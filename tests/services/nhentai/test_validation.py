# Third party
import pytest

# Internal
from app.core.validation import is_int_in
from app.services.nhentai.validation import (
    MAX_DIGITS,
    MAX_ID,
    is_gallery_id,
    parse_decimal,
    parse_gallery_id,
)


def test_max_id_is_the_largest_signed_32_bit_int_and_has_10_digits() -> None:
    assert MAX_ID == 2**31 - 1
    assert MAX_DIGITS == 10


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, True),
        (5, True),
        (10, True),
        (-1, False),
        (11, False),
        (True, False),
        (False, False),
        (5.0, False),
        ("5", False),
        (None, False),
    ],
)
def test_is_int_in_accepts_only_real_ints_inside_the_bounds(value: object, expected: bool) -> None:
    assert is_int_in(value, 0, 10) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1, True),
        (MAX_ID, True),
        (0, False),
        (MAX_ID + 1, False),
        (-1, False),
        (True, False),
        ("1", False),
        (1.0, False),
    ],
)
def test_is_gallery_id_is_1_to_2_31_minus_1(value: object, expected: bool) -> None:
    assert is_gallery_id(value) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", 0),
        ("007", 7),
        ("2147483647", MAX_ID),
        ("9999999999", 9_999_999_999),
        ("", None),
        ("12345678901", None),
        ("-1", None),
        ("+1", None),
        (" 1", None),
        ("1.0", None),
        ("１２", None),
        ("١٢٣", None),
        ("²", None),
        ("0x1", None),
    ],
)
def test_parse_decimal_reads_only_short_ascii_digit_strings(
    text: str, expected: int | None
) -> None:
    assert parse_decimal(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1", 1),
        ("300000", 300000),
        ("2147483647", MAX_ID),
        ("0", None),
        ("2147483648", None),
        ("9999999999", None),
        ("12345678901", None),
        ("abc", None),
        ("true", None),
        ("", None),
    ],
)
def test_parse_gallery_id_reads_a_valid_id_or_nothing(text: str, expected: int | None) -> None:
    assert parse_gallery_id(text) == expected
