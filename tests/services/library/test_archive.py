# Standard library
import dataclasses
import errno
import logging
import sqlite3
import time
import zipfile
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Third party
import httpx
import pytest
from sqlalchemy import Engine, create_engine

# Internal
from app.core.config import Settings, load_settings
from app.db.adopt import prepare_database
from app.services.library import LibraryError, archive
from app.services.library.archive import Outcome, StoredGallery, archive_gallery
from app.services.library.pages import Pause
from app.services.nhentai.client import ImageClient, NhentaiClient, NhentaiError
from app.services.nhentai.gallery import StoreError
from tests.conftest import (
    FIXTURES,
    ClientFactory,
    FakeCdn,
    FakeClock,
    ImagesFactory,
    json_response,
    load_json,
)

CDN = ["https://i1.nhentai.net"]
RUST_NAME_300000 = (
    (FIXTURES / "baseline" / "filenames.txt").read_text(encoding="utf-8").split("\n")[0]
)


class Api:
    """A fake nhentai gallery endpoint serving the saved answers, counting the calls."""

    def __init__(self) -> None:
        self.galleries: dict[int, Any] = {300000: load_json("gallery-300000.json")}
        self.calls: list[int] = []
        self.status: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        gallery_id = int(request.url.path.rsplit("/", 1)[1])
        self.calls.append(gallery_id)
        if self.status is not None:
            return json_response({"error": "down"}, self.status)
        if gallery_id not in self.galleries:
            return json_response({"error": "Gallery not found"}, 404)
        return json_response(self.galleries[gallery_id])


class Env:
    def __init__(
        self,
        engine: Engine,
        db: Path,
        library: Path,
        client: NhentaiClient,
        images: ImageClient,
        pause: Pause,
    ) -> None:
        self.engine, self.db, self.library = engine, db, library
        self.client, self.images, self.pause = client, images, pause
        self.settings: Settings = load_settings(
            {"LIBRARY_PATH": str(library), "DATABASE_PATH": str(db)}, db.parent / "absent.toml"
        )

    def archive(self, gallery_id: int = 300000, **settings: Any) -> Outcome:
        return archive_gallery(
            gallery_id,
            client=self.client,
            images=self.images,
            cdn_servers=CDN,
            engine=self.engine,
            settings=dataclasses.replace(self.settings, **settings),
            pause=self.pause,
        )

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute(statement)


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture
def cdn() -> FakeCdn:
    return FakeCdn()


@pytest.fixture
def env(
    tmp_path: Path,
    api: Api,
    cdn: FakeCdn,
    clock: FakeClock,
    make_client: ClientFactory,
    make_images: ImagesFactory,
) -> Iterator[Env]:
    engine = prepare_database(tmp_path / "db.sqlite")
    library = tmp_path / "library"
    library.mkdir()
    with make_client(api) as client, make_images(cdn) as images:
        yield Env(
            engine, tmp_path / "db.sqlite", library, client, images, Pause(clock.sleep, clock)
        )
    engine.dispose()


