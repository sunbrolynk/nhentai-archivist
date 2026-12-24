# Standard library
import copy
import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

# Third party
import httpx
import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

# Internal
from app.db.adopt import prepare_database
from app.services.nhentai.client import NhentaiClient
from app.services.nhentai.gallery import (
    MAX_TEXT,
    InvalidGalleryError,
    StoreError,
    fetch_gallery,
    parse_gallery,
    store_gallery,
)
from tests.conftest import ClientFactory, build_rust_db, json_response, load_json, rows

BASELINE_IDS = (300000, 500000, 698330)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[tuple[Engine, Path]]:
    path = tmp_path / "db.sqlite"
    engine = prepare_database(path)
    yield engine, path
    engine.dispose()


def serving(galleries: dict[int, Any]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        gallery_id = int(request.url.path.rsplit("/", 1)[1])
        if gallery_id not in galleries:
            return json_response({"error": "Gallery not found"}, 404)
        return json_response(galleries[gallery_id])

    return handler


def gallery(gallery_id: int = 300000) -> dict[str, Any]:
    return copy.deepcopy(load_json(f"gallery-{gallery_id}.json"))


def snapshot(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    return {
        "Hentai": rows(path, "SELECT * FROM Hentai ORDER BY id"),
        "Tag": rows(path, "SELECT * FROM Tag ORDER BY id"),
        "Hentai_Tag": rows(path, "SELECT * FROM Hentai_Tag ORDER BY rowid"),
    }


def test_baseline_galleries_reproduce_the_rust_rows_exactly(
    db: tuple[Engine, Path], tmp_path: Path, make_client: ClientFactory
) -> None:
    engine, path = db
    galleries = {gid: gallery(gid) for gid in BASELINE_IDS}
    with make_client(serving(galleries)) as client:
        for gid in BASELINE_IDS:
            assert fetch_gallery(client, engine, gid) is True
    rust = snapshot(build_rust_db(tmp_path / "rust.sqlite"))
    assert snapshot(path) == rust
    assert (
        rows(path, "SELECT typeof(media_id), typeof(upload_date) FROM Hentai")
        == [("integer", "text")] * 3
    )

    # The other side: the drifted live answer for 698330 does not match the baseline.
    live = gallery(698330)
    live["num_favorites"] = 207
    with make_client(serving({698330: live})) as client:
        fetch_gallery(client, engine, 698330)
    assert snapshot(path)["Hentai"] != rust["Hentai"]


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [
        (1580621421, "2020-02-02T05:30:21+00:00"),
        (0, "1970-01-01T00:00:00+00:00"),
        (253_402_300_799, "9999-12-31T23:59:59+00:00"),
    ],
)
def test_upload_date_is_rfc3339_utc_with_seconds(timestamp: int, expected: str) -> None:
    data = gallery()
    data["upload_date"] = timestamp
    assert parse_gallery(300000, data).hentai["upload_date"] == expected


@pytest.mark.parametrize("bad", [-1, 253_402_300_800, 1580621421.5, "1580621421", True, None])
def test_upload_date_that_is_not_a_unix_second_is_rejected(bad: object) -> None:
    data = gallery()
    data["upload_date"] = bad
    with pytest.raises(InvalidGalleryError, match="upload_date"):
        parse_gallery(300000, data)


def test_empty_titles_and_scanlator_are_stored_as_null() -> None:
    data = gallery()
    data["title"] = {"english": "", "japanese": None, "pretty": ""}
    data["scanlator"] = ""
    hentai = parse_gallery(300000, data).hentai
    assert [hentai[k] for k in ("title_english", "title_japanese", "title_pretty")] == [None] * 3
    assert hentai["scanlator"] is None
    del data["scanlator"]
    data["title"]["japanese"] = ""
    hentai = parse_gallery(300000, data).hentai
    assert hentai["scanlator"] is None and hentai["title_japanese"] is None

    data["scanlator"] = "someone"
    data["title"] = {"english": "E", "japanese": "J", "pretty": "P"}
    hentai = parse_gallery(300000, data).hentai
    assert hentai["scanlator"] == "someone"
    assert (hentai["title_english"], hentai["title_japanese"], hentai["title_pretty"]) == (
        "E",
        "J",
        "P",
    )


def test_image_types_map_to_rust_letters_from_the_last_extension() -> None:
    data = gallery()
    paths = ["g/1.gif", "g/2.jpg", "g/3.png", "g/4.webp", "g/5.webp.webp", "g/6.JPG", "g/7.png.jpg"]
    data["pages"] = [{"path": p} for p in paths]
    data["num_pages"] = len(paths)
    data["cover"] = {"path": "galleries/4338039/cover.webp.webp"}
    hentai = parse_gallery(300000, data).hentai
    assert hentai["page_types"] == "gjpwwjj"
    assert hentai["cover_type"] == "w"
    data["cover"] = {"path": "galleries/1/cover.jpg.webp"}
    assert parse_gallery(300000, data).hentai["cover_type"] == "w"


def test_a_gallery_without_pages_is_valid_when_num_pages_is_zero() -> None:
    data = gallery()
    del data["pages"]
    data["num_pages"] = 0
    assert parse_gallery(300000, data).hentai["page_types"] == ""
    data["num_pages"] = 1
    with pytest.raises(InvalidGalleryError, match="num_pages"):
        parse_gallery(300000, data)


def test_duplicate_tags_in_an_answer_are_stored_once(db: tuple[Engine, Path]) -> None:
    engine, path = db
    data = gallery()
    data["tags"].append(dict(data["tags"][0]))
    record = parse_gallery(300000, data)
    assert len(record.tags) == len(data["tags"]) - 1
    store_gallery(engine, record)
    assert rows(path, "SELECT count(*) FROM Hentai_Tag") == [(len(data["tags"]) - 1,)]


def tag(tag_id: int) -> dict[str, Any]:
    return {"id": tag_id, "type": "tag", "name": f"t{tag_id}", "url": f"/tag/t{tag_id}/"}


def test_links_are_replaced_on_every_write_even_when_tags_become_empty(
    db: tuple[Engine, Path],
) -> None:
    engine, path = db
    data = gallery()
    data["tags"] = [tag(1), tag(2)]
    store_gallery(engine, parse_gallery(300000, data))
    other = gallery(500000)
    other["tags"] = [tag(1)]
    store_gallery(engine, parse_gallery(500000, other))

    data["tags"] = [tag(2), tag(3)]
    store_gallery(engine, parse_gallery(300000, data))
    links = "SELECT hentai_id, tag_id FROM Hentai_Tag ORDER BY hentai_id, tag_id"
    assert rows(path, links) == [(300000, 2), (300000, 3), (500000, 1)]

    data["tags"] = []
    store_gallery(engine, parse_gallery(300000, data))
    assert rows(path, links) == [(500000, 1)]
    # Tags and the gallery row stay; only the links go.
    assert rows(path, "SELECT id FROM Tag ORDER BY id") == [(1,), (2,), (3,)]
    assert rows(path, "SELECT id FROM Hentai ORDER BY id") == [(300000,), (500000,)]


def test_refetch_updates_values_in_place_and_keeps_columns_it_does_not_write(
    db: tuple[Engine, Path],
) -> None:
    engine, path = db
    store_gallery(engine, parse_gallery(300000, gallery()))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("ALTER TABLE Hentai ADD COLUMN note TEXT")
        conn.execute("UPDATE Hentai SET note = 'kept' WHERE id = 300000")
        conn.execute("ALTER TABLE Tag ADD COLUMN note TEXT")
        conn.execute("UPDATE Tag SET note = 'kept'")
    data = gallery()
    data["num_favorites"] = 9999
    data["tags"][0]["name"] = "renamed"
    store_gallery(engine, parse_gallery(300000, data))
    assert rows(path, "SELECT num_favorites, note FROM Hentai") == [(9999, "kept")]
    assert rows(path, "SELECT name, note FROM Tag WHERE id = 33172") == [("renamed", "kept")]


def broken(change: Callable[[dict[str, Any]], object]) -> dict[str, Any]:
    data = gallery()
    change(data)
    return data


INVALID: dict[str, Callable[[dict[str, Any]], object]] = {
    "media_id letters": lambda d: d.update(media_id="12a"),
    "media_id empty": lambda d: d.update(media_id=""),
    "media_id as int": lambda d: d.update(media_id=1563073),
    "media_id arabic-indic digits": lambda d: d.update(media_id="١٢٣"),
    "media_id zero": lambda d: d.update(media_id="0"),
    "media_id over 2^31-1": lambda d: d.update(media_id="2147483648"),
    "unknown page extension": lambda d: d["pages"][3].update(path="galleries/1/4.bmp"),
    "page path without extension": lambda d: d["pages"][0].update(path="galleries/1/1"),
    "unknown cover extension": lambda d: d["cover"].update(path="galleries/1/cover.avif"),
    "page count above pages": lambda d: d.update(num_pages=9),
    "page count below pages": lambda d: d.update(num_pages=7),
    "num_pages negative": lambda d: d.update(num_pages=-1),
    "wrong id": lambda d: d.update(id=300001),
    "id as string": lambda d: d.update(id="300000"),
    "bad tag type": lambda d: d["tags"][2].update(type="unknown"),
    "tag type a list": lambda d: d["tags"][2].update(type=["tag"]),
    "tag type an object": lambda d: d["tags"][2].update(type={"tag": 1}),
    "tag id zero": lambda d: d["tags"][2].update(id=0),
    "tag id bool": lambda d: d["tags"][2].update(id=True),
    "tag name not text": lambda d: d["tags"][2].update(name=7),
    "tag url missing": lambda d: d["tags"][2].pop("url"),
    "tag not an object": lambda d: d["tags"].append("big breasts"),
    "tags missing": lambda d: d.pop("tags"),
    "oversize english title": lambda d: d["title"].update(english="x" * (MAX_TEXT + 1)),
    "oversize tag name": lambda d: d["tags"][0].update(name="x" * (MAX_TEXT + 1)),
    "oversize scanlator": lambda d: d.update(scanlator="x" * (MAX_TEXT + 1)),
    "pretty title missing": lambda d: d["title"].pop("pretty"),
    "title not an object": lambda d: d.update(title="t"),
    "negative favourites": lambda d: d.update(num_favorites=-1),
    "page not an object": lambda d: d["pages"].__setitem__(0, "galleries/1/1.jpg"),
}


@pytest.mark.parametrize("media_id", ["0", "12a", "2147483648", "", 1563073, None, "1.5"])
def test_a_bad_media_id_is_never_a_numeric_id(media_id: object) -> None:
    data = gallery()
    data["media_id"] = media_id
    with pytest.raises(InvalidGalleryError) as caught:
        parse_gallery(300000, data)
    assert str(caught.value) == "media_id is not a numeric id"


def test_the_largest_media_id_is_accepted() -> None:
    data = gallery()
    data["media_id"] = "2147483647"
    assert parse_gallery(300000, data).hentai["media_id"] == 2**31 - 1


@pytest.mark.parametrize("bad", [True, 0, 2**31, -1, "1"])
def test_gallery_and_tag_ids_must_be_1_to_2_31_minus_1(bad: object) -> None:
    data = gallery()
    data["id"] = bad
    with pytest.raises(InvalidGalleryError, match="invalid id"):
        parse_gallery(1 if bad is True else 300000, data)
    data = gallery()
    data["tags"][1]["id"] = bad
    with pytest.raises(InvalidGalleryError, match=r"invalid tags\[1\]\.id"):
        parse_gallery(300000, data)


def test_the_largest_gallery_and_tag_ids_are_accepted() -> None:
    data = gallery()
    data["id"] = 2**31 - 1
    data["tags"][1]["id"] = 2**31 - 1
    record = parse_gallery(2**31 - 1, data)
    assert record.hentai["id"] == 2**31 - 1
    assert 2**31 - 1 in [tag["id"] for tag in record.tags]


TEXT_FIELDS: dict[str, Callable[[dict[str, Any], str], object]] = {
    "title.english": lambda d, v: d["title"].update(english=v),
    "title.japanese": lambda d, v: d["title"].update(japanese=v),
    "title.pretty": lambda d, v: d["title"].update(pretty=v),
    "scanlator": lambda d, v: d.update(scanlator=v),
    "tags[0].name": lambda d, v: d["tags"][0].update(name=v),
    "tags[0].url": lambda d, v: d["tags"][0].update(url=v),
}


def raw_json(data: object) -> httpx.Response:
    # json.dumps escapes a lone surrogate as \udXXX; httpx's json= would refuse to encode it.
    body = json.dumps(data).encode("ascii")
    return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("surrogate", ["\ud800", "\udcff"], ids=["high", "low"])
@pytest.mark.parametrize("field", TEXT_FIELDS)
def test_a_lone_surrogate_in_any_text_field_rejects_the_gallery_naming_the_field(
    db: tuple[Engine, Path], make_client: ClientFactory, field: str, surrogate: str
) -> None:
    engine, path = db
    data = gallery()
    TEXT_FIELDS[field](data, f"before {surrogate} after")
    with make_client(lambda _request: raw_json(data)) as client:
        with pytest.raises(InvalidGalleryError) as caught:
            fetch_gallery(client, engine, 300000)
    assert str(caught.value) == f"{field} is not valid UTF-8 text"
    assert snapshot(path) == {"Hentai": [], "Tag": [], "Hentai_Tag": []}


def test_emoji_and_cjk_text_is_stored_as_given(
    db: tuple[Engine, Path], make_client: ClientFactory
) -> None:
    engine, path = db
    data = gallery()
    data["title"]["english"] = "Title \U0001f600 床初の少女"
    data["tags"][0]["name"] = "\U0001f3f3\ufe0f\u200d\U0001f308"
    with make_client(lambda _request: raw_json(data)) as client:
        assert fetch_gallery(client, engine, 300000) is True
    assert rows(path, "SELECT title_english FROM Hentai") == [("Title \U0001f600 床初の少女",)]
    assert rows(path, "SELECT name FROM Tag WHERE id = 33172") == [
        ("\U0001f3f3\ufe0f\u200d\U0001f308",)
    ]


@pytest.mark.parametrize("change", INVALID.values(), ids=INVALID.keys())
def test_any_invalid_field_rejects_the_gallery_and_writes_nothing(
    db: tuple[Engine, Path],
    make_client: ClientFactory,
    caplog: pytest.LogCaptureFixture,
    change: Callable[[dict[str, Any]], object],
) -> None:
    engine, path = db
    data = broken(change)
    with make_client(serving({300000: data})) as client:
        with pytest.raises(InvalidGalleryError):
            fetch_gallery(client, engine, 300000)
    assert snapshot(path) == {"Hentai": [], "Tag": [], "Hentai_Tag": []}
    assert "gallery failed id=300000 error_type=InvalidGalleryError" in caplog.text

    # A stored gallery is left exactly as it was by a later bad answer.
    store_gallery(engine, parse_gallery(300000, gallery()))
    before = snapshot(path)
    with make_client(serving({300000: data})) as client:
        with pytest.raises(InvalidGalleryError):
            fetch_gallery(client, engine, 300000)
    assert snapshot(path) == before


def test_text_at_the_length_cap_is_accepted() -> None:
    data = gallery()
    data["title"]["english"] = "x" * MAX_TEXT
    data["tags"][0]["name"] = "y" * MAX_TEXT
    record = parse_gallery(300000, data)
    assert record.hentai["title_english"] == "x" * MAX_TEXT
    assert record.tags[0]["name"] == "y" * MAX_TEXT


def test_answer_that_is_not_an_object_is_rejected() -> None:
    with pytest.raises(InvalidGalleryError):
        parse_gallery(300000, [gallery()])


def test_missing_gallery_returns_false_and_leaves_stored_rows(
    db: tuple[Engine, Path], make_client: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    engine, path = db
    store_gallery(engine, parse_gallery(300000, gallery()))
    before = snapshot(path)
    caplog.set_level(logging.INFO)
    with make_client(serving({})) as client:
        assert fetch_gallery(client, engine, 300000) is False
    assert snapshot(path) == before
    assert "gallery not found id=300000" in caplog.text
    assert "gallery saved" not in caplog.text


def test_a_failure_partway_through_the_write_rolls_back_the_whole_gallery(
    db: tuple[Engine, Path], make_client: ClientFactory
) -> None:
    engine, path = db
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER no_links BEFORE INSERT ON Hentai_Tag "
            "BEGIN SELECT RAISE(ABORT, 'links refused'); END"
        )
    with make_client(serving({300000: gallery()})) as client:
        with pytest.raises(StoreError) as caught:
            fetch_gallery(client, engine, 300000)
    assert isinstance(caught.value.__cause__, SQLAlchemyError)
    assert str(caught.value) == "gallery 300000 could not be written: IntegrityError"
    assert snapshot(path) == {"Hentai": [], "Tag": [], "Hentai_Tag": []}


def test_a_store_error_names_the_error_type_but_never_the_sql_or_its_values(
    db: tuple[Engine, Path], make_client: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    engine, path = db
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER no_galleries BEFORE INSERT ON Hentai "
            "BEGIN SELECT RAISE(ABORT, 'galleries refused'); END"
        )
    data = gallery()
    data["title"]["english"] = "SECRET TITLE"
    with make_client(serving({300000: data})) as client:
        with pytest.raises(StoreError) as caught:
            fetch_gallery(client, engine, 300000)
    cause = caught.value.__cause__
    assert isinstance(cause, SQLAlchemyError)
    assert "SECRET TITLE" in str(cause) and "INSERT" in str(cause)  # the seed reached the SQL
    message = str(caught.value)
    assert message == "gallery 300000 could not be written: IntegrityError"
    for leak in ("SECRET TITLE", "INSERT", "galleries refused", "1563073"):
        assert leak not in message
        assert leak not in caplog.text
    assert "gallery failed id=300000 error_type=StoreError" in caplog.text


@pytest.mark.network
def test_live_gallery_fetch_stores_a_valid_row(tmp_path: Path) -> None:
    """One anonymous call to the real API: the v2 gallery fields the parser needs still exist."""
    engine = prepare_database(tmp_path / "db.sqlite")
    try:
        with NhentaiClient() as client:
            assert fetch_gallery(client, engine, 300000) is True
    finally:
        engine.dispose()
    (row,) = rows(tmp_path / "db.sqlite", "SELECT id, media_id, num_pages, page_types FROM Hentai")
    assert row[:3] == (300000, 1563073, 8)
    assert row[3] == "j" * 8
