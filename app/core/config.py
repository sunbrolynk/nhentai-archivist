"""Settings from environment variables, then the old TOML file ./config/.env.

Rust's keys and defaults carry over; DATABASE_PATH and NHENTAI_API_KEY are new, and
LIBRARY_PATH, required in Rust, defaults to ./hentai/.
"""

# Standard library
import logging
import math
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

# Internal
from app.core.text import encodes_as_utf8
from app.core.validation import is_int_in

log = logging.getLogger(__name__)

DEFAULT_CONFIG_FILE = Path("./config/.env")
TitleType = Literal["English", "Japanese", "Pretty"]
TITLE_TYPES: tuple[TitleType, ...] = ("English", "Japanese", "Pretty")
# Keys the Rust version used to get past Cloudflare; the v2 API needs none of them.
IGNORED_KEYS = ("USER_AGENT", "COOKIE", "CF_CLEARANCE", "CSRFTOKEN")
MAX_WORKERS = 16


class ConfigError(Exception):
    """A setting is missing, malformed or of the wrong type."""


class SecretStr:
    """A string that never shows its value in repr, str, logs or tracebacks."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretStr) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)


@dataclass(frozen=True)
class Settings:
    """Every setting the app reads, already typed and with paths resolved."""

    circumvent_load_balancer: bool
    cleanup_temporary_files: bool
    debug: bool
    dontdownloadme_filepath: Path
    download_workers: int
    downloadme_filepath: Path
    filename_title_type: TitleType
    library_path: Path
    library_split: int
    nhentai_tags: tuple[str, ...] | None
    sleep_interval: int
    nhentai_api_key: SecretStr | None
    database_path: Path


def _as_bool(key: str, value: object) -> bool:
    if isinstance(value, bool):
        return value
    raise ConfigError(f"{key} must be true or false")


def _as_count(key: str, value: object) -> int:
    if is_int_in(value, 0, math.inf):
        return value
    raise ConfigError(f"{key} must be a whole number of 0 or more")


def _as_workers(key: str, value: object) -> int:
    if is_int_in(value, 1, MAX_WORKERS):
        return value
    raise ConfigError(f"{key} must be a whole number from 1 to {MAX_WORKERS}")


def _as_path(key: str, value: object) -> Path:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ConfigError(f"{key} must be a non-empty path")
    try:
        path = Path(value).expanduser().resolve()
    except (OSError, RuntimeError) as error:
        # RuntimeError: an unknown ~user, or a symlink loop on Python 3.12.
        raise ConfigError(f"{key} could not be resolved: {type(error).__name__}") from None
    log.info("config path key=%s path=%s", key, path)
    return path


def _as_title_type(key: str, value: object) -> TitleType:
    if value in TITLE_TYPES:
        return value
    raise ConfigError(f"{key} must be one of {', '.join(TITLE_TYPES)}")


def _as_tags(key: str, value: object) -> tuple[str, ...]:
    if not (isinstance(value, list) and all(isinstance(term, str) for term in value)):
        raise ConfigError(f'{key} must be a list of strings, for example ["tag:ffm-threesome"]')
    if not all(encodes_as_utf8(term) for term in value):
        raise ConfigError(f"{key} holds bytes that are not valid UTF-8 text")
    return tuple(value)


def _as_api_key(key: str, value: object) -> SecretStr | None:
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    value = value.strip()
    if not value:
        return None
    # The key goes into an HTTP header, so anything outside printable ASCII would break it.
    if not all(" " < char < "\x7f" for char in value):
        raise ConfigError(f"{key} holds characters an API key cannot contain")
    return SecretStr(value)


_PARSERS: dict[str, Callable[[str, object], Any]] = {
    "CIRCUMVENT_LOAD_BALANCER": _as_bool,
    "CLEANUP_TEMPORARY_FILES": _as_bool,
    "DEBUG": _as_bool,
    "DONTDOWNLOADME_FILEPATH": _as_path,
    "DOWNLOAD_WORKERS": _as_workers,
    "DOWNLOADME_FILEPATH": _as_path,
    "FILENAME_TITLE_TYPE": _as_title_type,
    "LIBRARY_PATH": _as_path,
    "LIBRARY_SPLIT": _as_count,
    "NHENTAI_TAGS": _as_tags,
    "SLEEP_INTERVAL": _as_count,
    "NHENTAI_API_KEY": _as_api_key,
    "DATABASE_PATH": _as_path,
}

_DEFAULTS: dict[str, object] = {
    "CIRCUMVENT_LOAD_BALANCER": False,
    "CLEANUP_TEMPORARY_FILES": True,
    "DEBUG": False,
    "DONTDOWNLOADME_FILEPATH": "./config/dontdownloadme.txt",
    "DOWNLOAD_WORKERS": 5,
    "DOWNLOADME_FILEPATH": "./config/downloadme.txt",
    "FILENAME_TITLE_TYPE": "English",
    "LIBRARY_PATH": "./hentai/",
    "LIBRARY_SPLIT": 0,
    "NHENTAI_TAGS": None,
    "SLEEP_INTERVAL": 50000,
    "NHENTAI_API_KEY": "",
    "DATABASE_PATH": "./db/db.sqlite",
}


def _env_value(key: str, raw: str) -> object:
    """Read an env var as TOML when it is valid, so `true`, `5` and `["a"]` keep their types."""
    if key in ("NHENTAI_API_KEY", "FILENAME_TITLE_TYPE") or _PARSERS[key] is _as_path:
        return raw
    try:
        return tomllib.loads(f"value = {raw}")["value"]
    except tomllib.TOMLDecodeError:
        return raw


def _read_file(config_file: Path) -> dict[str, Any]:
    """The TOML file's values, {} when it does not exist; any other problem is a ConfigError."""
    # from None throughout: the underlying errors can quote bytes from the file.
    try:
        shown = config_file.absolute()
        if not config_file.exists():
            log.info("config file absent path=%s", shown)
            return {}
        with config_file.open("rb") as handle:
            data = tomllib.load(handle)
        others_can_read = config_file.stat().st_mode & 0o077
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{config_file} is not valid TOML: {error}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{config_file} is not UTF-8 text; save it as UTF-8") from None
    except OSError as error:
        reason = error.strerror or type(error).__name__
        raise ConfigError(f"{config_file} could not be read: {reason}") from None
    log.info("config file loaded path=%s", shown)
    if os.name == "posix" and str(data.get("NHENTAI_API_KEY", "")).strip() and others_can_read:
        log.warning(
            "config file holds NHENTAI_API_KEY and other users can read it; "
            "restrict it with chmod 600 path=%s",
            shown,
        )
    return data


def load_settings(
    env: Mapping[str, str] | None = None, config_file: Path = DEFAULT_CONFIG_FILE
) -> Settings:
    """Build Settings: an env var wins over the file, the file over the Rust defaults."""
    env = os.environ if env is None else env
    file_values = _read_file(config_file)
    for key in IGNORED_KEYS:
        if key in env or key in file_values:
            log.info("config key %s is not used and is ignored", key)

    values: dict[str, Any] = {}
    for key, parse in _PARSERS.items():
        if key in env:
            raw: object = _env_value(key, env[key])
        else:
            raw = file_values.get(key, _DEFAULTS[key])
        values[key.lower()] = None if raw is None else parse(key, raw)
    return Settings(**values)
