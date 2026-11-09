"""The structural analysis of a licence and of each of its detail areas.

The measured attitudes of each structure type are summarised by their poles' Fisher mean, its
concentration and cone of confidence, and their density on the lower-hemisphere net (Kamb).
The poles of bedding and foliation, apart and together, give the fold axis of their pi-girdle
with its resampled uncertainty. Strikes are counted in rose diagrams: of the measured planes of
each type, one per measurement, and of the mapped traces and lineaments, by length in straight
pieces. Where the mapped faults and the lineaments cross, the crossings are counted in a
density raster, and along each mapped fault every piece is compared with the fault's own trend:
a piece turned clockwise of it would open under dextral slip and one turned anticlockwise under
sinistral slip, so a bend is a candidate dilational site under one sense of slip, which the map
does not record. The statistics are those of ``orientation_statistics``; every parameter is
declared in :class:`AnalysisSettings` and recorded with the results.

Lines come as one table of line sets (``source``): the mapped traces of each type as
``mapped <type>``, the terrain run's lineament draft as ``terrain lineament`` and the zero lines
of a magnetic run's tilt derivative as ``magnetic edge``, the names the drill package's structure
sheet gives them (``core.drilling.package_scene.STRUCTURE_SOURCES``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.geology import orientation_statistics as stats
from mining_pipeline.core.geology.structures import FABRIC_TYPES, TYPES

__all__ = [
    "LICENCE",
    "AnalysisSettings",
    "StructuralAnalysis",
    "analyse",
    "line_sets",
]

#: The name the whole licence's statistics are given beside its detail areas.
LICENCE = "Licence"
TERRAIN_LINEAMENT = "terrain lineament"
MAGNETIC_EDGE = "magnetic edge"
FABRIC_SETS = (*((kind,) for kind in FABRIC_TYPES), FABRIC_TYPES)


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
    rose_bin_deg: float = Field(default=10.0, gt=0.0, le=45.0)
    #: Lines are measured in straight pieces about this long, for the roses and the bends.
    piece_m: float = Field(default=100.0, gt=0.0)
    #: The line sets whose crossings are counted, and the counting grid.
    density_sources: tuple[str, ...] = ("mapped fault", TERRAIN_LINEAMENT, MAGNETIC_EDGE)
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
    fold_axes: pd.DataFrame
    densities: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray, float]]
    roses: pd.DataFrame
    rose_summary: pd.DataFrame
    intersections: Any
    density: dict[str, Any] | None
    bends: Any
    notes: list[str] = field(default_factory=list)


def _geoframe(rows, columns: Sequence[str], crs):
    """A GeoDataFrame of ``rows`` (dicts, each with its ``geometry``) holding ``columns``."""

    import geopandas as gpd

    frame = pd.DataFrame(list(rows), columns=list(columns))
    return gpd.GeoDataFrame(frame, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]


LINE_COLUMNS = ("source", "title", "line", "geometry")


def line_sets(traces, lineaments: Sequence[tuple[str, Any]] = (), *, crs=None):
    """One table of every line, its ``source`` and ``title``: the mapped traces by type and each
    named set of lineaments (``(source, GeoDataFrame)``), every multi-part line split into its
    parts, each part keeping the id of the line it came from (``line``)."""

    rows = [
        {"source": f"mapped {kind}", "title": str(title), "line": f"{title}#{row}", "geometry": g}
        for kind, title, row, g in zip(
            traces["type"], traces["source_title"], traces["source_row"], traces.geometry,
            strict=True,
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


def _orientation_rows(area: str, measurements, settings: AnalysisSettings, densities) -> list:
    rows = []
    for kind in TYPES:
        part = measurements[measurements["type"] == kind]
        if not len(part):
            continue
        poles = stats.pole_vectors(part["dip_direction_deg"], part["dip_deg"])
        mean = stats.fisher_mean(poles)
        direction, dip = (mean.trend + 180.0) % 360.0, 90.0 - mean.plunge
        rows.append(
            {
                "area": area, "type": kind, "count": mean.count,
                "mean_dip_direction_deg": direction, "mean_dip_deg": dip,
                "mean_strike_deg": (direction - 90.0) % 360.0,
                "pole_trend_deg": mean.trend, "pole_plunge_deg": mean.plunge,
                "resultant": mean.resultant, "k": mean.k, "alpha95_deg": mean.alpha95,
                "s1": mean.eigenvalues[0], "s2": mean.eigenvalues[1], "s3": mean.eigenvalues[2],
                "woodcock_k": mean.shape_k, "woodcock_c": mean.strength_c,
            }
        )  # fmt: skip
        if mean.count >= settings.kamb_minimum:
            densities[(area, kind)] = stats.kamb_density(
                poles, sigma=settings.kamb_sigma, nodes=settings.stereonet_nodes
            )
    return rows


def _fold_rows(area: str, measurements, settings: AnalysisSettings) -> list:
    rows = []
    for fabric in FABRIC_SETS:
        part = measurements[measurements["type"].isin(fabric)]
        name = " and ".join(fabric)
        row: dict[str, Any] = {"area": area, "fabric": name, "count": len(part)}
        if len(part) < settings.fold_axis_minimum:
            if len(part):
                rows.append(
                    row | {"status": f"not fitted: {len(part)} poles, fewer than "
                                     f"{settings.fold_axis_minimum}"}
                )  # fmt: skip
            continue
        axis = stats.fold_axis(
            stats.pole_vectors(part["dip_direction_deg"], part["dip_deg"]),
            samples=settings.bootstrap_samples,
            confidence=settings.confidence,
            seed=settings.seed,
        )
        status = "fitted"
        if math.isfinite(axis.shape_k) and axis.shape_k > 1.0:
            status = "fitted; the poles cluster more than they girdle (K > 1), so the axis is weak"
        rows.append(
            row | {
                "trend_deg": axis.trend, "plunge_deg": axis.plunge,
                "cone_deg": axis.cone, "trend_low_deg": axis.trend_range[0],
                "trend_high_deg": axis.trend_range[1], "plunge_low_deg": axis.plunge_range[0],
                "plunge_high_deg": axis.plunge_range[1],
                "girdle_dip_direction_deg": axis.girdle_dip_direction,
                "girdle_dip_deg": axis.girdle_dip, "s1": axis.eigenvalues[0],
                "s2": axis.eigenvalues[1], "s3": axis.eigenvalues[2], "woodcock_k": axis.shape_k,
                "status": status,
            }
        )  # fmt: skip
    return rows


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
    with the two sets and the angle between them; parts of one line never cross each other."""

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
            crossing = geometry.intersection(geometries[j])
            points = [crossing] if crossing.geom_type == "Point" else [
                part for part in getattr(crossing, "geoms", []) if part.geom_type == "Point"
            ]  # fmt: skip
            pair = sorted((chosen.at[i, "source"], chosen.at[j, "source"]))
            for point in points:
                angle = abs(
                    stats.signed_axial_difference(
                        _local_strike(geometry, point), _local_strike(geometries[j], point)
                    )
                )
                if angle >= minimum_angle_deg:
                    rows.append(
                        {"source_a": pair[0], "source_b": pair[1], "line_a": chosen.at[i, "line"],
                         "line_b": chosen.at[j, "line"], "angle_deg": float(angle),
                         "geometry": point}
                    )  # fmt: skip
    return _geoframe(rows, columns, lines.crs)


