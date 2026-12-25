"""ComicInfo.xml, byte for byte as the Rust version wrote it from the database."""

# Standard library
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from datetime import datetime

# ElementTree writes these raw, which makes the document invalid XML 1.0.
XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>'


def _joined(tags: Iterable[tuple[str, str]], types: tuple[str, ...], with_type: bool) -> str:
    names = [f"{kind}: {name}" if with_type else name for kind, name in tags if kind in types]
    return ",".join(sorted(names))


def comicinfo_xml(
    gallery_id: int,
    title_pretty: str | None,
    scanlator: str | None,
    upload_date: datetime,
    tags: list[tuple[str, str]],
) -> bytes:
    """One line of UTF-8, no BOM; empty optional fields are left out, Translator included."""
    fields = [
        ("Title", f"{gallery_id} {title_pretty or ''}"),
        ("Year", str(upload_date.year)),
        ("Month", str(upload_date.month)),
        ("Day", str(upload_date.day)),
        ("Writer", _joined(tags, ("artist",), False)),
        ("Translator", scanlator or ""),
        ("Publisher", _joined(tags, ("group",), False)),
        ("Genre", _joined(tags, ("category",), False)),
        ("Tags", _joined(tags, ("character", "language", "parody", "tag"), True)),
        ("Web", f"https://nhentai.net/g/{gallery_id}/"),
    ]
    root = ET.Element("ComicInfo")
    for name, text in fields:
        if text:
            ET.SubElement(root, name).text = XML_FORBIDDEN.sub("", text)
    return (DECLARATION + ET.tostring(root, encoding="unicode")).encode()
