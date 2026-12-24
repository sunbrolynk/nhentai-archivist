"""Command line entry point.

    python -m app.cli metadata (--ids ID ... | --downloadme FILE | --tags TERM ...)

Fills the database with gallery metadata and prints how many galleries were saved,
not found and failed. Exit codes:

    0  no gallery failed (a gallery nhentai does not have is not a failure),
       including a run with nothing to fetch
    1  any gallery failed, the run stopped early, or the search failed or was cut off
    2  a settings or database error, or an id file that cannot be read
    3  an unexpected error; the log holds the traceback
"""

# Standard library
import argparse
import logging
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

# Internal
from app.core.config import ConfigError, Settings, load_settings
from app.core.logging import configure_logging
from app.core.text import encodes_as_utf8
from app.db.adopt import DatabaseError, prepare_database
from app.services.nhentai.client import (
    ApiKeyError,
    BlockedError,
    NhentaiClient,
    NhentaiError,
    RateLimitedError,
)
from app.services.nhentai.gallery import StoreError, fetch_gallery
from app.services.nhentai.search import search_ids
from app.services.nhentai.validation import parse_gallery_id

log = logging.getLogger("app.cli")

EXIT_OK, EXIT_FAILED, EXIT_SETUP, EXIT_UNEXPECTED = 0, 1, 2, 3
# These fail every later request the same way, so the run stops instead of spending calls.
RUN_STOPPING_ERRORS = (ApiKeyError, BlockedError, RateLimitedError)


def _gallery_id(text: str) -> int:
    gallery_id = parse_gallery_id(text)
    if gallery_id is None:
        raise argparse.ArgumentTypeError("a gallery id is a positive whole number")
    return gallery_id


def _search_term(text: str) -> str:
    # ArgumentTypeError's message replaces argparse's default, which would echo the value.
    if not encodes_as_utf8(text):
        raise argparse.ArgumentTypeError("a search term holds bytes that are not valid UTF-8 text")
    return text


def _read_ids(path: Path) -> list[int]:
    """Gallery ids from a file with one per line; other lines are skipped and only counted."""
    ids: list[int] = []
    skipped = 0
    # utf-8-sig: a BOM from Windows Notepad would otherwise hide the first id.
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not line.strip():
            continue
        gallery_id = parse_gallery_id(line.strip())
        if gallery_id is None:
            skipped += 1
        else:
            ids.append(gallery_id)
    log.info("id file read path=%s ids=%d skipped_lines=%d", path, len(ids), skipped)
    return ids


def _gather_ids(
    args: argparse.Namespace, settings: Settings, client: NhentaiClient
) -> tuple[list[int], bool]:
    """The ids to fetch, in order, without duplicates or blacklisted ids.

    The flag says whether the search was cut off at MAX_SEARCH_PAGES.
    """
    truncated = False
    if args.ids:
        ids: list[int] = args.ids
    elif args.downloadme:
        ids = _read_ids(args.downloadme)
    else:
        ids, truncated = search_ids(client, args.tags)
    blacklist_path = settings.dontdownloadme_filepath
    blacklist = set(_read_ids(blacklist_path)) if blacklist_path.is_file() else set()
    kept = [gallery_id for gallery_id in dict.fromkeys(ids) if gallery_id not in blacklist]
    if len(kept) < len(set(ids)):
        log.info("blacklist applied removed=%d", len(set(ids)) - len(kept))
    return kept, truncated


def _stopped(error: Exception, detail: str = "") -> None:
    log.error("metadata run stopped error_type=%s error=%s%s", type(error).__name__, error, detail)


def _metadata(args: argparse.Namespace, settings: Settings) -> int:
    log.info("metadata run start")
    try:
        return _run(args, settings)
    except Exception as error:
        log.exception("metadata run stopped unexpectedly error_type=%s", type(error).__name__)
        return EXIT_UNEXPECTED


def _run(args: argparse.Namespace, settings: Settings) -> int:
    try:
        engine = prepare_database(settings.database_path)
    except DatabaseError as error:
        _stopped(error)
        return EXIT_SETUP
    counts: Counter[str] = Counter()
    try:
        with NhentaiClient(settings.nhentai_api_key) as client:
            try:
                ids, truncated = _gather_ids(args, settings, client)
            except OSError as error:
                _stopped(error, f" file={error.filename}")
                return EXIT_SETUP
            except NhentaiError as error:
                _stopped(error)
                return EXIT_FAILED
            for position, gallery_id in enumerate(ids):
                try:
                    saved = fetch_gallery(client, engine, gallery_id)
                    counts["saved" if saved else "not found"] += 1
                except RUN_STOPPING_ERRORS as error:
                    untried = len(ids) - position
                    counts["failed"] += untried
                    _stopped(error, f"; {untried} galleries not fetched")
                    break
                except (NhentaiError, StoreError):
                    counts["failed"] += 1
    finally:
        engine.dispose()

    print(
        f"saved {counts['saved']}, not found {counts['not found']}, failed {counts['failed']}"
        + ("" if ids else " (nothing to fetch)")
        + (" (search cut off)" if truncated else "")
    )
    log.info("metadata run done ids=%d truncated=%s %s", len(ids), truncated, dict(counts))
    return EXIT_FAILED if counts["failed"] or truncated else EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    metadata = commands.add_parser("metadata", help="fetch gallery metadata into the database")
    source = metadata.add_mutually_exclusive_group(required=True)
    source.add_argument("--ids", nargs="+", type=_gallery_id, metavar="ID")
    source.add_argument("--downloadme", type=Path, metavar="FILE", help="one gallery id per line")
    source.add_argument(
        "--tags",
        nargs="+",
        type=_search_term,
        metavar="TERM",
        help='for example "tag:ffm-threesome"',
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return its exit code."""
    args = _parser().parse_args(argv)
    configure_logging()
    try:
        settings = load_settings()
    except ConfigError as error:
        log.error("settings invalid error_type=%s error=%s", type(error).__name__, error)
        return EXIT_SETUP
    configure_logging(settings.debug)
    return _metadata(args, settings)


if __name__ == "__main__":
    sys.exit(main())
