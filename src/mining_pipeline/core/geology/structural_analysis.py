"""The structural analysis of a licence and of each of its detail areas.

The poles of each measured structure type are first named by their form
(``orientation_statistics.shape``): a cluster, a girdle, not distinguishable from uniform
(Bingham's test), or too few to tell. Only a cluster has a Fisher mean, with its concentration
and cone of confidence; every form keeps the eigenvectors of its orientation tensor, which
describe a girdle where a mean would sit between its arms. Where a type has enough poles
(``set_minimum``), they are separated into sets by k-means for axes, kept only where their
silhouette shows real structure. The poles' density on the lower-hemisphere net is counted by
Kamb's method.

The poles of bedding, and apart those of foliation, give the fold axis of their pi-girdle with
its resampled uncertainty; the two are not fitted together, because foliation need not be
parallel to bedding. An axis is undetermined where the poles cluster or its cone is too wide
(``orientation_statistics.fold_axis_doubt``). The licence's axis joins its areas into one
domain, which holds only where the fold is cylindrical across them (Ramsay and Huber 1987, The
Techniques of Modern Structural Geology, volume 2): it is determined only where the poles of
every area holding enough of them girdle about a determined axis of their own and those axes
agree within their cones.

Strikes are counted in rose diagrams: of the measured planes of each type, one per measurement,
and of the mapped traces and lineaments, by length in straight pieces. Where the declared line
sets cross, the crossings are counted per pair of sets and in a density raster; the segments of
an unreviewed lineament draft are never counted crossing each other, since one edge-detection
pass breaks one relief edge into many crossing segments. Along each mapped fault every piece is
compared with the fault's own trend: a piece turned clockwise of it would open under dextral slip
and one turned anticlockwise under sinistral slip, so a bend is a candidate dilational site under
one sense of slip, which the map does not record. The statistics are those of
``orientation_statistics``; every parameter is declared in :class:`AnalysisSettings` and recorded
with the results. Nothing here enters deposit scoring.

Lines come as one table of line sets (``source``): the mapped traces of each type as
``mapped <type>``, the terrain run's lineaments a geologist accepted as ``accepted lineament``,
those not yet reviewed as ``terrain lineament`` and the zero lines of a magnetic run's tilt
derivative as ``magnetic edge``, the names the drill package's structure sheet gives them
(``core.drilling.package_scene.STRUCTURE_SOURCES``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.geology import orientation_statistics as stats
from mining_pipeline.core.geology.structures import FABRIC_TYPES, TYPES

__all__ = [
    "ACCEPTED_LINEAMENT",
    "DRAFT_SETS",
    "LICENCE",
    "AnalysisSettings",
    "StructuralAnalysis",
    "analyse",
    "line_sets",
]

#: The name the whole licence's statistics are given beside its detail areas.
LICENCE = "Licence"
TERRAIN_LINEAMENT = "terrain lineament"
ACCEPTED_LINEAMENT = "accepted lineament"
MAGNETIC_EDGE = "magnetic edge"
#: Line sets drawn by a machine and not reviewed, whose lines are never counted crossing each
#: other.
DRAFT_SETS = frozenset({TERRAIN_LINEAMENT})


class AnalysisSettings(BaseModel):
    """The declared parameters of the analysis, each recorded with its results."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Kamb's counting cone: a uniform distribution reads this many standard deviations.
    kamb_sigma: float = Field(default=3.0, gt=0.0)
    #: Poles needed before their density is contoured: Kamb's cone widens as the count falls
    #: (75 degrees for three poles), until one pole colours half the net.
    kamb_minimum: int = Field(default=10, ge=3)
    stereonet_nodes: int = Field(default=61, ge=21, le=201)
    #: Poles needed before a fold axis is fitted to a girdle.
    fold_axis_minimum: int = Field(default=5, ge=3)
    bootstrap_samples: int = Field(default=1000, ge=0)
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    seed: int = Field(default=0, ge=0)
    #: The widest cone of a determined fold axis (``orientation_statistics.AXIS_CONE_LIMIT_DEG``).
    axis_cone_limit_deg: float = Field(default=stats.AXIS_CONE_LIMIT_DEG, gt=0.0, le=90.0)
    #: Bingham's test rejects uniform poles below this chance.
    uniformity_p: float = Field(default=0.05, gt=0.0, lt=0.5)
    #: Poles needed before their form (cluster or girdle) is named and a cluster given a mean.
    form_minimum: int = Field(default=5, ge=3)
    #: Poles of one type needed before they are separated into sets, the most sets sought, the
    #: fewest poles a set may hold and the mean silhouette the sets must reach.
    set_minimum: int = Field(default=20, ge=6)
    most_sets: int = Field(default=4, ge=2)
    set_smallest: int = Field(default=5, ge=3)
    set_silhouette: float = Field(default=0.5, gt=0.0, lt=1.0)
    rose_bin_deg: float = Field(default=10.0, gt=0.0, le=45.0)
    #: Lines are measured in straight pieces about this long, for the roses and the bends.
    piece_m: float = Field(default=100.0, gt=0.0)
    #: The line sets whose crossings are counted, and the counting grid.
    density_sources: tuple[str, ...] = ("mapped fault", ACCEPTED_LINEAMENT, MAGNETIC_EDGE)
    #: Lines meeting at less than this angle are not counted as crossing: two near-parallel
    #: drafts of one break cross at a shallow angle many times without being two structures.
    crossing_minimum_angle_deg: float = Field(default=20.0, ge=0.0, le=90.0)
    density_cell_m: float = Field(default=50.0, gt=0.0)
    density_radius_m: float = Field(default=500.0, gt=0.0)
    #: A fault piece turned at least this far from the fault's trend is a bend.
    bend_threshold_deg: float = Field(default=15.0, gt=0.0, lt=90.0)
    bend_minimum_length_m: float = Field(default=300.0, ge=0.0)
    #: Tilt-derivative zero lines shorter than this are left out of the magnetic edges.
    magnetic_minimum_length_m: float = Field(default=250.0, ge=0.0)


