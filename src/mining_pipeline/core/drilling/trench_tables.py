"""Historical trench interval tables: digitized trench drawings as drillhole-style tables.

Each trench folder holds ``csv/<ID>_COLLAR.csv`` (length and azimuth), ``_ZONE.csv`` (zones
such as crushed rock between chainages along the trench) and ``_STRUCT.csv`` (contacts and
faults where they meet the trench, with the dip azimuth and dip drawn beside them and a
confidence flag). Chainage is metres along the trench from its first point. The tables carry no
coordinates; the trench is placed by a separate centre-line. The bearings are as drawn; where
they were taken against another north than the grid the centre-lines use (a compass's magnetic
north), :func:`rotated_bearings` turns them to grid.
"""

from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

__all__ = [
    "TrenchLog",
    "measured_attitudes",
    "read_trench_logs",
    "rotated_bearings",
    "zone_attitude",
]


@dataclass(frozen=True)
class TrenchLog:
    trench_id: str
    length_m: float
    azimuth_deg: float
    zones: pd.DataFrame
    structures: pd.DataFrame


def trench_id(name) -> str:
    """A trench's id from its name: the first word, with a Cyrillic К written as Latin K."""

    first = str(name).strip().split()[0] if str(name).strip() else str(name)
    return re.sub(r"^[КкKk]", "K", first).upper()


def _table(folder: Path, trench_id: str, name: str) -> pd.DataFrame:
    path = folder / "csv" / f"{trench_id}_{name}.csv"
    if not path.is_file():
        return pd.DataFrame()
    return pd.read_csv(path, encoding="utf-8-sig")


def read_trench_logs(root) -> list[TrenchLog]:
    """Every trench under ``root`` that has a collar table, sorted by trench id."""

    logs = []
    for collar_path in sorted(Path(root).glob("*/csv/*_COLLAR.csv")):
        trench_id = collar_path.name.removesuffix("_COLLAR.csv")
        folder = collar_path.parent.parent
        collar = pd.read_csv(collar_path, encoding="utf-8-sig").iloc[0]
        structures = _table(folder, trench_id, "STRUCT")
        for column in ("AZ", "DIP", "AT"):
            if column in structures:
                structures[column] = pd.to_numeric(structures[column], errors="coerce")
        zones = _table(folder, trench_id, "ZONE")
        for column in ("FROM", "TO"):
            if column in zones:
                zones[column] = pd.to_numeric(zones[column], errors="coerce")
        logs.append(
            TrenchLog(
                trench_id=trench_id,
                length_m=float(collar["LENGTH"]),
                azimuth_deg=float(collar["AZ"]),
                zones=zones,
                structures=structures,
            )
        )
    return logs


def rotated_bearings(logs, correction_deg: float) -> list[TrenchLog]:
    """The logs with every drawn bearing turned by ``correction_deg`` (clockwise positive).

    A drawn dip azimuth and the trench's drawn azimuth both turn; the dip does not. Turning the
    dip azimuth turns the strike with it, since the strike is always 90 degrees from it. Bearings
    taken against magnetic north reach grid north by adding the declination of the day they were
    taken and subtracting the grid's meridian convergence.
    """

    if not math.isfinite(correction_deg):
        raise ValueError("a trench azimuth correction must be a finite angle in degrees")
    turned = []
    for log in logs:
        structures = log.structures.copy()
        if "AZ" in structures:
            structures["AZ"] = (structures["AZ"] + correction_deg) % 360.0
        turned.append(
            dataclasses.replace(
                log,
                azimuth_deg=(log.azimuth_deg + correction_deg) % 360.0,
                structures=structures,
            )
        )
    return turned


def _confident(structures: pd.DataFrame, types) -> pd.DataFrame:
    if structures.empty or not {"AT", "TYPE", "AZ", "DIP"} <= set(structures.columns):
        return pd.DataFrame(columns=["AT", "TYPE", "AZ", "DIP"], dtype=float)
    rows = structures[
        structures.TYPE.isin(list(types)) & structures.AZ.notna() & structures.DIP.notna()
    ]
    if "FLAG_CONF" in rows:
        rows = rows[rows.FLAG_CONF.astype(str).str.upper() == "H"]
    return rows


def zone_attitude(
    structures: pd.DataFrame, start_m: float, end_m: float, *, types, tolerance_m: float
) -> tuple[float, float] | None:
    """The confidently drawn (dip azimuth, dip) closest to a zone, if one lies within reach.

    A contact or fault drawn within ``tolerance_m`` of the zone's ends is taken as the zone's
    own attitude; the nearest to the zone's centre wins.
    """

    rows = _confident(structures, types)
    rows = rows[rows.AT.between(start_m - tolerance_m, end_m + tolerance_m)]
    if rows.empty:
        return None
    centre = 0.5 * (start_m + end_m)
    nearest = rows.iloc[int(np.argmin(np.abs(rows.AT.to_numpy(float) - centre)))]
    return float(nearest.AZ), float(nearest.DIP)


def measured_attitudes(logs, *, types) -> np.ndarray:
    """(n, 2) confidently drawn (dip azimuth, dip) of the given types across all trenches."""

    frames = [_confident(log.structures, types) for log in logs]
    frames = [frame[["AZ", "DIP"]] for frame in frames if len(frame)]
    if not frames:
        return np.zeros((0, 2))
    return pd.concat(frames).to_numpy(float)
