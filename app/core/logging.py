"""Logging setup."""

# Standard library
import logging

FORMAT = "[%(asctime)s] %(levelname)-7s %(name)s: %(message)s"


def configure_logging(debug: bool = False) -> None:
    """Log to stderr at INFO, or DEBUG when asked.

    httpx and httpcore stay at WARNING even in debug, so request-level detail from
    the libraries never reaches the log next to a request that carries the API key.
    """
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format=FORMAT,
        datefmt="%Y-%m-%dT%H:%M:%S",
        force=True,
    )
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def log_failure(
    logger: logging.Logger,
    event: str,
    error: BaseException,
    *,
    level: int = logging.ERROR,
    error_type: str | None = None,
    suffix: str = "",
    **fields: object,
) -> None:
    """Log `{event} {key}={value} ... error_type={class} error={error}{suffix}`.

    Values go in as logging arguments, never into the format string. error_type replaces
    the class name when the error wraps a more telling cause.
    """
    names = "".join(f" {key}=%s" for key in fields)
    logger.log(
        level,
        event.replace("%", "%%") + names + " error_type=%s error=%s%s",
        *fields.values(),
        error_type or type(error).__name__,
        error,
        suffix,
    )
