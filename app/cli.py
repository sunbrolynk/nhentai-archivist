"""Command line entry point.

    python -m app.cli metadata (--ids ID ... | --downloadme FILE | --tags TERM ...)
    python -m app.cli download (--ids ID ... | --downloadme FILE | --tags TERM ...)

metadata fills the database with gallery metadata; download also builds each gallery's
cbz in the library, fetching metadata first when it is not in the database. Both print
how many galleries were saved, not found and failed (download also counts skipped,
those already in the library). Exit codes:

    0  no gallery failed (a gallery nhentai does not have is not a failure),
       including a run with nothing to fetch
    1  any gallery failed, the run stopped early, or the search failed or was cut off
    2  a settings or database error, or an id file that cannot be read
    3  an unexpected error; the log holds the traceback
    130  stopped with Ctrl+C; queued page downloads are dropped
"""

# Standard library
import argparse
import logging
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path

# Third party
from sqlalchemy import Engine

# Internal
from app.core.config import ConfigError, Settings, load_settings
from app.core.logging import configure_logging, log_failure
from app.core.text import encodes_as_utf8
from app.db.adopt import DatabaseError, prepare_database
from app.services.library import LibraryError
from app.services.library.archive import archive_gallery
from app.services.library.pages import Pause
from app.services.library.paths import warn_rust_files_beside
from app.services.nhentai.client import (
    ApiKeyError,
    BlockedError,
    ImageClient,
    NhentaiClient,
    NhentaiError,
    RateLimitedError,
)
from app.services.nhentai.gallery import StoreError, fetch_gallery
from app.services.nhentai.search import search_ids
from app.services.nhentai.validation import parse_gallery_id

log = logging.getLogger("app.cli")

EXIT_OK, EXIT_FAILED, EXIT_SETUP, EXIT_UNEXPECTED = 0, 1, 2, 3
# 128 + SIGINT, what a shell reports for a command stopped with Ctrl+C.
EXIT_INTERRUPTED = 130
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


def _stopped(command: str, error: BaseException, detail: str = "") -> None:
    log_failure(log, f"{command} run stopped", error, suffix=detail)


def _command(args: argparse.Namespace, settings: Settings) -> int:
    log.info("%s run start", args.command)
    try:
        return _run(args, settings)
    except KeyboardInterrupt as error:
        _stopped(args.command, error)
        return EXIT_INTERRUPTED
    except Exception as error:
        log.exception(
            "%s run stopped unexpectedly error_type=%s", args.command, type(error).__name__
        )
        return EXIT_UNEXPECTED


def _fetcher(client: NhentaiClient, engine: Engine) -> Callable[[int], str]:
    def fetch(gallery_id: int) -> str:
        return "saved" if fetch_gallery(client, engine, gallery_id) else "not found"

    return fetch


def _downloader(
    settings: Settings, client: NhentaiClient, engine: Engine, stack: ExitStack
) -> Callable[[int], str]:
    """Archive one gallery per call; the image servers and the CDN pause are shared by the run."""
    cdn_servers = client.image_servers()
    images = stack.enter_context(ImageClient(settings.download_workers))
    pause = Pause()
    warn_rust_files_beside(settings.library_path)

    def download(gallery_id: int) -> str:
        return archive_gallery(
            gallery_id,
            client=client,
            images=images,
            cdn_servers=cdn_servers,
            engine=engine,
            settings=settings,
            pause=pause,
        ).value

    return download


def _run(args: argparse.Namespace, settings: Settings) -> int:
    command: str = args.command
    try:
        engine = prepare_database(settings.database_path)
    except DatabaseError as error:
        _stopped(command, error)
        return EXIT_SETUP
    counts: Counter[str] = Counter()
    try:
        with NhentaiClient(settings.nhentai_api_key) as client, ExitStack() as stack:
            try:
                ids, truncated = _gather_ids(args, settings, client)
                if command == "download" and ids:
                    process = _downloader(settings, client, engine, stack)
                else:
                    process = _fetcher(client, engine)
            except OSError as error:
                _stopped(command, error, f" file={error.filename}")
                return EXIT_SETUP
            except NhentaiError as error:
                _stopped(command, error)
                return EXIT_FAILED
            for position, gallery_id in enumerate(ids):
                try:
                    counts[process(gallery_id)] += 1
                except RUN_STOPPING_ERRORS as error:
                    untried = len(ids) - position
                    counts["failed"] += untried
                    _stopped(command, error, f"; {untried} galleries not fetched")
                    break
                except (NhentaiError, StoreError, LibraryError):
                    counts["failed"] += 1
    finally:
        engine.dispose()

    skipped = f", skipped {counts['skipped']}" if command == "download" else ""
    print(
        f"saved {counts['saved']}{skipped}, not found {counts['not found']}, "
        f"failed {counts['failed']}"
        + ("" if ids else " (nothing to fetch)")
        + (" (search cut off)" if truncated else "")
    )
    log.info("%s run done ids=%d truncated=%s %s", command, len(ids), truncated, dict(counts))
    return EXIT_FAILED if counts["failed"] or truncated else EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("metadata", "fetch gallery metadata into the database"),
        ("download", "download galleries into the cbz library"),
    ):
        source = commands.add_parser(name, help=help_text).add_mutually_exclusive_group(
            required=True
        )
        source.add_argument("--ids", nargs="+", type=_gallery_id, metavar="ID")
        source.add_argument(
            "--downloadme", type=Path, metavar="FILE", help="one gallery id per line"
        )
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
        log_failure(log, "settings invalid", error)
        return EXIT_SETUP
    configure_logging(settings.debug)
    return _command(args, settings)


if __name__ == "__main__":
    sys.exit(main())
