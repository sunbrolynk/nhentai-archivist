"""Shared fixtures: a fake clock, a mocked nhentai client, and the Rust baseline DB."""

# Standard library
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

# Third party
import httpx
import pytest

# Internal
from app.core.config import SecretStr
from app.services.nhentai.client import NhentaiClient

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASELINE_DUMP = FIXTURES / "baseline" / "run1-ids-db-dump.sql"
API_KEY = "test-key-not-real"


def load_json(name: str) -> Any:
    return json.loads((FIXTURES / "nhentai" / name).read_text(encoding="utf-8"))


def json_response(data: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


class FakeClock:
    """A monotonic clock that only moves when the code under test sleeps or a test ticks it."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


ClientFactory = Callable[..., NhentaiClient]


@pytest.fixture
def make_client(clock: FakeClock) -> ClientFactory:
    """Build a client whose every request goes to handler, never to the network."""

    def build(
        handler: Callable[[httpx.Request], httpx.Response], api_key: str | None = None
    ) -> NhentaiClient:
        return NhentaiClient(
            SecretStr(api_key) if api_key else None,
            transport=httpx.MockTransport(handler),
            clock=clock,
            sleep=clock.sleep,
        )

    return build


def build_rust_db(path: Path) -> Path:
    """The database file the Rust version left behind after baseline run 1."""
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(BASELINE_DUMP.read_text(encoding="utf-8"))
    return path


def rows(path: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql).fetchall()


def schema(path: Path) -> list[tuple[Any, ...]]:
    return rows(path, "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY name")