def _crossing_density(points, frame, settings: AnalysisSettings) -> dict[str, Any] | None:
    """Crossings per square kilometre within ``density_radius_m`` of each cell's centre over
    ``frame`` (west, south, east, north)."""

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
    return {
        "array": density,
        "transform": Affine(cell, 0.0, west, 0.0, -cell, north),
        "unit": "crossings per km2",
        "radius_m": settings.density_radius_m,
        "cell_m": cell,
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

    orientations, folds, bins, summary = [], [], [], []
    densities: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}
    pieces = _pieces(lines, settings.piece_m)
    for name, geometry in [(LICENCE, None), *areas]:
        inside = _clip(measurements, geometry)
        orientations += _orientation_rows(name, inside, settings, densities)
        folds += _fold_rows(name, inside, settings)
        area_pieces = (
            pieces if geometry is None else _pieces(_clip(lines, geometry), settings.piece_m)
        )
        rose_bins, rose_summary = _rose_rows(name, inside, area_pieces, settings)
        bins += rose_bins
        summary += rose_summary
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
        orientations=pd.DataFrame(orientations),
        fold_axes=pd.DataFrame(folds),
        densities=densities,
        roses=pd.DataFrame(bins),
        rose_summary=pd.DataFrame(summary),
        intersections=crossings,
        density=_crossing_density(crossings, frame, settings),
        bends=_bends(pieces, lines, lines.crs, settings),
        notes=notes,
    )
