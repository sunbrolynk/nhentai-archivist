"""The only door to the network: every nhentai API call goes through NhentaiClient,
every image download through ImageClient.

NhentaiClient owns the base URL, the User-Agent, the optional API key header,
per-endpoint pacing, the bounded 429 backoff and the response size cap. ImageClient is a
separate connection pool without the key, so it never reaches the image hosts. Errors
carry the status and path only, never the request, its headers or the key.
"""

# Standard library
import enum
import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

# Third party
import httpx

# Internal
from app import __version__
from app.core.config import SecretStr
from app.core.files import remove_regular
from app.core.logging import log_failure
from app.services.nhentai.validation import parse_decimal

log = logging.getLogger(__name__)

BASE_URL = "https://nhentai.net/api/v2/"
USER_AGENT = f"nhentai-archivist/{__version__} (+https://github.com/sunbrolynk/nhentai-archivist)"
MAX_BODY_BYTES = 5 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
RATE_LIMIT_BACKOFF = (15.0, 30.0, 60.0)
SERVER_ERROR_BACKOFF = (5.0, 15.0)

DEFAULT_IMAGE_SERVER = "https://i.nhentai.net"
IMAGE_HOST = re.compile(r"[a-z0-9-]+\.nhentai\.net")
MAX_IMAGE_BYTES = 32 * 1024 * 1024
IMAGE_DEADLINE = 120.0
IMAGE_BACKOFF_DEFAULT = 5.0
IMAGE_BACKOFF_MAX = 60.0
HEADER_BYTES = 12


class Endpoint(enum.Enum):
    """API endpoints with their own rate limit."""

    SEARCH = "search"
    GALLERY = "gallery"
    CDN = "cdn"


# Requests per minute: the last limits nhentai documented, anonymous and with a key.
# cdn has no documented limit; it is called once per run and paced like gallery.
RATE_LIMITS: dict[bool, dict[Endpoint, int]] = {
    False: {Endpoint.SEARCH: 10, Endpoint.GALLERY: 20, Endpoint.CDN: 20},
    True: {Endpoint.SEARCH: 20, Endpoint.GALLERY: 45, Endpoint.CDN: 45},
}


class NhentaiError(Exception):
    """A call to the nhentai API failed."""


class ApiKeyError(NhentaiError):
    """nhentai refused the call for lack of a valid API key; no later call will succeed."""


class RateLimitedError(NhentaiError):
    """nhentai kept answering 429 after the whole backoff budget was spent."""


class BlockedError(NhentaiError):
    """A 401/403 that is not an API answer, such as a bot-protection page; keys will not help."""


class ApiResponseError(NhentaiError):
    """The response was not a usable JSON answer (status, redirect, type or size)."""


class ApiUnavailableError(NhentaiError):
    """Server errors or transport failures outlasted the retry budget."""


class ImageError(NhentaiError):
    """One image download from one server failed; nothing was left under the page name.

    retry_after is set for 429 and 5xx answers: the seconds to wait before the next try.
    """

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ImageNotFoundError(ImageError):
    """The image server answered 404; the servers mirror each other, so it is gone everywhere."""


def is_image_server(url: object) -> bool:
    """True for an https origin on an nhentai.net subdomain, with nothing else in the URL."""
    # urlsplit drops tab, CR and LF silently and keeps an empty "?" or "#" as nothing.
    if not isinstance(url, str) or len(url) > 255 or url.endswith(("?", "#")):
        return False
    if not all("!" <= char <= "~" for char in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and IMAGE_HOST.fullmatch(parts.hostname or "") is not None
        and parts.username is None
        and parts.password is None
        and port in (None, 443)
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    )


