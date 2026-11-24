"""Faults, contacts and dykes around a drill area, as each independent survey sees them.

Every source sees structure differently and none of them alone is a fault. The magnetic field
shows edges: the tilt derivative crosses zero over the edge of a magnetised body, and Euler depth
solutions with a structural index of 1 sit on thin dykes or sill edges, 0 on contacts. The
terrain shows straight breaks in its relief, which may as well be a road. ASTER lineaments are
hypotheses from imagery, the geological maps hold the traces a geologist drew, trench walls
hold measured attitudes and drill core holds crushed and brecciated intervals.

A piece of one source's line runs beside another source where that source draws a line within
``distance_m`` of it running within ``azimuth_tolerance_deg`` of its strike. Lines are compared in
straight pieces of ``piece_m``, so a long curving magnetic edge runs beside the other line only
where it does. Being beside another source's line is not corroboration by itself: a dense source
(a terrain lineament draft has a line every few hundred metres) lies beside half of any other
line by chance. So each pair of sources is given its chance rate (:func:`chance_rates`): the
share of the first source's length beside the second when the first is moved by random shifts
around the frame, and the excess of the real share over it. Each source is kept as it was drawn.
"""

from __future__ import annotations

import io
import math
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.trench_tables import trench_id

__all__ = [
    "LOGGED_STRUCTURE",
    "StructureMap",
    "chance_rates",
    "corroborate",
    "logged_structure",
    "magnetic_tilt_grid",
    "pieces",
    "tilt_zero_lines",
    "trench_attitudes",
]

#: Words a drill log uses for a crushed, cataclastic, brecciated or faulted interval (Russian
#: 1980s logs, English and Mongolian), not for ordinary fracturing, which nearly every interval
#: of an altered granitoid names.
LOGGED_STRUCTURE = re.compile(
    r"зон\w* дробл|дроблен|катакла|брекчи|разлом|тектонич|милонит|"
    r"fault|breccia|crush|cataclas|mylonit|shear zone|хагарал|бутрал",
    re.IGNORECASE,
)


@dataclass
class StructureMap:
    """The structural evidence drawn on one sheet, each table in the area's projected CRS.

    ``lines`` holds every line with its ``source`` and ``kind``; ``pieces`` the straight pieces
    of those lines with their strike and the other sources whose lines run beside them
    (``corroborated_by``, empty where none does); ``chance`` the share of each source's length
    beside each other source with its chance rate and their ratio (:func:`chance_rates`).
    ``euler`` holds the magnetic depth solutions, ``attitudes`` the trench measurements placed along their trench and ``logged`` the drill-logged
    intervals of crushed or faulted rock placed on their hole. ``tilt`` is the tilt-derivative
    window drawn under them, with its ``(west, east, south, north)`` extent.
    """

    lines: pd.DataFrame = field(default_factory=pd.DataFrame)
    pieces: pd.DataFrame = field(default_factory=pd.DataFrame)
    chance: pd.DataFrame = field(default_factory=pd.DataFrame)
    euler: pd.DataFrame = field(default_factory=pd.DataFrame)
    attitudes: pd.DataFrame = field(default_factory=pd.DataFrame)
    logged: pd.DataFrame = field(default_factory=pd.DataFrame)
    tilt: tuple[np.ndarray, tuple[float, float, float, float]] | None = None
    notes: list[str] = field(default_factory=list)


def strike(x0: float, y0: float, x1: float, y1: float) -> float:
    """The grid strike of a straight piece, 0-180 degrees."""

    return math.degrees(math.atan2(x1 - x0, y1 - y0)) % 180.0


def pieces(lines: pd.DataFrame, piece_m: float) -> pd.DataFrame:
    """Each line cut into straight pieces about ``piece_m`` long, with their strike."""

    from shapely.geometry import LineString

    rows = []
    for index, row in lines.iterrows():
        geometry = row["geometry"]
        for part in getattr(geometry, "geoms", [geometry]):
            if part.length <= 0:
                continue
            count = max(1, int(round(part.length / piece_m)))
            marks = np.linspace(0.0, part.length, count + 1)
            for a, b in zip(marks[:-1], marks[1:], strict=True):
                start, end = part.interpolate(a), part.interpolate(b)
                rows.append(
                    {
                        "line": index,
                        "source": row["source"],
                        "geometry": LineString([(start.x, start.y), (end.x, end.y)]),
                        "strike_deg": strike(start.x, start.y, end.x, end.y),
                        "length_m": float(b - a),
                    }
                )
    return pd.DataFrame(rows, columns=["line", "source", "geometry", "strike_deg", "length_m"])


