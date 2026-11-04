"""Declared days of base records whose GSM-19 header kept the day before.

Both the area configuration (``magnetic_survey``) and the campaign settings check a declaration
here; it imports nothing from the project so the configuration can use it without depending on
the magnetic campaign.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date


def checked_base_record_dates(
    dates: Mapping[str, object] | tuple[tuple[str, str], ...], basis: str
) -> tuple[tuple[str, str], ...]:
    """Declared base-record days as sorted (file name, ISO day) pairs, each day a real date and
    the declaration carrying the basis it rests on; ValueError otherwise."""

    mapping = dict(dates)
    for name, value in mapping.items():
        try:
            date.fromisoformat(str(value))
        except ValueError as exc:
            raise ValueError(
                f"base_record_dates gives {name} a date that is not YYYY-MM-DD: {value!r}"
            ) from exc
    if mapping and not basis.strip():
        raise ValueError("base_record_dates needs its base_record_dates_basis")
    return tuple(sorted((str(name), str(value)) for name, value in mapping.items()))
