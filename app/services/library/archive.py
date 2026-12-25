"""Archive one gallery: metadata from the database (fetched when missing), pages, cbz."""

# Standard library
import enum
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# Third party
from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError

# Internal
from app.core.config import Settings
from app.core.logging import log_failure
from app.core.text import encodes_as_utf8
from app.core.validation import is_int_in
from app.db.models import Hentai, HentaiTag, Tag
from app.services.library import LibraryError
from app.services.library.comicinfo import comicinfo_xml
from app.services.library.package import build_cbz, keep_or_clean
from app.services.library.pages import Pause, download_pages
from app.services.library.paths import (
    cbz_name,
    check_contained,
    contained_folder,
    existing_cbz,
    split_folder,
    work_folder,
)
from app.services.nhentai.client import ImageClient, NhentaiClient
from app.services.nhentai.gallery import IMAGE_LETTERS, MAX_PAGES, StoreError, fetch_gallery
from app.services.nhentai.validation import is_gallery_id

log = logging.getLogger(__name__)

EXTENSIONS = {letter: ext for ext, letter in IMAGE_LETTERS.items()}


class Outcome(enum.Enum):
    """What happened to one gallery that did not fail."""

    SAVED = "saved"
    SKIPPED = "skipped"
    NOT_FOUND = "not found"


@dataclass(frozen=True)
class StoredGallery:
    """A Hentai row and its tags that passed the checks a download depends on."""

    gallery_id: int
    media_id: int
    page_exts: list[str]
    title_english: str | None
    title_japanese: str | None
    title_pretty: str | None
    scanlator: str | None
    upload_date: datetime
    tags: list[tuple[str, str]]

    def filename_title(self, title_type: str) -> str:
        """The FILENAME_TITLE_TYPE title; Japanese and Pretty fall back to English when empty."""
        chosen = {"Japanese": self.title_japanese, "Pretty": self.title_pretty}.get(title_type)
        if title_type != "English" and not chosen:
            log.warning(
                "%s title missing, using the English title id=%d", title_type, self.gallery_id
            )
        return chosen or self.title_english or ""


class BadRowError(Exception):
    """The stored row cannot drive a download, for example media_id 0 from the Rust version."""


def _checked(gallery_id: int, row: dict[str, object], tags: list[tuple[str, str]]) -> StoredGallery:
    media_id, num_pages, page_types = row["media_id"], row["num_pages"], row["page_types"]
    if not is_gallery_id(media_id):
        raise BadRowError("invalid media_id")
    if not is_int_in(num_pages, 1, MAX_PAGES):
        raise BadRowError("no pages or an invalid page count")
    if not (isinstance(page_types, str) and len(page_types) == num_pages):
        raise BadRowError("page_types does not match num_pages")
    if not set(page_types) <= EXTENSIONS.keys():
        raise BadRowError("unknown page type letter")
    titles = [row[key] for key in ("title_english", "title_japanese", "title_pretty", "scanlator")]
    if not all(t is None or (isinstance(t, str) and encodes_as_utf8(t)) for t in titles):
        raise BadRowError("a title or the scanlator is not valid text")
    try:
        upload_date = datetime.fromisoformat(str(row["upload_date"]))
    except ValueError:
        raise BadRowError("invalid upload_date") from None
    # sqlx read a date without an offset as UTC; local time would shift Year/Month/Day.
    if upload_date.tzinfo is None:
        upload_date = upload_date.replace(tzinfo=UTC)
    upload_date = upload_date.astimezone(UTC)
    english, japanese, pretty, scanlator = (t if isinstance(t, str) else None for t in titles)
    return StoredGallery(
        gallery_id=gallery_id,
        media_id=media_id,
        page_exts=[EXTENSIONS[letter] for letter in page_types],
        title_english=english,
        title_japanese=japanese,
        title_pretty=pretty,
        scanlator=scanlator,
        upload_date=upload_date,
        tags=tags,
    )


def _load(engine: Engine, gallery_id: int) -> StoredGallery | None:
    """The stored gallery, None when it is not in the database; BadRowError when unusable."""
    try:
        with engine.connect() as connection:
            row = (
                connection.execute(select(Hentai.__table__).where(Hentai.id == gallery_id))
                .mappings()
                .first()
            )
            tags = connection.execute(
                select(Tag.type, Tag.name)
                .join(HentaiTag, HentaiTag.tag_id == Tag.id)
                .where(HentaiTag.hentai_id == gallery_id)
            ).all()
    except SQLAlchemyError as error:
        raise StoreError(
            f"gallery {gallery_id} could not be read: {type(error).__name__}"
        ) from error
    if row is None:
        return None
    if not all(isinstance(kind, str) and isinstance(name, str) for kind, name in tags):
        raise BadRowError("a tag is not text")
    return _checked(gallery_id, dict(row), [(kind, name) for kind, name in tags])