def cbz_entries(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as cbz:
        return cbz.namelist()


def test_a_gallery_not_in_the_database_is_fetched_then_saved_under_the_rust_name(
    env: Env, api: Api, cdn: FakeCdn
) -> None:
    assert env.archive() is Outcome.SAVED
    assert api.calls == [300000]
    final = env.library / RUST_NAME_300000
    assert cbz_entries(final) == [f"300000-{n:05d}.jpg" for n in range(1, 9)] + ["ComicInfo.xml"]
    assert len(cdn.requests) == 8
    assert sorted(p.name for p in env.library.iterdir()) == [RUST_NAME_300000]

    final.unlink()
    assert env.archive() is Outcome.SAVED
    # Stored by the first run: no second metadata call.
    assert api.calls == [300000]


def test_any_cbz_with_the_id_prefix_is_skipped_with_no_downloads(
    env: Env, api: Api, cdn: FakeCdn
) -> None:
    split = env.library / "300000~300099"
    split.mkdir()
    (split / "300000 an older title.cbz").write_bytes(b"old")
    assert env.archive(library_split=100) is Outcome.SKIPPED
    assert cdn.requests == []
    assert (split / "300000 an older title.cbz").read_bytes() == b"old"
    assert env.archive(library_split=0) is Outcome.SAVED


def test_a_gallery_nhentai_does_not_have_is_not_found_and_nothing_is_written(
    env: Env, api: Api, cdn: FakeCdn
) -> None:
    assert env.archive(123) is Outcome.NOT_FOUND
    assert api.calls == [123]
    assert cdn.requests == []
    assert list(env.library.iterdir()) == []


def test_a_metadata_failure_is_raised_as_the_api_error(env: Env, api: Api, cdn: FakeCdn) -> None:
    api.status = 400
    with pytest.raises(NhentaiError) as caught:
        env.archive()
    assert not isinstance(caught.value, LibraryError)
    assert cdn.requests == []


@pytest.mark.parametrize(
    "damage",
    [
        "media_id = 0",
        "media_id = -1",
        "media_id = 'abc'",
        "page_types = 'jjjjjjjx'",
        "page_types = 'jjj'",
        "page_types = 'jjjjjjjjj'",
        "num_pages = 0, page_types = ''",
        "upload_date = 'yesterday'",
        "title_pretty = x'41'",
        "scanlator = x'41'",
    ],
)
def test_an_unusable_stored_row_is_fetched_again_once_and_then_used(
    env: Env, api: Api, damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    env.archive()
    (env.library / RUST_NAME_300000).unlink()
    env.sql(f"UPDATE Hentai SET {damage} WHERE id = 300000")
    assert env.archive() is Outcome.SAVED
    assert api.calls == [300000, 300000]
    assert "stored metadata unusable, fetching it again id=300000 reason=" in caplog.text
    assert len(cbz_entries(env.library / RUST_NAME_300000)) == 9


def test_a_row_still_unusable_after_the_fresh_fetch_fails_the_gallery(
    env: Env, cdn: FakeCdn, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.archive()
    (env.library / RUST_NAME_300000).unlink()
    env.sql("UPDATE Hentai SET media_id = 0 WHERE id = 300000")
    fetched: list[int] = []

    def fetch_leaving_the_row(client: object, engine: object, gallery_id: int) -> bool:
        fetched.append(gallery_id)
        return True

    monkeypatch.setattr(archive, "fetch_gallery", fetch_leaving_the_row)
    cdn.requests.clear()
    with pytest.raises(
        LibraryError, match="metadata unusable after a fresh fetch: invalid media_id"
    ):
        env.archive()
    assert fetched == [300000]
    assert cdn.requests == []


@pytest.fixture
def tokyo_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Local time 9 hours ahead of UTC, where reading a naive date as local shifts the day."""
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("stored", "day"),
    [
        ("2020-02-02T05:30:21+09:00", 1),
        ("2020-02-02T05:30:21+00:00", 2),
        ("2020-02-02T05:30:21", 2),
        ("2020-02-01T20:30:21-09:00", 2),
    ],
)
def test_comicinfo_dates_are_in_utc_and_a_date_without_offset_is_read_as_utc(
    env: Env, tokyo_time: None, stored: str, day: int
) -> None:
    env.archive()
    (env.library / RUST_NAME_300000).unlink()
    env.sql(f"UPDATE Hentai SET upload_date = '{stored}' WHERE id = 300000")
    env.archive()
    with zipfile.ZipFile(env.library / RUST_NAME_300000) as cbz:
        info = cbz.read("ComicInfo.xml").decode()
    assert f"<Year>2020</Year><Month>2</Month><Day>{day}</Day>" in info


def stored(english: str | None, japanese: str | None, pretty: str | None) -> StoredGallery:
    return StoredGallery(
        gallery_id=1,
        media_id=1,
        page_exts=["jpg"],
        title_english=english,
        title_japanese=japanese,
        title_pretty=pretty,
        scanlator=None,
        upload_date=datetime(2020, 1, 1, tzinfo=UTC),
        tags=[],
    )


@pytest.mark.parametrize(
    ("title_type", "titles", "chosen", "warns"),
    [
        ("English", ("en", "ja", "pr"), "en", False),
        ("Japanese", ("en", "ja", "pr"), "ja", False),
        ("Pretty", ("en", "ja", "pr"), "pr", False),
        ("English", (None, "ja", "pr"), "", False),
        ("Japanese", ("en", None, "pr"), "en", True),
        ("Japanese", ("en", "", "pr"), "en", True),
        ("Pretty", ("en", "ja", None), "en", True),
        ("Pretty", (None, "ja", ""), "", True),
    ],
)
def test_filename_title_type_picks_its_title_and_falls_back_to_english(
    title_type: str,
    titles: tuple[str | None, str | None, str | None],
    chosen: str,
    warns: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert stored(*titles).filename_title(title_type) == chosen
    assert (f"{title_type} title missing, using the English title id=1" in caplog.text) is warns


def test_the_japanese_title_names_the_file_when_asked(env: Env) -> None:
    assert env.archive(filename_title_type="Japanese") is Outcome.SAVED
    assert [p.name for p in env.library.iterdir()] == [
        "300000 (C97) [bolze. (○蜜柑)] 床初の少女と秘密のお仕事 (ライザのアトリエ).cbz"
    ]


def test_a_missing_page_fails_the_gallery_with_no_cbz_and_keeps_the_good_pages(
    env: Env, cdn: FakeCdn
) -> None:
    cdn.broken["/galleries/1563073/3.jpg"] = 404
    with pytest.raises(LibraryError, match="1 of 8 pages missing"):
        env.archive()
    assert sorted(p.name for p in env.library.iterdir()) == ["300000"]
    kept = sorted(p.name for p in (env.library / "300000").iterdir())
    assert kept == [f"300000-{n:05d}.jpg" for n in (1, 2, 4, 5, 6, 7, 8)]

    cdn.broken.clear()
    cdn.requests.clear()
    assert env.archive() is Outcome.SAVED
    assert [r.url.path for r in cdn.requests] == ["/galleries/1563073/3.jpg"]


def test_split_1_puts_the_cbz_in_the_work_folder_and_cleanup_keeps_it(env: Env) -> None:
    assert env.archive(library_split=1) is Outcome.SAVED
    assert [p.name for p in (env.library / "300000").iterdir()] == [RUST_NAME_300000]


def test_without_cleanup_the_pages_and_comicinfo_stay_in_the_work_folder(env: Env) -> None:
    assert env.archive(cleanup_temporary_files=False) is Outcome.SAVED
    work = sorted(p.name for p in (env.library / "300000").iterdir())
    assert work == [f"300000-{n:05d}.jpg" for n in range(1, 9)] + ["ComicInfo.xml"]


def test_a_file_system_error_fails_as_a_library_error_logged_with_its_real_class(
    env: Env, api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    split = env.library / "300000~300099"
    split.write_bytes(b"a file where the split folder goes")
    with pytest.raises(LibraryError, match="gallery 300000: Not a directory file=") as caught:
        env.archive(library_split=100)
    assert isinstance(caught.value.__cause__, NotADirectoryError)
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert record.getMessage().startswith(
        "gallery download failed id=300000 error_type=NotADirectoryError error=gallery 300000: "
    )
    # The skip scan fails first: no API call and the file is left as it was.
    assert api.calls == []
    assert split.read_bytes() == b"a file where the split folder goes"


def test_a_library_refusal_is_logged_as_a_library_error(
    env: Env, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "outside").mkdir()
    (env.library / "300000~300099").symlink_to(tmp_path / "outside")
    with pytest.raises(LibraryError, match="leads outside the library"):
        env.archive(library_split=100)
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "gallery download failed id=300000 error_type=LibraryError error=" in (
        record.getMessage()
    )
    assert list((tmp_path / "outside").iterdir()) == []


def test_a_blob_tag_name_is_fetched_again_once_and_then_used(
    env: Env, api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    env.archive()
    (env.library / RUST_NAME_300000).unlink()
    env.sql(
        "UPDATE Tag SET name = x'41' WHERE id = "
        "(SELECT tag_id FROM Hentai_Tag WHERE hentai_id = 300000 LIMIT 1)"
    )
    assert env.archive() is Outcome.SAVED
    assert api.calls == [300000, 300000]
    assert "reason=a tag is not text" in caplog.text


def end_lines(caplog: pytest.LogCaptureFixture, gallery_id: int) -> list[str]:
    """The start, done and failed lines of one gallery, in order."""
    prefixes = tuple(
        f"gallery download {word} id={gallery_id}" for word in ("start", "done", "failed")
    )
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(prefixes)]


@pytest.mark.parametrize(
    ("setup", "outcome"),
    [("none", "saved"), ("cbz", "skipped"), ("unknown", "not found")],
)
def test_every_finished_gallery_gets_one_done_line_with_its_outcome(
    env: Env, caplog: pytest.LogCaptureFixture, setup: str, outcome: str
) -> None:
    caplog.set_level(logging.INFO)
    gallery_id = 123 if setup == "unknown" else 300000
    if setup == "cbz":
        (env.library / "300000 x.cbz").write_bytes(b"")
    env.archive(gallery_id)
    start, done = end_lines(caplog, gallery_id)
    assert start == f"gallery download start id={gallery_id}"
    assert done.startswith(f"gallery download done id={gallery_id} outcome={outcome}")


def unreadable_engine(tmp_path: Path) -> Engine:
    # A folder at the database path: every connect fails with an SQLAlchemy error.
    (tmp_path / "folder.sqlite").mkdir()
    return create_engine(f"sqlite:///{tmp_path / 'folder.sqlite'}")


@pytest.mark.parametrize(
    ("failure", "error_type"),
    [
        ("api", "ApiResponseError"),
        ("database", "StoreError"),
        ("disk", "OSError"),
        ("interrupt", "KeyboardInterrupt"),
    ],
)
def test_every_failed_gallery_gets_one_failed_line_with_the_real_class(
    env: Env,
    api: Api,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
    error_type: str,
) -> None:
    caplog.set_level(logging.INFO)
    expected: type[BaseException] = LibraryError
    if failure == "api":
        api.status, expected = 400, NhentaiError
    elif failure == "database":
        env.engine, expected = unreadable_engine(tmp_path), StoreError
    elif failure == "disk":

        def disk_full(source: object, target: object) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr("app.services.nhentai.client.os.replace", disk_full)
    else:

        def interrupted(*args: object, **kwargs: object) -> list[str]:
            raise KeyboardInterrupt

        monkeypatch.setattr(archive, "download_pages", interrupted)
        expected = KeyboardInterrupt
    with pytest.raises(expected):
        env.archive()
    start, failed = end_lines(caplog, 300000)
    assert start == "gallery download start id=300000"
    assert failed.startswith(f"gallery download failed id=300000 error_type={error_type} error=")


def test_a_cbz_in_the_library_is_skipped_before_any_metadata_call(
    env: Env, api: Api, cdn: FakeCdn
) -> None:
    split = env.library / "300000~300099"
    split.mkdir()
    (split / "300000 x.cbz").write_bytes(b"old")
    # No row at all, then an unusable row: neither costs an API call.
    assert env.archive(library_split=100) is Outcome.SKIPPED
    env.sql(
        "INSERT INTO Hentai VALUES(300000,'j',0,1,8,'jjjjjjjj',NULL,'t',NULL,NULL,"
        "'2020-02-02T05:30:21+00:00')"
    )
    assert env.archive(library_split=100) is Outcome.SKIPPED
    assert api.calls == []
    assert cdn.requests == []


def test_galleries_not_saved_create_no_split_folder(env: Env, cdn: FakeCdn) -> None:
    assert env.archive(123, library_split=100) is Outcome.NOT_FOUND
    cdn.broken["/galleries/1563073/1.jpg"] = 404
    with pytest.raises(LibraryError):
        env.archive(library_split=100)
    assert sorted(p.name for p in env.library.iterdir()) == ["300000"]


def test_a_gallery_that_got_no_page_leaves_no_work_folder(env: Env, cdn: FakeCdn) -> None:
    for number in range(1, 9):
        cdn.broken[f"/galleries/1563073/{number}.jpg"] = 404
    with pytest.raises(LibraryError, match="8 of 8 pages missing"):
        env.archive()
    assert list(env.library.iterdir()) == []


def test_the_run_pause_reaches_the_page_downloads(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    passed: list[object] = []

    def recording(*args: object, **kwargs: object) -> list[str]:
        passed.append(kwargs["pause"])
        raise LibraryError("stop here")

    monkeypatch.setattr(archive, "download_pages", recording)
    pause = Pause()
    with pytest.raises(LibraryError):
        archive_gallery(
            300000,
            client=env.client,
            images=env.images,
            cdn_servers=CDN,
            engine=env.engine,
            settings=env.settings,
            pause=pause,
        )
    assert passed == [pause]


@pytest.mark.parametrize(("split", "looped"), [(100, "300000~300099"), (0, "300000")])
def test_a_symlink_loop_on_the_way_fails_the_gallery_and_creates_nothing(
    env: Env, caplog: pytest.LogCaptureFixture, split: int, looped: str
) -> None:
    (env.library / looped).symlink_to(env.library / looped)
    with pytest.raises(LibraryError, match="goes through a symlink loop; refusing to write there"):
        env.archive(library_split=split)
    assert [p.name for p in env.library.iterdir()] == [looped]
    assert (env.library / looped).is_symlink()
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert record.getMessage().startswith(
        "gallery download failed id=300000 error_type=LibraryError error="
    )
