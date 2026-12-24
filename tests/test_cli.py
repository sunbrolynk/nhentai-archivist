# Standard library
import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

# Third party
import httpx
import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

# Internal
from app import cli
from app.core.config import IGNORED_KEYS, SecretStr
from app.services.nhentai import gallery as gallery_module
from app.services.nhentai.client import NhentaiClient
from app.services.nhentai.gallery import GalleryRecord
from tests.conftest import API_KEY, FakeClock, json_response, load_json, rows

CONFIG_KEYS = (
    "CIRCUMVENT_LOAD_BALANCER",
    "CLEANUP_TEMPORARY_FILES",
    "DEBUG",
    "DONTDOWNLOADME_FILEPATH",
    "DOWNLOAD_WORKERS",
    "DOWNLOADME_FILEPATH",
    "FILENAME_TITLE_TYPE",
    "LIBRARY_PATH",
    "LIBRARY_SPLIT",
    "NHENTAI_TAGS",
    "SLEEP_INTERVAL",
    "NHENTAI_API_KEY",
    "DATABASE_PATH",
    *IGNORED_KEYS,
)


class Api:
    """A fake nhentai: galleries by id, one search answer, and a log of what was asked."""

    def __init__(self, galleries: dict[int, Any] | None = None, search: list[int] | None = None):
        self.galleries: dict[int, Any] = galleries or {}
        self.search = search or []
        self.requests: list[httpx.Request] = []
        self.status: dict[int, int] = {}
        self.raw: dict[int, Callable[[], httpx.Response]] = {}
        self.search_status = 200
        self.search_pages = 1

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/search"):
            if self.search_status != 200:
                return json_response({"error": "bad query"}, self.search_status)
            return json_response(
                {"result": [{"id": i} for i in self.search], "num_pages": self.search_pages}
            )
        gallery_id = int(request.url.path.rsplit("/", 1)[1])
        if gallery_id in self.raw:
            return self.raw[gallery_id]()
        if gallery_id in self.status:
            return json_response({"error": "nope"}, self.status[gallery_id])
        if gallery_id not in self.galleries:
            return json_response({"error": "Gallery not found"}, 404)
        return json_response(self.galleries[gallery_id])

    @property
    def gallery_calls(self) -> list[int]:
        return [
            int(r.url.path.rsplit("/", 1)[1]) for r in self.requests if "galleries" in r.url.path
        ]


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    for key in CONFIG_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "db" / "db.sqlite"))
    monkeypatch.setenv("DONTDOWNLOADME_FILEPATH", str(tmp_path / "dontdownloadme.txt"))
    root = logging.getLogger()
    saved = (root.level, root.handlers[:])
    yield
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> Api:
    fake = Api({gid: load_json(f"gallery-{gid}.json") for gid in (300000, 500000, 698330)})

    def client(api_key: SecretStr | None) -> NhentaiClient:
        return NhentaiClient(
            api_key, transport=httpx.MockTransport(fake), clock=clock, sleep=clock.sleep
        )

    monkeypatch.setattr("app.cli.NhentaiClient", client)
    return fake


def saved_ids(tmp_path: Path) -> list[int]:
    return [gid for (gid,) in rows(tmp_path / "db" / "db.sqlite", "SELECT id FROM Hentai")]


def run(*argv: str) -> int:
    return cli.main(["metadata", *argv])