@dataclass
class StructuralAnalysis:
    """Every table the analysis makes (see :func:`analyse`) and the settings it used."""

    settings: AnalysisSettings
    areas: list[str]
    orientations: pd.DataFrame
    sets: pd.DataFrame
    fold_axes: pd.DataFrame
    densities: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray, float]]
    roses: pd.DataFrame
    rose_summary: pd.DataFrame
    intersections: Any
    crossing_pairs: pd.DataFrame
    density: dict[str, Any] | None
    bends: Any
    notes: list[str] = field(default_factory=list)


def _geoframe(rows, columns: Sequence[str], crs):
    """A GeoDataFrame of ``rows`` (dicts, each with its ``geometry``) holding ``columns``."""

    import geopandas as gpd

    frame = pd.DataFrame(list(rows), columns=list(columns))
    return gpd.GeoDataFrame(frame, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]


LINE_COLUMNS = ("source", "title", "line", "geometry")
_MEAN = (
    "mean_dip_direction_deg", "mean_dip_deg", "mean_strike_deg", "pole_trend_deg",
    "pole_plunge_deg", "resultant", "k", "alpha95_deg",
)  # fmt: skip
#: The orientation table: each type's form and eigenvectors (principal first), and its Fisher
#: mean where its poles cluster (empty otherwise).
ORIENTATION_COLUMNS = (
    "area", "type", "count", "form", "bingham_p", "e1_trend_deg", "e1_plunge_deg",
    "e2_trend_deg", "e2_plunge_deg", "e3_trend_deg", "e3_plunge_deg", *_MEAN, "s1", "s2", "s3",
    "woodcock_k", "woodcock_c", "sets",
)  # fmt: skip
SET_COLUMNS = ("area", "type", "set", "count", "silhouette", *_MEAN)


