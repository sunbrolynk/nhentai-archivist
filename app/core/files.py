"""The one rule for files the app writes or removes: a regular file, or nothing at all."""

# Standard library
import errno
import stat
from pathlib import Path


def regular_or_absent(path: Path) -> bool:
    """True for a regular file, False when nothing is there; FileExistsError for anything else.

    lstat, so a symlink is in the way rather than followed.
    """
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise FileExistsError(errno.EEXIST, "in the way and not a regular file", str(path))
    return True


def remove_regular(path: Path) -> None:
    """Unlink path when it is a regular file; absent is fine, anything else is refused."""
    if regular_or_absent(path):
        path.unlink()
