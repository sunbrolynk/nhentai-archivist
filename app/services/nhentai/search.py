"""Search nhentai for a list of terms and return the matching gallery ids."""

# Standard library
import logging
from typing import NamedTuple

# Internal
from app.core.logging import log_failure
from app.core.validation import is_int_in
from app.services.nhentai.client import ApiResponseError, Endpoint, NhentaiClient, NhentaiError
from app.services.nhentai.validation import MAX_ID, is_gallery_id

log = logging.getLogger(__name__)

MAX_SEARCH_PAGES = 10_000


class SearchResult(NamedTuple):
    """Matching ids, sorted ascending, and whether pages past MAX_SEARCH_PAGES were left unread."""

    ids: list[int]
    truncated: bool


def _page(client: NhentaiClient, query: str, page: int) -> tuple[int, list[int]]:
    """One results page: the total page count and the ids on it."""
    data = client.get_json(Endpoint.SEARCH, "search", {"query": query, "page": page})
    if not isinstance(data, dict):
        raise ApiResponseError(f"search page {page}: not a search answer")
    num_pages, result = data.get("num_pages"), data.get("result")
    if not is_int_in(num_pages, 0, MAX_ID):
        raise ApiResponseError(f"search page {page}: invalid num_pages")
    if not isinstance(result, list):
        raise ApiResponseError(f"search page {page}: invalid result")
    ids: list[int] = []
    for item in result:
        gallery_id = item.get("id") if isinstance(item, dict) else None
        if not is_gallery_id(gallery_id):
            raise ApiResponseError(f"search page {page}: invalid gallery id")
        ids.append(gallery_id)
    return num_pages, ids


def search_ids(client: NhentaiClient, terms: list[str]) -> SearchResult:
    """Every gallery id matching all terms, deduplicated and sorted ascending.

    Pages are read from 1 up to num_pages, stopping early at the first empty page.
    An empty result is logged as a warning: a configured search that finds nothing is
    usually a query nhentai does not understand.
    """
    query = " ".join(terms)
    log.info("search start query=%r", query)
    try:
        found, pages, truncated = _collect(client, query)
    except NhentaiError as error:
        log_failure(log, "search failed", error, query=repr(query))
        raise
    if not found:
        log.warning(
            "search found nothing query=%r; check the terms "
            "(uploaded:<Nd finds nothing, uploaded:<24h works)",
            query,
        )
    log.info(
        "search done query=%r ids=%d pages=%d truncated=%s", query, len(found), pages, truncated
    )
    return SearchResult(sorted(found), truncated)


def _collect(client: NhentaiClient, query: str) -> tuple[set[int], int, bool]:
    """The ids from every non-empty page, how many pages held results, and if any went unread."""
    found: set[int] = set()
    num_pages, ids = _page(client, query, 1)
    truncated = num_pages > MAX_SEARCH_PAGES
    if truncated:
        log.warning(
            "search has %d pages, reading only the first %d query=%r",
            num_pages,
            MAX_SEARCH_PAGES,
            query,
        )
        num_pages = MAX_SEARCH_PAGES
    page = 1
    while ids:
        found.update(ids)
        log.info("search page done page=%d of=%d ids=%d", page, num_pages, len(ids))
        page += 1
        if page > num_pages:
            break
        _, ids = _page(client, query, page)
    # An empty page before the cap means nothing past it was lost.
    return found, page - 1, truncated and page > num_pages
