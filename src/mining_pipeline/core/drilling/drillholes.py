"""Drill holes in three dimensions: one segment per sampled interval, carrying its grades.

A collar table and an interval table are two-dimensional facts about a one-dimensional line
through the ground. Turning them into geometry needs the hole's path, and that is where the
quiet errors live:

* **A hole with no located collar cannot be placed at all.** The F-3694 register has 34 holes
  with assays and 33 located collars, and the temptation is to drop the difference. A dropped
  hole is assay data silently deleted, so unplaced intervals come back as their own table
  rather than being filtered away.
* **No survey record is not the same as vertical.** These 1981-83 holes have no downhole
  survey, so vertical is the only defensible assumption - but it is an assumption, and every
  geometry this module returns names the basis it was built on. A hole assumed vertical that
  was actually drilled at 60 degrees puts its 200 m intersection 100 m from where this says.
* **An interval is a length, not a point.** Plotting a sample at its midpoint loses the
  thickness that makes it economic. Each interval is a segment from its own top to its own
  bottom, so a 1.5 m sample and a 12 m sample do not look alike.

The reporting unit for "what metal was found at what depth" is an intercept: a contiguous run
of intervals above a cut-off, with its length-weighted grade. That is what a geologist quotes
and what a single peak sample cannot substitute for.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import numpy as np

__all__ = [
    "Intercept",
    "MetalSummary",
    "TraceBasis",
    "composites",
    "downhole_position",
    "intercepts",
    "interval_traces",
    "metal_summary",
    "unambiguous_collars",
]

#: What was assumed about the hole path, carried on every geometry this module writes.
VERTICAL_BASIS = "vertical: no downhole survey record in the source register"
SURVEYED_BASIS = "desurveyed from the register's own dip and azimuth"


@dataclass(frozen=True)
class TraceBasis:
    """How the geometry was built, and what it cost."""

    path_basis: str
    collar_elevation_basis: str = ""
    placed_holes: int = 0
    placed_intervals: int = 0
    unplaced_holes: tuple[str, ...] = ()
    unplaced_intervals: int = 0
    ambiguous_holes: tuple[str, ...] = ()
    dropped_intervals: int = 0
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Intercept:
    """A contiguous run above a cut-off, with the grade a geologist would quote."""

    hole_id: str
    element: str
    unit: str
    from_m: float
    to_m: float
    length_m: float
    grade: float
    cutoff: float
    max_grade: float
    samples: int
    internal_waste_m: float = 0.0
    basis: str = "length-weighted mean over a contiguous run at or above the cut-off"

    @property
    def grade_thickness(self) -> float:
        """Grade times length - the usual way two intercepts of different length compare."""

        return float(self.grade * self.length_m)


def _number(value: Any) -> float:
    """A register cell as a float, or NaN. OCR of a 1983 passport does not always give one."""

    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def downhole_position(
    easting: float,
    northing: float,
    collar_elevation: float,
    depth: float,
    *,
    dip_deg: float = 90.0,
    azimuth_deg: float = 0.0,
) -> tuple[float, float, float]:
    """Where a point ``depth`` metres down a straight hole sits.

    ``dip_deg`` is measured downwards from horizontal, so 90 is vertical - the convention the
    register would use if it recorded one. ``azimuth_deg`` is a compass bearing.
    """
    from mining_pipeline.core.drilling.planning import directions

    east, north, up = float(depth) * directions(float(azimuth_deg), abs(float(dip_deg)))
    return (
        float(easting) + float(east),
        float(northing) + float(north),
        float(collar_elevation) + float(up),
    )


def interval_traces(
    collars,
    intervals,
    *,
    epsg: int,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
    easting_column: str = "easting",
    northing_column: str = "northing",
    elevation_column: str = "elevation_m",
    dip_column: str | None = None,
    azimuth_column: str | None = None,
    collar_elevation_basis: str = "",
):
    """3-D segments, one per interval, with every column the interval table carried.

    Returns ``(traces, unplaced, basis)``: a GeoDataFrame of ``LineString Z``; the intervals
    whose hole has no located collar, as a plain frame so nothing is lost; and the
    :class:`TraceBasis` naming what the geometry assumed.
    """

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString

    collar_frame = pd.DataFrame(collars)
    interval_frame = pd.DataFrame(intervals).copy()
    for column in (hole_column, from_column, to_column):
        if column not in interval_frame.columns:
            raise ValueError(f"the interval table has no {column!r} column")
    for column in (hole_column, easting_column, northing_column, elevation_column):
        if column not in collar_frame.columns:
            raise ValueError(f"the collar table has no {column!r} column")

    supported = unambiguous_collars(collar_frame, hole_column=hole_column)
    ambiguous = tuple(sorted(set(collar_frame[hole_column]) - set(supported[hole_column])))
    located = supported.dropna(subset=[easting_column, northing_column, elevation_column])
    index = located.set_index(hole_column)

    surveyed = dip_column is not None and dip_column in located.columns
    known = interval_frame[hole_column].isin(index.index)
    unplaced = interval_frame[~known]
    placed = interval_frame[known].copy()

    depths = placed[[from_column, to_column]].apply(pd.to_numeric, errors="coerce")
    start, end = depths[from_column].to_numpy(float), depths[to_column].to_numpy(float)
    usable = np.isfinite(start) & np.isfinite(end) & (start >= 0) & (end > start)
    dropped = int((~usable).sum())
    placed = placed[usable]
    depths = depths[usable]

    rows = []
    geometries = []
    for (_, interval), (_, depth) in zip(placed.iterrows(), depths.iterrows(), strict=True):
        collar = index.loc[interval[hole_column]]
        dip = float(collar[dip_column]) if surveyed else 90.0
        azimuth = (
            float(collar[azimuth_column])
            if surveyed and azimuth_column is not None and azimuth_column in located.columns
            else 0.0
        )
        start = downhole_position(
            float(collar[easting_column]),
            float(collar[northing_column]),
            float(collar[elevation_column]),
            float(depth[from_column]),
            dip_deg=dip,
            azimuth_deg=azimuth,
        )
        end = downhole_position(
            float(collar[easting_column]),
            float(collar[northing_column]),
            float(collar[elevation_column]),
            float(depth[to_column]),
            dip_deg=dip,
            azimuth_deg=azimuth,
        )
        record = interval.to_dict()
        record["collar_easting_m"] = float(collar[easting_column])
        record["collar_northing_m"] = float(collar[northing_column])
        record["collar_elevation_m"] = float(collar[elevation_column])
        record["interval_from_easting_m"] = start[0]
        record["interval_from_northing_m"] = start[1]
        record["interval_to_easting_m"] = end[0]
        record["interval_to_northing_m"] = end[1]
        record["elevation_from_m"] = start[2]
        record["elevation_to_m"] = end[2]
        record["interval_length_m"] = float(depth[to_column] - depth[from_column])
        record["path_basis"] = SURVEYED_BASIS if surveyed else VERTICAL_BASIS
        rows.append(record)
        geometries.append(LineString([start, end]))

    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry=geometries, crs=f"EPSG:{epsg}"
    )
    notes = []
    if dropped:
        notes.append(
            f"{dropped} interval(s) had no usable from/to depth and carry no geometry; they "
            "remain in the source table"
        )
    if len(unplaced):
        notes.append(
            f"{unplaced[hole_column].nunique()} hole(s) have intervals but no unique supported collar, "
            "so their assays cannot be placed in space - they are returned, not discarded"
        )
    basis = TraceBasis(
        path_basis=SURVEYED_BASIS if surveyed else VERTICAL_BASIS,
        collar_elevation_basis=collar_elevation_basis,
        placed_holes=int(placed[hole_column].nunique()),
        placed_intervals=int(len(placed)),
        unplaced_holes=tuple(sorted(unplaced[hole_column].dropna().astype(str).unique())),
        unplaced_intervals=int(len(unplaced)),
        ambiguous_holes=ambiguous,
        dropped_intervals=dropped,
        notes=tuple(notes),
    )
    return traces, unplaced, basis


def unambiguous_collars(collars, *, hole_column: str = "hole_id"):
    """Withhold placement when a hole has more than one candidate collar position."""
    import pandas as pd

    frame = pd.DataFrame(collars)
    ambiguous = frame[hole_column].duplicated(keep=False)
    if "position_status" in frame:
        ambiguous |= frame.position_status.eq("conflicting_positions")
    return frame.loc[~ambiguous].copy()


def intercepts(
    intervals,
    *,
    element: str,
    unit: str,
    cutoff: float,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
    min_length_m: float = 0.0,
    max_internal_waste_m: float = 0.0,
    issues: list[dict[str, Any]] | None = None,
) -> list[Intercept]:
    """Contiguous runs at or above ``cutoff``, length-weighted.

    ``max_internal_waste_m`` allows a run to carry that much continuous below-cut-off material
    without being split, which is how a real intersection is reported - but the waste is
    counted and returned, because an intercept quoted without it overstates continuity.
    Intervals with no analysis are never treated as below cut-off: a hole that was not assayed
    is not a hole that came back barren, and bridging across one would invent continuity.
    """

    import pandas as pd

    frame = _checked_intervals(intervals, hole_column, from_column, to_column)
    if element not in frame.columns:
        raise ValueError(f"the interval table has no {element!r} column")
    diagnostics = _interval_issues(frame, hole_column, from_column, to_column)
    if issues is not None:
        issues.extend(diagnostics)
    elif diagnostics:
        import logging

        logging.getLogger(__name__).warning(
            "%d invalid or overlapping intervals withheld from %s intercepts",
            len(diagnostics),
            element,
        )
    found: list[Intercept] = []
    for hole, block in frame.groupby(hole_column, sort=True):
        ordered = block.sort_values("_from_depth", kind="stable")
        depths_from = pd.to_numeric(ordered[from_column], errors="coerce").to_numpy(float)
        depths_to = pd.to_numeric(ordered[to_column], errors="coerce").to_numpy(float)
        values = pd.to_numeric(ordered[element], errors="coerce").to_numpy(float)

        close = partial(
            _close,
            hole,
            element,
            unit,
            cutoff,
            depths_from=depths_from,
            depths_to=depths_to,
            values=values,
            min_length_m=min_length_m,
        )
        run: list[int] = []
        waste: list[int] = []
        bridged: list[int] = []
        previous_end = None
        for position in range(len(ordered)):
            usable = ordered.iloc[position]["interval_status"] == "valid"
            gap = previous_end is not None and depths_from[position] != previous_end
            if not usable or gap:
                found.append(close(run, bridged))
                run, waste, bridged = [], [], []
            previous_end = depths_to[position] if usable else None
            if not usable:
                continue
            if np.isfinite(values[position]) and values[position] >= float(cutoff):
                # Below-cut-off material that a later ore sample bridges over is part of the
                # run's length and has to stay counted, or the intercept quotes a continuity
                # it does not have.
                run.extend(waste)
                bridged.extend(waste)
                waste = []
                run.append(position)
                continue
            if not run:
                continue
            # Not analysed is not barren; it ends the run rather than bridging it.
            if not np.isfinite(values[position]):
                found.append(close(run, bridged))
                run, waste, bridged = [], [], []
                continue
            waste.append(position)
            spanned = sum(depths_to[index] - depths_from[index] for index in waste)
            if spanned > float(max_internal_waste_m):
                found.append(close(run, bridged))
                run, waste, bridged = [], [], []
        found.append(close(run, bridged))
    return [item for item in found if item is not None]


def composites(
    intervals,
    *,
    columns: Sequence[str],
    length_m: float,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
    minimum_coverage: float = 0.5,
):
    """Fixed-length, length-weighted composites from the collar down, one value per column.

    A composite's value is the length-weighted mean of the analysed material inside it, and its
    ``<column>_coverage`` is the analysed share of its length. Below ``minimum_coverage`` the
    value is left missing: an unanalysed stretch is not averaged in as zero, and a few
    centimetres of sample do not speak for a whole composite. Invalid or overlapping intervals
    are withheld, as for intercepts.
    """

    import pandas as pd

    if not length_m > 0 or not 0 < minimum_coverage <= 1:
        raise ValueError("composite length must be positive and coverage in (0, 1]")
    frame = _checked_intervals(intervals, hole_column, from_column, to_column)
    frame = frame[frame.interval_status.eq("valid")]
    rows = []
    for hole, block in frame.groupby(hole_column, sort=True):
        start_depth = block["_from_depth"].to_numpy(float)
        end_depth = block["_to_depth"].to_numpy(float)
        values = {c: pd.to_numeric(block[c], errors="coerce").to_numpy(float) for c in columns}
        for start in np.arange(0.0, float(end_depth.max()), length_m):
            end = start + length_m
            overlap = np.clip(np.minimum(end_depth, end) - np.maximum(start_depth, start), 0, None)
            if not overlap.any():
                continue
            row: dict[str, Any] = {hole_column: hole, "from_m": start, "to_m": end}
            for column, v in values.items():
                ok = np.isfinite(v) & (overlap > 0)
                covered = float(overlap[ok].sum())
                coverage = covered / length_m
                row[column] = (
                    float((v[ok] * overlap[ok]).sum() / covered)
                    if coverage >= minimum_coverage
                    else float("nan")
                )
                row[f"{column}_coverage"] = coverage
            rows.append(row)
    return pd.DataFrame(rows)


def _checked_intervals(intervals, hole_column, from_column, to_column):
    import pandas as pd

    frame = pd.DataFrame(intervals).copy().reset_index(drop=True)
    depths = frame[[from_column, to_column]].apply(pd.to_numeric, errors="coerce")
    valid = (
        np.isfinite(depths).all(axis=1)
        & depths[from_column].ge(0)
        & depths[to_column].gt(depths[from_column])
    )
    frame["interval_status"] = np.where(valid, "valid", "invalid depth interval")
    identified = frame[hole_column].notna() & frame[hole_column].astype(str).str.strip().ne("")
    frame.loc[~identified, "interval_status"] = "missing hole identity"
    frame["_from_depth"] = depths[from_column]
    frame["_to_depth"] = depths[to_column]
    for _, block in frame[valid & identified].groupby(hole_column, sort=False):
        furthest = -math.inf
        previous = None
        for index in block.sort_values("_from_depth", kind="stable").index:
            start = _number(frame.at[index, "_from_depth"])
            end = _number(frame.at[index, "_to_depth"])
            if start < furthest:
                frame.at[index, "interval_status"] = "overlapping interval"
                frame.at[previous, "interval_status"] = "overlapping interval"
            if end > furthest:
                furthest, previous = end, index
    return frame


def _interval_issues(frame, hole_column, from_column, to_column):
    records = []
    for index, row in frame[frame.interval_status.ne("valid")].iterrows():
        record = {
            "hole_id": str(row[hole_column]),
            "record_index": int(index) + 1,
            "issue": row.interval_status,
            "from_m": float(row._from_depth) if np.isfinite(row._from_depth) else None,
            "to_m": float(row._to_depth) if np.isfinite(row._to_depth) else None,
        }
        for column in ("source_file", "source_record", "sample_id"):
            if column in row:
                record[column] = str(row[column])
        records.append(record)
    return records


def _close(
    hole,
    element: str,
    unit: str,
    cutoff: float,
    run: Sequence[int],
    bridged: Sequence[int],
    depths_from: np.ndarray,
    depths_to: np.ndarray,
    values: np.ndarray,
    min_length_m: float,
):
    """One intercept from a finished run, or None if it is shorter than the reporting floor."""

    if not run:
        return None
    members = sorted(run)
    lengths = np.array([depths_to[index] - depths_from[index] for index in members], dtype=float)
    grades = np.array([values[index] for index in members], dtype=float)
    total = float(lengths.sum())
    if total < float(min_length_m):
        return None
    weighted = float(np.nansum(grades * lengths) / total) if total > 0 else float("nan")
    # Bridged material is already part of the run's length; this is how much of it was
    # below cut-off, so a reader can judge the continuity the intercept claims.
    waste_length = float(sum(depths_to[index] - depths_from[index] for index in bridged))
    return Intercept(
        hole_id=str(hole),
        element=element,
        unit=unit,
        from_m=float(depths_from[members[0]]),
        to_m=float(depths_to[members[-1]]),
        length_m=total,
        grade=weighted,
        cutoff=float(cutoff),
        max_grade=float(np.nanmax(grades)) if len(grades) else float("nan"),
        samples=len(members),
        internal_waste_m=waste_length,
    )


@dataclass(frozen=True)
class MetalSummary:
    """What one element did across a whole campaign, without a single peak standing in for it."""

    element: str
    unit: str
    analysed_intervals: int
    analysed_length_m: float
    holes_analysed: int
    holes_above_cutoff: int
    cutoff: float
    max_grade: float
    max_grade_hole: str = ""
    max_grade_from_m: float = float("nan")
    max_grade_to_m: float = float("nan")
    best_intercept: Intercept | None = None
    intercepts_found: int = 0
    detail: tuple[Intercept, ...] = field(default_factory=tuple)
    interval_issues: tuple[dict[str, Any], ...] = field(default_factory=tuple)


def metal_summary(
    intervals,
    *,
    element: str,
    unit: str,
    cutoff: float,
    hole_column: str = "hole_id",
    from_column: str = "from_m",
    to_column: str = "to_m",
    min_length_m: float = 0.0,
    max_internal_waste_m: float = 0.0,
) -> MetalSummary:
    """One element's story: coverage, the best intercept by grade-thickness, and the peak."""

    import pandas as pd

    frame = _checked_intervals(intervals, hole_column, from_column, to_column)
    values = pd.to_numeric(frame[element], errors="coerce")
    lengths = pd.to_numeric(frame[to_column], errors="coerce") - pd.to_numeric(
        frame[from_column], errors="coerce"
    )
    analysed = np.isfinite(values) & frame.interval_status.eq("valid")
    values = values.where(analysed)
    issues: list[dict[str, Any]] = []
    found = intercepts(
        frame,
        element=element,
        unit=unit,
        cutoff=cutoff,
        hole_column=hole_column,
        from_column=from_column,
        to_column=to_column,
        min_length_m=min_length_m,
        max_internal_waste_m=max_internal_waste_m,
        issues=issues,
    )
    best = max(found, key=lambda item: item.grade_thickness) if found else None
    peak_row = frame.loc[values.idxmax()] if analysed.any() else None
    return MetalSummary(
        element=element,
        unit=unit,
        analysed_intervals=int(analysed.sum()),
        analysed_length_m=float(lengths[analysed].sum()) if analysed.any() else 0.0,
        holes_analysed=int(frame.loc[analysed, hole_column].nunique()),
        holes_above_cutoff=len({item.hole_id for item in found}),
        cutoff=float(cutoff),
        max_grade=float(values.max()) if analysed.any() else float("nan"),
        max_grade_hole=str(peak_row[hole_column]) if peak_row is not None else "",
        max_grade_from_m=_number(peak_row[from_column]) if peak_row is not None else float("nan"),
        max_grade_to_m=_number(peak_row[to_column]) if peak_row is not None else float("nan"),
        best_intercept=best,
        intercepts_found=len(found),
        detail=tuple(sorted(found, key=lambda item: -item.grade_thickness)),
        interval_issues=tuple(issues),
    )
