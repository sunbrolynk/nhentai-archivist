# Standard library
import math

# Third party
import pytest

# Internal
from app.core.validation import is_int_in


@pytest.mark.parametrize("value", [0, 1, 16, 10**100])
def test_any_whole_number_from_low_up_passes_an_infinite_high(value: int) -> None:
    assert is_int_in(value, 0, math.inf) is True


@pytest.mark.parametrize("value", [True, False, -1, 1.0, math.inf, "5", None])
def test_bools_negatives_floats_and_text_fail_even_with_an_infinite_high(value: object) -> None:
    assert is_int_in(value, 0, math.inf) is False


def test_a_finite_range_includes_both_ends_and_nothing_past_them() -> None:
    assert [is_int_in(value, 1, 16) for value in (0, 1, 16, 17)] == [False, True, True, False]
