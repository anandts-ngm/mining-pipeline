"""How far each electrode's height in the station table lies from the height a fit stood it at.

A fit stands its electrodes on its own ground: a joint 3-D model on the DEM it was given, a 2.5-D
section on its line's ground profile. The station table records the surveyed height of each
station. Where the two disagree by much, the DEM, the surveyed height, its vertical datum or the
electrode's place along the line is wrong, and only independent survey control can say which.

The comparison is made once per physical electrode, whatever roles it played and however many
readings used it: an electrode used only as a potential electrode counts as much as one used as
a current electrode in a hundred readings, and the order of the readings changes nothing. A
remote electrode is not a station of the line and is recorded where it is placed
(``geometry.place_remote_electrodes``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

__all__ = ["electrode_heights", "station_datum"]

#: The electrodes of a reading, each with the flag that marks it remote where it can be.
_ENDS = (("a", None), ("b", "remote_b"), ("m", None), ("n", "remote_n"))


def electrode_heights(
    readings,
    station_height: Callable[[np.ndarray], np.ndarray],
    used_height: Callable[[np.ndarray], np.ndarray],
    *,
    station_datum: str | None,
    used_datum: str | None,
) -> dict[str, Any]:
    """Each distinct line electrode of ``readings`` (chainages ``x_a``, ``x_b``, ``x_m``,
    ``x_n``; a ``remote_b`` or ``remote_n`` electrode left out) with its roles, its height in the
    station table (``station_height`` of its chainage), the height the fit stood it at
    (``used_height``) and their difference, used less station, with the median and the largest
    difference over the electrodes and the vertical datum of each height.

    ``state`` is ``compared`` where every electrode has a station height, ``partly compared``
    where some have none and ``no station heights`` where none has, so a line whose table holds
    no heights is not read as one that agrees with its ground."""

    roles: dict[float, set[str]] = {}
    for end, remote in _ENDS:
        along = readings[f"x_{end}"].to_numpy(float)
        line = np.isfinite(along)
        if remote is not None and remote in readings:
            line &= ~readings[remote].to_numpy(bool)
        for value in np.unique(along[line]):
            roles.setdefault(float(value), set()).add(end.upper())
    chainage = np.array(sorted(roles), dtype=float)
    station = np.asarray(station_height(chainage), dtype=float)
    used = np.asarray(used_height(chainage), dtype=float)
    difference = used - station
    compared = np.isfinite(difference)
    by_electrode = [
        {
            "station_m": float(x),
            "roles": "".join(sorted(roles[float(x)])),
            "station_table_m": _number(s),
            "used_m": _number(u),
            "difference_m": _number(d),
        }
        for x, s, u, d in zip(chainage, station, used, difference, strict=True)
    ]
    largest = (
        by_electrode[int(np.flatnonzero(compared)[np.argmax(np.abs(difference[compared]))])]
        if compared.any()
        else None
    )
    count, with_height = len(chainage), int(compared.sum())
    return {
        "basis": (
            "each distinct line electrode once, whatever its roles and readings; the height the "
            "fit stood it at less its station table height at its chainage"
        ),
        "state": (
            "compared"
            if count and with_height == count
            else "partly compared"
            if with_height
            else "no station heights"
        ),
        "electrodes": count,
        "with_station_height": with_height,
        "station_vertical_datum": station_datum,
        "used_vertical_datum": used_datum,
        "median_difference_m": float(np.median(difference[compared])) if with_height else None,
        "max_abs_difference_m": float(np.abs(difference[compared]).max()) if with_height else None,
        "largest": largest,
        "by_electrode": by_electrode,
    }


def station_datum(stations) -> str | None:
    """The vertical datum a line's station table declares its heights in (its
    ``vertical_datum`` column, ``survey.read_stations``), or ``None`` where it declares none or
    more than one."""

    declared = set(stations["vertical_datum"].dropna()) if "vertical_datum" in stations else set()
    return str(declared.pop()) if len(declared) == 1 else None


def _number(value: float) -> float | None:
    return float(value) if np.isfinite(value) else None
