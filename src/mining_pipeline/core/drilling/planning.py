"""Straight drill-trajectory geometry and the realisation search for complete hole designs.

``collar_slopes`` and ``trajectories_below_terrain`` are shared trajectory geometry, on the
directions and straight paths of ``trajectories``. The realisation search scores every rig-compatible design aimed at a target region
against the plausible models and ranks the designs over a sweep of trade-offs.

A target region's shape (:func:`region_geometry`) decides how it should be crossed. Through a
tabular target, a hole's length times the sine of its crossing angle is the true thickness
whatever the angle, so target metres alone cannot tell a hole across the plane from one
running down it; a declared crossing weight adds the preference for high-angle crossings to
the swept trade-offs. A volume target has no plane to cross, and the longest intersection is
the aim.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
from mining_pipeline.core.drilling.trajectories import directions, points_along
from mining_pipeline.core.interpretation import target_geometry
from mining_pipeline.core.terrain.terrain_sampling import InsetTerrain

#: Judgement: the slope a collar or a trench stands on is read across 25 m, about the footprint
#: of a diamond-drill pad and the search's collar spacing, and about one cell of the global
#: terrain models (GEDTM30, about 25-30 m), so a shorter baseline would read within one cell.
#: It stays 25 m on a finer declared terrain (``designs.search.site_terrain``), so a slope means
#: the same pad-sized tilt on either surface; no published pad size was found to set it by.
SLOPE_BASELINE_M = 25.0
#: The rig a design names where no declared rig takes it, as the search with every limit but the
#: boundary set aside can keep one (``search_region``'s ``relax_limits``); its flag says so.
NO_RIG_NAME = "none"


@dataclass(frozen=True)
class HoleEnd:
    """Where a hole may stop: ``past_m`` beyond the last of the ``cells`` (flat, one flag per grid
    cell) its straight path runs through. A search given several stops each path at the
    farthest of them (``search_region``'s ``ends``)."""

    cells: np.ndarray
    past_m: float


def _baseline_gradient(terrain, easting, northing):
    half = SLOPE_BASELINE_M / 2
    dx = (terrain(easting + half, northing) - terrain(easting - half, northing)) / SLOPE_BASELINE_M
    dy = (terrain(easting, northing + half) - terrain(easting, northing - half)) / SLOPE_BASELINE_M
    return dx, dy


def _on_inset(dx, dy) -> np.ndarray:
    return np.isfinite(dx) & np.isfinite(dy)


def terrain_gradient(terrain, easting, northing) -> tuple[np.ndarray, np.ndarray]:
    """The terrain's rise per metre eastwards and northwards at each site, across the slope
    baseline (:data:`SLOPE_BASELINE_M`), which :func:`collar_slopes` turns into a slope and the
    vehicle reach (``site_reach``) resolves along and across a route.

    On a finer terrain laid over the extent's (``InsetTerrain``) a site whose whole baseline lies
    on the finer terrain is read on it alone, and any other site on the extent's terrain alone:
    a baseline across the finer terrain's edge would read the step between the two surfaces,
    which can be metres, as slope.
    """
    easting, northing = np.asarray(easting), np.asarray(northing)
    if isinstance(terrain, InsetTerrain):
        fx, fy = _baseline_gradient(terrain.inset, easting, northing)
        bx, by = _baseline_gradient(terrain.base, easting, northing)
        fine = _on_inset(fx, fy)
        return np.where(fine, fx, bx), np.where(fine, fy, by)
    return _baseline_gradient(terrain, easting, northing)


def collar_slopes(terrain, easting, northing):
    """Terrain slope in degrees across the same baseline (:data:`SLOPE_BASELINE_M`) for every
    drill design and trench, read on the surface :func:`terrain_gradient` reads."""

    return np.degrees(np.arctan(np.hypot(*terrain_gradient(terrain, easting, northing))))


def slopes_on_inset(terrain, easting, northing) -> np.ndarray:
    """Whether :func:`collar_slopes` reads each site's slope on the finer terrain of an
    ``InsetTerrain`` (its whole baseline lies on it); False everywhere on any other terrain."""

    easting, northing = np.asarray(easting, float), np.asarray(northing, float)
    if not isinstance(terrain, InsetTerrain):
        return np.zeros(np.broadcast_shapes(easting.shape, northing.shape), bool)
    return _on_inset(*_baseline_gradient(terrain.inset, easting, northing))


def site_fields(terrain, access, collar, reach=None) -> dict:
    """What a design's row records of where its collar stands beyond its slope: where ``access``
    (``collar_sites.SiteAccess``) is declared, its access status and distance to a track; where
    the vehicle reach (``site_reach.Reach``) applies, whether a vehicle can drive to it and the
    route's length; on a finer terrain laid over the extent's, which surface gave its elevation
    and which its slope. Empty where none applies, so such a run's tables keep the columns they
    had."""

    x, y = np.array([collar[0]], float), np.array([collar[1]], float)
    fields = {} if access is None else access.fields(x, y)[0]
    if reach is not None:
        fields.update(reach.fields(x, y)[0])
    if isinstance(terrain, InsetTerrain):
        fields["collar_terrain"] = "site" if terrain.covers(x, y)[0] else "extent"
        fields["slope_terrain"] = "site" if slopes_on_inset(terrain, x, y)[0] else "extent"
    return fields


def trajectories_below_terrain(collars, vectors, lengths, terrain, *, step):
    """Check the entire measured-depth path, including collar and toe, against sampled terrain."""
    collars, vectors = np.atleast_2d(collars), np.atleast_2d(vectors)
    lengths = np.atleast_1d(lengths)
    finite = np.isfinite(lengths) & (lengths > 0) & np.isfinite(collars).all(axis=1)
    result = np.zeros(len(lengths), dtype=bool)
    if not finite.any():
        return result
    spacing = min(step, getattr(terrain, "resolution_m", step) / 2)
    if not np.isfinite(spacing) or spacing <= 0:
        raise ValueError("trajectory terrain sampling step must be positive and finite")
    distances = np.arange(0.0, lengths[finite].max(), spacing)
    measured_depth = np.minimum(distances[None, :], lengths[finite, None])
    measured_depth = np.column_stack((measured_depth, lengths[finite]))
    xyz = collars[finite, None, :] + vectors[finite, None, :] * measured_depth[:, :, None]
    ground = np.asarray(terrain(xyz[..., 0].ravel(), xyz[..., 1].ravel())).reshape(xyz.shape[:2])
    result[finite] = (np.isfinite(ground) & (xyz[..., 2] <= ground + 1e-6)).all(axis=1)
    return result


# --------------------------------------------------------------------------- realisation search


def region_orientations(model, cells: np.ndarray, *, minimum_cells: int = 6):
    """Per realisation, the unit normal of the region's target cells where they form a plane.

    Returns (R, 3) normals with NaN rows where that realisation's target inside the region is
    too small or not tabular; a hole's true-width factor is then left at one rather than
    invented from a shape that has no attitude.
    """

    centres = model.centres()[cells]
    normals = np.full((model.count, 3), np.nan)
    for r in range(model.count):
        inside = model.target[r, cells]
        if inside.sum() < minimum_cells:
            continue
        axes, extents, _ = target_geometry.principal_frame(centres[inside])
        orientation = target_geometry.orientation_of(axes, extents, cell=model.grid.cell)
        if orientation.shape_class.startswith("tabular"):
            normals[r] = axes[2]
    return normals


#: The columns of :meth:`RegionGeometry.as_record`, so a run with no region still writes them.
REGION_GEOMETRY_COLUMNS = (
    "region_id",
    "shape",
    "shape_class",
    "centroid_easting",
    "centroid_northing",
    "centroid_elevation_m",
    "span_long_m",
    "span_intermediate_m",
    "span_short_m",
    "length_to_width",
    "width_to_thickness",
    "strike_deg",
    "dip_deg",
    "dip_azimuth_deg",
    "plane_spread_deg_p50",
    "plane_spread_deg_p90",
    "planar_realisations",
    "declared_plane",
    "basis",
)


@dataclass(frozen=True)
class RegionGeometry:
    """A target region's shape and, for a tabular one, the plane a hole should cross.

    ``axes`` are the region's principal axes, longest first, from its cells weighted by mean
    belief, and ``spans_m`` its extent along them. ``normal`` is the upward unit normal of the
    best-fit plane (``None`` for a volume). ``plane_spread_deg_p50`` and ``_p90`` are how far
    the planes of the realisations whose own target in the region is tabular lie from it;
    ``planar_realisations`` is the weighted share of those realisations. A ``declared`` plane
    comes from the specification's structural data instead of the realisations.
    """

    region_id: str
    shape: str
    shape_class: str
    centroid: np.ndarray
    axes: np.ndarray
    spans_m: np.ndarray
    length_to_width: float
    width_to_thickness: float
    normal: np.ndarray | None
    plane_spread_deg_p50: float
    plane_spread_deg_p90: float
    planar_realisations: float
    declared: bool
    basis: str
    #: Upward normals of the planes each realisation crosses where the declared plane carries
    #: its uncertainty (``measured_plane.plane_draws``); None for one fixed plane.
    plane_draws: np.ndarray | None = None

    def attitude(self) -> tuple[float, float, float]:
        """Strike (right-hand rule), dip and dip azimuth of the plane
        (``target_geometry.attitude_of``), NaN for a volume, for the strike and dip azimuth of
        a level plane and for the dip azimuth of a vertical one."""

        nan = float("nan")
        if self.normal is None:
            return nan, nan, nan
        strike, dip, dip_azimuth = target_geometry.attitude_of(self.normal)
        return (
            nan if strike is None else strike,
            dip,
            nan if dip_azimuth is None else dip_azimuth,
        )

    def as_record(self) -> dict:
        strike, dip, dip_azimuth = self.attitude()
        return {
            "region_id": self.region_id,
            "shape": self.shape,
            "shape_class": self.shape_class,
            "centroid_easting": float(self.centroid[0]),
            "centroid_northing": float(self.centroid[1]),
            "centroid_elevation_m": float(self.centroid[2]),
            "span_long_m": float(self.spans_m[0]),
            "span_intermediate_m": float(self.spans_m[1]),
            "span_short_m": float(self.spans_m[2]),
            "length_to_width": self.length_to_width,
            "width_to_thickness": self.width_to_thickness,
            "strike_deg": strike,
            "dip_deg": dip,
            "dip_azimuth_deg": dip_azimuth,
            "plane_spread_deg_p50": self.plane_spread_deg_p50,
            "plane_spread_deg_p90": self.plane_spread_deg_p90,
            "planar_realisations": self.planar_realisations,
            "declared_plane": self.declared,
            "basis": self.basis,
        }


def region_geometry(
    model,
    region_id: str,
    cells: np.ndarray,
    *,
    normals: np.ndarray | None = None,
    declared: dict | None = None,
) -> RegionGeometry:
    """The region's principal axes, its shape and, if tabular, its best-fit plane.

    The axes are those of the region's cells weighted by mean belief, and the shape follows the
    rule bodies are classed by elsewhere (``target_geometry.orientation_of``): tabular where
    the intermediate span is at least three times the shortest. The plane's uncertainty is the
    spread of the planes the individual realisations make in the region (``normals``, from
    :func:`region_orientations`). A ``declared`` plane (``dip_azimuth_deg``, ``dip_deg``,
    ``basis``) from mapped structure overrides the shape and plane.
    """

    from mining_pipeline.core.interpretation.target_sources import plane_normal

    cells = np.asarray(cells)
    centres = model.centres()[cells]
    belief = np.clip(np.asarray(model.belief_mean, dtype=float)[cells], 0.0, None)
    weights = belief if belief.sum() > 0 else np.ones(len(cells))
    axes, extents, centroid = target_geometry.principal_frame(centres, weights)
    orientation = target_geometry.orientation_of(axes, extents, cell=model.grid.cell)
    spans = np.asarray(extents, dtype=float) + model.grid.cell * np.abs(axes).sum(axis=1)
    if normals is None:
        normals = region_orientations(model, cells)
    planar = np.isfinite(normals[:, 0])
    basis = "belief-weighted principal axes of the region's cells"
    drawn = None
    if declared is not None:
        from mining_pipeline.core.drilling.measured_plane import plane_draws

        drawn = plane_draws(declared, model.count, seed=int(declared.get("seed", 0)))
        normal = plane_normal(float(declared["dip_azimuth_deg"]), float(declared["dip_deg"]))
        shape, shape_class = "tabular", "tabular (declared plane)"
        basis = str(declared.get("basis", "declared plane"))
    elif orientation.shape_class.startswith("tabular"):
        normal = axes[2] if axes[2][2] >= 0 else -axes[2]
        shape, shape_class = "tabular", orientation.shape_class
    else:
        normal, shape, shape_class = None, "volume", orientation.shape_class
    spread = [float("nan"), float("nan")]
    if drawn is not None and normal is not None:
        # How far the drawn planes lie from the declared one.
        angles = np.degrees(np.arccos(np.clip(np.abs(drawn @ normal), 0.0, 1.0)))
        spread = weighted_quantiles(angles, model.weights, (0.5, 0.9))
    elif normal is not None and planar.any():
        angles = np.degrees(np.arccos(np.clip(np.abs(normals[planar] @ normal), 0.0, 1.0)))
        spread = weighted_quantiles(angles, model.weights[planar], (0.5, 0.9))
    return RegionGeometry(
        region_id=region_id,
        shape=shape,
        shape_class=shape_class,
        centroid=centroid,
        axes=axes,
        spans_m=spans,
        length_to_width=orientation.length_to_width,
        width_to_thickness=orientation.width_to_thickness,
        normal=None if normal is None else np.asarray(normal, dtype=float),
        plane_spread_deg_p50=spread[0],
        plane_spread_deg_p90=spread[1],
        planar_realisations=float(model.weights @ planar),
        declared=declared is not None,
        basis=basis,
        plane_draws=drawn,
    )


def declared_geometry(model, region: dict, plane: dict | None) -> None:
    """Give ``region`` (a ground holes are searched for, with its ``region_id`` and ``cells``)
    the declared ``plane`` of the mineralisation as its geometry, where the plane applies to it:
    to every ground unless it names its ``regions``."""

    if plane is not None and region["region_id"] in plane.get("regions", [region["region_id"]]):
        region["geometry"] = region_geometry(
            model, region["region_id"], region["cells"], declared=plane
        )


def _crossing(geometry: RegionGeometry | None, normals, vector, metres, weights) -> dict:
    """Crossing angle, true-thickness factor and true thickness of one design, and its penalty.

    Each realisation is crossed at the angle to its own plane where its target in the region is
    tabular, else to the region's plane (always the region's where that plane is declared, or
    the plane drawn for the realisation about it where the declared plane carries its
    uncertainty). The penalty, one minus the expected sine of the crossing angle, is zero for a
    volume target.
    """

    nan = float("nan")
    if geometry is None or geometry.normal is None:
        return {
            "target_shape": "volume" if geometry is None else geometry.shape,
            "crossing_angle_deg": nan,
            "crossing_angle_deg_p10": nan,
            "crossing_angle_deg_p90": nan,
            "true_thickness_factor": nan,
            "true_thickness_m_p10": nan,
            "true_thickness_m_p50": nan,
            "true_thickness_m_p90": nan,
            "crossing_penalty": 0.0,
        }
    region_factor = abs(float(geometry.normal @ vector))
    own = np.abs(normals @ vector)
    if geometry.plane_draws is not None:
        factors = np.abs(geometry.plane_draws @ vector)
    elif geometry.declared:
        factors = np.full(len(weights), region_factor)
    else:
        factors = np.where(np.isfinite(own), own, region_factor)
    angles = np.degrees(np.arcsin(np.clip(factors, 0.0, 1.0)))
    angle_q = weighted_quantiles(angles, weights, (0.1, 0.9))
    thickness_q = weighted_quantiles(metres * factors, weights, (0.1, 0.5, 0.9))
    return {
        "target_shape": geometry.shape,
        "crossing_angle_deg": math.degrees(math.asin(min(1.0, region_factor))),
        "crossing_angle_deg_p10": angle_q[0],
        "crossing_angle_deg_p90": angle_q[1],
        "true_thickness_factor": region_factor,
        "true_thickness_m_p10": thickness_q[0],
        "true_thickness_m_p50": thickness_q[1],
        "true_thickness_m_p90": thickness_q[2],
        "crossing_penalty": float(1.0 - weights @ factors),
    }


def admit_regions(
    regions,
    model,
    depth: np.ndarray,
    *,
    minimum_depth_m: float,
    minimum_cells: int,
    budget: int | None = None,
):
    """Every target region considered for drilling: searched, or excluded with its reason.

    A region is a drilling candidate where at least ``minimum_cells`` of its cells lie deeper
    than ``minimum_depth_m``; shallower ground is tested by trenching, so a region without
    enough deep cells is reported as a trench target. Candidates are ordered by their expected
    persistent volume (persistence summed over their deep cells: the expected number of target
    cells across realisations), not by size alone. With a ``budget`` only that many are searched
    and the rest are recorded as beyond it; without one, every candidate is searched.

    Returns the regions to search (cells restricted to the deep ones) and a table with one row
    per region: its status, the reason and its expected persistent volume.
    """

    rows, candidates = [], []
    for region in regions:
        cells = np.asarray(region["cells"])
        deep = cells[depth[cells] >= minimum_depth_m]
        expected = float(np.asarray(model.persistence)[deep].sum())
        row = {
            "region_id": region["region_id"],
            "cells": int(len(cells)),
            "deep_cells": int(len(deep)),
            "expected_target_cells": expected,
            "priority_rank": None,
            "status": "candidate",
            "reason": "",
        }
        if len(deep) < minimum_cells:
            row["status"] = "trench_target"
            row["reason"] = f"fewer than {minimum_cells} cells deeper than {minimum_depth_m:g} m"
        else:
            candidates.append(dict(region, cells=deep, expected_target_cells=expected))
        rows.append(row)
    candidates.sort(key=lambda region: (-region["expected_target_cells"], region["region_id"]))
    by_id = {row["region_id"]: row for row in rows}
    searched = candidates if budget is None else candidates[: int(budget)]
    for rank, region in enumerate(candidates, start=1):
        row = by_id[region["region_id"]]
        row["priority_rank"] = rank
        if rank <= len(searched):
            row["status"] = "searched"
        else:
            row["status"] = "beyond_budget"
            row["reason"] = (
                f"ranked {rank} of {len(candidates)} by expected persistent volume; the declared "
                f"search budget is {budget} regions"
            )
    columns = [
        "region_id",
        "cells",
        "deep_cells",
        "expected_target_cells",
        "priority_rank",
        "status",
        "reason",
    ]
    return searched, pd.DataFrame(rows, columns=columns)


def dilate(mask: np.ndarray, cells: int) -> np.ndarray:
    from scipy import ndimage

    if cells <= 0:
        return mask
    return ndimage.binary_dilation(mask, structure=np.ones((3, 3, 3), bool), iterations=cells)


def scoring_mask(model, cells, eligible, search) -> np.ndarray:
    """The cells whose target metres count for a design aimed at a region, as a flat mask.

    The region's cells grown by ``region_dilation_cells`` in every direction, so a realisation
    whose target lies a cell beside the persistent region still counts, but never into a cell
    that ``eligible`` (flat, one flag per cell) leaves out. The drilling workflow leaves out
    every cell centred shallower than the minimum target depth: :func:`admit_regions` sets that
    ground aside for trenching, and growing a region whose top lies at that depth would
    otherwise take back the cells just above it. The screen, the planned path and its deviated
    paths must all score on this one mask: a deviated forecast scored on other cells would not
    describe the ground the planned forecast does.
    """

    mask = np.zeros(model.grid.count, dtype=bool)
    mask[cells] = True
    grown = dilate(mask.reshape(model.grid.shape), search.region_dilation_cells).ravel()
    return grown & np.asarray(eligible, dtype=bool)


def _candidate_rays(collars, centroid, radius, azimuths, inclinations, search, maximum, *,
                    beyond: bool = False):  # fmt: skip
    """Collar-direction pairs whose straight path passes through the region's bounding sphere,
    each as long as it takes to leave the sphere plus ``tail_m``, rounded up to 10 m and held
    between the minimum length and ``maximum``. A path leaving the sphere beyond ``maximum`` is
    dropped, unless ``beyond``, when it is kept at its full length for :func:`_trimmed` to
    shorten."""

    vectors = directions(*np.meshgrid(azimuths, inclinations, indexing="ij")).reshape(-1, 3)
    offset = centroid[None, :] - collars
    along = offset @ vectors.T
    closest = np.linalg.norm(offset[:, None, :] - along[:, :, None] * vectors[None, :, :], axis=2)
    reach = np.sqrt(np.maximum(radius**2 - closest**2, 0.0))
    exit_depth = along + reach
    hits = (closest <= radius) & (along > 0)
    length = np.ceil((exit_depth + search.tail_m) / 10.0) * 10.0
    length = np.clip(length, search.minimum_length_m, math.inf if beyond else maximum)
    if not beyond:
        hits &= exit_depth + search.tail_m <= maximum + 1e-6
    collar_index, vector_index = np.nonzero(hits)
    return (
        collars[collar_index],
        vectors[vector_index],
        length[collar_index, vector_index],
        collar_index,
    )


def _trimmed(model, starts, vectors, lengths, ends, search) -> np.ndarray:
    """Each path's length stopped at the farthest of ``ends`` (:class:`HoleEnd`): past the last
    of a stop's cells its path meets by the stop's ``past_m``, rounded up to 10 m, held between
    the minimum length and the path's own ``lengths``. A path meeting none of the cells keeps
    the minimum length."""

    trimmed = np.zeros(len(starts))
    step = search.step_m
    for start in range(0, len(starts), 4096):
        stop = min(start + 4096, len(starts))
        depths = np.arange(step / 2, float(lengths[start:stop].max()), step)
        points = starts[start:stop, None, :] + depths[None, :, None] * vectors[start:stop, None, :]
        index = model.cell_index(points.reshape(-1, 3)).reshape(stop - start, len(depths))
        valid = (index >= 0) & (depths[None, :] <= lengths[start:stop, None])
        cell = np.maximum(index, 0)
        need = np.zeros(stop - start)
        for end in ends:
            inside = valid & np.asarray(end.cells, bool)[cell]
            last = len(depths) - 1 - np.argmax(inside[:, ::-1], axis=1)
            reached = np.where(inside.any(axis=1), depths[last] + step / 2 + end.past_m, 0.0)
            need = np.maximum(need, reached)
        trimmed[start:stop] = np.ceil(need / 10.0 - 1e-9) * 10.0
    return np.clip(trimmed, search.minimum_length_m, lengths)


def _path_samples(collar, vector, length, step):
    depths = np.arange(step / 2, length, step)
    return depths, points_along(collar, vector, depths)


def design_samples(row, search) -> tuple[np.ndarray, np.ndarray]:
    """A design's planned path sampled every ``search.step_m``, at the middle of each step: the
    depths along the hole and the points, as a design's cells are read."""

    collar = np.array([row["easting"], row["northing"], row["rl_m"]], dtype=float)
    vector = directions(row["azimuth_deg"], -row["dip_deg"])
    return _path_samples(collar, vector, float(row["planned_depth_m"]), search.step_m)


def design_path(row, search) -> np.ndarray:
    """The planned path of a design (``easting``, ``northing``, ``rl_m``, ``azimuth_deg``,
    ``dip_deg`` negative down, ``planned_depth_m``): its collar and its end, the straight line a
    planned hole follows. ``search`` is not read; a path is the same at every sampling step."""

    collar = np.array([row["easting"], row["northing"], row["rl_m"]], dtype=float)
    vector = directions(row["azimuth_deg"], -row["dip_deg"])
    return np.vstack([collar, collar + vector * float(row["planned_depth_m"])])


def segments_of(paths) -> tuple[np.ndarray, np.ndarray]:
    """The segments of ``paths``, each a polyline of (k, 3) vertices (a single vertex a point),
    as (m, 3) starts and ends."""

    starts, ends = [], []
    for path in paths:
        vertices = np.asarray(path, dtype=float).reshape(-1, 3)
        if len(vertices) == 1:
            starts.append(vertices)
            ends.append(vertices)
        elif len(vertices):
            starts.append(vertices[:-1])
            ends.append(vertices[1:])
    if not starts:
        return np.zeros((0, 3)), np.zeros((0, 3))
    return np.concatenate(starts), np.concatenate(ends)


def segment_distances(p0, p1, q0, q1) -> np.ndarray:
    """The least distance between segments ``p0``-``p1`` and ``q0``-``q1`` (arrays of points
    broadcast against each other), measured exactly: the closest points of two segments
    (Ericson 2005, Real-Time Collision Detection, section 5.1.9), clamped to each segment, a
    segment of no length a point, and parallel segments handled by fixing one end."""

    p0, p1, q0, q1 = (np.asarray(v, dtype=float) for v in (p0, p1, q0, q1))
    d1, d2, r = p1 - p0, q1 - q0, p0 - q0
    a = np.einsum("...i,...i", d1, d1)
    e = np.einsum("...i,...i", d2, d2)
    f = np.einsum("...i,...i", d2, r)
    c = np.einsum("...i,...i", d1, r)
    b = np.einsum("...i,...i", d1, d2)
    tiny = 1e-12
    point_p, point_q = a <= tiny, e <= tiny
    safe_a, safe_e = np.where(point_p, 1.0, a), np.where(point_q, 1.0, e)
    denominator = a * e - b * b
    general = denominator > tiny * np.maximum(a * e, tiny)
    s = np.where(general, np.clip((b * f - c * e) / np.where(general, denominator, 1.0), 0, 1), 0)
    t = (b * s + f) / safe_e
    below, above = t < 0.0, t > 1.0
    s = np.where(
        below, np.clip(-c / safe_a, 0, 1), np.where(above, np.clip((b - c) / safe_a, 0, 1), s)
    )
    t = np.clip(t, 0.0, 1.0)
    # A segment of no length is a point: the other's nearest point to it.
    s = np.where(point_p, 0.0, np.where(point_q, np.clip(-c / safe_a, 0, 1), s))
    t = np.where(point_q, 0.0, np.where(point_p, np.clip(f / safe_e, 0, 1), t))
    gap = (p0 + d1 * s[..., None]) - (q0 + d2 * t[..., None])
    return np.sqrt(np.einsum("...i,...i", gap, gap))


def clearance(path, segments: tuple[np.ndarray, np.ndarray]) -> float:
    """The least distance between the polyline ``path`` and the ``segments``
    (:func:`segments_of`); infinite where there are none."""

    starts, ends = segments
    p0, p1 = segments_of([path])
    if not len(starts) or not len(p0):
        return math.inf
    return float(segment_distances(p0[:, None], p1[:, None], starts[None], ends[None]).min())


def paths_apart(path, other, minimum_m: float) -> bool:
    """Whether two paths keep at least ``minimum_m`` from each other everywhere along both.

    Measured exactly between their segments, their ends included (:func:`clearance`): the
    nearest of points sampled along two continuous paths is only an upper bound on how close
    they come, and could pass two holes that meet between samples (audit DRL-07)."""

    return clearance(path, segments_of([other])) >= minimum_m


def _planned_hits(model, collar, vector, length, region_mask, normals, search):
    """The samples along a planned path, which of them lie in the grid, their cells, where each
    realisation's target in the region is met, its target metres and its true width (the
    metres times ``|d . n|`` where the realisation's target in the region is planar)."""

    depths, points = _path_samples(collar, vector, length, search.step_m)
    index = model.cell_index(points)
    inside = index >= 0
    safe = np.where(inside, index, 0)
    in_region = inside & region_mask[safe]
    hits = model.target[:, safe] & in_region[None, :]
    metres = hits.sum(axis=1) * search.step_m
    factor = np.abs(normals @ vector)
    factor = np.where(np.isfinite(factor), factor, 1.0)
    return depths, inside, safe, hits, metres, metres * factor


def realisation_widths(model, row, region, search) -> np.ndarray:
    """Each realisation's true width of target along the planned path of the design ``row``,
    counted on the scoring mask and normals of the region it is aimed at as
    :func:`search_region` left them, as :func:`evaluate_path` counts it."""

    collar = np.array([row["easting"], row["northing"], row["rl_m"]], dtype=float)
    vector = directions(row["azimuth_deg"], -row["dip_deg"])
    return _planned_hits(
        model,
        collar,
        vector,
        float(row["planned_depth_m"]),
        region["scoring_mask"],
        region["normals"],
        search,
    )[-1]


def _by_type(name: str, model, hit) -> dict[str, str]:
    """``{name: <JSON>}`` holding the share of each deposit type's realisations in which the
    hole meets its target, where the realisations carry deposit types; nothing where they do
    not, so a run without them writes the columns it always wrote."""

    shares = model.share_by_type(hit)
    if not shares:
        return {}
    return {name: json.dumps({key: round(value, 6) for key, value in shares.items()})}


def weighted_quantiles(values, weights, quantiles):
    values = np.asarray(values, dtype=float)
    finite = np.isfinite(values)
    if not finite.any():
        return [float("nan")] * len(quantiles)
    v, w = values[finite], np.asarray(weights, dtype=float)[finite]
    order = np.argsort(v)
    cumulative = np.cumsum(w[order]) / w.sum()
    return [
        float(v[order][np.searchsorted(cumulative, q, side="left").clip(0, len(v) - 1)])
        for q in quantiles
    ]


def evaluate_path(
    model,
    collar,
    vector,
    length,
    region_mask,
    normals,
    search,
    *,
    seed,
    geometry=None,
    channel=None,
):
    """Everything the realisations predict for one complete hole design.

    Target metres are counted only inside the region the hole is aimed at; the true-width
    factor ``|d . n|`` applies where that realisation's target is planar. The predicted log is
    the geological class and target flag in each ``bin_m`` bin. The expected information gain
    about the competing interpretations is that of the log the hole would read through
    ``channel`` (``information.LoggingChannel``; the search's declared one where none is
    given). With the region's ``geometry`` the design also carries its crossing angle, true
    thickness and crossing penalty (:func:`_crossing`).

    The information gain is a sampled estimate, returned with its standard error and sample
    count. ``seed`` fixes the stream it samples: designs that are compared must be given the
    same one, so that what differs between their gains is the designs and not the draws
    (``information.expected_information_gain``).
    """

    from mining_pipeline.core.drilling.information import expected_information_gain

    depths, inside, safe, hits, metres, true_width = _planned_hits(
        model, collar, vector, length, region_mask, normals, search
    )
    w = model.weights
    entry = np.where(hits.any(axis=1), depths[np.argmax(hits, axis=1)] - search.step_m / 2, np.nan)
    last = hits.shape[1] - 1 - np.argmax(hits[:, ::-1], axis=1)
    exit_ = np.where(hits.any(axis=1), depths[last] + search.step_m / 2, np.nan)
    per_bin = max(1, int(round(search.bin_m / search.step_m)))
    bins = int(math.ceil(len(depths) / per_bin))
    centre_sample = np.minimum(np.arange(bins) * per_bin + per_bin // 2, len(depths) - 1)
    unit = model.classes[:, safe[centre_sample]][model.geology_index].astype(int)
    unit = np.where(inside[centre_sample][None, :], unit, -1)
    unit = np.where(unit < 0, len(model.class_names), unit)
    padded = np.zeros((hits.shape[0], bins * per_bin), dtype=bool)
    padded[:, : hits.shape[1]] = hits
    flag = padded.reshape(hits.shape[0], bins, per_bin).any(axis=2)
    outcome = unit * 2 + flag
    information = expected_information_gain(
        outcome,
        w,
        model.groups,
        classes=len(model.class_names) + 1,
        channel=search.declared_channel() if channel is None else channel,
        samples=search.information_samples,
        seed=seed,
    )
    uncommitted = model.plausibility_mean[safe] - model.belief_mean[safe]
    unknown_fraction = float(np.mean(np.where(inside, uncommitted > 0.8, True)))
    p10, p50, p90 = weighted_quantiles(metres, w, (0.1, 0.5, 0.9))
    entry_q = weighted_quantiles(entry, w, (0.1, 0.5, 0.9))
    exit_q = weighted_quantiles(exit_, w, (0.1, 0.5, 0.9))
    on_target = hits.any(axis=0)
    support = {}
    for name in model.source_target_mean:
        if on_target.any():
            cells = safe[on_target]
            support[name] = float(
                np.mean(
                    model.source_target_mean[name][cells] - model.source_against_mean[name][cells]
                )
            )
        else:
            support[name] = float("nan")
    hit = true_width >= search.minimum_target_m
    return {
        "expected_target_m": float(w @ metres),
        "expected_true_width_m": float(w @ true_width),
        "hit_fraction": float(w @ hit),
        **_by_type("hit_fraction_by_type", model, hit),
        "target_m_p10": p10,
        "target_m_p50": p50,
        "target_m_p90": p90,
        "entry_m_p10": entry_q[0],
        "entry_m_p50": entry_q[1],
        "entry_m_p90": entry_q[2],
        "exit_m_p10": exit_q[0],
        "exit_m_p50": exit_q[1],
        "exit_m_p90": exit_q[2],
        "planar_fraction": float(w @ np.isfinite(normals[:, 0])),
        "information_gain_nats": information.nats,
        "information_gain_se_nats": information.standard_error,
        "information_samples": information.samples,
        "unknown_path_fraction": unknown_fraction,
        "path_conflict_mean": float(np.mean(model.conflict_mean[safe][inside]))
        if inside.any()
        else float("nan"),
        **_crossing(geometry, normals, vector, metres, w),
        "source_balance": support,
        "outcome": outcome.astype(np.int16),
    }


def search_region(
    model,
    region,
    *,
    eligible,
    terrain,
    boundary,
    rigs: list[Rig],
    search,
    existing=None,
    seed,
    channel=None,
    screen=None,
    access=None,
    reach=None,
    relax_sites: bool = False,
    relax_limits: bool = False,
    ends: tuple[HoleEnd, ...] = (),
):
    """Every feasible complete design aimed at one target region, screened then fully scored.

    Collars are laid on a square grid of ``collar_spacing_m`` within reach of the region and
    kept where the rules allow, applied in turn: inside ``boundary``, on ``terrain`` (which may
    be a finer surface laid over the extent's, ``InsetTerrain``), no steeper than
    ``maximum_terrain_slope_deg`` across :data:`SLOPE_BASELINE_M`, where ``access`` (a
    ``collar_sites.SiteAccess``) is declared, outside its no-go areas and within its distance of a
    track, and, where ``reach`` (a ``site_reach.Reach``) applies, where a vehicle can drive to it.
    How many sites each rule removed is kept on ``region`` (``collar_sites``). ``relax_sites``
    sets the slope limit and the vehicle reach aside, every other rule held: the search a ground
    is given again where no site met them (``drill_context.search_ground``, which flags what each
    design's collar breaks). ``relax_limits`` sets aside, beside those two, the hole's limits:
    the maximum length (``maximum_length_m`` and the rigs' depth limits), the rigs' inclinations
    and the separation from ``existing`` (the paths a design keeps clear of, each a polyline,
    measured exactly by :func:`clearance`), holding the boundary, the terrain, the declared access
    and the path below the ground: the last search a deposit-body ground is given where nothing
    else gave a hole through its body. A design no declared rig takes then names its rig
    :data:`NO_RIG_NAME`.

    A path is drilled until it leaves the region's bounding sphere and ``tail_m`` beyond, so it
    clears whatever of the region lies past it; with ``ends`` (:class:`HoleEnd`) it stops at the
    farthest of them instead (the deposit-body holes: their body's exit plus the tail, or the
    deepest ground a geophysical model sees, the review of 9 December 2026), and the length to
    the sphere, held at the hole's maximum, is kept as the design's ``extension_depth_m``, the
    extension a hole may be drilled on to where its core asks for it. A path is dropped only
    where its stopped length breaks the maximum.

    Screening uses persistence along the path, which is the exact expected target length over
    the realisations, so no design is dropped for a reason the full evaluation would reverse.
    ``screen`` (one value per cell) replaces the persistence where a region is aimed at ground
    no realisation makes a target in (``hole_tiers``' best exploration grounds): there every
    path's persistence is nothing, and the screen ranks the paths by what they are aimed at.
    With crossing weights declared, a tabular region is screened on what its ranking weighs
    instead: the expected length times the sine of the crossing angle (true thickness) and the
    largest crossing penalty. Screening on length alone would keep only the holes running down
    the plane, and the ranking could never choose a hole across it.

    Designs are scored on the region's :func:`scoring_mask` within ``eligible``. The mask and
    the realisations' normals within it are kept on ``region`` (``scoring_mask``, ``normals``)
    for :func:`deviation_intervals`, so a programme hole's deviated forecast is scored exactly
    as its planned path was.

    Every design's information gain is that of the log read through ``channel``, estimated on
    the stream ``seed`` fixes (:func:`evaluate_path`); regions whose designs are ranked together
    are searched with one seed and one channel.
    """

    from shapely.geometry import LineString

    cells = region["cells"]
    mask = scoring_mask(model, cells, eligible, search)
    region["scoring_mask"] = mask
    centres = model.centres()
    centroid = region["centroid"]
    radius = float(np.max(np.linalg.norm(centres[mask] - centroid, axis=1))) + model.grid.cell
    relax_sites = relax_sites or relax_limits
    maximum = (
        math.inf
        if relax_limits
        else min(search.maximum_length_m, max(rig.limit(search.core_size) for rig in rigs))
    )
    depth_below = float(np.nanmax(terrain(centroid[None, 0], centroid[None, 1])) - centroid[2])
    spread = max(depth_below, 0.0) / math.tan(math.radians(min(search.inclinations_deg))) + radius
    xs = np.arange(centroid[0] - spread, centroid[0] + spread + 1e-6, search.collar_spacing_m)
    ys = np.arange(centroid[1] - spread, centroid[1] + spread + 1e-6, search.collar_spacing_m)
    gx, gy = np.meshgrid(xs, ys)
    gx, gy = gx.ravel(), gy.ravel()
    keep = np.hypot(gx - centroid[0], gy - centroid[1]) <= spread
    gx, gy = gx[keep], gy[keep]
    from shapely import contains_xy

    keep = contains_xy(boundary, gx, gy)
    counts = {"sites": int(len(gx)), "outside_boundary": int((~keep).sum())}
    gx, gy = gx[keep], gy[keep]
    gz = np.asarray(terrain(gx, gy), dtype=float)
    slope = collar_slopes(terrain, gx, gy)
    finite = np.isfinite(gz) & np.isfinite(slope)
    keep = finite & (slope <= search.maximum_terrain_slope_deg)
    counts["off_terrain"] = int((~finite).sum())
    counts["too_steep"] = int((finite & ~keep).sum())
    if relax_sites:
        keep = finite.copy()
    if access is not None:
        keep, refused = access.screen(gx, gy, keep)
        counts.update(refused)
    if reach is not None and not relax_sites:
        keep, refused = reach.screen(gx, gy, keep)
        counts.update(refused)
    counts["kept"] = int(keep.sum())
    if isinstance(terrain, InsetTerrain):
        counts["kept_on_site_terrain"] = int((keep & terrain.covers(gx, gy)).sum())
    region["collar_sites"] = counts
    collars = np.column_stack((gx[keep], gy[keep], gz[keep]))
    if not len(collars):
        return pd.DataFrame(), {}
    azimuths = np.arange(0.0, 360.0, search.azimuth_step_deg)
    inclinations = np.asarray(
        [
            d
            for d in search.inclinations_deg
            if relax_limits
            or any(r.minimum_inclination_deg <= d <= r.maximum_inclination_deg for r in rigs)
        ],
        dtype=float,
    )
    starts, vectors, lengths, _ = _candidate_rays(
        collars, centroid, radius, azimuths, inclinations, search, maximum, beyond=bool(ends)
    )
    extensions = None
    if ends and len(starts):
        extensions = np.minimum(lengths, maximum)
        lengths = _trimmed(model, starts, vectors, lengths, ends, search)
        kept = lengths <= maximum + 1e-6
        starts, vectors, lengths, extensions = (
            starts[kept],
            vectors[kept],
            lengths[kept],
            extensions[kept],
        )
    if not len(starts):
        return pd.DataFrame(), {}
    normals = region_orientations(model, np.flatnonzero(mask))
    region["normals"] = normals
    if "geometry" not in region:
        region["geometry"] = region_geometry(model, region["region_id"], cells, normals=normals)
    geometry = region["geometry"]
    expected = np.zeros(len(starts))
    regional = np.where(mask, model.persistence if screen is None else screen, 0.0)
    for start in range(0, len(starts), 4096):
        stop = min(start + 4096, len(starts))
        longest = float(lengths[start:stop].max())
        depths = np.arange(search.step_m / 2, longest, search.step_m)
        points = starts[start:stop, None, :] + depths[None, :, None] * vectors[start:stop, None, :]
        index = model.cell_index(points.reshape(-1, 3)).reshape(stop - start, len(depths))
        valid = (index >= 0) & (depths[None, :] <= lengths[start:stop, None])
        expected[start:stop] = (
            np.where(valid, regional[np.maximum(index, 0)], 0.0).sum(axis=1) * search.step_m
        )
    score = expected
    crossing = tuple(search.crossing_weights)
    if crossing and geometry.normal is not None:
        sine = np.abs(vectors @ geometry.normal)
        score = expected * sine / search.reference_target_m - max(crossing) * (1.0 - sine)
    order = np.argsort(-score, kind="stable")
    order = order[expected[order] > 0][: search.screen_paths * 4]
    kept_clear = segments_of(existing or ())
    rows, outcomes = [], {}
    for k in order:
        if len(rows) >= search.screen_paths:
            break
        collar, vector, length = starts[k], vectors[k], float(lengths[k])
        if not trajectories_below_terrain(collar, vector, length, terrain, step=search.step_m)[0]:
            continue
        end = collar + vector * length
        if not boundary.covers(LineString([collar[:2], end[:2]])):
            continue
        inclination = float(-math.degrees(math.asin(vector[2])))
        suitable = [r for r in rigs if r.accepts(search.core_size, round(inclination, 6), length)]
        if not suitable and not relax_limits:
            continue
        if len(kept_clear[0]) and not relax_limits:
            path = np.vstack([collar, collar + vector * length])
            if clearance(path, kept_clear) < search.minimum_separation_m:
                continue
        scored = evaluate_path(
            model,
            collar,
            vector,
            length,
            mask,
            normals,
            search,
            seed=seed,
            geometry=geometry,
            channel=channel,
        )
        azimuth = float(math.degrees(math.atan2(vector[0], vector[1])) % 360.0)
        design_id = f"{region['region_id']}-{len(rows) + 1:04d}"
        outcomes[design_id] = scored.pop("outcome")
        balance = scored.pop("source_balance")
        rows.append(
            {
                "design_id": design_id,
                "region_id": region["region_id"],
                "easting": float(collar[0]),
                "northing": float(collar[1]),
                "rl_m": float(collar[2]),
                "azimuth_deg": round(azimuth, 3),
                "dip_deg": -round(inclination, 3),
                "planned_depth_m": length,
                **({"extension_depth_m": float(extensions[k])} if extensions is not None else {}),
                "terrain_slope_deg": float(
                    collar_slopes(terrain, collar[None, 0], collar[None, 1])[0]
                ),
                **site_fields(terrain, access, collar, reach),
                "rig": suitable[0].name if suitable else NO_RIG_NAME,
                "screen_expected_target_m": float(expected[k]),
                **scored,
                **{f"source_balance_{name}": value for name, value in balance.items()},
            }
        )
    return pd.DataFrame(rows), outcomes


def declared_design(
    model,
    region,
    declared,
    *,
    eligible,
    terrain,
    boundary,
    rigs: list[Rig],
    search,
    seed,
    channel=None,
    access=None,
    reach=None,
):
    """A hole someone proposes, scored exactly as a searched design aimed at ``region`` is.

    ``declared`` gives ``hole_id``, the collar ``easting`` and ``northing``, ``azimuth_deg``
    (grid), ``dip_deg`` (negative down) and ``length_m``; the collar stands on ``terrain``. The
    hole is scored on the region's :func:`scoring_mask` and the realisations' normals within it,
    the same as :func:`search_region` leaves on ``region`` (they are made here when the region
    was not searched). A searched design must pass the boundary, terrain, access, rig and
    separation limits to be kept; a declared one is scored whatever it fails and is never moved,
    and says what it fails in ``below_terrain``, ``inside_boundary``, ``rig`` (empty when no rig
    takes it), where ``access`` is declared, ``access_status``, and, where ``reach`` applies,
    ``reachable``. Its
    information gain is estimated on the stream ``seed`` fixes: given the searched designs'
    seed and ``channel``, a declared hole on a searched design's path gets that design's gain.
    Returns the scored row and the predicted outcome per realisation and bin.
    """

    from shapely.geometry import LineString

    if "scoring_mask" not in region:
        region["scoring_mask"] = scoring_mask(model, region["cells"], eligible, search)
    mask = region["scoring_mask"]
    if "normals" not in region:
        region["normals"] = region_orientations(model, np.flatnonzero(mask))
    if "geometry" not in region:
        region["geometry"] = region_geometry(
            model, region["region_id"], region["cells"], normals=region["normals"]
        )
    easting, northing = float(declared["easting"]), float(declared["northing"])
    rl = float(np.asarray(terrain(np.array([easting]), np.array([northing])), dtype=float)[0])
    if not math.isfinite(rl):
        raise ValueError(f"{declared['hole_id']}: the terrain has no elevation at the collar")
    collar = np.array([easting, northing, rl])
    azimuth, dip = float(declared["azimuth_deg"]), float(declared["dip_deg"])
    length = float(declared["length_m"])
    vector = directions(azimuth, -dip)
    scored = evaluate_path(
        model,
        collar,
        vector,
        length,
        mask,
        region["normals"],
        search,
        seed=seed,
        geometry=region["geometry"],
        channel=channel,
    )
    outcome = scored.pop("outcome")
    balance = scored.pop("source_balance")
    suitable = [r for r in rigs if r.accepts(search.core_size, round(-dip, 6), length)]
    end = collar + vector * length
    return {
        "design_id": str(declared["hole_id"]),
        "region_id": region["region_id"],
        "easting": easting,
        "northing": northing,
        "rl_m": rl,
        "azimuth_deg": azimuth,
        "dip_deg": dip,
        "planned_depth_m": length,
        "terrain_slope_deg": float(collar_slopes(terrain, collar[None, 0], collar[None, 1])[0]),
        **site_fields(terrain, access, collar, reach),
        "rig": suitable[0].name if suitable else "",
        "below_terrain": bool(
            trajectories_below_terrain(collar, vector, length, terrain, step=search.step_m)[0]
        ),
        "inside_boundary": bool(boundary.covers(LineString([collar[:2], end[:2]]))),
        **scored,
        **{f"source_balance_{name}": value for name, value in balance.items()},
        "basis": str(declared.get("basis", "")),
    }, outcome


def pareto_front(
    table,
    maximise=("expected_true_width_m", "information_gain_nats"),
    minimise=("planned_depth_m",),
):
    """Rows no other row beats on every objective at once, with one row of each set tied on
    every objective: the first by design id, else by position.

    Rows tied on every objective are one choice by every measure the front compares (every
    azimuth from the one collar a small ground allows ties so), and keeping each would list the
    same choice many times over in the packages' tables, plans and the 3-D view. The first by
    design id is the one each tier's ranking puts first among them, so a tied programme hole
    keeps its place on the front."""

    values = np.column_stack(
        [table[c].to_numpy(float) for c in maximise] + [-table[c].to_numpy(float) for c in minimise]
    )
    dominated = np.zeros(len(values), dtype=bool)
    for i in range(len(values)):
        better_or_equal = (values >= values[i]).all(axis=1)
        strictly = (values > values[i]).any(axis=1)
        dominated[i] = bool((better_or_equal & strictly).any())
    order = (
        np.argsort(table["design_id"].astype(str).to_numpy(), kind="stable")
        if "design_id" in table
        else np.arange(len(values))
    )
    seen: set[bytes] = set()
    for i in order:
        if dominated[i]:
            continue
        key = values[i].tobytes()
        if key in seen:
            dominated[i] = True
        else:
            seen.add(key)
    return ~dominated


def rank_designs(table, search):
    """Utility under every swept trade-off, and how often each design stays in the top ``k``.

    ``U = E[true width]/m_ref + lambda * EIG - mu * length/L_ref - kappa * crossing penalty``,
    where the crossing penalty (one minus the expected sine of the crossing angle) is zero for
    volume targets and ``kappa`` is swept only when ``crossing_weights`` are declared. The
    swept weights are reported with the result; no single combination is privileged.
    """

    frame = table.copy()
    if frame.empty:
        return frame
    crossing = tuple(search.crossing_weights)
    frame["pareto_optimal"] = (
        pareto_front(frame, minimise=("planned_depth_m", "crossing_penalty"))
        if crossing
        else pareto_front(frame)
    )
    in_top = np.zeros(len(frame))
    utilities = []
    for lam in search.information_weights:
        for mu in search.length_weights:
            for kappa in crossing or (0.0,):
                utility = (
                    frame["expected_true_width_m"] / search.reference_target_m
                    + lam * frame["information_gain_nats"]
                    - mu * frame["planned_depth_m"] / search.reference_length_m
                )
                if kappa:
                    utility = utility - kappa * frame["crossing_penalty"]
                utilities.append(utility.to_numpy())
                ranks = (-utility).rank(method="min").to_numpy()
                in_top += ranks <= search.top_k
    frame["top_k_share"] = in_top / len(utilities)
    frame["utility_median"] = np.median(np.vstack(utilities), axis=0)
    return in_order(frame, DESIGN_ORDER)


#: The order :func:`rank_designs` puts designs in, best first: each column with whether it
#: ascends.
DESIGN_ORDER = (
    ("pareto_optimal", False),
    ("top_k_share", False),
    ("utility_median", False),
    ("design_id", True),
)


def in_order(frame, order):
    """``frame`` sorted by ``order`` (each column with whether it ascends), stably, its index
    reset."""

    return frame.sort_values(
        [column for column, _ in order],
        ascending=[ascending for _, ascending in order],
        kind="stable",
    ).reset_index(drop=True)


def select_programme(
    ranked,
    outcomes,
    model,
    search,
    *,
    seed,
    information_weight=1.0,
    length_weight=1.0,
    crossing_weight=None,
    channel=None,
):
    """Greedy sequential choice of holes by marginal utility, information counted jointly.

    Each step adds the design with the largest ``E[true width]/m_ref + lambda * [I(K; Y_S, Y_h)
    - I(K; Y_S)] - mu * length/L_ref - kappa * crossing penalty``, never within the minimum
    separation of a chosen hole. ``kappa`` defaults to one when crossing weights are declared,
    like the other weights, and to zero otherwise. Information already bought by earlier holes
    is not paid for twice.

    Greedy choice is a heuristic here, with no bound on how far its set falls short of the
    best. The constant-factor bound for greedy choice (Nemhauser, Wolsey and Fisher 1978;
    Krause and Guestrin 2005) needs a submodular objective, and the information about the
    interpretation group is submodular only where the holes' logs are independent given the
    group. They are not: realisations within one group differ, so what one hole logs says
    something about what another will. The utility also subtracts length, and the minimum
    separation forbids some sets, neither of which the bound allows for.

    Every joint gain, of every candidate in every step, is that of the logs read through
    ``channel`` (the search's declared one where none is given), estimated on the stream
    ``seed`` fixes. A candidate's log follows the chosen holes' logs, so ``I(K; Y_S, Y_h)`` and
    ``I(K; Y_S)`` sample the same realisations and read the chosen holes' bins alike: their
    difference carries only the error of the paired samples (``marginal_information_se_nats``),
    and two candidates with the same predicted log tie exactly. Estimated each from draws of
    its own, the difference of two gains had more error than close candidates differ by.
    """

    from mining_pipeline.core.drilling.information import (
        expected_information_gain,
        joint_predictions,
    )

    if ranked.empty:
        return ranked
    if crossing_weight is None:
        crossing_weight = 1.0 if tuple(search.crossing_weights) else 0.0
    if channel is None:
        channel = search.declared_channel()
    classes = len(model.class_names) + 1
    chosen: list[dict] = []
    chosen_paths: list[np.ndarray] = []
    current = None
    pool = ranked.copy()
    wanted = search.initial_holes + search.reserve_holes
    while len(chosen) < wanted and len(pool):
        best, best_gain, best_information = None, -np.inf, None
        bought = 0.0 if current is None else current.nats
        for row in pool.to_dict("records"):
            points = design_path(row, search)
            if not all(
                paths_apart(points, other, search.minimum_separation_m) for other in chosen_paths
            ):
                continue
            joint = joint_predictions(
                *[outcomes[c["design_id"]] for c in chosen], outcomes[row["design_id"]]
            )
            information = expected_information_gain(
                joint,
                model.weights,
                model.groups,
                classes=classes,
                channel=channel,
                samples=search.information_samples,
                seed=seed,
            )
            gain = (
                row["expected_true_width_m"] / search.reference_target_m
                + information_weight * (information.nats - bought)
                - length_weight * row["planned_depth_m"] / search.reference_length_m
            )
            if crossing_weight:
                gain -= crossing_weight * row["crossing_penalty"]
            if gain > best_gain:
                best, best_gain, best_information = row, gain, information
        if best is None or best_information is None:
            break
        added = best_information.minus(current)
        chosen_paths.append(design_path(best, search))
        rank = len(chosen) + 1
        chosen.append(
            dict(
                best,
                programme_rank=rank,
                drill_hole_id=f"{search.hole_id_prefix}-{rank:02d}",
                stage="INITIAL" if rank <= search.initial_holes else "RESERVE",
                marginal_information_nats=added.nats,
                marginal_information_se_nats=added.standard_error,
                cumulative_information_nats=best_information.nats,
                cumulative_information_se_nats=best_information.standard_error,
                marginal_utility=best_gain,
            )
        )
        current = best_information
        pool = pool[pool.design_id != best["design_id"]]
    return pd.DataFrame(chosen)


def deviated_paths(row, search, *, rng) -> tuple[np.ndarray, np.ndarray]:
    """A design's plausible drilled paths: ``search.deviation_draws`` paths, each set out with
    ``setout_sd_m`` horizontal error and drilled with the declared random-walk deviation, sampled
    every ``step_m`` along the hole; returns the depths and the (draws, depths, 3) points."""

    depths = np.arange(search.step_m / 2, row["planned_depth_m"], search.step_m)
    collar = [row["easting"], row["northing"], row["rl_m"]]
    paths = drawn_paths(
        collar, row["azimuth_deg"], -row["dip_deg"], row["planned_depth_m"], depths, search, rng=rng
    )
    return depths, paths


def drawn_paths(
    collar, azimuth_deg, dip_deg, length_m, depths, search: TrajectorySearch, *, rng
) -> np.ndarray:
    """(``search.deviation_draws``, len(depths), 3) plausible drilled paths of a hole planned
    straight from ``collar`` at ``azimuth_deg`` and ``dip_deg`` (positive down) for ``length_m``:
    each set out with ``setout_sd_m`` horizontal error and drilled with the declared random-walk
    deviation. The calculation's forecasts and grades and the packages' envelopes all draw
    their paths here, in this order of draws from ``rng``."""

    from mining_pipeline.core.drilling.trajectories import DeviationModel, desurvey, deviation_draws

    draws = search.deviation_draws
    deviation = DeviationModel(search.sd_azimuth_deg_per_100m, search.sd_dip_deg_per_100m)
    md, azimuth, dip = deviation_draws(
        azimuth_deg, dip_deg, length_m, deviation, draws=draws, rng=rng
    )
    collars = np.tile(np.asarray(collar, dtype=float), (draws, 1))
    collars[:, :2] += rng.normal(0.0, search.setout_sd_m, (draws, 2))
    return desurvey(collars, md, azimuth, dip, depths)


def deviation_intervals(model, row, region, search, *, rng):
    """Target intervals of one design across realisations and plausible deviated paths.

    The planned hole is set out with ``setout_sd_m`` horizontal error and drilled with the
    declared random-walk deviation; each realisation meets one drawn path. Quantiles are over
    that joint spread, not over geology alone. ``region`` is the region the design is aimed at
    as :func:`search_region` left it, and target counts on its ``scoring_mask``, as on the
    planned path.

    A hit is judged on true width, as :func:`evaluate_path` judges the planned path: the target
    metres where a realisation's target in the region is not planar, else the sum over target
    samples of the sample length times ``|t . n|``, with ``n`` the realisation's normal and ``t``
    the drawn path's own direction at the sample. Deviation turns the hole as well as moving
    it, and across a plane met at a low angle a degree or two of turn changes the true width
    noticeably; along a straight path the sum is the planned ``metres * |d . n|``.
    """

    region_mask = region["scoring_mask"]
    normals = region["normals"]
    draws = search.deviation_draws
    depths, paths = deviated_paths(row, search, rng=rng)
    pick = rng.integers(0, draws, model.count)
    index = model.cell_index(paths[pick].reshape(-1, 3)).reshape(model.count, len(depths))
    inside = index >= 0
    safe = np.where(inside, index, 0)
    hits = model.target[np.arange(model.count)[:, None], safe] & inside & region_mask[safe]
    metres = hits.sum(axis=1) * search.step_m
    tangents = np.gradient(paths, axis=1)
    tangents /= np.linalg.norm(tangents, axis=2, keepdims=True)
    planar = np.isfinite(normals).all(axis=1)
    across = np.abs(
        np.einsum("rsk,rk->rs", tangents[pick], np.where(planar[:, None], normals, 0.0))
    )
    true_width = np.where(planar, (hits * across).sum(axis=1) * search.step_m, metres)
    entry = np.where(hits.any(axis=1), depths[np.argmax(hits, axis=1)] - search.step_m / 2, np.nan)
    last = hits.shape[1] - 1 - np.argmax(hits[:, ::-1], axis=1)
    exit_ = np.where(hits.any(axis=1), depths[last] + search.step_m / 2, np.nan)
    w = model.weights
    hit = true_width >= search.minimum_target_m
    out = {
        "deviated_hit_fraction": float(w @ hit),
        **_by_type("deviated_hit_fraction_by_type", model, hit),
    }
    for name, values in (
        ("target_m", metres),
        ("true_width_m", true_width),
        ("entry_m", entry),
        ("exit_m", exit_),
    ):
        for q, value in zip(
            (10, 50, 90), weighted_quantiles(values, w, (0.1, 0.5, 0.9)), strict=True
        ):
            out[f"deviated_{name}_p{q}"] = value
    lateral = np.linalg.norm(paths[:, -1, :2] - paths[:, -1, :2].mean(axis=0), axis=1)
    out["toe_lateral_spread_p90_m"] = float(np.percentile(lateral, 90))
    factor = float(row.get("true_thickness_factor", float("nan")))
    if math.isfinite(factor):
        for q in (10, 50, 90):
            out[f"deviated_true_thickness_m_p{q}"] = out[f"deviated_target_m_p{q}"] * factor
    return out