def line_sets(traces, lineaments: Sequence[tuple[str, Any]] = (), *, crs=None):
    """One table of every line, its ``source`` and ``title``: the mapped traces by type and each
    named set of lineaments (``(source, GeoDataFrame)``), every multi-part line split into its
    parts, each part keeping the id of the line it came from (``line``)."""

    # A title may read several files, whose row numbers start again in each; the id then names
    # the file too, so two files' rows are never taken for one line.
    files = traces.groupby("source_title")["source_file"].nunique() if len(traces) else {}
    rows = [
        {"source": f"mapped {kind}", "title": str(title),
         "line": f"{title}/{Path(str(file)).name}#{row}" if files[title] > 1 else f"{title}#{row}",
         "geometry": g}
        for kind, title, file, row, g in zip(
            traces["type"], traces["source_title"], traces["source_file"], traces["source_row"],
            traces.geometry, strict=True,
        )
    ]  # fmt: skip
    # Several sets may share a source (a terrain run's drafts, one per file), and crossings are
    # counted only between different lines, so the numbering runs on across a source's sets.
    numbered: dict[str, int] = {}
    for source, frame in lineaments:
        start = numbered.get(source, 0)
        rows += [
            {"source": source, "title": source, "line": f"{source}#{n}", "geometry": geometry}
            for n, geometry in enumerate(frame.geometry, start=start + 1)
        ]
        numbered[source] = start + len(frame)
    merged = _geoframe(rows, LINE_COLUMNS, crs if crs is not None else traces.crs)
    merged = merged[merged.geometry.notna() & ~merged.geometry.is_empty]
    return merged.explode(index_parts=False).reset_index(drop=True)


def _pieces(lines, piece_m: float) -> pd.DataFrame:
    """Each line cut into straight pieces about ``piece_m`` long, with their direction
    (0-360, along the line), strike (0-180) and length."""

    from shapely.geometry import LineString

    rows = []
    for index, row in enumerate(lines.itertuples(index=False)):
        geometry = row.geometry
        if geometry.length <= 0:
            continue
        count = max(1, int(round(geometry.length / piece_m)))
        marks = np.linspace(0.0, geometry.length, count + 1)
        for order, (a, b) in enumerate(zip(marks[:-1], marks[1:], strict=True)):
            start, end = geometry.interpolate(a), geometry.interpolate(b)
            direction = math.degrees(math.atan2(end.x - start.x, end.y - start.y)) % 360.0
            rows.append(
                {
                    "part": index, "piece": order, "source": row.source, "title": row.title,
                    "line": row.line, "direction_deg": direction, "strike_deg": direction % 180.0,
                    "length_m": float(b - a),
                    "geometry": LineString([(start.x, start.y), (end.x, end.y)]),
                }
            )  # fmt: skip
    columns = [
        "part", "piece", "source", "title", "line", "direction_deg", "strike_deg", "length_m",
        "geometry",
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=columns)


def _mean_columns(mean: stats.Mean) -> dict[str, Any]:
    direction, dip = (mean.trend + 180.0) % 360.0, 90.0 - mean.plunge
    return {
        "mean_dip_direction_deg": direction, "mean_dip_deg": dip,
        "mean_strike_deg": (direction - 90.0) % 360.0,
        "pole_trend_deg": mean.trend, "pole_plunge_deg": mean.plunge,
        "resultant": mean.resultant, "k": mean.k, "alpha95_deg": mean.alpha95,
    }  # fmt: skip


