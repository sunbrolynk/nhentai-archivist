"""The strict-int rule shared by settings, API answers and stored rows."""

# Standard library
from typing import TypeGuard


def is_int_in(value: object, low: int, high: float) -> TypeGuard[int]:
    """True for a real int (not a bool) between low and high inclusive."""
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
