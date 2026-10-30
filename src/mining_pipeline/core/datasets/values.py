"""A delivered table's cells as numbers.

Registers, logs and run tables hold numbers as text, as blanks and now and then as a word.
Readers take a cell through these so that a value that is not a number is NaN, or None, the
same way everywhere.
"""

from __future__ import annotations

import math


def as_float(value) -> float:
    """``value`` as a float, or NaN when it is missing or not a number; infinities stay."""

    try:
        return float(value)
    except TypeError, ValueError:
        return math.nan


def finite_float(value, default: float = math.nan) -> float:
    """``value`` as a finite float, or ``default``."""

    number = as_float(value)
    return number if math.isfinite(number) else default


def optional_finite(value) -> float | None:
    """``value`` as a finite float, or None."""

    number = as_float(value)
    return number if math.isfinite(number) else None
