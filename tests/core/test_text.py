# Third party
import pytest

# Internal
from app.core.text import encodes_as_utf8


@pytest.mark.parametrize(
    "text",
    ["", "tag:ffm-threesome", "床初の少女と秘密のお仕事", "\U0001f600", "a‍b", "\x00"],
    ids=["empty", "ascii", "cjk", "emoji", "zwj", "nul"],
)
def test_text_that_utf8_can_hold_is_accepted(text: str) -> None:
    assert encodes_as_utf8(text) is True


@pytest.mark.parametrize(
    "text",
    ["\ud800", "x\udbffy", "\udc80", "tag:\udcff", b"caf\xe9".decode("utf-8", "surrogateescape")],
    ids=["high", "high-inside", "low", "low-inside", "surrogateescape"],
)
def test_text_with_a_lone_surrogate_is_rejected(text: str) -> None:
    assert encodes_as_utf8(text) is False
