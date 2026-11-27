"""Historical trench interval tables: digitized trench drawings as drillhole-style tables.

Each trench folder holds ``csv/<ID>_COLLAR.csv`` (length and azimuth), ``_ZONE.csv`` (zones
such as crushed rock between chainages along the trench) and ``_STRUCT.csv`` (contacts and
faults where they meet the trench, with the dip azimuth and dip drawn beside them and a
confidence flag). Chainage is metres along the trench from its first point. The tables carry no
coordinates; the trench is placed by a separate centre-line. The bearings are as drawn; where
they were taken against another north than the grid the centre-lines use (a compass's magnetic
north), :func:`rotated_bearings` turns them to grid.

A trench may instead be placed by an end-point table (:func:`endpoint_trenches`), and its logged
zones read from house-layout tables or a digitisation archive's Russian descriptions
(:func:`trench_zones`); the drill package and the 3-D view both read trenches this way.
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
    "HOUSE_ZONE_NAMES",
    "TRENCH_COLUMNS",
    "ZONE_WORDS",
    "TrenchLog",
    "endpoint_trenches",
    "measured_attitudes",
    "read_trench_logs",
    "rotated_bearings",
    "trench_dimensions",
    "trench_id",
    "trench_zones",
    "zone_attitude",
]


TRENCH_COLUMNS = {
    "name": ("нэр", "name", "trench", "id"),
    "start_e": ("эхлэл_e", "start_e", "start_easting"),
    "start_n": ("эхлэл_n", "start_n", "start_northing"),
    "end_e": ("төгсгөл_e", "end_e", "end_easting"),
    "end_n": ("төгсгөл_n", "end_n", "end_northing"),
    "length_m": ("урт_м", "length_m", "length"),
    "azimuth_deg": ("аз_grid", "azimuth_grid_deg", "azimuth_deg", "azimuth"),
}
# A zone a 1980s trench log names ("Зона каолинизации ..."), by the stem of its Russian word.
ZONE_WORDS = (
    ("каолин", "kaolinisation", "tan"),
    ("осветл", "bleaching", "lightgrey"),
    ("обесцвеч", "bleaching", "lightgrey"),
    ("окисл", "oxidation", "peru"),
    ("ожелезн", "iron staining", "sandybrown"),
    ("дробл", "crushing", "dimgray"),
    ("тектон", "tectonic", "dimgray"),
    ("разлом", "fault", "dimgray"),
    ("окварц", "silicification", "slateblue"),
    ("сульфид", "sulphide", "goldenrod"),
    ("пирит", "pyrite", "goldenrod"),
    ("хлорит", "chloritisation", "darkseagreen"),
    ("альбит", "albitisation", "lightsteelblue"),
    ("серицит", "sericitisation", "plum"),
    ("березит", "beresite", "thistle"),
)
HOUSE_ZONE_NAMES = {
    "CRUSH": ("crush zone", "dimgray"),
    "QV": ("quartz vein", "deepskyblue"),
    "VEIN": ("quartz vein", "deepskyblue"),
}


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


def _table(folder: Path, trench: str, name: str) -> pd.DataFrame:
    path = folder / "csv" / f"{trench}_{name}.csv"
    if not path.is_file():
        return pd.DataFrame()
    return pd.read_csv(path, encoding="utf-8-sig")


def read_trench_logs(root) -> list[TrenchLog]:
    """Every trench under ``root`` that has a collar table, sorted by trench id."""

    logs = []
    for collar_path in sorted(Path(root).glob("*/csv/*_COLLAR.csv")):
        trench = collar_path.name.removesuffix("_COLLAR.csv")
        folder = collar_path.parent.parent
        collar = pd.read_csv(collar_path, encoding="utf-8-sig").iloc[0]
        structures = _table(folder, trench, "STRUCT")
        for column in ("AZ", "DIP", "AT"):
            if column in structures:
                structures[column] = pd.to_numeric(structures[column], errors="coerce")
        zones = _table(folder, trench, "ZONE")
        for column in ("FROM", "TO"):
            if column in zones:
                zones[column] = pd.to_numeric(zones[column], errors="coerce")
        logs.append(
            TrenchLog(
                trench_id=trench,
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


def trench_zones(tables: tuple[Path, ...], tid: str):
    """Logged zones of a trench as (from, to, name, colour), from house-layout or staged interval
    tables, and the files they came from."""

    import io
    import zipfile

    zones, sources = [], []
    for root in tables:
        for path in Path(root).rglob(f"{tid}_ZONE.csv"):
            table = pd.read_csv(path, encoding="utf-8-sig")
            for r in table.to_dict("records"):
                if str(r["ZONE"]) in HOUSE_ZONE_NAMES:
                    name, colour = HOUSE_ZONE_NAMES[str(r["ZONE"])]
                    zones.append((_number(r["FROM"]), _number(r["TO"]), name, colour))
            sources.append(path)
        if zones:
            continue
        folders = [p for p in Path(root).rglob("*") if p.is_dir() and trench_id(p.name) == tid]
        for folder in folders:
            for path in sorted(folder.rglob("*")):
                found = []
                if path.suffix.lower() == ".zip":
                    with zipfile.ZipFile(path) as archive:
                        found = [
                            pd.read_csv(io.BytesIO(archive.read(n)), encoding="utf-8-sig")
                            for n in archive.namelist()
                            if Path(n).name.upper() == "DESCRIPTION_RU_MN.CSV"
                        ]
                elif path.name.upper() == "DESCRIPTION_RU_MN.CSV":
                    found = [pd.read_csv(path, encoding="utf-8-sig")]
                for table in found:
                    for r in table.to_dict("records"):
                        head = re.match(r"\s*зона\s+(\w+)", str(r["DESCRIPTION_RU"]).lower())
                        if head:
                            name, colour = next(
                                (
                                    (n, c)
                                    for stem, n, c in ZONE_WORDS
                                    if head.group(1).startswith(stem)
                                ),
                                (head.group(1), "khaki"),
                            )
                            zones.append((_number(r["FROM_M"]), _number(r["TO_M"]), name, colour))
                    sources.append(path)
                if zones:
                    break
            if zones:
                break
    return sorted(set(zones)), list(dict.fromkeys(sources))


def trench_dimensions(tables: tuple[Path, ...], tid: str) -> dict | None:
    """The mean width and depth a trench's drawing states in its header (``WIDTH_HEADER`` and
    ``DEPTH_HEADER`` of its house-layout ``<tid>_COLLAR.csv``, in metres), each ``None`` where
    the header states none, with the table they came from; ``None`` where no table of it holds
    either."""

    for root in tables:
        for path in sorted(Path(root).rglob(f"{tid}_COLLAR.csv")):
            row = pd.read_csv(path, encoding="utf-8-sig").iloc[0]
            found = {
                key: value if math.isfinite(value) and value > 0 else None
                for key, value in (
                    ("width_m", _number(row.get("WIDTH_HEADER"))),
                    ("depth_m", _number(row.get("DEPTH_HEADER"))),
                )
            }
            if any(value is not None for value in found.values()):
                return {**found, "table": path}
    return None


def endpoint_trenches(path) -> list[dict]:
    """Trenches of an end-point table, one straight line from start to end per row.

    The columns are found by their names (:data:`TRENCH_COLUMNS`, the owner's Mongolian headers
    or English ones), the name and end points otherwise by position. Each trench has its ``id``
    (:func:`trench_id`), the table's ``name``, its ``geometry`` and the tabled ``length`` and
    grid ``azimuth``, or the line's own where the table has no such column or leaves it blank.
    """

    from shapely.geometry import LineString

    table = pd.read_csv(path, encoding="utf-8-sig")
    headers = {str(c).strip().lower(): c for c in table.columns}
    columns = {}
    for position, (key, names) in enumerate(TRENCH_COLUMNS.items()):
        found = next((headers[n] for n in names if n in headers), None)
        if found is None and key not in {"length_m", "azimuth_deg"}:
            found = table.columns[position]
        columns[key] = found
    trenches = []
    for row in table.to_dict("records"):
        start = (float(row[columns["start_e"]]), float(row[columns["start_n"]]))
        end = (float(row[columns["end_e"]]), float(row[columns["end_n"]]))
        geometry = LineString([start, end])
        length = _number(row.get(columns["length_m"]))
        azimuth = _number(row.get(columns["azimuth_deg"]))
        trenches.append(
            {
                "id": trench_id(row[columns["name"]]),
                "name": str(row[columns["name"]]),
                "geometry": geometry,
                "length": length if np.isfinite(length) else geometry.length,
                "azimuth": azimuth
                if np.isfinite(azimuth)
                else math.degrees(math.atan2(end[0] - start[0], end[1] - start[1])) % 360,
            }
        )
    return trenches


def _number(value) -> float:
    value = pd.to_numeric(value, errors="coerce")
    return float(value) if pd.notna(value) else math.nan
