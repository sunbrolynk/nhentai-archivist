# Standard library
import gzip
import logging
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

# Third party
import httpx
import pytest

# Internal
from app import __version__
from app.services.library.pages import header_ok
from app.services.nhentai.client import (
    DEFAULT_IMAGE_SERVER,
    MAX_BODY_BYTES,
    MAX_IMAGE_BYTES,
    USER_AGENT,
    ApiKeyError,
    ApiResponseError,
    ApiUnavailableError,
    BlockedError,
    Endpoint,
    ImageClient,
    ImageError,
    ImageNotFoundError,
    NhentaiError,
    RateLimitedError,
    image_servers,
    is_image_server,
)
from tests.conftest import (
    API_KEY,
    MAGIC,
    ClientFactory,
    FakeClock,
    ImagesFactory,
    image_response,
    json_response,
)

OK = {"ok": True}


class Recorder:
    """A MockTransport handler that answers from a script and records every request."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def full_text(error: BaseException) -> str:
    return "".join(traceback.format_exception(error))


def test_requests_go_to_the_v2_base_with_an_honest_user_agent_and_no_key(
    make_client: ClientFactory,
) -> None:
    handler = Recorder(json_response(OK))
    with make_client(handler) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/300000") == OK
    request = handler.requests[0]
    assert str(request.url) == "https://nhentai.net/api/v2/galleries/300000"
    assert request.headers["User-Agent"] == (
        f"nhentai-archivist/{__version__} (+https://github.com/sunbrolynk/nhentai-archivist)"
    )
    assert "Mozilla" not in request.headers["User-Agent"]
    assert "Authorization" not in request.headers


def test_api_key_goes_in_the_authorization_header_only(make_client: ClientFactory) -> None:
    handler = Recorder(json_response(OK))
    with make_client(handler, api_key=API_KEY) as client:
        client.get_json(Endpoint.SEARCH, "search", {"query": "a", "page": 1})
    request = handler.requests[0]
    assert request.headers["Authorization"] == f"Key {API_KEY}"
    assert API_KEY not in str(request.url)


def test_cookies_set_by_the_server_are_never_sent_back(make_client: ClientFactory) -> None:
    handler = Recorder(
        httpx.Response(200, json=OK, headers={"Set-Cookie": "csrftoken=abc; Path=/"}),
        json_response(OK),
    )
    with make_client(handler) as client:
        client.get_json(Endpoint.GALLERY, "galleries/1")
        client.get_json(Endpoint.GALLERY, "galleries/2")
    assert "Cookie" not in handler.requests[1].headers


@pytest.mark.parametrize(
    ("api_key", "gallery_wait", "search_wait"),
    [(None, 60 / 20, 60 / 10), (API_KEY, 60 / 45, 60 / 20)],
)
def test_pacing_waits_per_endpoint_by_the_documented_limits(
    make_client: ClientFactory,
    clock: FakeClock,
    api_key: str | None,
    gallery_wait: float,
    search_wait: float,
) -> None:
    with make_client(Recorder(json_response(OK)), api_key=api_key) as client:
        client.get_json(Endpoint.GALLERY, "galleries/1")
        client.get_json(Endpoint.SEARCH, "search")  # another endpoint: no wait
        assert clock.sleeps == []
        client.get_json(Endpoint.GALLERY, "galleries/2")
        assert clock.sleeps == [pytest.approx(gallery_wait)]
        client.get_json(Endpoint.SEARCH, "search")
        # The gallery wait already counts towards the search interval.
        assert clock.sleeps[1] == pytest.approx(search_wait - gallery_wait)
        clock.now += 3600
        client.get_json(Endpoint.GALLERY, "galleries/3")
        assert len(clock.sleeps) == 2


def test_429_backs_off_15_30_60_then_succeeds(make_client: ClientFactory, clock: FakeClock) -> None:
    limited = httpx.Response(429)
    handler = Recorder(limited, limited, limited, json_response(OK))
    with make_client(handler) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/1") == OK
    assert clock.sleeps == [15.0, 30.0, 60.0]
    assert len(handler.requests) == 4


def test_429_after_the_whole_backoff_fails_loudly(
    make_client: ClientFactory, clock: FakeClock
) -> None:
    handler = Recorder(httpx.Response(429))
    with make_client(handler, api_key=API_KEY) as client, pytest.raises(RateLimitedError) as caught:
        client.get_json(Endpoint.GALLERY, "galleries/1")
    assert clock.sleeps == [15.0, 30.0, 60.0]
    assert len(handler.requests) == 4
    assert "galleries/1" in str(caught.value)
    assert API_KEY not in full_text(caught.value)


@pytest.mark.parametrize(
    "failure",
    [httpx.Response(500), httpx.Response(503), httpx.ConnectError("refused")],
    ids=["500", "503", "transport"],
)
def test_server_and_transport_errors_retry_twice_then_give_up(
    make_client: ClientFactory, clock: FakeClock, failure: httpx.Response | Exception
) -> None:
    handler = Recorder(failure, failure, json_response(OK))
    with make_client(handler) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/1") == OK
    assert clock.sleeps == [5.0, 15.0]

    clock.sleeps.clear()
    handler = Recorder(failure)
    with make_client(handler, api_key=API_KEY) as client:
        with pytest.raises(ApiUnavailableError) as caught:
            client.get_json(Endpoint.GALLERY, "galleries/1")
    assert len(handler.requests) == 3
    assert clock.sleeps[-2:] == [5.0, 15.0]
    assert API_KEY not in full_text(caught.value)


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize(
    ("api_key", "wording"), [(None, "API key required"), (API_KEY, "API key rejected")]
)
def test_auth_refusal_says_required_without_a_key_and_rejected_with_one(
    make_client: ClientFactory, status: int, api_key: str | None, wording: str
) -> None:
    handler = Recorder(json_response({"error": "Authentication required"}, status))
    with make_client(handler, api_key=api_key) as client, pytest.raises(ApiKeyError) as caught:
        client.get_json(Endpoint.GALLERY, "galleries/1")
    message = str(caught.value)
    assert message.startswith(wording)
    other = "API key rejected" if api_key is None else "API key required"
    assert other not in message
    assert str(status) in message and "Authentication required" in message
    assert len(handler.requests) == 1
    assert API_KEY not in full_text(caught.value)
    assert "Authorization" not in full_text(caught.value)


def test_404_returns_none_without_retrying(make_client: ClientFactory, clock: FakeClock) -> None:
    handler = Recorder(json_response({"error": "Gallery not found"}, 404))
    with make_client(handler) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/999999999") is None
    assert len(handler.requests) == 1
    assert clock.sleeps == []


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_errors_and_never_followed(make_client: ClientFactory, status: int) -> None:
    handler = Recorder(httpx.Response(status, headers={"Location": "https://evil.example/x"}))
    with make_client(handler, api_key=API_KEY) as client, pytest.raises(ApiResponseError) as caught:
        client.get_json(Endpoint.GALLERY, "galleries/1")
    assert len(handler.requests) == 1
    assert f"HTTP {status}" in str(caught.value)
    assert "evil.example" not in str(caught.value)


def test_other_client_errors_fail_at_once_with_the_api_message(
    make_client: ClientFactory, clock: FakeClock
) -> None:
    handler = Recorder(json_response({"error": "bad page"}, 422))
    with make_client(handler) as client, pytest.raises(ApiResponseError, match="422.*bad page"):
        client.get_json(Endpoint.SEARCH, "search")
    assert len(handler.requests) == 1
    assert clock.sleeps == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>cloudflare</html>", headers={"Content-Type": "text/html"}),
        httpx.Response(200, content=b"{not json", headers={"Content-Type": "application/json"}),
        httpx.Response(200, content=b'{"a": 1}'),
    ],
    ids=["html", "broken-json", "no-content-type"],
)
def test_non_json_answers_are_rejected(
    make_client: ClientFactory, response: httpx.Response
) -> None:
    with make_client(Recorder(response)) as client, pytest.raises(ApiResponseError):
        client.get_json(Endpoint.GALLERY, "galleries/1")


def test_json_with_a_charset_parameter_is_accepted(make_client: ClientFactory) -> None:
    response = httpx.Response(
        200, content=b'{"a": 1}', headers={"Content-Type": "Application/JSON; charset=utf-8"}
    )
    with make_client(Recorder(response)) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/1") == {"a": 1}


def json_of_size(size: int) -> httpx.Response:
    body = b'"' + b"a" * (size - 2) + b'"'
    return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})


def test_body_over_5_mib_is_rejected_and_one_at_the_cap_is_read(
    make_client: ClientFactory,
) -> None:
    assert MAX_BODY_BYTES == 5 * 1024 * 1024
    with make_client(Recorder(json_of_size(MAX_BODY_BYTES))) as client:
        body = client.get_json(Endpoint.GALLERY, "galleries/1")
        assert body is not None and len(body) == MAX_BODY_BYTES - 2
    with make_client(Recorder(json_of_size(MAX_BODY_BYTES + 1))) as client:
        with pytest.raises(ApiResponseError, match="larger than"):
            client.get_json(Endpoint.GALLERY, "galleries/1")


def gzip_garbage() -> httpx.Response:
    headers = {"Content-Encoding": "gzip", "Content-Type": "application/json"}
    # A stream, so the body is only decoded when the client reads it.
    return httpx.Response(200, stream=httpx.ByteStream(b"not gzip at all"), headers=headers)


def deep_json(status: int) -> httpx.Response:
    # Small enough for the size cap, deep enough to exhaust the json module's recursion.
    body = b"[" * 200_000 + b"]" * 200_000
    return httpx.Response(status, content=body, headers={"Content-Type": "application/json"})


def test_a_body_that_cannot_be_decoded_is_an_api_response_error(
    make_client: ClientFactory, clock: FakeClock
) -> None:
    handler = Recorder(gzip_garbage())
    with make_client(handler, api_key=API_KEY) as client:
        with pytest.raises(ApiResponseError, match="could not be decoded") as caught:
            client.get_json(Endpoint.GALLERY, "galleries/1")
    assert caught.value.__cause__ is None
    assert len(handler.requests) == 1 and clock.sleeps == []
    gzipped = httpx.Response(
        200,
        content=gzip.compress(b'{"a": 1}'),
        headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
    )
    with make_client(Recorder(gzipped)) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/1") == {"a": 1}


def test_deeply_nested_json_is_an_api_response_error_not_a_crash(
    make_client: ClientFactory,
) -> None:
    with make_client(Recorder(deep_json(200))) as client:
        with pytest.raises(ApiResponseError, match="not valid JSON"):
            client.get_json(Endpoint.GALLERY, "galleries/1")
    with make_client(Recorder(deep_json(422))) as client:
        with pytest.raises(ApiResponseError, match="unexpected HTTP 422$"):
            client.get_json(Endpoint.SEARCH, "search")
    with make_client(Recorder(deep_json(403))) as client:
        with pytest.raises(ApiKeyError, match=r"HTTP 403 for galleries/1\. Add"):
            client.get_json(Endpoint.GALLERY, "galleries/1")
    nested = b"[" * 50 + b"]" * 50
    shallow = httpx.Response(200, content=nested, headers={"Content-Type": "application/json"})
    with make_client(Recorder(shallow)) as client:
        assert client.get_json(Endpoint.GALLERY, "galleries/1") is not None


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize(
    "response_kwargs",
    [
        {"text": "<html>Just a moment...</html>", "headers": {"Content-Type": "text/html"}},
        {"content": b'{"error": "x"}'},
    ],
    ids=["html", "json-without-content-type"],
)
def test_a_non_json_auth_refusal_is_a_block_not_a_key_problem(
    make_client: ClientFactory, status: int, response_kwargs: dict[str, Any]
) -> None:
    handler = Recorder(httpx.Response(status, **response_kwargs))
    with make_client(handler, api_key=API_KEY) as client, pytest.raises(BlockedError) as caught:
        client.get_json(Endpoint.GALLERY, "galleries/1")
    assert str(caught.value) == (f"galleries/1: blocked by nhentai's protection (status {status})")
    assert not isinstance(caught.value, ApiKeyError)
    assert len(handler.requests) == 1
    with make_client(Recorder(json_response({"error": "x"}, status))) as client:
        with pytest.raises(ApiKeyError):
            client.get_json(Endpoint.GALLERY, "galleries/1")


def test_a_422_explains_itself_with_the_detail_field(make_client: ClientFactory) -> None:
    answer = json_response({"detail": [{"msg": "page must be positive"}]}, 422)
    with make_client(Recorder(answer)) as client:
        with pytest.raises(ApiResponseError, match="422: .*page must be positive"):
            client.get_json(Endpoint.SEARCH, "search")
    with make_client(Recorder(json_response({"other": "x"}, 422))) as client:
        with pytest.raises(ApiResponseError, match="unexpected HTTP 422$"):
            client.get_json(Endpoint.SEARCH, "search")
    both = json_response({"error": "from error", "detail": "from detail"}, 422)
    with make_client(Recorder(both)) as client:
        with pytest.raises(ApiResponseError, match="from error"):
            client.get_json(Endpoint.SEARCH, "search")


ERROR_CASES: list[tuple[Callable[[], httpx.Response | Exception], type[NhentaiError]]] = [
    (lambda: httpx.Response(429), RateLimitedError),
    (lambda: httpx.Response(502), ApiUnavailableError),
    (lambda: httpx.ReadTimeout("timed out"), ApiUnavailableError),
    (lambda: json_response({"error": "nope"}, 403), ApiKeyError),
    (lambda: httpx.Response(302, headers={"Location": "/x"}), ApiResponseError),
    (
        lambda: httpx.Response(200, text="x", headers={"Content-Type": "text/plain"}),
        ApiResponseError,
    ),
    (lambda: json_of_size(MAX_BODY_BYTES + 1), ApiResponseError),
    (lambda: gzip_garbage(), ApiResponseError),
    (lambda: deep_json(200), ApiResponseError),
    (lambda: httpx.Response(403, text="<html>challenge</html>"), BlockedError),
]


@pytest.mark.parametrize(("answer", "error_type"), ERROR_CASES)
def test_errors_and_logs_never_carry_the_key_or_headers(
    make_client: ClientFactory,
    caplog: pytest.LogCaptureFixture,
    answer: Callable[[], httpx.Response | Exception],
    error_type: type[NhentaiError],
) -> None:
    caplog.set_level(logging.DEBUG)
    with make_client(Recorder(answer()), api_key=API_KEY) as client:
        with pytest.raises(error_type) as caught:
            client.get_json(Endpoint.GALLERY, "galleries/1")
    # The message, repr and log, not the formatted traceback: its file paths can hold any name.
    shown = str(caught.value) + repr(caught.value) + caplog.text
    for leak in (API_KEY, "Authorization", "User-Agent", USER_AGENT):
        assert leak not in shown
    assert API_KEY not in full_text(caught.value)
    assert "galleries/1" in str(caught.value)


# Image downloads

PAGE_PATH = "/galleries/1563073/1.jpg"
JPG = MAGIC["jpg"] + b"rest of the page"


def fetch(images: ImageClient, dest: Path, server: str = DEFAULT_IMAGE_SERVER) -> int:
    return images.download(server, PAGE_PATH, dest, header_ok("jpg"))


def leftovers(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def test_an_image_lands_under_its_name_with_no_key_cookie_or_compression(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    handler = Recorder(image_response(JPG))
    with make_images(handler) as images:
        assert fetch(images, tmp_path / "1.jpg") == len(JPG)
    assert (tmp_path / "1.jpg").read_bytes() == JPG
    assert leftovers(tmp_path) == ["1.jpg"]
    request = handler.requests[0]
    assert str(request.url) == "https://i.nhentai.net/galleries/1563073/1.jpg"
    assert request.headers["User-Agent"] == USER_AGENT
    assert request.headers["Accept-Encoding"] == "identity"
    assert "Authorization" not in request.headers
    assert "Cookie" not in request.headers


def test_a_cookie_an_image_server_sets_is_never_sent_back(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    handler = Recorder(
        httpx.Response(
            200,
            headers={"Content-Length": str(len(JPG)), "Set-Cookie": "track=abc; Path=/"},
            content=JPG,
        ),
        image_response(JPG),
    )
    with make_images(handler) as images:
        fetch(images, tmp_path / "1.jpg")
        fetch(images, tmp_path / "2.jpg")
    assert handler.requests[0].headers.get("Cookie") is None
    assert handler.requests[1].headers.get("Cookie") is None


def test_a_404_is_not_found_with_no_retry_hint_and_nothing_left(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    with make_images(Recorder(httpx.Response(404, text="<html>404</html>"))) as images:
        with pytest.raises(ImageNotFoundError) as caught:
            fetch(images, tmp_path / "1.jpg")
    assert caught.value.retry_after is None
    assert leftovers(tmp_path) == []


def latin1(headers: dict[str, str]) -> list[tuple[bytes, bytes]]:
    """Raw header bytes, so a value such as superscript two reaches the client as sent."""
    return [(key.encode(), value.encode("latin-1")) for key, value in headers.items()]


@pytest.mark.parametrize("status", [429, 500, 503])
@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [
        ({"Retry-After": "7"}, 7.0),
        ({"Retry-After": "0"}, 0.0),
        ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, 5.0),
        ({}, 5.0),
        ({"Retry-After": "60"}, 60.0),
        ({"Retry-After": "600"}, 60.0),
        ({"Retry-After": "-3"}, 5.0),
        ({"Retry-After": "1.5"}, 5.0),
        ({"Retry-After": "\u00b2"}, 5.0),
        # Ten digits is the longest number read; eleven is not a number of seconds at all.
        ({"Retry-After": "9999999999"}, 60.0),
        ({"Retry-After": "99999999999"}, 5.0),
    ],
)
def test_429_and_5xx_say_how_long_to_wait_capped_at_60_seconds(
    make_images: ImagesFactory,
    tmp_path: Path,
    status: int,
    retry_after: dict[str, str],
    expected: float,
) -> None:
    answer = httpx.Response(status, headers=latin1(retry_after))
    with make_images(Recorder(answer)) as images:
        with pytest.raises(ImageError) as caught:
            fetch(images, tmp_path / "1.jpg")
    assert not isinstance(caught.value, ImageNotFoundError)
    assert caught.value.retry_after == expected
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("status", [201, 204, 206, 301, 302, 304, 307, 400, 403, 418])
def test_any_other_status_fails_without_a_retry_hint_or_following_a_redirect(
    make_images: ImagesFactory, tmp_path: Path, status: int
) -> None:
    handler = Recorder(
        httpx.Response(status, headers={"Location": "https://evil.example/x.jpg"}, content=JPG),
        image_response(JPG),
    )
    with make_images(handler) as images:
        with pytest.raises(ImageError, match=f"HTTP {status}") as caught:
            fetch(images, tmp_path / "1.jpg")
        assert caught.value.retry_after is None
        assert not isinstance(caught.value, ImageNotFoundError)
        assert len(handler.requests) == 1
        assert leftovers(tmp_path) == []
        # The same client still downloads once the server answers 200.
        assert fetch(images, tmp_path / "1.jpg") == len(JPG)


def stream_with(length: str | None, *chunks: bytes) -> httpx.Response:
    headers = {} if length is None else {"Content-Length": length}
    return httpx.Response(200, headers=latin1(headers), content=iter(chunks))


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (stream_with(None, JPG), "no Content-Length"),
        (stream_with("abc", JPG), "no Content-Length"),
        (stream_with("\u00b2", JPG), "no Content-Length"),
        (stream_with("-5", JPG), "no Content-Length"),
        (stream_with("1" * 11, JPG), "no Content-Length"),
        (stream_with("9" * 10, JPG), "outside 1.."),
        (stream_with("0", b""), "outside 1.."),
        (stream_with(str(MAX_IMAGE_BYTES + 1), JPG), "outside 1.."),
        (stream_with("4", JPG), "body longer than Content-Length 4"),
        (stream_with(str(len(JPG) + 1), JPG), f"got {len(JPG)} of {len(JPG) + 1} bytes"),
        (image_response(b"<html>Not an image</html>"), "not the expected image type"),
        (image_response(MAGIC["webp"]), "not the expected image type"),
    ],
)
def test_a_body_that_is_not_the_whole_announced_image_fails_and_leaves_nothing(
    make_images: ImagesFactory, tmp_path: Path, answer: httpx.Response, message: str
) -> None:
    with make_images(Recorder(answer)) as images:
        with pytest.raises(ImageError, match=message) as caught:
            fetch(images, tmp_path / "1.jpg")
    assert caught.value.retry_after is None
    assert leftovers(tmp_path) == []


def test_the_size_check_accepts_one_byte_and_a_body_split_into_chunks(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    handler = Recorder(
        stream_with("1", b"x"), stream_with(str(len(JPG)), *(bytes([b]) for b in JPG))
    )
    with make_images(handler) as images:
        assert images.download(DEFAULT_IMAGE_SERVER, "/a", tmp_path / "a", lambda _: True) == 1
        # Byte-sized chunks: the header check still sees the first 12 bytes together.
        assert fetch(images, tmp_path / "1.jpg") == len(JPG)
    assert (tmp_path / "1.jpg").read_bytes() == JPG


@pytest.mark.parametrize(("step", "finishes"), [(59.0, True), (61.0, False)])
def test_an_image_has_120_seconds_in_all(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, step: float, finishes: bool
) -> None:
    def slow() -> Iterator[bytes]:
        for chunk in (JPG[:8], JPG[8:]):
            clock.now += step
            yield chunk

    answer = httpx.Response(200, headers={"Content-Length": str(len(JPG))}, content=slow())
    with make_images(Recorder(answer)) as images:
        if finishes:
            assert fetch(images, tmp_path / "1.jpg") == len(JPG)
        else:
            with pytest.raises(ImageError, match="took longer than 120s"):
                fetch(images, tmp_path / "1.jpg")
    assert leftovers(tmp_path) == (["1.jpg"] if finishes else [])


def test_a_transport_error_is_an_image_error_that_hides_the_request(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    handler = Recorder(httpx.ConnectError("boom"), image_response(JPG))
    with make_images(handler) as images:
        with pytest.raises(ImageError, match="transport error ConnectError") as caught:
            fetch(images, tmp_path / "1.jpg")
        assert caught.value.__cause__ is None and caught.value.__suppress_context__
        assert leftovers(tmp_path) == []
        assert fetch(images, tmp_path / "1.jpg") == len(JPG)


def test_an_unusable_url_is_an_image_error_and_leaves_nothing(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    handler = Recorder(httpx.InvalidURL("Invalid non-printable ASCII character in URL"))
    with make_images(handler) as images:
        with pytest.raises(ImageError, match="transport error InvalidURL") as caught:
            fetch(images, tmp_path / "1.jpg")
    assert caught.value.retry_after is None
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert leftovers(tmp_path) == []


def test_a_connection_lost_mid_body_leaves_no_part_file(
    make_images: ImagesFactory, tmp_path: Path
) -> None:
    def cut_off() -> Iterator[bytes]:
        yield JPG[:8]
        assert (tmp_path / "1.jpg.part").exists()
        raise httpx.ReadError("connection reset")

    answer = httpx.Response(200, headers={"Content-Length": str(len(JPG))}, content=cut_off())
    with make_images(Recorder(answer)) as images:
        with pytest.raises(ImageError, match="transport error ReadError"):
            fetch(images, tmp_path / "1.jpg")
    assert leftovers(tmp_path) == []


def test_a_stale_regular_part_file_is_replaced(make_images: ImagesFactory, tmp_path: Path) -> None:
    (tmp_path / "1.jpg.part").write_bytes(b"half a page")
    with make_images(Recorder(image_response(JPG))) as images:
        fetch(images, tmp_path / "1.jpg")
    assert leftovers(tmp_path) == ["1.jpg"]
    assert (tmp_path / "1.jpg").read_bytes() == JPG


@pytest.mark.parametrize("kind", ["symlink", "directory"])
def test_a_part_path_that_is_not_a_regular_file_is_refused_before_any_request(
    make_images: ImagesFactory, tmp_path: Path, kind: str
) -> None:
    target = tmp_path / "elsewhere"
    target.write_bytes(b"keep me")
    part = tmp_path / "1.jpg.part"
    if kind == "symlink":
        part.symlink_to(target)
    else:
        part.mkdir()
    handler = Recorder(image_response(JPG))
    with make_images(handler) as images:
        with pytest.raises(FileExistsError):
            fetch(images, tmp_path / "1.jpg")
    assert handler.requests == []
    assert part.is_symlink() if kind == "symlink" else part.is_dir()
    assert target.read_bytes() == b"keep me"
    assert not (tmp_path / "1.jpg").exists()


@pytest.mark.parametrize(
    ("server", "path"),
    [
        ("http://i.nhentai.net", PAGE_PATH),
        ("https://evil.example", PAGE_PATH),
        ("https://i1.nhentai.net.evil.example", PAGE_PATH),
        ("https://i.nhentai.net", "galleries/1/1.jpg"),
        ("https://i.nhentai.net", "@evil.example/1.jpg"),
    ],
)
def test_download_refuses_a_server_or_path_that_fails_the_host_rule(
    make_images: ImagesFactory, tmp_path: Path, server: str, path: str
) -> None:
    handler = Recorder(image_response(JPG))
    with make_images(handler) as images:
        with pytest.raises(ValueError, match="not an image server URL"):
            images.download(server, path, tmp_path / "1.jpg", header_ok("jpg"))
        assert handler.requests == []
        fetch(images, tmp_path / "2.jpg", server="https://i3.nhentai.net")
    assert str(handler.requests[0].url).startswith("https://i3.nhentai.net/")


ONE_LABEL_255 = "https://" + "a" * (255 - len("https://.nhentai.net")) + ".nhentai.net"


@pytest.mark.parametrize(
    "url",
    [
        "https://i.nhentai.net",
        "https://i1.nhentai.net",
        "https://i4.nhentai.net/",
        "https://i1.nhentai.net:443",
        "https://img-cdn-2.nhentai.net",
        ONE_LABEL_255,
    ],
)
def test_https_nhentai_subdomain_origins_are_image_servers(url: str) -> None:
    assert len(ONE_LABEL_255) == 255
    assert is_image_server(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "http://i1.nhentai.net",
        "ftp://i1.nhentai.net",
        "i1.nhentai.net",
        "//i1.nhentai.net",
        "https://https://i1.nhentai.net",
        "https://nhentai.net",
        "https://a.b.nhentai.net",
        "https://evilnhentai.net",
        "https://i1.nhentai.net.evil.com",
        "https://i1.nhentai.net@evil.com",
        "https://user@i1.nhentai.net",
        "https://user:pw@i1.nhentai.net",
        "https://:pw@i1.nhentai.net",
        "https://i1.nhentai.net:8443",
        "https://i1.nhentai.net:99999",
        "https://i1.nhentai.net:x",
        "https://i1.nhentai.net/galleries",
        "https://i1.nhentai.net?x=1",
        "https://i1.nhentai.net#top",
        "https://i_1.nhentai.net",
        "https://[::1]",
        "",
        ONE_LABEL_255.replace("https://", "https://a"),
        None,
        443,
        b"https://i1.nhentai.net",
        ["https://i1.nhentai.net"],
    ],
)
def test_anything_else_is_not_an_image_server(url: object) -> None:
    assert is_image_server(url) is False


def test_image_servers_keeps_valid_entries_and_drops_the_rest_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    answer = {
        "image_servers": [
            "https://i1.nhentai.net/",
            "https://i2.nhentai.net",
            "https://i2.nhentai.net.evil.com",
            42,
            "x" * 500,
        ],
        "thumb_servers": ["https://t1.nhentai.net"],
    }
    with caplog.at_level(logging.WARNING):
        assert image_servers(answer) == ["https://i1.nhentai.net", "https://i2.nhentai.net"]
    dropped = [r.getMessage() for r in caplog.records]
    assert len(dropped) == 3
    assert "'https://i2.nhentai.net.evil.com'" in dropped[0]
    assert "entry=42" in dropped[1]
    # %.80r keeps a hostile entry from flooding the log.
    assert "x" * 80 not in dropped[2]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"image_servers": []}, "no usable image servers"),
        ({"image_servers": ["http://i1.nhentai.net", None]}, "no usable image servers"),
        ({"image_servers": "https://i1.nhentai.net"}, "not a cdn answer"),
        ({"thumb_servers": ["https://t1.nhentai.net"]}, "not a cdn answer"),
        (["https://i1.nhentai.net"], "not a cdn answer"),
        (None, "not a cdn answer"),
    ],
)
def test_a_cdn_answer_without_a_usable_server_fails(answer: object, message: str) -> None:
    with pytest.raises(ApiResponseError, match=message):
        image_servers(answer)


def test_the_client_asks_cdn_once_and_logs_a_failure_by_class(
    make_client: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    good = Recorder(json_response({"image_servers": ["https://i1.nhentai.net"]}))
    with make_client(good) as client:
        assert client.image_servers() == ["https://i1.nhentai.net"]
    assert [str(r.url) for r in good.requests] == ["https://nhentai.net/api/v2/cdn"]

    with make_client(Recorder(json_response({"image_servers": []}))) as client:
        with pytest.raises(ApiResponseError):
            client.image_servers()
    assert "image servers failed error_type=ApiResponseError error=cdn: no usable" in caplog.text


# Entries urlsplit would otherwise clean up or read as an empty query or fragment.
CONTROL_OR_EMPTY_SUFFIX = [
    "https://i1.nhentai.net\n",
    "https://i1.nhentai.net\r",
    "https://i1.nhen\ttai.net",
    "https://i1.nhentai.net/?",
    "https://i1.nhentai.net#",
    "https://i1.nhentai.net/#",
    " https://i1.nhentai.net",
    "https://i1.nhentai.net\x00",
    "https://i1.nhentai.net?a=1",
    "https://i1.nhentai.net\x7f",
    "https://i1.nhentai.net\u00a0",
    # Kelvin sign: lower() turns it into "k", so only the ASCII check refuses it.
    "https://\u212a1.nhentai.net",
]
CLEAN = ["https://i1.nhentai.net", "https://i1.nhentai.net/", "https://i.nhentai.net:443"]


@pytest.mark.parametrize("url", CONTROL_OR_EMPTY_SUFFIX)
def test_control_characters_spaces_and_empty_query_or_fragment_are_not_image_servers(
    url: str,
) -> None:
    assert is_image_server(url) is False


@pytest.mark.parametrize("url", CLEAN)
def test_clean_origins_stay_image_servers(url: str) -> None:
    assert is_image_server(url) is True


def test_image_servers_drops_control_and_empty_suffix_entries_and_keeps_clean_ones(
    caplog: pytest.LogCaptureFixture,
) -> None:
    answer = {"image_servers": [*CONTROL_OR_EMPTY_SUFFIX, *CLEAN]}
    with caplog.at_level(logging.WARNING):
        servers = image_servers(answer)
    assert servers == [
        "https://i1.nhentai.net",
        "https://i1.nhentai.net",
        "https://i.nhentai.net:443",
    ]
    assert len(caplog.records) == len(CONTROL_OR_EMPTY_SUFFIX)
    with pytest.raises(ApiResponseError, match="no usable image servers"):
        image_servers({"image_servers": CONTROL_OR_EMPTY_SUFFIX})
