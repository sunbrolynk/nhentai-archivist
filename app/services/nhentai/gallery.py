"""Fetch one gallery's metadata, validate every field, and write it in one transaction.

Rows match what the Rust version wrote: empty titles and scanlator become NULL,
image types are stored as single letters, upload_date is RFC 3339 UTC text.
"""

# Standard library
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# Third party
from sqlalchemy import Engine, delete, insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

# Internal
from app.core.logging import log_failure
from app.core.text import encodes_as_utf8
from app.core.validation import is_int_in
from app.db.models import Hentai, HentaiTag, Tag
from app.services.nhentai.client import Endpoint, NhentaiClient, NhentaiError
from app.services.nhentai.validation import is_gallery_id, parse_gallery_id

log = logging.getLogger(__name__)

IMAGE_LETTERS = {"gif": "g", "jpg": "j", "png": "p", "webp": "w"}
TAG_TYPES = frozenset({"tag", "artist", "parody", "character", "group", "language", "category"})
MAX_PAGES = 10_000
MAX_TEXT = 1024
MAX_TIMESTAMP = 253_402_300_799  # 9999-12-31T23:59:59Z, the last second datetime can hold


class InvalidGalleryError(NhentaiError):
    """The API answered with a gallery that fails validation; nothing was written."""


class StoreError(Exception):
    """A valid gallery could not be written to the database; the transaction was rolled back."""


@dataclass(frozen=True)
class GalleryRecord:
    """One validated gallery, ready to write: the Hentai row and its tags in API order."""

    hentai: dict[str, Any]
    tags: list[dict[str, Any]]


def _int(value: object, field: str, low: int, high: int) -> int:
    if is_int_in(value, low, high):
        return value
    raise InvalidGalleryError(f"invalid {field}")


def _id(value: object, field: str) -> int:
    if is_gallery_id(value):
        return value
    raise InvalidGalleryError(f"invalid {field}")


def _text(value: object, field: str, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        raise InvalidGalleryError(f"invalid {field}")
    # SQLite cannot store lone surrogates and would fail the write.
    if not encodes_as_utf8(value):
        raise InvalidGalleryError(f"{field} is not valid UTF-8 text")
    return value


def _letter(path: object, field: str) -> str:
    """Image type letter from the text after the path's last dot, as Rust read it."""
    if isinstance(path, str):
        letter = IMAGE_LETTERS.get(path.rsplit(".", 1)[-1].strip().lower())
        if letter:
            return letter
    raise InvalidGalleryError(f"unknown image type in {field}")


def _dict(value: object, field: str) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    raise InvalidGalleryError(f"invalid {field}")


def _list(value: object, field: str) -> list[Any]:
    if isinstance(value, list):
        return value
    raise InvalidGalleryError(f"invalid {field}")


def parse_gallery(gallery_id: int, data: object) -> GalleryRecord:
    """Validate a GET galleries/{id} answer and map it to rows; any bad field rejects it all."""
    data = _dict(data, "gallery")
    if _id(data.get("id"), "id") != gallery_id:
        raise InvalidGalleryError("id does not match the requested gallery")
    raw_media_id = data.get("media_id")
    media_id = parse_gallery_id(raw_media_id) if isinstance(raw_media_id, str) else None
    if media_id is None:
        raise InvalidGalleryError("media_id is not a numeric id")
    title = _dict(data.get("title"), "title")
    num_pages = _int(data.get("num_pages"), "num_pages", 0, MAX_PAGES)
    pages = _list(data.get("pages", []), "pages")
    if len(pages) != num_pages:
        raise InvalidGalleryError("pages does not match num_pages")
    page_types = "".join(
        _letter(_dict(page, "pages").get("path"), f"pages[{n}].path")
        for n, page in enumerate(pages)
    )
    upload_date = _int(data.get("upload_date"), "upload_date", 0, MAX_TIMESTAMP)

    tags: dict[int, dict[str, Any]] = {}
    for n, raw_tag in enumerate(_list(data.get("tags"), "tags")):
        tag = _dict(raw_tag, f"tags[{n}]")
        tag_type = tag.get("type")
        if not isinstance(tag_type, str) or tag_type not in TAG_TYPES:
            raise InvalidGalleryError(f"unknown tags[{n}].type")
        tag_id = _id(tag.get("id"), f"tags[{n}].id")
        tags.setdefault(
            tag_id,
            {
                "id": tag_id,
                "name": _text(tag.get("name"), f"tags[{n}].name"),
                "type": tag_type,
                "url": _text(tag.get("url"), f"tags[{n}].url"),
            },
        )

    hentai = {
        "id": gallery_id,
        "cover_type": _letter(_dict(data.get("cover"), "cover").get("path"), "cover.path"),
        "media_id": media_id,
        "num_favorites": _int(data.get("num_favorites"), "num_favorites", 0, 2**63 - 1),
        "num_pages": num_pages,
        "page_types": page_types,
        "scanlator": _text(data.get("scanlator"), "scanlator", required=False) or None,
        "title_english": _text(title.get("english"), "title.english") or None,
        "title_japanese": _text(title.get("japanese"), "title.japanese", required=False) or None,
        "title_pretty": _text(title.get("pretty"), "title.pretty") or None,
        "upload_date": datetime.fromtimestamp(upload_date, UTC).isoformat(),
    }
    return GalleryRecord(hentai=hentai, tags=list(tags.values()))


def store_gallery(engine: Engine, record: GalleryRecord) -> None:
    """Upsert the gallery and its tags and replace its tag links, all in one transaction.

    Links are replaced even when the gallery now has no tags; Rust kept the stale ones.
    """
    hentai_upsert = sqlite_insert(Hentai)
    tag_upsert = sqlite_insert(Tag)
    gallery_id = record.hentai["id"]
    with engine.begin() as connection:
        connection.execute(
            hentai_upsert.on_conflict_do_update(
                index_elements=[Hentai.id],
                set_={key: hentai_upsert.excluded[key] for key in record.hentai if key != "id"},
            ),
            record.hentai,
        )
        if record.tags:
            connection.execute(
                tag_upsert.on_conflict_do_update(
                    index_elements=[Tag.id],
                    set_={key: tag_upsert.excluded[key] for key in ("name", "type", "url")},
                ),
                record.tags,
            )
        connection.execute(delete(HentaiTag).where(HentaiTag.hentai_id == gallery_id))
        if record.tags:
            connection.execute(
                insert(HentaiTag),
                [{"hentai_id": gallery_id, "tag_id": tag["id"]} for tag in record.tags],
            )


def fetch_gallery(client: NhentaiClient, engine: Engine, gallery_id: int) -> bool:
    """Fetch and store one gallery. True when saved, False when nhentai has no such gallery.

    A missing gallery leaves any rows already in the database untouched.
    """
    log.info("gallery fetch start id=%d", gallery_id)
    try:
        data = client.get_json(Endpoint.GALLERY, f"galleries/{gallery_id}")
        if data is None:
            log.warning("gallery not found id=%d, existing rows left as they are", gallery_id)
            return False
        record = parse_gallery(gallery_id, data)
        try:
            store_gallery(engine, record)
        except SQLAlchemyError as error:
            # The SQLAlchemy text carries the SQL and its parameters; keep it only as the cause.
            raise StoreError(
                f"gallery {gallery_id} could not be written: {type(error).__name__}"
            ) from error
    except (NhentaiError, StoreError) as error:
        log_failure(log, "gallery failed", error, id=gallery_id)
        raise
    log.info(
        "gallery saved id=%d pages=%d tags=%d",
        gallery_id,
        record.hentai["num_pages"],
        len(record.tags),
    )
    return True