def _stored(client: NhentaiClient, engine: Engine, gallery_id: int) -> StoredGallery | None:
    """The gallery from the database, fetched first when missing and refetched once when bad."""
    try:
        gallery = _load(engine, gallery_id)
    except BadRowError as error:
        log.warning(
            "stored metadata unusable, fetching it again id=%d reason=%s", gallery_id, error
        )
        gallery = None
    if gallery is not None:
        return gallery
    if not fetch_gallery(client, engine, gallery_id):
        return None
    try:
        return _load(engine, gallery_id)
    except BadRowError as error:
        raise LibraryError(
            f"gallery {gallery_id}: metadata unusable after a fresh fetch: {error}"
        ) from None


def _archive(
    gallery: StoredGallery,
    folder: Path,
    images: ImageClient,
    cdn_servers: list[str],
    settings: Settings,
    pause: Pause,
) -> Path:
    library = settings.library_path
    gallery_id = gallery.gallery_id
    final = folder / cbz_name(gallery_id, gallery.filename_title(settings.filename_title_type))
    work = work_folder(library, gallery_id)
    try:
        pages = download_pages(
            images,
            gallery_id=gallery_id,
            media_id=gallery.media_id,
            page_exts=gallery.page_exts,
            work=work,
            cdn_servers=cdn_servers,
            circumvent_load_balancer=settings.circumvent_load_balancer,
            workers=settings.download_workers,
            pause=pause,
        )
    except BaseException:
        # A gallery that got no page must not leave an empty {id} folder behind.
        with suppress(OSError):
            work.rmdir()
        raise
    comicinfo = comicinfo_xml(
        gallery_id, gallery.title_pretty, gallery.scanlator, gallery.upload_date, gallery.tags
    )
    contained_folder(library, folder)
    build_cbz(gallery_id, work, pages, comicinfo, final)
    keep_or_clean(work, pages, comicinfo, settings.cleanup_temporary_files)
    return final


def _download(
    gallery_id: int,
    client: NhentaiClient,
    images: ImageClient,
    cdn_servers: list[str],
    engine: Engine,
    settings: Settings,
    pause: Pause,
) -> tuple[Outcome, Path | None]:
    library = settings.library_path
    folder = split_folder(library, gallery_id, settings.library_split)
    try:
        check_contained(library, folder)
        found = existing_cbz(folder, gallery_id)
        if found is not None:
            return Outcome.SKIPPED, found
        gallery = _stored(client, engine, gallery_id)
        if gallery is None:
            return Outcome.NOT_FOUND, None
        return Outcome.SAVED, _archive(gallery, folder, images, cdn_servers, settings, pause)
    except OSError as error:
        reason = error.strerror or type(error).__name__
        raise LibraryError(f"gallery {gallery_id}: {reason} file={error.filename}") from error


def archive_gallery(
    gallery_id: int,
    *,
    client: NhentaiClient,
    images: ImageClient,
    cdn_servers: list[str],
    engine: Engine,
    settings: Settings,
    pause: Pause,
) -> Outcome:
    """Download one gallery into the library unless a `{id} *.cbz` is already there.

    The library is checked first, so a gallery already in it costs no API call. Raises
    NhentaiError or StoreError from the metadata step and LibraryError for everything
    after it, file system errors included; every start gets one done or failed line.
    pause is the run's shared CDN pause.
    """
    log.info("gallery download start id=%d", gallery_id)
    try:
        outcome, path = _download(gallery_id, client, images, cdn_servers, engine, settings, pause)
    except BaseException as error:
        cause = error.__cause__ if isinstance(error.__cause__, OSError) else error
        log_failure(
            log, "gallery download failed", error, error_type=type(cause).__name__, id=gallery_id
        )
        raise
    if path is None:
        log.info("gallery download done id=%d outcome=%s", gallery_id, outcome.value)
    else:
        log.info("gallery download done id=%d outcome=%s path=%s", gallery_id, outcome.value, path)
    return outcome