def _orientation_rows(area: str, measurements, settings: AnalysisSettings, densities, sets):
    """Each type's row of the orientation table; the rows of its sets are added to ``sets``."""

    rows = []
    for kind in TYPES:
        part = measurements[measurements["type"] == kind]
        if not len(part):
            continue
        poles = stats.pole_vectors(part["dip_direction_deg"], part["dip_deg"])
        form = stats.shape(poles, p=settings.uniformity_p, minimum=settings.form_minimum)
        row: dict[str, Any] = {
            "area": area, "type": kind, "count": form.count, "form": form.form,
            "bingham_p": form.bingham_p,
            **{f"e{i}_{name}": value for i, axis in enumerate(form.axes, start=1)
               for name, value in zip(("trend_deg", "plunge_deg"), axis, strict=True)},
            "s1": form.eigenvalues[0], "s2": form.eigenvalues[1], "s3": form.eigenvalues[2],
            "woodcock_k": form.shape_k, "woodcock_c": form.strength_c,
        }  # fmt: skip
        if form.form == stats.CLUSTER:
            row |= _mean_columns(stats.fisher_mean(poles))
        found = (
            stats.axial_sets(
                poles,
                most=settings.most_sets,
                smallest=settings.set_smallest,
                silhouette=settings.set_silhouette,
                seed=settings.seed,
            )  # fmt: skip
            if form.count >= settings.set_minimum
            else None
        )
        row["sets"] = 0 if found is None else len(found.centres)
        if found is not None:
            for number in range(len(found.centres)):
                members = poles[found.labels == number]
                sets.append(
                    {"area": area, "type": kind, "set": number + 1, "count": len(members),
                     "silhouette": found.silhouette, **_mean_columns(stats.fisher_mean(members))}
                )  # fmt: skip
        rows.append(row)
        if form.count >= settings.kamb_minimum:
            densities[(area, kind)] = stats.kamb_density(
                poles, sigma=settings.kamb_sigma, nodes=settings.stereonet_nodes
            )
    return rows


def _fold_rows(area: str, measurements, settings: AnalysisSettings) -> list:
    rows = []
    for fabric in FABRIC_TYPES:
        part = measurements[measurements["type"] == fabric]
        row: dict[str, Any] = {"area": area, "fabric": fabric, "count": len(part)}
        if len(part) < settings.fold_axis_minimum:
            if len(part):
                rows.append(
                    row | {"determined": False, "status": f"not fitted: {len(part)} poles, "
                           f"fewer than {settings.fold_axis_minimum}"}
                )  # fmt: skip
            continue
        axis = stats.fold_axis(
            stats.pole_vectors(part["dip_direction_deg"], part["dip_deg"]),
            samples=settings.bootstrap_samples,
            confidence=settings.confidence,
            seed=settings.seed,
        )
        doubt = stats.fold_axis_doubt(axis, cone_limit_deg=settings.axis_cone_limit_deg)
        rows.append(
            row | {
                "trend_deg": axis.trend, "plunge_deg": axis.plunge,
                "cone_deg": axis.cone, "trend_low_deg": axis.trend_range[0],
                "trend_high_deg": axis.trend_range[1], "plunge_low_deg": axis.plunge_range[0],
                "plunge_high_deg": axis.plunge_range[1],
                "girdle_dip_direction_deg": axis.girdle_dip_direction,
                "girdle_dip_deg": axis.girdle_dip, "s1": axis.eigenvalues[0],
                "s2": axis.eigenvalues[1], "s3": axis.eigenvalues[2], "woodcock_k": axis.shape_k,
                "determined": not doubt,
                "status": "determined" if not doubt else f"undetermined: {doubt}",
            }
        )  # fmt: skip
    return rows


def _one_domain(folds: list[dict[str, Any]], areas: Sequence[str], minimum: int) -> None:
    """Mark the licence's fold axis of a fabric undetermined where its areas do not show one
    cylindrical fold: an area holding enough poles whose own axis is undetermined, or two areas
    whose axes differ by more than the wider of their cones. Where areas are declared but none
    holds enough poles, nothing shows that the licence's girdle is one fold rather than the
    spread between differently oriented beds of separate areas."""

    if not areas:
        return
    for licence in (row for row in folds if row["area"] == LICENCE and row.get("determined")):
        fabric = licence["fabric"]
        tested = [
            row for row in folds
            if row["area"] != LICENCE and row["fabric"] == fabric and "trend_deg" in row
        ]  # fmt: skip
        reasons = [
            f"the {fabric} of {row['area']} gives no axis of its own "
            f"({row['status'].removeprefix('undetermined: ')})"
            for row in tested
            if not row["determined"]
        ]
        axes = [
            (row, stats.line_vectors(row["trend_deg"], row["plunge_deg"])[0])
            for row in tested
            if row["determined"]
        ]
        for i, (first, a) in enumerate(axes):
            for second, b in axes[i + 1 :]:
                angle = math.degrees(math.acos(min(1.0, abs(float(a @ b)))))
                if angle > max(first["cone_deg"], second["cone_deg"]):
                    reasons.append(
                        f"the axes of {first['area']} and {second['area']} differ by {angle:.0f} "
                        "degrees, more than their cones"
                    )
        if not tested:
            reasons.append(
                f"no area holds the {minimum} poles of {fabric} that would show a girdle of its "
                "own, so the licence's may join differently oriented beds of separate areas "
                "rather than one fold"
            )
        if reasons:
            licence["determined"] = False
            licence["status"] = "undetermined: " + "; ".join(reasons)