def corroborate(
    table: pd.DataFrame, *, distance_m: float, azimuth_tolerance_deg: float
) -> pd.DataFrame:
    """``table`` (from :func:`pieces`) with ``corroborated_by``: the other sources with a piece
    within ``distance_m`` whose strike differs by at most ``azimuth_tolerance_deg``."""

    from shapely.strtree import STRtree

    if table.empty:
        return table.assign(corroborated_by=pd.Series(dtype=str))
    geometries = list(table.geometry)
    tree = STRtree(geometries)
    sources = table.source.to_numpy()
    strikes = table.strike_deg.to_numpy(float)
    found = []
    for index, geometry in enumerate(geometries):
        near = tree.query(geometry, predicate="dwithin", distance=distance_m)
        others = set()
        for other in near:
            if sources[other] == sources[index]:
                continue
            difference = abs(strikes[other] - strikes[index]) % 180.0
            if min(difference, 180.0 - difference) <= azimuth_tolerance_deg:
                others.add(str(sources[other]))
        found.append(", ".join(sorted(others)))
    return table.assign(corroborated_by=found)


#: The columns of :func:`chance_rates`.
CHANCE_COLUMNS = ("source", "beside", "length_m", "share", "chance", "excess", "p_value", "shifts")


def _beside(table: pd.DataFrame, others: pd.DataFrame, distance_m: float, tolerance: float):
    """Whether each piece of ``table`` has a piece of ``others`` within ``distance_m`` running
    within ``tolerance`` degrees of its strike."""

    from shapely.strtree import STRtree

    found = np.zeros(len(table), dtype=bool)
    if table.empty or others.empty:
        return found
    tree = STRtree(list(others.geometry))
    mine, theirs = tree.query(list(table.geometry), predicate="dwithin", distance=distance_m)
    difference = (
        np.abs(table.strike_deg.to_numpy(float)[mine] - others.strike_deg.to_numpy(float)[theirs])
        % 180.0
    )
    close = np.minimum(difference, 180.0 - difference) <= tolerance
    found[mine[close]] = True
    return found


