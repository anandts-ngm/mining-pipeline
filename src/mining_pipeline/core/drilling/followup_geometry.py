"""Straight-hole terrain constraints and closed-surface downhole intervals.

Coordinates and distances are metres in a common projected CRS and vertical datum.
These calculations intersect model geometry; they do not predict mineralisation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

from mining_pipeline.core.drilling.planning import directions, trajectories_below_terrain


@dataclass(frozen=True)
class MeshIntersection:
    status: Literal["HIT", "MISS", "UNAVAILABLE", "ERROR"]
    intervals: tuple[tuple[float, float], ...] = ()
    detail: str = ""


def mesh_intervals(ply_path, collar, end) -> MeshIntersection:
    """Intersect a finite segment with a closed manifold, keeping disjoint spans.

    Midpoint containment between boundary crossings handles segments beginning or
    ending inside the body and tangencies without assuming an even crossing count.
    """
    if not ply_path or not Path(str(ply_path)).is_file():
        return MeshIntersection("UNAVAILABLE", detail="body mesh is not on disk")
    origin, toe = np.asarray(collar, dtype=float), np.asarray(end, dtype=float)
    if origin.shape != (3,) or toe.shape != (3,) or not np.isfinite([origin, toe]).all():
        return MeshIntersection("ERROR", detail="non-finite or invalid segment coordinates")
    length = float(np.linalg.norm(toe - origin))
    if length <= 0:
        return MeshIntersection("ERROR", detail="segment has zero length")
    try:
        import pyvista as pv
    except ImportError:  # pragma: no cover - optional dependency
        return MeshIntersection("UNAVAILABLE", detail="PyVista is unavailable")
    try:
        mesh = pv.read(str(ply_path))
        if not isinstance(mesh, pv.PolyData) or not mesh.n_cells:
            return MeshIntersection("ERROR", detail="body mesh is not a nonempty surface")
        if not np.isfinite(mesh.points).all():
            return MeshIntersection("ERROR", detail="body mesh has non-finite coordinates")
        # Local double precision avoids ray-intersection precision loss at UTM offsets.
        mesh.points = np.asarray(mesh.points, dtype=float) - origin
        mesh = mesh.triangulate().clean()
        if mesh.n_open_edges or not mesh.is_manifold:
            return MeshIntersection("ERROR", detail="body mesh is open or non-manifold")
        areas = np.asarray(mesh.compute_cell_sizes()["Area"])
        if not len(areas) or np.any(areas <= 0):
            return MeshIntersection("ERROR", detail="body mesh has degenerate faces")
        vector = (toe - origin) / length
        points, _ = mesh.ray_trace([0.0, 0.0, 0.0], (toe - origin).tolist())
        crossings = np.asarray(points, dtype=float).reshape((-1, 3)) @ vector
        tolerance = max(1e-7, length * 1e-9)
        edges = np.sort(np.r_[0.0, np.clip(crossings, 0.0, length), length])
        edges = edges[np.r_[True, np.diff(edges) > tolerance]]
        if length - edges[-1] <= tolerance:
            edges[-1] = length
        else:
            edges = np.r_[edges, length]
        midpoints = ((edges[:-1] + edges[1:]) / 2)[:, None] * vector
        selected = pv.PolyData(midpoints).select_interior_points(
            mesh, method="cell_locator", locator_tolerance=1e-9, check_surface=True
        )["selected_points"]
        # Enclosure parity can include a ray running exactly along a surface edge.
        # Such a segment has no support in the body's interior, regardless of normals.
        distance = pv.PolyData(midpoints).compute_implicit_distance(mesh)["implicit_distance"]
        selected = selected & (np.abs(distance) > tolerance)
        spans: list[tuple[float, float]] = []
        for a, b, inside in zip(edges[:-1], edges[1:], selected, strict=True):
            if inside and b - a > tolerance:
                if spans and abs(spans[-1][1] - a) <= tolerance:
                    spans[-1] = (spans[-1][0], float(b))
                else:
                    spans.append((float(a), float(b)))
        return MeshIntersection(
            "HIT" if spans else "MISS",
            tuple(spans),
            "closed model mesh intersection"
            if spans
            else "planned segment misses the closed model mesh",
        )
    except Exception as exc:  # noqa: BLE001 - preserve a failed computation as a distinct outcome
        return MeshIntersection("ERROR", detail=f"mesh intersection failed: {type(exc).__name__}")


@dataclass(frozen=True)
class CollarGeometry:
    collar: tuple[float, float, float]
    end: tuple[float, float, float]
    aim_downhole_m: float
    planned_depth_m: float
    terrain_basis: str
    aim_residual_m: float


def solve_collar(aim, azimuth_deg, settings, terrain_of, fallback_ground) -> CollarGeometry:
    """Find a terrain collar whose forward straight hole reaches the explicit XYZ aim.

    The first bracketed terrain intersection along the backward ray is used. Search
    spacing is at most one metre and half the supplied DEM resolution. A 1 mm
    altitude residual is a numerical consistency check, not a survey accuracy claim.
    """
    from scipy.optimize import brentq

    aim = np.asarray(aim, dtype=float)
    vector = directions(azimuth_deg, -settings.dip_deg)
    if not np.isfinite(aim).all():
        raise ValueError("aim coordinates are not finite")
    if terrain_of is None:
        depth = (float(fallback_ground) - aim[2]) / -vector[2]
        basis = "ground elevation above the modelled top (no DEM; assumed level terrain)"
    else:
        resolution = float(getattr(terrain_of, "resolution_m", 2.0))
        if not np.isfinite(resolution) or resolution <= 0:
            raise ValueError("terrain resolution is invalid")
        step = min(1.0, resolution / 2)
        distances = np.linspace(
            0.0, settings.hole_max_m, int(np.ceil(settings.hole_max_m / step)) + 1
        )
        xyz = aim - distances[:, None] * vector
        ground = np.asarray(terrain_of(xyz[:, 0], xyz[:, 1]), dtype=float)
        if ground.shape != distances.shape:
            raise ValueError("terrain returned an invalid sampling shape")
        residuals = ground - xyz[:, 2]
        if not np.isfinite(residuals[0]) or residuals[0] <= 0:
            raise ValueError("terrain at the aim is unavailable or the aim is not below ground")
        crossings = np.flatnonzero(residuals <= 0)
        if not len(crossings):
            raise ValueError("no terrain collar reaches the aim within the hole length limit")
        index = int(crossings[0])
        if not np.isfinite(residuals[: index + 1]).all():
            raise ValueError("terrain has no data between the aim and collar")

        def residual(distance):
            point = aim - distance * vector
            return float(np.asarray(terrain_of([point[0]], [point[1]]))[0] - point[2])

        depth = brentq(residual, distances[index - 1], distances[index], xtol=1e-9)
        if not np.isfinite(residual(depth)) or abs(residual(depth)) > 1e-3:
            raise ValueError("terrain collar does not converge to the aim within 1 mm")
        basis = "DEM at collar"
    if not np.isfinite(depth) or not 0 < depth <= settings.hole_max_m:
        raise ValueError("no positive collar-to-aim distance within the hole length limit")
    collar = aim - depth * vector
    planned = min(settings.hole_max_m, max(settings.hole_min_m, depth + settings.hole_through_m))
    end = collar + planned * vector
    if (
        terrain_of is not None
        and not trajectories_below_terrain(collar, vector, planned, terrain_of, step=1.0)[0]
    ):
        raise ValueError(
            "planned collar-to-toe trajectory is above terrain or crosses terrain NoData"
        )
    return CollarGeometry(
        tuple(collar),
        tuple(end),
        float(depth),
        float(planned),
        basis,
        float(np.linalg.norm(collar + depth * vector - aim)),
    )
