"""Checks for values that come from the API or the user: strict ints and gallery ids."""

# Standard library
from typing import TypeGuard

# Internal
from app.core.validation import is_int_in

MAX_ID = 2**31 - 1
MAX_DIGITS = len(str(MAX_ID))


def is_gallery_id(value: object) -> TypeGuard[int]:
    """True for a valid gallery, media or tag id."""
    return is_int_in(value, 1, MAX_ID)


def parse_decimal(text: str) -> int | None:
    """The int in a string of ASCII digits short enough to be an id, else None."""
    if 0 < len(text) <= MAX_DIGITS and text.isascii() and text.isdigit():
        return int(text)
    return None


def parse_gallery_id(text: str) -> int | None:
    """The gallery id written in text, else None."""
    value = parse_decimal(text)
    return value if is_gallery_id(value) else None
