"""Download a gallery's pages into its work folder, in parallel, with bounded tries.

Only ImageClient.download runs in the worker threads; every API call stays on the
caller's thread, where NhentaiClient's pacing is safe.
"""

# Standard library
import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from itertools import cycle, islice
from pathlib import Path

# Internal
from app.core.files import regular_or_absent
from app.core.logging import log_failure
from app.services.library import LibraryError
from app.services.nhentai.client import (
    DEFAULT_IMAGE_SERVER,
    HEADER_BYTES,
    MAX_IMAGE_BYTES,
    ImageClient,
    ImageError,
    ImageNotFoundError,
)

log = logging.getLogger(__name__)

TRIES_PER_PAGE = 3
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def header_ok(ext: str) -> Callable[[bytes], bool]:
    """A check that a file's first bytes are the image type its extension names."""
    if ext == "jpg":
        return lambda head: head.startswith(b"\xff\xd8\xff")
    if ext == "png":
        return lambda head: head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "gif":
        return lambda head: head.startswith((b"GIF87a", b"GIF89a"))
    if ext == "webp":
        return lambda head: head.startswith(b"RIFF") and head[8:12] == b"WEBP"
    raise ValueError(f"unknown image extension {ext!r}")


def page_name(gallery_id: int, number: int, ext: str) -> str:
    """`{id}-{00001}.{ext}`, the name inside the cbz and in the work folder."""
    return f"{gallery_id}-{number:05d}.{ext}"


def _ends_whole(ext: str, head: bytes, tail: bytes, size: int) -> bool:
    """The format's own end marker: a cut-off file fails even with a good header."""
    if ext == "jpg":
        return tail.endswith(b"\xff\xd9")
    if ext == "png":
        return tail.endswith(PNG_END)
    if ext == "gif":
        return tail.endswith(b"\x3b")
    return int.from_bytes(head[4:8], "little") + 8 == size


def _reusable(path: Path, ext: str) -> bool:
    """True for a leftover page that is whole; anything else is removed and fetched again.

    A JPEG with trailing bytes counts as cut off, which costs one extra request.
    """
    if not regular_or_absent(path):
        return False
    size = path.stat().st_size
    if 0 < size <= MAX_IMAGE_BYTES:
        with path.open("rb") as file:
            head = file.read(HEADER_BYTES)
            file.seek(max(size - len(PNG_END), 0))
            tail = file.read()
        if header_ok(ext)(head) and _ends_whole(ext, head, tail, size):
            return True
    log.warning("leftover page is incomplete, fetching it again path=%s size=%d", path, size)
    path.unlink()
    return False


def _server_order(cdn_servers: list[str], circumvent_load_balancer: bool) -> list[str]:
    # A fresh order per page spreads the fallback load, as Rust did.
    servers = random.sample(cdn_servers, len(cdn_servers))
    return servers if circumvent_load_balancer else [DEFAULT_IMAGE_SERVER, *servers]


class Pause:
    """A not-before time shared by every page download of a run: one 429 or 5xx slows them all.

    One per download run, so the next gallery does not start at full speed after a 429.
    """

    def __init__(
        self,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0

    def extend(self, seconds: float, page: str) -> None:
        if seconds <= 0:
            return
        with self._lock:
            now = self._clock()
            if now >= self._until:
                log.warning(
                    "image servers asked to slow down, all page downloads wait wait=%.0fs page=%s",
                    seconds,
                    page,
                )
            self._until = max(self._until, now + seconds)

    def wait(self) -> None:
        """Sleep until the not-before time, again if another worker moved it during the sleep."""
        while True:
            with self._lock:
                target = self._until
                remaining = target - self._clock()
            if remaining <= 0:
                return
            self._sleep(remaining)
            with self._lock:
                if self._until <= target:
                    return


def _fetch_page(
    images: ImageClient,
    servers: list[str],
    url_path: str,
    dest: Path,
    ext: str,
    pause: Pause,
) -> None:
    """Up to TRIES_PER_PAGE tries across servers; a 404 ends it at once, being gone everywhere."""
    error: ImageError | None = None
    for server in islice(cycle(servers), TRIES_PER_PAGE):
        pause.wait()
        try:
            images.download(server, url_path, dest, header_ok(ext))
            return
        except ImageNotFoundError:
            raise LibraryError(
                f"page {dest.name} is not on the image servers (HTTP 404); the gallery's page "
                "data in the database may be stale, fetch its metadata again"
            ) from None
        except ImageError as failure:
            error = failure
            log_failure(log, "page try failed", failure, level=logging.WARNING, page=dest.name)
            if failure.retry_after is not None:
                pause.extend(failure.retry_after, dest.name)
    raise LibraryError(f"page {dest.name} failed {TRIES_PER_PAGE} tries, last: {error}") from error


def download_pages(
    images: ImageClient,
    *,
    gallery_id: int,
    media_id: int,
    page_exts: list[str],
    work: Path,
    cdn_servers: list[str],
    circumvent_load_balancer: bool,
    workers: int,
    pause: Pause,
) -> list[str]:
    """Every page in work under its page name, reusing good leftovers; returns the names.

    Raises LibraryError when any page is still missing, after every page had its tries;
    any other error from a worker, a programming error, comes out unchanged.
    """
    names = [page_name(gallery_id, n, ext) for n, ext in enumerate(page_exts, 1)]
    missing = [
        (n, ext) for n, ext in enumerate(page_exts, 1) if not _reusable(work / names[n - 1], ext)
    ]
    log.info(
        "pages download start id=%d pages=%d reused=%d",
        gallery_id,
        len(names),
        len(names) - len(missing),
    )
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page")
    try:
        futures = [
            pool.submit(
                _fetch_page,
                images,
                _server_order(cdn_servers, circumvent_load_balancer),
                f"/galleries/{media_id}/{n}.{ext}",
                work / names[n - 1],
                ext,
                pause,
            )
            for n, ext in missing
        ]
        wait(futures)
    finally:
        # On Ctrl+C the queued pages are dropped; only the downloads already running finish.
        pool.shutdown(wait=True, cancel_futures=True)
    failed = [error for error in (f.exception() for f in futures) if error is not None]
    for error in failed:
        if not isinstance(error, LibraryError | OSError):
            raise error
    for error in failed:
        log_failure(log, "page failed", error, id=gallery_id)
    if failed:
        disk_error = next((error for error in failed if isinstance(error, OSError)), None)
        raise LibraryError(
            f"gallery {gallery_id}: {len(failed)} of {len(names)} pages missing; first: {failed[0]}"
        ) from disk_error
    log.info("pages download done id=%d pages=%d fetched=%d", gallery_id, len(names), len(missing))
    return names
