"""Shared fixtures: a fake clock, mocked nhentai and image clients, and the Rust baseline DB."""

# Standard library
import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

# Third party
import httpx
import pytest

# Internal
from app.core.config import SecretStr
from app.services.nhentai.client import ImageClient, NhentaiClient

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASELINE_DUMP = FIXTURES / "baseline" / "run1-ids-db-dump.sql"
API_KEY = "test-key-not-real"
# Synthetic page bodies: just the magic bytes each type needs, never real images.
MAGIC = {
    "jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
    "png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
    "gif": b"GIF89a\x01\x00\x01\x00",
    "webp": b"RIFF\x24\x00\x00\x00WEBPVP8 ",
}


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


IMAGE_ENDS = {
    "jpg": b"\xff\xd9",
    "png": b"\x00\x00\x00\x00IEND\xaeB`\x82",
    "gif": b";",
    "webp": b"",
}


def image_bytes(ext: str, tail: str = "") -> bytes:
    """A synthetic image whole by the checks a leftover page gets: header and format ending."""
    body = MAGIC[ext] + tail.encode() + IMAGE_ENDS[ext]
    if ext == "webp":
        body = body[:4] + (len(body) - 8).to_bytes(4, "little") + body[8:]
    return body


def image_response(
    body: bytes, status: int = 200, headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(
        status, headers={"Content-Length": str(len(body)), **(headers or {})}, content=body
    )


class FakeCdn:
    """Image hosts that serve a synthetic image for any page path unless told otherwise.

    script() queues one-off answers per full URL or per path; broken answers a status forever.
    """

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.scripted: dict[str, list[httpx.Response]] = {}
        self.broken: dict[str, int] = {}
        self._lock = threading.Lock()

    def script(self, key: str, *answers: httpx.Response) -> None:
        self.scripted.setdefault(key, []).extend(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            self.requests.append(request)
            for key in (str(request.url), request.url.path):
                if self.scripted.get(key):
                    return self.scripted[key].pop(0)
                if key in self.broken:
                    return httpx.Response(self.broken[key], text="<html>nginx</html>")
        ext = request.url.path.rsplit(".", 1)[1]
        return image_response(image_bytes(ext, request.url.path))

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


ImagesFactory = Callable[..., ImageClient]


@pytest.fixture
def make_images(clock: FakeClock) -> ImagesFactory:
    """Build an image client whose every request goes to handler, never to the network."""

    def build(handler: Callable[[httpx.Request], httpx.Response], workers: int = 5) -> ImageClient:
        return ImageClient(workers, transport=httpx.MockTransport(handler), clock=clock)

    return build