def chance_rates(
    pieces: pd.DataFrame,
    frame: tuple[float, float, float, float],
    *,
    distance_m: float,
    azimuth_tolerance_deg: float,
    shifts: int = 99,
    seed: int = 0,
) -> pd.DataFrame:
    """For each ordered pair of sources, the share of the first's length beside the second's
    lines (``share``), its chance rate (``chance``: the mean share over ``shifts`` random
    shifts of the first source's pieces together around ``frame``, (west, east, south, north),
    read as a torus, each piece wrapped by its midpoint), their ratio (``excess``, none where
    chance gives nothing) and the share of shifts at least as large as the real one, the real
    one counted among them (``p_value``).

    A shift keeps each source's orientations, lengths and clustering and loses only their
    alignment with the other source (a toroidal shift test, Upton and Fingleton 1985), so an
    excess near one says the two sources lie beside each other no more than their densities
    make them, whatever the label beside would suggest. The shares, real and shifted, are of the
    length whose midpoint lies on ground the second source covers (the hull of its lines,
    widened by ``distance_m``): a magnetic edge exists only over the survey, and a piece moved
    off it could never lie beside one, which would lower the chance and raise the excess for
    nothing. Pieces outside the frame are left out.
    """

    import shapely

    rows = []
    if pieces.empty:
        return pd.DataFrame(rows, columns=list(CHANCE_COLUMNS))
    west, east, south, north = frame
    width, height = east - west, north - south
    centres = shapely.get_coordinates(shapely.centroid(np.asarray(list(pieces.geometry))))
    inside = (
        (centres[:, 0] >= west) & (centres[:, 0] < east)
        & (centres[:, 1] >= south) & (centres[:, 1] < north)
    )  # fmt: skip
    pieces = pieces[inside].reset_index(drop=True)
    centres = centres[inside]
    offsets = np.random.default_rng(seed).random((int(shifts), 2)) * np.array([width, height])
    sources = sorted(set(pieces.source))
    for source in sources:
        chosen = (pieces.source == source).to_numpy()
        mine = pieces[chosen].reset_index(drop=True)
        where = centres[chosen]
        # Every piece is a straight two-point line (``pieces``), moved whole by its midpoint.
        coordinates = shapely.get_coordinates(np.asarray(list(mine.geometry)))
        owner = np.repeat(np.arange(len(mine)), 2)
        length = mine.length_m.to_numpy(float)
        others = {other: pieces[pieces.source == other] for other in sources if other != source}
        covers = {
            other: shapely.buffer(
                shapely.convex_hull(shapely.union_all(np.asarray(list(theirs.geometry)))),
                distance_m,
            )
            for other, theirs in others.items()
        }
        null = {other: [] for other in others}
        for dx, dy in offsets:
            moved = np.column_stack(
                [
                    (where[:, 0] - west + dx) % width + west - where[:, 0],
                    (where[:, 1] - south + dy) % height + south - where[:, 1],
                ]
            )
            shifted = mine.assign(
                geometry=shapely.linestrings(coordinates + moved[owner], indices=owner)
            )
            middles = where + moved
            for other, theirs in others.items():
                kept = shapely.contains_xy(covers[other], middles[:, 0], middles[:, 1])
                if kept.any():
                    beside = _beside(shifted, theirs, distance_m, azimuth_tolerance_deg)
                    null[other].append(float(length[beside & kept].sum() / length[kept].sum()))
        for other, theirs in others.items():
            kept = shapely.contains_xy(covers[other], where[:, 0], where[:, 1])
            if not kept.any() or not null[other]:
                continue
            beside = _beside(mine, theirs, distance_m, azimuth_tolerance_deg)
            share = float(length[beside & kept].sum() / length[kept].sum())
            drawn = np.asarray(null[other])
            chance = float(drawn.mean())
            rows.append(
                {
                    "source": source,
                    "beside": other,
                    "length_m": float(length[kept].sum()),
                    "share": share,
                    "chance": chance,
                    "excess": share / chance if chance > 0 else float("nan"),
                    "p_value": (1 + int((drawn >= share).sum())) / (1 + len(drawn)),
                    "shifts": len(drawn),
                }
            )
    return pd.DataFrame(rows, columns=list(CHANCE_COLUMNS))


def magnetic_tilt_grid(folder: Path) -> Path | None:
    """The tilt-derivative grid a ``magnetics.process`` run wrote in its scientific ``folder``:
    the merged field's where it made one, else the walking blocks'."""

    folder = Path(folder)
    grids = sorted(folder.glob("*Magnetic_Merged_tilt_derivative_v01.tif")) or sorted(
        folder.glob("*Ground_Magnetic_tilt_derivative_v01.tif")
    )
    return grids[0] if grids else None


def tilt_zero_lines(path: Path, frame, *, minimum_length_m: float):
    """The tilt derivative over ``frame`` (west, east, south, north) and its zero lines.

    Returns the grid north row first with its extent, and the zero contours at least
    ``minimum_length_m`` long as shapely lines; ``(None, [])`` where the grid does not reach the
    frame.
    """

    import contourpy
    import rasterio
    import rasterio.windows
    from shapely.geometry import LineString

    west, east, south, north = frame
    with rasterio.open(path) as source:
        window = rasterio.windows.from_bounds(west, south, east, north, transform=source.transform)
        window = window.round_offsets().round_lengths()
        values = source.read(1, window=window, masked=True, boundless=True).astype(float)
        transform = source.window_transform(window)
    grid = np.asarray(values.filled(np.nan), float)
    if not np.isfinite(grid).any():
        return None, []
    rows, columns = grid.shape
    x = transform.c + transform.a * (np.arange(columns) + 0.5)
    y = transform.f + transform.e * (np.arange(rows) + 0.5)
    generator = contourpy.contour_generator(x, y, np.ma.masked_invalid(grid))
    lines = [
        LineString(line)
        for line in generator.lines(0.0)
        if len(line) > 1 and LineString(line).length >= minimum_length_m
    ]
    extent = (
        float(transform.c),
        float(transform.c + transform.a * columns),
        float(transform.f + transform.e * rows),
        float(transform.f),
    )
    return (grid, extent), lines


