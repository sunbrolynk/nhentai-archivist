# Standard library
import logging
from collections.abc import Iterator
from typing import Any

# Third party
import pytest

# Internal
from app.core.logging import configure_logging, log_failure


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved = (root.level, root.handlers[:])
    libraries = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
    yield
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]
    for name, level in libraries.items():
        logging.getLogger(name).setLevel(level)


@pytest.mark.parametrize(("debug", "level"), [(False, logging.INFO), (True, logging.DEBUG)])
def test_root_level_follows_debug_and_http_libraries_stay_at_warning(
    debug: bool, level: int
) -> None:
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    configure_logging(debug)
    assert logging.getLogger().level == level
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


class CannotFetchError(Exception):
    pass


@pytest.mark.parametrize(
    ("old_format", "old_args", "call"),
    [
        (
            "gallery failed id=%d error_type=%s error=%s",
            (300000, "CannotFetchError", "boom"),
            lambda log, e: log_failure(log, "gallery failed", e, id=300000),
        ),
        (
            "search failed query=%r error_type=%s error=%s",
            ("tag:a b", "CannotFetchError", "boom"),
            lambda log, e: log_failure(log, "search failed", e, query=repr("tag:a b")),
        ),
        (
            "database prepare failed path=%s error_type=%s error=%s",
            ("/data/db.sqlite", "CannotFetchError", "boom"),
            lambda log, e: log_failure(log, "database prepare failed", e, path="/data/db.sqlite"),
        ),
        (
            "database prepare failed path=%s state=%s error_type=%s error=%s",
            ("/data/db.sqlite", "rust", "CannotFetchError", "boom"),
            lambda log, e: log_failure(
                log, "database prepare failed", e, path="/data/db.sqlite", state="rust"
            ),
        ),
        (
            "metadata run stopped error_type=%s error=%s%s",
            ("CannotFetchError", "boom", "; 3 galleries not fetched"),
            lambda log, e: log_failure(
                log, "metadata run stopped", e, suffix="; 3 galleries not fetched"
            ),
        ),
        (
            "metadata run stopped error_type=%s error=%s%s",
            ("CannotFetchError", "boom", " file=/x/downloadme.txt"),
            lambda log, e: log_failure(
                log, "metadata run stopped", e, suffix=" file=/x/downloadme.txt"
            ),
        ),
    ],
)
def test_failure_lines_read_exactly_as_the_hand_written_ones_did(
    old_format: str,
    old_args: tuple[object, ...],
    call: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    call(logging.getLogger("t"), CannotFetchError("boom"))
    [record] = caplog.records
    assert record.getMessage() == old_format % old_args
    assert record.levelno == logging.ERROR
    assert record.exc_info is None and record.stack_info is None


def test_level_and_error_type_can_be_set_by_the_caller(caplog: pytest.LogCaptureFixture) -> None:
    error = CannotFetchError("wrapped")
    log_failure(logging.getLogger("t"), "page try failed", error, level=logging.WARNING, page="p")
    log_failure(logging.getLogger("t"), "gallery download failed", error, error_type="OSError")
    first, second = caplog.records
    assert first.levelno == logging.WARNING
    assert first.getMessage() == "page try failed page=p error_type=CannotFetchError error=wrapped"
    assert second.getMessage() == ("gallery download failed error_type=OSError error=wrapped")


@pytest.mark.parametrize("event", ["100% failed", "bad %s here", "%(name)s", "%d%%"])
def test_a_percent_sign_in_the_event_is_logged_as_written(
    event: str, caplog: pytest.LogCaptureFixture
) -> None:
    log_failure(logging.getLogger("t"), event, ValueError("50%s off"), path="%s%d")
    assert caplog.records[0].getMessage() == (
        f"{event} path=%s%d error_type=ValueError error=50%s off"
    )


def test_only_the_given_values_reach_the_log_and_never_a_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    try:
        raise ValueError("cause holding secret-header-value")
    except ValueError as cause:
        error = CannotFetchError("plain message")
        error.__cause__ = cause
    log_failure(logging.getLogger("t"), "x failed", error, id=1)
    [record] = caplog.records
    assert record.args == (1, "CannotFetchError", error, "")
    assert record.exc_info is None
    assert "secret-header-value" not in caplog.text
