"""SQLAlchemy models for the Rust schema: Hentai, Tag and Hentai_Tag."""

# Third party
from sqlalchemy import ForeignKey, Integer, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for every table the app owns."""


class Hentai(Base):
    """One gallery's metadata. upload_date is RFC 3339 text, as Rust's sqlx wrote it."""

    __tablename__ = "Hentai"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    cover_type: Mapped[str] = mapped_column(Text)
    media_id: Mapped[int] = mapped_column(Integer)
    num_favorites: Mapped[int] = mapped_column(Integer)
    num_pages: Mapped[int] = mapped_column(Integer)
    page_types: Mapped[str] = mapped_column(Text)
    scanlator: Mapped[str | None] = mapped_column(Text)
    title_english: Mapped[str | None] = mapped_column(Text)
    title_japanese: Mapped[str | None] = mapped_column(Text)
    title_pretty: Mapped[str | None] = mapped_column(Text)
    upload_date: Mapped[str] = mapped_column(Text)


class Tag(Base):
    """A tag, artist, parody, character, group, language or category."""

    __tablename__ = "Tag"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)


class HentaiTag(Base):
    """Link between a gallery and one of its tags."""

    __tablename__ = "Hentai_Tag"

    hentai_id: Mapped[int] = mapped_column(Integer, ForeignKey("Hentai.id"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("Tag.id"), primary_key=True)