def _rose_rows(area: str, measurements, pieces: pd.DataFrame, settings: AnalysisSettings):
    """Rose bins and a summary per set: the measured planes of each type, one each, and the
    pieces of each line set, by length."""

    sets: list[tuple[str, str, np.ndarray, np.ndarray | None]] = [
        (f"measured {kind}", "measurements", part["strike_deg"].to_numpy(float), None)
        for kind in TYPES
        if len(part := measurements[measurements["type"] == kind])
    ]
    sets += [
        (str(source), "lines", part["strike_deg"].to_numpy(float), part["length_m"].to_numpy(float))
        for source, part in pieces.groupby("source", sort=True)
    ]
    bins, summary = [], []
    for source, kind, strikes, weights in sets:
        edges, totals = stats.axial_histogram(strikes, weights, bin_deg=settings.rose_bin_deg)
        counts = stats.axial_histogram(strikes, bin_deg=settings.rose_bin_deg)[1]
        bins += [
            {"area": area, "set": source, "kind": kind, "bin_from_deg": low,
             "bin_to_deg": low + settings.rose_bin_deg, "count": int(number),
             "length_m": float(total) if weights is not None else math.nan}
            for low, total, number in zip(edges, totals, counts, strict=True)
        ]  # fmt: skip
        mean, resultant = stats.axial_mean(strikes, weights)
        share = totals / totals.sum() if totals.sum() > 0 else totals
        peaks = [
            f"{edges[i]:g}-{edges[i] + settings.rose_bin_deg:g} ({share[i]:.0%})"
            for i in np.argsort(-totals, kind="stable")[:3]
            if totals[i] > 0
        ]
        summary.append(
            {"area": area, "set": source, "kind": kind, "count": len(strikes),
             "length_km": float(weights.sum()) / 1000.0 if weights is not None else math.nan,
             "axial_mean_strike_deg": mean, "mean_resultant_length": resultant,
             "strongest_bins": "; ".join(peaks)}
        )  # fmt: skip
    return bins, summary


def _local_strike(line, point, step: float = 10.0) -> float:
    """The strike (0-180) of ``line`` where it passes ``point``."""

    along = line.project(point)
    start = line.interpolate(max(along - step, 0.0))
    end = line.interpolate(min(along + step, line.length))
    return math.degrees(math.atan2(end.x - start.x, end.y - start.y)) % 180.0


def _crossings(lines, sources: Sequence[str], minimum_angle_deg: float):
    """The points where two lines of ``sources`` cross at ``minimum_angle_deg`` or more, each
    with the two sets and the angle between them; parts of one line never cross each other, nor
    two lines of one draft set (:data:`DRAFT_SETS`)."""

    from shapely.strtree import STRtree

    chosen = lines[lines["source"].isin(sources)].reset_index(drop=True)
    columns = ["source_a", "source_b", "line_a", "line_b", "angle_deg", "geometry"]
    if len(chosen) < 2:
        return _geoframe([], columns, lines.crs)
    geometries = list(chosen.geometry)
    tree = STRtree(geometries)
    rows = []
    for i, geometry in enumerate(geometries):
        for j in tree.query(geometry, predicate="intersects"):
            j = int(j)
            if j <= i or chosen.at[i, "line"] == chosen.at[j, "line"]:
                continue
            if chosen.at[i, "source"] == chosen.at[j, "source"] in DRAFT_SETS:
                continue
            crossing = geometry.intersection(geometries[j])
            points = [crossing] if crossing.geom_type == "Point" else [
                part for part in getattr(crossing, "geoms", []) if part.geom_type == "Point"
            ]  # fmt: skip
            # Source and line are sorted together, so each line keeps its own source.
            (source_a, line_a), (source_b, line_b) = sorted(
                ((chosen.at[i, "source"], chosen.at[i, "line"]),
                 (chosen.at[j, "source"], chosen.at[j, "line"]))
            )  # fmt: skip
            for point in points:
                angle = abs(
                    stats.signed_axial_difference(
                        _local_strike(geometry, point), _local_strike(geometries[j], point)
                    )
                )
                if angle >= minimum_angle_deg:
                    rows.append(
                        {"source_a": source_a, "source_b": source_b, "line_a": line_a,
                         "line_b": line_b, "angle_deg": float(angle), "geometry": point}
                    )  # fmt: skip
    return _geoframe(rows, columns, lines.crs)