def image_servers(data: object) -> list[str]:
    """The valid image servers from a GET cdn answer; invalid entries are dropped with a warning."""
    entries = data.get("image_servers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ApiResponseError("cdn: not a cdn answer")
    servers: list[str] = []
    for entry in entries:
        if is_image_server(entry):
            servers.append(entry.rstrip("/"))
        else:
            log.warning("image server dropped, not an https nhentai.net host entry=%.80r", entry)
    if not servers:
        raise ApiResponseError("cdn: no usable image servers")
    return servers


def _retry_after(response: httpx.Response) -> float:
    """Retry-After in seconds, capped; the default when absent, an HTTP date or over 10 digits."""
    seconds = parse_decimal(response.headers.get("Retry-After", ""))
    return min(IMAGE_BACKOFF_DEFAULT if seconds is None else seconds, IMAGE_BACKOFF_MAX)


def _content_length(response: httpx.Response, url: str) -> int:
    length = parse_decimal(response.headers.get("Content-Length", ""))
    if length is None:
        raise ImageError(f"{url}: no Content-Length")
    if not 0 < length <= MAX_IMAGE_BYTES:
        raise ImageError(f"{url}: Content-Length {length} outside 1..{MAX_IMAGE_BYTES}")
    return length


def _error_detail(body: bytes) -> str:
    """The API's own `error` (or 422 `detail`) text, shortened, or nothing."""
    try:
        data = json.loads(body)
        message = data.get("error") or data.get("detail")
    except (ValueError, RecursionError, AttributeError):
        return ""
    return f": {str(message)[:200]!r}" if message else ""


def _is_json(response: httpx.Response) -> bool:
    content_type: str = response.headers.get("Content-Type", "")
    return content_type.split(";")[0].strip().lower() == "application/json"


class NhentaiClient:
    """Paced JSON GETs against the nhentai v2 API."""

    def __init__(
        self,
        api_key: SecretStr | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if api_key is not None:
            headers["Authorization"] = f"Key {api_key.get_secret_value()}"
        self._has_key = api_key is not None
        self._intervals = {
            endpoint: 60.0 / per_minute
            for endpoint, per_minute in RATE_LIMITS[self._has_key].items()
        }
        self._last_request: dict[Endpoint, float] = {}
        self._clock = clock
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers=headers,
            timeout=TIMEOUT,
            follow_redirects=False,
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _pace(self, endpoint: Endpoint) -> None:
        last = self._last_request.get(endpoint)
        if last is not None:
            wait = last + self._intervals[endpoint] - self._clock()
            if wait > 0:
                log.debug("pacing endpoint=%s wait=%.2fs", endpoint.value, wait)
                self._sleep(wait)
        self._last_request[endpoint] = self._clock()

    def _send(
        self, endpoint: Endpoint, path: str, params: Mapping[str, str | int] | None
    ) -> tuple[httpx.Response, bytes]:
        """One paced GET; the body is read up to the cap and no further."""
        self._pace(endpoint)
        with self._http.stream("GET", path, params=params) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    raise ApiResponseError(f"{path}: response larger than {MAX_BODY_BYTES} bytes")
        return response, bytes(body)

    def image_servers(self) -> list[str]:
        """The CDN image servers, validated; fails when none is usable."""
        log.info("image servers fetch start")
        try:
            servers = image_servers(self.get_json(Endpoint.CDN, "cdn"))
        except NhentaiError as error:
            log_failure(log, "image servers failed", error)
            raise
        log.info("image servers fetch done servers=%d", len(servers))
        return servers

    def get_json(
        self, endpoint: Endpoint, path: str, params: Mapping[str, str | int] | None = None
    ) -> Any | None:
        """GET path and return its parsed JSON, or None on 404."""
        rate_limited = 0
        failures = 0
        while True:
            try:
                response, body = self._send(endpoint, path, params)
            except httpx.DecodingError:
                # from None keeps the httpx error and its request headers out of printed tracebacks.
                raise ApiResponseError(f"{path}: response body could not be decoded") from None
            except httpx.TransportError as error:
                status = f"transport error {type(error).__name__}"
            else:
                status = str(response.status_code)
                if response.status_code == 200:
                    return self._parse(path, response, body)
                if response.status_code == 404:
                    return None
                if response.status_code in (401, 403):
                    if not _is_json(response):
                        raise BlockedError(
                            f"{path}: blocked by nhentai's protection (status {status})"
                        )
                    raise ApiKeyError(self._key_message(path, response, body))
                if response.status_code == 429:
                    if rate_limited == len(RATE_LIMIT_BACKOFF):
                        raise RateLimitedError(
                            f"{path}: nhentai still answered 429 after backing off "
                            f"{sum(RATE_LIMIT_BACKOFF):.0f}s; try again later"
                        )
                    delay = RATE_LIMIT_BACKOFF[rate_limited]
                    rate_limited += 1
                    log.warning("rate limited path=%s retry_in=%.0fs", path, delay)
                    self._sleep(delay)
                    continue
                if response.status_code < 500:
                    raise ApiResponseError(f"{path}: unexpected HTTP {status}{_error_detail(body)}")
            if failures == len(SERVER_ERROR_BACKOFF):
                raise ApiUnavailableError(f"{path}: {status}, gave up after {failures + 1} tries")
            delay = SERVER_ERROR_BACKOFF[failures]
            failures += 1
            log.warning("request failed path=%s status=%s retry_in=%.0fs", path, status, delay)
            self._sleep(delay)

    def _key_message(self, path: str, response: httpx.Response, body: bytes) -> str:
        detail = _error_detail(body)
        if self._has_key:
            return (
                f"API key rejected: nhentai answered HTTP {response.status_code} for {path}"
                f"{detail}. Check NHENTAI_API_KEY."
            )
        return (
            f"API key required: nhentai answered HTTP {response.status_code} for {path}"
            f"{detail}. Add NHENTAI_API_KEY to the settings."
        )

    @staticmethod
    def _parse(path: str, response: httpx.Response, body: bytes) -> Any:
        if not _is_json(response):
            content_type = response.headers.get("Content-Type", "")
            raise ApiResponseError(f"{path}: expected JSON, got {content_type[:50]!r}")
        try:
            return json.loads(body)
        except (ValueError, RecursionError):
            raise ApiResponseError(f"{path}: response is not valid JSON") from None


class ImageClient:
    """Streamed image downloads to files, safe to share between worker threads.

    No Authorization header, no base URL and no redirects: every URL is checked against
    the image host rule before it is requested.
    """

    def __init__(
        self,
        workers: int,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._http = httpx.Client(
            # identity: Content-Length must count the image bytes, and nothing gets decompressed.
            headers={"User-Agent": USER_AGENT, "Accept": "image/*", "Accept-Encoding": "identity"},
            timeout=TIMEOUT,
            follow_redirects=False,
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            limits=httpx.Limits(max_connections=workers, max_keepalive_connections=workers),
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def download(
        self, server: str, path: str, dest: Path, header_ok: Callable[[bytes], bool]
    ) -> int:
        """Stream server + path into dest through dest.part and return the size.

        dest appears only once the whole body arrived, matched Content-Length and
        passed header_ok on its first bytes; on any failure the .part file is removed.
        """
        if not (is_image_server(server) and path.startswith("/")):
            raise ValueError("not an image server URL")
        url = server + path
        part = dest.with_name(dest.name + ".part")
        remove_regular(part)
        try:
            size = self._stream(url, part, header_ok)
            os.replace(part, dest)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            part.unlink(missing_ok=True)
            # from None keeps the httpx error and its request out of printed tracebacks.
            raise ImageError(f"{url}: transport error {type(error).__name__}") from None
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        return size

    def _stream(self, url: str, part: Path, header_ok: Callable[[bytes], bool]) -> int:
        deadline = self._clock() + IMAGE_DEADLINE
        with self._http.stream("GET", url) as response:
            status = response.status_code
            if status == 404:
                raise ImageNotFoundError(f"{url}: HTTP 404")
            if status == 429 or status >= 500:
                raise ImageError(f"{url}: HTTP {status}", retry_after=_retry_after(response))
            if status != 200:
                raise ImageError(f"{url}: HTTP {status}")
            length = _content_length(response, url)
            log.debug(
                "image response url=%s length=%d content_type=%.50r",
                url,
                length,
                response.headers.get("Content-Type", ""),
            )
            written = 0
            head = b""
            with part.open("xb") as file:
                for chunk in response.iter_bytes():
                    written += len(chunk)
                    if written > length:
                        raise ImageError(f"{url}: body longer than Content-Length {length}")
                    if self._clock() > deadline:
                        raise ImageError(f"{url}: took longer than {IMAGE_DEADLINE:.0f}s")
                    if len(head) < HEADER_BYTES:
                        head += chunk[: HEADER_BYTES - len(head)]
                    file.write(chunk)
                if written != length:
                    raise ImageError(f"{url}: got {written} of {length} bytes")
                if not header_ok(head):
                    raise ImageError(f"{url}: content is not the expected image type")
                file.flush()
                os.fsync(file.fileno())
        return written
