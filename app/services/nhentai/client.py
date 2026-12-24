"""The only door to the network: every nhentai API call goes through NhentaiClient.

It owns the base URL, the User-Agent, the optional API key header, per-endpoint pacing,
the bounded 429 backoff and the response size cap. Errors carry the status and path
only, never the request, its headers or the key.
"""

# Standard library
import enum
import json
import logging
import time
from collections.abc import Callable, Mapping
from http.cookiejar import CookieJar, DefaultCookiePolicy
from types import TracebackType
from typing import Any, Self

# Third party
import httpx

# Internal
from app import __version__
from app.core.config import SecretStr

log = logging.getLogger(__name__)

BASE_URL = "https://nhentai.net/api/v2/"
USER_AGENT = f"nhentai-archivist/{__version__} (+https://github.com/sunbrolynk/nhentai-archivist)"
MAX_BODY_BYTES = 5 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
RATE_LIMIT_BACKOFF = (15.0, 30.0, 60.0)
SERVER_ERROR_BACKOFF = (5.0, 15.0)


class Endpoint(enum.Enum):
    """API endpoints with their own rate limit."""

    SEARCH = "search"
    GALLERY = "gallery"


# Requests per minute: the last limits nhentai documented, anonymous and with a key.
RATE_LIMITS: dict[bool, dict[Endpoint, int]] = {
    False: {Endpoint.SEARCH: 10, Endpoint.GALLERY: 20},
    True: {Endpoint.SEARCH: 20, Endpoint.GALLERY: 45},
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
