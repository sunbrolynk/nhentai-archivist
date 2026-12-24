# Standard library
import gzip
import logging
import traceback
from collections.abc import Callable
from typing import Any

# Third party
import httpx
import pytest

# Internal
from app import __version__
from app.services.nhentai.client import (
    MAX_BODY_BYTES,
    USER_AGENT,
    ApiKeyError,
    ApiResponseError,
    ApiUnavailableError,
    BlockedError,
    Endpoint,
    NhentaiError,
    RateLimitedError,
)
from tests.conftest import API_KEY, ClientFactory, FakeClock, json_response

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
        assert len(client.get_json(Endpoint.GALLERY, "galleries/1")) == MAX_BODY_BYTES - 2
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