def trench_attitudes(tables: Sequence[Path], trench: str) -> tuple[pd.DataFrame, list[Path]]:
    """A trench's measured attitudes (chainage, dip direction, dip) and the files they came from.

    Two layouts are read: the house interval tables (``<trench>_STRUCT.csv``: ``AT``, ``AZ``,
    ``DIP``) and a digitisation package (``STRUCT.csv`` in the trench's folder or archive:
    ``AT_M``, ``AZIMUTH_DEG``, ``DIP_DEG``).
    """

    frames, sources = [], []

    def take(table: pd.DataFrame, source: Path) -> None:
        names = {str(c).strip().upper(): c for c in table.columns}
        at = names.get("AT") or names.get("AT_M")
        azimuth = names.get("AZ") or names.get("AZIMUTH_DEG")
        dip = names.get("DIP") or names.get("DIP_DEG")
        if at is None or azimuth is None or dip is None:
            return
        frames.append(
            pd.DataFrame(
                {
                    "at_m": pd.to_numeric(table[at], errors="coerce"),
                    "dip_direction_deg": pd.to_numeric(table[azimuth], errors="coerce"),
                    "dip_deg": pd.to_numeric(table[dip], errors="coerce"),
                }
            ).dropna()
        )
        sources.append(source)

    for root in tables:
        for path in Path(root).rglob(f"{trench}_STRUCT.csv"):
            take(pd.read_csv(path, encoding="utf-8-sig"), path)
        if frames:
            continue
        folders = [p for p in Path(root).rglob("*") if p.is_dir() and trench_id(p.name) == trench]
        for folder in folders:
            for path in sorted(folder.rglob("*")):
                if path.suffix.lower() == ".zip":
                    with zipfile.ZipFile(path) as archive:
                        for name in archive.namelist():
                            if Path(name).name.upper() == "STRUCT.CSV":
                                table = pd.read_csv(
                                    io.BytesIO(archive.read(name)), encoding="utf-8-sig"
                                )
                                take(table, path)
                elif path.name.upper() == "STRUCT.CSV":
                    take(pd.read_csv(path, encoding="utf-8-sig"), path)
    if not frames:
        return pd.DataFrame(columns=["at_m", "dip_direction_deg", "dip_deg"]), []
    table = pd.concat(frames, ignore_index=True).drop_duplicates()
    return table.sort_values("at_m", ignore_index=True), list(dict.fromkeys(sources))


def logged_structure(logged: pd.DataFrame, holes: Sequence[dict]) -> pd.DataFrame:
    """Each logged interval of crushed, brecciated or faulted rock, at its middle on its hole."""

    columns = ["hole_id", "from_m", "to_m", "easting", "northing", "text"]
    if logged.empty or "text" not in logged:
        return pd.DataFrame(columns=columns)
    paths = {str(h["hole_id"]): h for h in holes}
    rows = []
    for row in logged.to_dict("records"):
        hole = paths.get(str(row["hole_id"]))
        if hole is None or not LOGGED_STRUCTURE.search(str(row.get("text", ""))):
            continue
        middle = (float(row["from_m"]) + float(row["to_m"])) / 2
        k = int(np.argmin(np.abs(np.asarray(hole["md"], float) - middle)))
        rows.append(
            {
                "hole_id": str(row["hole_id"]),
                "from_m": float(row["from_m"]),
                "to_m": float(row["to_m"]),
                "easting": float(hole["te"][k]),
                "northing": float(hole["tn"][k]),
                "text": str(row["text"]),
            }
        )
    return pd.DataFrame(rows, columns=columns)
