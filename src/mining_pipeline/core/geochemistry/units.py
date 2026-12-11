"""Concentration units the geochemistry readers recognise, as multiples of one ppm.

One table, so that a ppb column carries the same factor whether it arrives in a laboratory
certificate, a portable-XRF export or a reference-material certificate. Each source format still
names the spellings it actually writes through ``accepted``: recognising a spelling a format
never uses would quietly turn an unexplained column into a concentration nobody declared.
"""

from __future__ import annotations

from collections.abc import Collection

__all__ = ["PPM_PER_UNIT", "READER_SPELLINGS", "canonical_unit", "ppm_per_unit"]

#: Case-folded spelling -> (canonical unit, multiplier to ppm). ``mg/kg`` and ``g/t`` are ppm by
#: definition (a mass fraction of one part per million), and ``wt.%``, ``wt%`` and ``pct`` are
#: spellings of mass per cent.
_UNITS: dict[str, tuple[str, float]] = {
    "ppm": ("ppm", 1.0),
    "mg/kg": ("ppm", 1.0),
    "ppb": ("ppb", 0.001),
    "%": ("%", 10_000.0),
    "wt.%": ("%", 10_000.0),
    "wt%": ("%", 10_000.0),
    "pct": ("%", 10_000.0),
    "g/t": ("ppm", 1.0),
}

PPM_PER_UNIT: dict[str, float] = {spelling: factor for spelling, (_, factor) in _UNITS.items()}

#: The spellings a reader accepts where it names none of its own: every one but ``g/t``, which
#: only the drill-assay registers of historical holes write. No pXRF export or laboratory
#: certificate in the archives does, so a ``g/t`` column there is not taken as a concentration.
READER_SPELLINGS: frozenset[str] = frozenset(PPM_PER_UNIT) - {"g/t"}


def canonical_unit(spelling: object) -> str | None:
    """``ppm``, ``ppb`` or ``%`` for a recognised spelling, otherwise ``None``."""

    entry = _UNITS.get(str(spelling).strip().casefold())
    return entry[0] if entry is not None else None


def ppm_per_unit(spelling: str, *, accepted: Collection[str] = READER_SPELLINGS) -> float | None:
    """The multiplier to ppm, or ``None`` when the spelling is not one ``accepted`` lists.

    Matching ignores case but not surrounding whitespace, which each reader strips itself.
    """

    key = spelling.casefold()
    return PPM_PER_UNIT[key] if key in accepted and key in PPM_PER_UNIT else None