def _density_grid(points, frame, settings: AnalysisSettings) -> tuple[np.ndarray, Any]:
    """Crossings per square kilometre within ``density_radius_m`` of each cell's centre over
    ``frame`` (west, south, east, north), and the grid's transform."""

    from affine import Affine
    from scipy.spatial import KDTree

    west, south, east, north = (float(value) for value in frame)
    cell = settings.density_cell_m
    columns = max(1, int(math.ceil((east - west) / cell)))
    rows = max(1, int(math.ceil((north - south) / cell)))
    x = west + (np.arange(columns) + 0.5) * cell
    y = north - (np.arange(rows) + 0.5) * cell
    xx, yy = np.meshgrid(x, y)
    density = np.zeros(xx.shape, dtype="float32")
    if len(points):
        tree = KDTree(np.column_stack((points.geometry.x, points.geometry.y)))
        counts = tree.query_ball_point(
            np.column_stack((xx.ravel(), yy.ravel())), settings.density_radius_m, return_length=True
        )
        area_km2 = math.pi * settings.density_radius_m**2 / 1e6
        density = (np.asarray(counts, float) / area_km2).reshape(xx.shape).astype("float32")
    return density, Affine(cell, 0.0, west, 0.0, -cell, north)


def _crossing_pairs(points, frame, settings: AnalysisSettings) -> pd.DataFrame:
    """Each pair of line sets that cross: its crossings, their share of all and the highest
    density they reach alone, so a density drawn of every pair says which pair makes it."""

    columns = ["source_a", "source_b", "crossings", "share", "peak_per_km2", "draft"]
    if not len(points):
        return pd.DataFrame(columns=columns)
    rows = []
    for (a, b), part in points.groupby(["source_a", "source_b"], sort=True):
        grid, _ = _density_grid(part, frame, settings)
        rows.append(
            {"source_a": a, "source_b": b, "crossings": len(part),
             "share": len(part) / len(points), "peak_per_km2": float(grid.max()),
             "draft": bool({a, b} & DRAFT_SETS)}
        )  # fmt: skip
    return pd.DataFrame(rows, columns=columns)


def _crossing_density(points, frame, settings: AnalysisSettings) -> dict[str, Any] | None:
    """The crossing density over ``frame`` (:func:`_density_grid`), with its unit and scale."""

    density, transform = _density_grid(points, frame, settings)
    return {
        "array": density,
        "transform": transform,
        "unit": "crossings per km2",
        "radius_m": settings.density_radius_m,
        "cell_m": settings.density_cell_m,
    }


