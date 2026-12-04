"""A delivered table's cells as numbers.

Registers, logs and run tables hold numbers as text, as blanks and now and then as a word.
Readers take a cell through these so that a value that is not a number is NaN, or None, the
same way everywhere.
"""

from __future__ import annotations

import math
import re

#: A number typed with its digits in groups of three, as "671 289.0" or "5 445 920": the
#: separator is any space (Mongolian and Russian sheets write a no-break or thin space).
_GROUPED = re.compile(r"[+-]?\d{1,3}(?:[    ]\d{3})+(?:\.\d+)?")


def as_float(value) -> float:
    """``value`` as a float, or NaN when it is missing or not a number; infinities stay."""

    try:
        return float(value)
    except TypeError, ValueError:
        return math.nan


def grouped_float(value) -> float:
    """``value`` as :func:`as_float` reads it, also where the text groups its digits by spaces.

    Only whole groups of three after the first are read, so "12 5" stays not a number rather
    than becoming 125; a comma is never taken as a separator, since it may be a decimal point.
    """

    if isinstance(value, str) and _GROUPED.fullmatch(text := value.strip()):
        return float(re.sub(r"\s", "", text))
    return as_float(value)


def finite_float(value, default: float = math.nan) -> float:
    """``value`` as a finite float, or ``default``."""

    number = as_float(value)
    return number if math.isfinite(number) else default


def optional_finite(value) -> float | None:
    """``value`` as a finite float, or None."""

    number = as_float(value)
    return number if math.isfinite(number) else None


def natural_key(text: str) -> tuple:
    """An id's sort key with its numbers compared as numbers, so DH-9 comes before DH-10 and
    DTDH2601 before DTDH2603, whatever order a register lists them in."""

    return tuple(
        int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", text)
    )
