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
