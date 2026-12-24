"""Build the cbz in the work folder, move it into place without overwriting, then clean up."""

# Standard library
import errno
import logging
import os
import shutil
import time
import zipfile
from pathlib import Path

# Internal
from app.core.files import regular_or_absent, remove_regular
from app.core.logging import log_failure
from app.services.library import LibraryError

log = logging.getLogger(__name__)

COMICINFO = "ComicInfo.xml"
# A Unix regular file, rw-rw-rw-, as the Rust zip writer set on every entry.
ENTRY_ATTR = 0o100666 << 16


def _entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = ENTRY_ATTR
    return info


def _write_zip(temp: Path, work: Path, pages: list[str], comicinfo: bytes) -> None:
    with temp.open("xb") as raw:
        with zipfile.ZipFile(raw, "w") as archive:
            for name in pages:
                if not regular_or_absent(work / name):
                    raise LibraryError(f"{work / name} vanished before it was archived")
                with (work / name).open("rb") as source, archive.open(_entry(name), "w") as target:
                    shutil.copyfileobj(source, target)
            archive.writestr(_entry(COMICINFO), comicinfo)
        raw.flush()
        os.fsync(raw.fileno())


def _move_into_place(temp: Path, final: Path) -> None:
    """Move temp to final, failing if final exists; never os.replace onto a finished cbz."""
    appeared = f"{final} appeared while the gallery was built; left as it is"
    try:
        os.link(temp, final)
    except FileExistsError:
        raise LibraryError(appeared) from None
    except OSError as error:
        # EXDEV: a moved work folder must not turn into a slow copy across devices.
        if error.errno == errno.EXDEV:
            raise
        # Hard links unsupported here (FAT, some network shares): rename after re-checking.
        if os.path.lexists(final):
            raise LibraryError(appeared) from None
        os.rename(temp, final)
    else:
        temp.unlink()
    _fsync_folder(final.parent)


def _fsync_folder(folder: Path) -> None:
    """Make the new directory entry durable; Windows cannot open a folder for fsync."""
    if os.name != "posix":
        return
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def build_cbz(gallery_id: int, work: Path, pages: list[str], comicinfo: bytes, final: Path) -> None:
    """Write `{id}.temp` in work, fsync it and move it to final; on failure remove the temp."""
    temp = work / f"{gallery_id}.temp"
    remove_regular(temp)
    try:
        _write_zip(temp, work, pages, comicinfo)
        _move_into_place(temp, final)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def keep_or_clean(work: Path, pages: list[str], comicinfo: bytes, cleanup: bool) -> None:
    """Remove exactly the files this app wrote and the folder if empty, or leave ComicInfo.xml.

    Never a recursive delete: with LIBRARY_SPLIT 1 the work folder also holds the cbz.
    """
    if not cleanup:
        try:
            with (work / COMICINFO).open("xb") as file:
                file.write(comicinfo)
        except FileExistsError:
            log.warning("ComicInfo.xml already in the work folder, left as it is folder=%s", work)
        return
    for name in [*pages, COMICINFO]:
        path = work / name
        try:
            remove_regular(path)
        except OSError as error:
            log_failure(log, "temporary file not removed", error, level=logging.WARNING, path=path)
    try:
        work.rmdir()
    except OSError as error:
        log.info("work folder kept folder=%s reason=%s", work, error.strerror)
