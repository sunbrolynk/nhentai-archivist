# Standard library
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

# Third party
import httpx
import pytest

# Internal
from app.db.adopt import prepare_database
from app.services.library.archive import _load
from app.services.library.comicinfo import comicinfo_xml
from app.services.nhentai.gallery import fetch_gallery
from tests.conftest import FIXTURES, ClientFactory, json_response, load_json

DATE = datetime(2020, 2, 2, 5, 30, 21, tzinfo=UTC)
TAGS = [
    ("tag", "nakadashi"),
    ("artist", "maru mikan"),
    ("group", "bolze."),
    ("category", "doujinshi"),
    ("parody", "atelier ryza"),
    ("language", "japanese"),
    ("character", "reisalin stout"),
    ("tag", "ahegao"),
]


def built(**overrides: object) -> str:
    arguments: dict[str, object] = {
        "gallery_id": 300000,
        "title_pretty": "Pretty",
        "scanlator": None,
        "upload_date": DATE,
        "tags": TAGS,
    } | overrides
    return comicinfo_xml(**arguments).decode()  # type: ignore[arg-type]


@pytest.mark.parametrize("gallery_id", [300000, 500000, 698330])
def test_baseline_galleries_give_the_rust_comicinfo_without_the_empty_translator(
    gallery_id: int, tmp_path: Path, make_client: ClientFactory
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(load_json(f"gallery-{gallery_id}.json"))

    engine = prepare_database(tmp_path / "db.sqlite")
    try:
        with make_client(handler) as client:
            assert fetch_gallery(client, engine, gallery_id)
        stored = _load(engine, gallery_id)
    finally:
        engine.dispose()
    assert stored is not None
    rust = (FIXTURES / "baseline" / f"ci-{gallery_id}.xml").read_bytes()
    ours = comicinfo_xml(
        gallery_id, stored.title_pretty, stored.scanlator, stored.upload_date, stored.tags
    )
    assert ours == rust.replace(b"<Translator></Translator>", b"")
    assert ours != rust


def test_the_document_is_one_line_of_utf8_with_the_rust_declaration() -> None:
    raw = comicinfo_xml(300000, "Pretty", None, DATE, TAGS)
    assert raw.startswith(b'<?xml version="1.0" encoding="UTF-8"?><ComicInfo><Title>')
    assert raw.endswith(b"<Web>https://nhentai.net/g/300000/</Web></ComicInfo>")
    assert b"\n" not in raw and not raw.startswith(b"\xef\xbb\xbf")
    assert ET.fromstring(raw).tag == "ComicInfo"


def test_fields_come_in_rust_order_sorted_and_joined_without_spaces() -> None:
    root = ET.fromstring(built(scanlator="scan group"))
    assert [child.tag for child in root] == [
        "Title", "Year", "Month", "Day", "Writer", "Translator", "Publisher", "Genre", "Tags",
        "Web",
    ]  # fmt: skip
    assert root.findtext("Tags") == (
        "character: reisalin stout,language: japanese,parody: atelier ryza,"
        "tag: ahegao,tag: nakadashi"
    )
    assert root.findtext("Writer") == "maru mikan"


def test_translator_is_written_only_when_there_is_a_scanlator() -> None:
    assert "<Writer>maru mikan</Writer><Translator>scan group</Translator><Publisher>" in built(
        scanlator="scan group"
    )
    assert "Translator" not in built(scanlator=None)
    assert "Translator" not in built(scanlator="")


def test_fields_with_nothing_in_them_are_left_out() -> None:
    no_group = built(tags=[t for t in TAGS if t[0] != "group"])
    assert "Publisher" not in no_group and "<Writer>maru mikan</Writer>" in no_group
    bare = ET.fromstring(built(tags=[]))
    assert [child.tag for child in bare] == ["Title", "Year", "Month", "Day", "Web"]


@pytest.mark.parametrize("pretty", [None, ""])
def test_a_missing_pretty_title_keeps_the_trailing_space(pretty: str | None) -> None:
    assert "<Title>300000 </Title>" in built(title_pretty=pretty)
    assert "<Title>300000 Pretty</Title>" in built()


def test_dates_are_not_zero_padded() -> None:
    text = built(upload_date=datetime(2026, 1, 5, tzinfo=UTC))
    assert "<Year>2026</Year><Month>1</Month><Day>5</Day>" in text
    text = built(upload_date=datetime(2026, 11, 18, tzinfo=UTC))
    assert "<Year>2026</Year><Month>11</Month><Day>18</Day>" in text


def test_only_ampersand_and_angle_brackets_are_escaped() -> None:
    text = built(title_pretty='Rock & Roll\'s <"Best">', scanlator="A&B")
    assert '<Title>300000 Rock &amp; Roll\'s &lt;"Best"&gt;</Title>' in text
    assert "<Translator>A&amp;B</Translator>" in text
    assert ET.fromstring(text).findtext("Title") == '300000 Rock & Roll\'s <"Best">'


def test_characters_xml_forbids_are_stripped_and_the_rest_kept() -> None:
    forbidden = "\x00\x01\x08\x0b\x0c\x0e\x1f\ud800\udfff\ufffe\uffff"
    allowed = "\t\n\x7f\x85\ue000\U0001f600"
    raw = comicinfo_xml(1, f"a{forbidden}b{allowed}", None, DATE, [("tag", f"x{forbidden}y")])
    root = ET.fromstring(raw)
    assert root.findtext("Title") == f"1 ab{allowed}"
    assert root.findtext("Tags") == "tag: xy"