def _bends(pieces: pd.DataFrame, lines, crs, settings: AnalysisSettings):
    """Each piece of every mapped fault at least ``bend_minimum_length_m`` long, its turn from
    the fault's own length-weighted trend, how sharply the fault turns there and, for a bend,
    the sense of slip under which it would open."""

    lengths = lines.groupby("line").geometry.apply(lambda part: float(part.length.sum()))
    faults = pieces[
        (pieces["source"] == "mapped fault")
        & pieces["line"].map(lambda line: lengths.get(line, 0.0) >= settings.bend_minimum_length_m)
    ]
    rows = []
    for line, fault in faults.groupby("line", sort=True):
        trend, _ = stats.axial_mean(fault["strike_deg"], fault["length_m"])
        fault = fault.assign(off=stats.signed_axial_difference(fault["strike_deg"], trend))
        for _, ordered in fault.groupby("part", sort=False):
            ordered = ordered.sort_values("piece")
            directions = ordered["direction_deg"].to_numpy(float)
            # The turn into each piece from the one before it along the same part of the line.
            turns = np.r_[np.nan, (np.diff(directions) + 180.0) % 360.0 - 180.0]
            for row, turn in zip(ordered.itertuples(index=False), turns, strict=True):
                bend = abs(row.off) >= settings.bend_threshold_deg
                rows.append(
                    {"line": line, "title": row.title, "piece": int(row.piece),
                     "strike_deg": row.strike_deg, "fault_trend_deg": trend,
                     "turn_from_trend_deg": float(row.off),
                     "turn_per_100m_deg": float(turn) / row.length_m * 100.0
                     if math.isfinite(turn) else math.nan,
                     "bend": bool(bend),
                     "opens_under": ("dextral" if row.off > 0 else "sinistral") if bend else "",
                     "geometry": row.geometry}
                )  # fmt: skip
    columns = [
        "line", "title", "piece", "strike_deg", "fault_trend_deg", "turn_from_trend_deg",
        "turn_per_100m_deg", "bend", "opens_under", "geometry",
    ]  # fmt: skip
    return _geoframe(rows, columns, crs)


def _clip(frame, geometry):
    if geometry is None:
        return frame
    if frame.geom_type.isin(["Point"]).all():
        return frame[frame.within(geometry)]
    clipped = frame.assign(geometry=frame.geometry.intersection(geometry))
    clipped = clipped[~clipped.geometry.is_empty]
    return clipped.explode(index_parts=False).reset_index(drop=True)


def analyse(
    measurements,
    lines,
    *,
    areas: Sequence[tuple[str, Any]],
    frame: tuple[float, float, float, float],
    settings: AnalysisSettings,
) -> StructuralAnalysis:
    """The analysis of ``measurements`` (``structures.read_measurements``) and ``lines``
    (:func:`line_sets`) over the licence and each named area ((name, geometry)); the crossing
    density is gridded over ``frame`` (west, south, east, north)."""

    orientations, sets, folds, bins, summary = [], [], [], [], []
    densities: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}
    pieces = _pieces(lines, settings.piece_m)
    for name, geometry in [(LICENCE, None), *areas]:
        inside = _clip(measurements, geometry)
        orientations += _orientation_rows(name, inside, settings, densities, sets)
        folds += _fold_rows(name, inside, settings)
        area_pieces = (
            pieces if geometry is None else _pieces(_clip(lines, geometry), settings.piece_m)
        )
        rose_bins, rose_summary = _rose_rows(name, inside, area_pieces, settings)
        bins += rose_bins
        summary += rose_summary
    _one_domain(folds, [name for name, _ in areas], settings.fold_axis_minimum)
    crossings = _crossings(lines, settings.density_sources, settings.crossing_minimum_angle_deg)
    present = sorted(set(lines["source"]) & set(settings.density_sources)) if len(lines) else []
    notes = []
    if len(present) < 2:
        notes.append(
            "Crossings are counted between the line sets "
            f"{', '.join(settings.density_sources)}; {len(present)} of them are present."
        )
    return StructuralAnalysis(
        settings=settings,
        areas=[LICENCE, *(name for name, _ in areas)],
        orientations=pd.DataFrame(orientations, columns=list(ORIENTATION_COLUMNS)),
        sets=pd.DataFrame(sets, columns=list(SET_COLUMNS)),
        fold_axes=pd.DataFrame(folds),
        densities=densities,
        roses=pd.DataFrame(bins),
        rose_summary=pd.DataFrame(summary),
        intersections=crossings,
        crossing_pairs=_crossing_pairs(crossings, frame, settings),
        density=_crossing_density(crossings, frame, settings),
        bends=_bends(pieces, lines, lines.crs, settings),
        notes=notes,
    )
