# Standard library
import logging
from collections.abc import Callable
from typing import Any

# Third party
import httpx
import pytest

# Internal
from app.services.nhentai.client import ApiResponseError, ApiUnavailableError
from app.services.nhentai.search import SearchResult, search_ids
from tests.conftest import ClientFactory, FakeClock, json_response, load_json

Handler = Callable[[httpx.Request], httpx.Response]
# More calls than any test needs: a search that ignores num_pages fails here instead of hanging.
MAX_CALLS = 20


def bounded(handler: Handler) -> Handler:
    calls = 0

    def call(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls > MAX_CALLS:
            raise AssertionError(f"search kept paging past {MAX_CALLS} requests")
        return handler(request)

    return call


class Pages:
    """Serves search pages by number and records which pages were asked for."""

    def __init__(self, num_pages: int, pages: dict[int, list[int]]) -> None:
        self.num_pages = num_pages
        self.pages = pages
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self.requests) > MAX_CALLS:
            raise AssertionError(f"search kept paging past {MAX_CALLS} requests")
        page = int(request.url.params["page"])
        ids = self.pages.get(page, [])
        return json_response(
            {"result": [{"id": i} for i in ids], "num_pages": self.num_pages, "per_page": 25}
        )

    @property
    def asked(self) -> list[int]:
        return [int(r.url.params["page"]) for r in self.requests]


def test_terms_are_joined_by_spaces_and_url_encoded_without_a_literal_plus(
    make_client: ClientFactory,
) -> None:
    pages = Pages(1, {1: [5]})
    with make_client(pages) as client:
        search_ids(client, ['tag:"big breasts"', "pages:<4", "uploaded:<24h"])
    request = pages.requests[0]
    assert request.url.path == "/api/v2/search"
    assert request.url.params["query"] == 'tag:"big breasts" pages:<4 uploaded:<24h'
    assert request.url.params["page"] == "1"
    assert b"%2B" not in request.url.query
    assert "sort" not in request.url.params


def test_a_real_search_page_gives_its_ids_sorted_ascending(make_client: ClientFactory) -> None:
    answer = load_json("search-page.json")
    expected = sorted(item["id"] for item in answer["result"])
    with make_client(bounded(lambda _request: json_response(answer))) as client:
        assert search_ids(client, ["pages:<4"]) == SearchResult(expected, truncated=False)
    assert expected != [item["id"] for item in answer["result"]]  # the API sends newest first


def test_pages_are_read_up_to_num_pages_with_search_pacing(
    make_client: ClientFactory, clock: FakeClock
) -> None:
    pages = Pages(3, {1: [30, 10], 2: [20], 3: [40], 4: [99]})
    with make_client(pages) as client:
        assert search_ids(client, ["a"]) == SearchResult([10, 20, 30, 40], truncated=False)
    assert pages.asked == [1, 2, 3]
    assert clock.sleeps == [6.0, 6.0]


def test_paging_stops_at_the_first_empty_page(make_client: ClientFactory) -> None:
    pages = Pages(5, {1: [1], 2: [], 3: [3]})
    with make_client(pages) as client:
        assert search_ids(client, ["a"]) == SearchResult([1], truncated=False)
    assert pages.asked == [1, 2]


def test_ids_repeated_across_pages_are_returned_once(make_client: ClientFactory) -> None:
    pages = Pages(2, {1: [7, 3, 7], 2: [3, 1]})
    with make_client(pages) as client:
        assert search_ids(client, ["a"]).ids == [1, 3, 7]


def test_a_search_cut_off_at_the_page_cap_says_so(
    make_client: ClientFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.nhentai.search")
    monkeypatch.setattr("app.services.nhentai.search.MAX_SEARCH_PAGES", 2)
    pages = Pages(50, {n: [n] for n in range(1, 51)})
    with make_client(pages) as client:
        assert search_ids(client, ["a"]) == SearchResult([1, 2], truncated=True)
    assert pages.asked == [1, 2]
    assert "reading only the first 2" in caplog.text
    assert "truncated=True" in caplog.text


def test_an_empty_page_before_the_cap_means_nothing_was_cut_off(
    make_client: ClientFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.nhentai.search")
    monkeypatch.setattr("app.services.nhentai.search.MAX_SEARCH_PAGES", 3)
    pages = Pages(50, {1: [1], 2: [2]})
    with make_client(pages) as client:
        assert search_ids(client, ["a"]) == SearchResult([1, 2], truncated=False)
    assert pages.asked == [1, 2, 3]
    assert "truncated=False" in caplog.text


def test_empty_result_warns_with_the_uploaded_hint_and_a_full_one_does_not(
    make_client: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    empty = load_json("search-empty.json")
    with make_client(bounded(lambda _request: json_response(empty))) as client:
        assert search_ids(client, ["uploaded:<1d"]) == SearchResult([], truncated=False)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        "search found nothing query='uploaded:<1d'; check the terms "
        "(uploaded:<Nd finds nothing, uploaded:<24h works)"
    ]
    caplog.clear()
    with make_client(Pages(1, {1: [1]})) as client:
        search_ids(client, ["a"])
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_failing_page_aborts_the_whole_search(
    make_client: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    good = Pages(3, {1: [1], 2: [2], 3: [3]})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == "2":
            return httpx.Response(503)
        return good(request)

    with make_client(handler) as client, pytest.raises(ApiUnavailableError):
        search_ids(client, ["a"])
    assert "search failed query='a' error_type=ApiUnavailableError" in caplog.text
    assert good.asked == [1]


def page_answer(data: object) -> Handler:
    return bounded(lambda _request: json_response(data))


@pytest.mark.parametrize(
    "answer",
    [
        [],
        {"result": [{"id": 1}]},
        {"result": [{"id": 1}], "num_pages": -1},
        {"result": [{"id": 1}], "num_pages": True},
        {"result": {"id": 1}, "num_pages": 1},
        {"result": [{"id": "1"}], "num_pages": 1},
        {"result": [{"id": 0}], "num_pages": 1},
        {"result": [{"id": 2**31}], "num_pages": 1},
        {"result": [{"id": True}], "num_pages": 1},
        {"result": [7], "num_pages": 1},
        {"result": [{"no_id": 1}], "num_pages": 1},
    ],
)
def test_a_malformed_search_answer_is_rejected(make_client: ClientFactory, answer: Any) -> None:
    with make_client(page_answer(answer)) as client, pytest.raises(ApiResponseError):
        search_ids(client, ["a"])


def test_largest_valid_gallery_id_is_accepted(make_client: ClientFactory) -> None:
    with make_client(page_answer({"result": [{"id": 2**31 - 1}], "num_pages": 1})) as client:
        assert search_ids(client, ["a"]).ids == [2**31 - 1]