def test_ids_are_fetched_saved_and_counted(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--ids", "300000", "500000", "300000") == 0
    assert capsys.readouterr().out == "saved 2, not found 0, failed 0\n"
    assert api.gallery_calls == [300000, 500000]
    assert saved_ids(tmp_path) == [300000, 500000]


def test_some_saved_and_some_missing_still_exits_0(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--ids", "300000", "123") == 0
    assert capsys.readouterr().out == "saved 1, not found 1, failed 0\n"


def test_all_missing_is_not_a_failure_and_exits_0(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--ids", "123", "456") == 0
    assert capsys.readouterr().out == "saved 0, not found 2, failed 0\n"


def test_nothing_saved_exits_1(api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    api.galleries[300000] = {"id": 300000}
    assert run("--ids", "123", "300000") == 1
    assert capsys.readouterr().out == "saved 0, not found 1, failed 1\n"


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "2147483648", "１２"])
def test_an_id_argument_that_is_not_a_gallery_id_is_a_usage_error(
    api: Api, bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        run("--ids", "300000", bad)
    assert caught.value.code == 2
    assert "positive whole number" in capsys.readouterr().err
    assert api.requests == []


def test_sources_are_mutually_exclusive_and_one_is_required(api: Api) -> None:
    for argv in ([], ["--ids", "1", "--tags", "a"]):
        with pytest.raises(SystemExit) as caught:
            run(*argv)
        assert caught.value.code == 2


def test_downloadme_reads_ids_counts_bad_lines_and_never_echoes_them(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_line = "COOKIE=very-private-line"
    (tmp_path / "list.txt").write_text(
        f"300000\n  500000  \n\n{secret_line}\n0\n12a\n300000\n", encoding="utf-8"
    )
    assert run("--downloadme", str(tmp_path / "list.txt")) == 0
    out, err = capsys.readouterr()
    assert out == "saved 2, not found 0, failed 0\n"
    assert "ids=3 skipped_lines=3" in err
    assert api.gallery_calls == [300000, 500000]
    for shown in (out, err):
        assert secret_line not in shown and "12a" not in shown


def test_unreadable_downloadme_exits_2_before_any_fetch(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = tmp_path / "absent.txt"
    assert run("--downloadme", str(absent)) == 2
    err = capsys.readouterr().err
    assert "metadata run stopped error_type=FileNotFoundError error=" in err
    assert f"file={absent}" in err
    assert api.requests == []


def test_unreadable_dontdownloadme_names_that_file(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "dontdownloadme.txt").mkdir()
    assert run("--ids", "300000") == 0  # a directory is not a file, so no blacklist
    blacklist = tmp_path / "dontdownloadme.txt"
    blacklist.rmdir()
    blacklist.write_text("300000\n", encoding="utf-8")
    blacklist.chmod(0)
    try:
        assert run("--ids", "300000") == 2
    finally:
        blacklist.chmod(0o600)
    err = capsys.readouterr().err
    assert "error_type=PermissionError" in err
    assert f"file={blacklist}" in err


@pytest.mark.parametrize("source", ["downloadme", "dontdownloadme"])
def test_a_utf8_bom_does_not_hide_the_first_id(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str
) -> None:
    bom = "\ufeff"
    if source == "downloadme":
        (tmp_path / "list.txt").write_text(f"{bom}300000\n500000\n", encoding="utf-8")
        assert run("--downloadme", str(tmp_path / "list.txt")) == 0
        assert api.gallery_calls == [300000, 500000]
        assert "ids=2 skipped_lines=0" in capsys.readouterr().err
    else:
        (tmp_path / "dontdownloadme.txt").write_text(f"{bom}300000\n", encoding="utf-8")
        assert run("--ids", "300000", "500000") == 0
        assert api.gallery_calls == [500000]
        assert "blacklist applied removed=1" in capsys.readouterr().err


def test_tags_search_then_fetch_every_result(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api.search = [698330, 300000]
    assert run("--tags", "pages:<40", "language:chinese") == 0
    assert api.requests[0].url.params["query"] == "pages:<40 language:chinese"
    assert api.gallery_calls == [300000, 698330]
    assert saved_ids(tmp_path) == [300000, 698330]


def test_empty_search_exits_0_and_says_nothing_to_fetch(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--tags", "uploaded:<1d") == 0
    out, err = capsys.readouterr()
    assert out == "saved 0, not found 0, failed 0 (nothing to fetch)\n"
    assert "search found nothing" in err and "uploaded:<24h works" in err
    assert api.gallery_calls == []


def test_failed_search_exits_1_without_fetching(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    api.search_status = 422
    assert run("--tags", "a") == 1
    assert "metadata run stopped error_type=ApiResponseError" in capsys.readouterr().err
    assert len(api.requests) == 1
    assert api.gallery_calls == []


def test_dontdownloadme_ids_are_skipped(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "dontdownloadme.txt").write_text("500000\nnot-an-id\n", encoding="utf-8")
    assert run("--ids", "300000", "500000") == 0
    out, err = capsys.readouterr()
    assert out == "saved 1, not found 0, failed 0\n"
    assert api.gallery_calls == [300000]
    assert "blacklist applied removed=1" in err


def test_everything_blacklisted_means_nothing_to_fetch(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "dontdownloadme.txt").write_text("300000\n", encoding="utf-8")
    assert run("--ids", "300000") == 0
    assert "(nothing to fetch)" in capsys.readouterr().out
    assert api.gallery_calls == []


def test_a_search_cut_off_at_the_page_cap_exits_1_after_saving(
    api: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("app.services.nhentai.search.MAX_SEARCH_PAGES", 1)
    api.search = [300000]
    api.search_pages = 5
    assert run("--tags", "a") == 1
    out, err = capsys.readouterr()
    assert out == "saved 1, not found 0, failed 0 (search cut off)\n"
    assert "metadata run done ids=1 truncated=True" in err
    api.search_pages = 1
    assert run("--tags", "a") == 0
    assert capsys.readouterr().out == "saved 1, not found 0, failed 0\n"


@pytest.mark.parametrize(
    ("answer", "error_type"),
    [
        (lambda: json_response({"error": "nope"}, 401), "ApiKeyError"),
        (lambda: json_response({"error": "nope"}, 403), "ApiKeyError"),
        (lambda: httpx.Response(429), "RateLimitedError"),
        (lambda: httpx.Response(403, text="<html>challenge</html>"), "BlockedError"),
    ],
    ids=["401", "403", "429", "blocked"],
)
def test_key_block_or_rate_limit_stops_the_run_counts_the_rest_and_exits_1(
    api: Api,
    capsys: pytest.CaptureFixture[str],
    answer: Callable[[], httpx.Response],
    error_type: str,
) -> None:
    api.raw[1] = answer
    assert run("--ids", "300000", "1", "500000", "698330") == 1
    out, err = capsys.readouterr()
    assert out == "saved 1, not found 0, failed 3\n"
    assert api.gallery_calls.count(500000) == 0
    assert f"metadata run stopped error_type={error_type}" in err
    assert "3 galleries not fetched" in err

    api.requests.clear()
    assert run("--ids", "1", "300000") == 1
    assert capsys.readouterr().out == "saved 0, not found 0, failed 2\n"
    assert set(api.gallery_calls) == {1}


def test_unexpected_error_exits_3_with_an_end_line(
    api: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object) -> bool:
        raise KeyError("surprise")

    monkeypatch.setattr("app.cli.fetch_gallery", boom)
    assert run("--ids", "300000") == 3
    out, err = capsys.readouterr()
    assert "metadata run stopped unexpectedly error_type=KeyError" in err
    assert "Traceback" in err
    assert out == ""


def test_an_invalid_gallery_fails_alone_and_the_run_goes_on(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    api.galleries[500000] = dict(api.galleries[500000], media_id="x")
    assert run("--ids", "500000", "300000") == 1
    assert capsys.readouterr().out == "saved 1, not found 0, failed 1\n"
    assert api.gallery_calls == [500000, 300000]


def bad_tag_type() -> httpx.Response:
    data = load_json("gallery-500000.json")
    data["tags"][0]["type"] = ["tag"]
    return json_response(data)


def undecodable() -> httpx.Response:
    headers = {"Content-Encoding": "gzip", "Content-Type": "application/json"}
    return httpx.Response(200, stream=httpx.ByteStream(b"not gzip"), headers=headers)


def deep_json() -> httpx.Response:
    body = b"[" * 200_000 + b"]" * 200_000
    return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})


def surrogate_title() -> httpx.Response:
    data = load_json("gallery-500000.json")
    data["title"]["english"] = "bad \ud800 title"
    body = json.dumps(data).encode("ascii")  # escaped as \ud800, as a server could send it
    return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})


def deep_error() -> httpx.Response:
    body = b"[" * 200_000 + b"]" * 200_000
    return httpx.Response(422, content=body, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize(
    ("answer", "error_type"),
    [
        (bad_tag_type, "InvalidGalleryError"),
        (undecodable, "ApiResponseError"),
        (deep_json, "ApiResponseError"),
        (deep_error, "ApiResponseError"),
        (surrogate_title, "InvalidGalleryError"),
    ],
    ids=["tag-type-list", "undecodable", "deep-json", "deep-error-body", "surrogate-title"],
)
def test_a_hostile_answer_fails_that_gallery_only_and_the_run_goes_on(
    api: Api,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    answer: Callable[[], httpx.Response],
    error_type: str,
) -> None:
    api.raw[500000] = answer
    assert run("--ids", "500000", "300000") == 1
    out, err = capsys.readouterr()
    assert out == "saved 1, not found 0, failed 1\n"
    assert f"gallery failed id=500000 error_type={error_type}" in err
    assert "metadata run done" in err
    assert saved_ids(tmp_path) == [300000]


def test_a_database_write_failure_fails_that_gallery_only_and_the_run_goes_on(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_store = gallery_module.store_gallery

    def failing_store(engine: Engine, record: GalleryRecord) -> None:
        if record.hentai["id"] == 500000:
            raise OperationalError("INSERT INTO Hentai ...", {}, sqlite3.OperationalError("full"))
        real_store(engine, record)

    monkeypatch.setattr("app.services.nhentai.gallery.store_gallery", failing_store)
    assert run("--ids", "500000", "300000") == 1
    out, err = capsys.readouterr()
    assert out == "saved 1, not found 0, failed 1\n"
    assert api.gallery_calls == [500000, 300000]
    assert "gallery failed id=500000 error_type=StoreError" in err
    assert "INSERT INTO" not in err
    assert saved_ids(tmp_path) == [300000]


def test_a_search_term_that_is_not_utf8_is_a_usage_error_without_echoing_it(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = "tag:caf\udce9"
    with pytest.raises(SystemExit) as caught:
        run("--tags", "tag:ok", bad)
    assert caught.value.code == 2
    err = capsys.readouterr().err
    assert "--tags" in err and "not valid UTF-8" in err
    assert bad not in err and "caf" not in err
    assert api.requests == []
    assert not (tmp_path / "db").exists()
    assert run("--tags", "tag:ok", "tag:café") == 0


def test_nhentai_tags_that_are_not_utf8_stop_any_run_as_invalid_settings(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = "tag:caf\udce9"
    monkeypatch.setenv("NHENTAI_TAGS", f'["tag:ok", "{bad}"]')
    assert run("--ids", "300000") == 2
    err = capsys.readouterr().err
    assert "settings invalid error_type=ConfigError error=NHENTAI_TAGS" in err
    assert bad not in err
    assert api.requests == []
    assert not (tmp_path / "db").exists()


def test_a_non_utf8_config_file_exits_2_as_invalid_settings(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / ".env").write_bytes(b'LIBRARY_PATH = "./h\xe9ntai/"\n')
    assert run("--ids", "300000") == 2
    err = capsys.readouterr().err
    assert "settings invalid error_type=ConfigError" in err
    assert "is not UTF-8 text; save it as UTF-8" in err
    assert "ntai" not in err
    assert api.requests == []
    (tmp_path / "config" / ".env").write_bytes('LIBRARY_PATH = "./h\xe9ntai/"\n'.encode())
    assert run("--ids", "300000") == 0


def test_invalid_settings_exit_2_before_any_request(
    api: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DOWNLOAD_WORKERS", "many")
    assert run("--ids", "300000") == 2
    assert (
        "settings invalid error_type=ConfigError error=DOWNLOAD_WORKERS" in capsys.readouterr().err
    )
    assert api.requests == []


def test_a_database_it_cannot_adopt_exits_2_before_any_request(
    api: Api, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "db" / "db.sqlite"
    db.parent.mkdir()
    db.write_bytes(b"not sqlite" * 100)
    assert run("--ids", "300000") == 2
    err = capsys.readouterr().err
    assert "metadata run stopped error_type=DatabaseError" in err
    assert "could not be read as SQLite" in err
    assert api.requests == []
    assert db.read_bytes() == b"not sqlite" * 100


def test_the_api_key_is_sent_but_never_printed_even_in_debug(
    api: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NHENTAI_API_KEY", API_KEY)
    monkeypatch.setenv("DEBUG", "true")
    api.status[1] = 403
    assert run("--ids", "300000", "500000", "1") == 1
    out, err = capsys.readouterr()
    assert "API key rejected" in err
    assert "DEBUG" in err  # debug logging really was on
    assert API_KEY not in out and API_KEY not in err
    assert api.requests[0].headers["Authorization"] == f"Key {API_KEY}"
