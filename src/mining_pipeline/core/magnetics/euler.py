"""Euler deconvolution: source depths from the field and its gradients, independent of inversion.

Euler's homogeneity equation relates a potential-field anomaly and its three gradients to the
position of a simple source through a structural index N: 3 for a sphere or dipole, 2 for a pipe,
1 for a thin dyke or sill edge, 0 for a contact. Solved over a moving window it yields a cloud of
source positions whose depths do not depend on any inversion, which is why an industry review
expects them beside the inverted model.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

EULER_SUFFIX = "_Phase11_Magnetic_Euler_Solutions_v01"
SOLUTIONS_LAYER = "euler_solutions"
STRUCTURAL_INDEX_MEANING = {
    0.0: "contact / step",
    1.0: "thin dyke or sill edge",
    2.0: "pipe / horizontal cylinder",
    3.0: "sphere / dipole",
}
#: The point of the idealised source that each index's depth locates (Reid et al., 1990). For a
#: compact body it is the centre, not the top, so an Euler depth and an inversion body's top are
#: estimates of different features even where both are right.
STRUCTURAL_INDEX_DEPTH_POINT = {
    0.0: "edge of the contact",
    1.0: "top of the dyke or sill edge",
    2.0: "axis of the pipe or cylinder",
    3.0: "centre of the sphere or dipole",
}


@dataclass(frozen=True)
class EulerSettings:
    window_cells: int = 11
    #: Windows step this fraction of their width; overlapping windows give the cloud its density.
    step_fraction: float = 0.33
    #: Reject solutions whose depth uncertainty exceeds this fraction of the depth.
    max_relative_depth_error: float = 0.20
    #: A window whose field varies less than this has no anomaly to solve for.
    min_window_range_nt: float = 5.0
    #: Solutions farther than this many window widths from the window centre are extrapolations.
    max_offset_windows: float = 0.75
    min_depth_cells: float = 1.0
    max_depth_m: float = 400.0


def euler_solutions(
    field: np.ndarray,
    eastings: np.ndarray,
    northings: np.ndarray,
    *,
    vertical_derivative_up: np.ndarray,
    structural_index: float,
    settings: EulerSettings = EulerSettings(),
) -> list[dict[str, float]]:
    """Solve Euler's equation over moving windows of a south-up grid.

    ``field`` is indexed ``[northing, easting]`` with ascending coordinates; the vertical
    derivative is taken positive upward (as the FFT derivative delivers it) and flipped here to the
    downward sense of the equation. Depths are below the observation plane.
    """

    field = np.asarray(field, dtype=float)
    eastings = np.asarray(eastings, dtype=float)
    northings = np.asarray(northings, dtype=float)
    up = np.asarray(vertical_derivative_up, dtype=float)
    if field.shape != up.shape or field.shape != (len(northings), len(eastings)):
        raise ValueError("Euler grids must share one shape with the coordinate axes")
    cell = float(abs(eastings[1] - eastings[0])) if len(eastings) > 1 else 1.0
    gy, gx = np.gradient(field, northings, eastings)
    gz = -up  # Euler's z points down
    xx, yy = np.meshgrid(eastings, northings)
    n = float(structural_index)
    w = int(settings.window_cells)
    step = max(1, int(round(w * settings.step_fraction)))
    solutions: list[dict[str, float]] = []
    rows, cols = field.shape
    for i0 in range(0, rows - w + 1, step):
        for j0 in range(0, cols - w + 1, step):
            sl = (slice(i0, i0 + w), slice(j0, j0 + w))
            t, tx, ty, tz = field[sl], gx[sl], gy[sl], gz[sl]
            finite = np.isfinite(t) & np.isfinite(tx) & np.isfinite(ty) & np.isfinite(tz)
            if finite.sum() < 0.8 * w * w:
                continue
            values = t[finite]
            if float(np.ptp(values)) < settings.min_window_range_nt:
                continue
            x, y = xx[sl][finite], yy[sl][finite]
            # The background enters multiplied by N, so at N = 0 its column would be all zeros.
            # A contact instead satisfies the equation with a constant on the right-hand side
            # (Reid et al., 1990), and that constant takes the fourth column; no background can
            # be identified.
            fourth = np.full(finite.sum(), n if n else 1.0)
            a = np.column_stack((tx[finite], ty[finite], tz[finite], fourth))
            b = x * tx[finite] + y * ty[finite] + n * values
            try:
                params, _residuals, rank, _sv = np.linalg.lstsq(a, b, rcond=None)
            except np.linalg.LinAlgError:
                continue
            if rank < 4:
                continue
            x0, y0, z0, base = (float(v) for v in params)
            fitted = a @ params
            dof = max(int(finite.sum()) - 4, 1)
            sigma2 = float(np.sum((b - fitted) ** 2)) / dof
            try:
                covariance = sigma2 * np.linalg.inv(a.T @ a)
            except np.linalg.LinAlgError:
                continue
            depth_error = math.sqrt(max(float(covariance[2, 2]), 0.0))
            centre_x = float(xx[sl].mean())
            centre_y = float(yy[sl].mean())
            half = settings.max_offset_windows * w * cell
            if not (settings.min_depth_cells * cell <= z0 <= settings.max_depth_m):
                continue
            if depth_error > settings.max_relative_depth_error * z0:
                continue
            if abs(x0 - centre_x) > half or abs(y0 - centre_y) > half:
                continue
            solutions.append(
                {
                    "easting": x0,
                    "northing": y0,
                    "depth_below_plane_m": z0,
                    "depth_error_m": depth_error,
                    "structural_index": n,
                    "background_nt": base if n else float("nan"),
                    "window_m": w * cell,
                    "window_range_nt": float(np.ptp(values)),
                    "misfit_nt": math.sqrt(sigma2 / max(n, 1.0) ** 2),
                }
            )
    return solutions


def solutions_for_grids(
    grids: dict[str, np.ndarray],
    eastings: np.ndarray,
    northings: np.ndarray,
    *,
    plane_elevation_m: float | np.ndarray,
    terrain_of,
    structural_indices=(1.0, 2.0, 3.0),
    window_cells: int = 11,
):
    """Euler solutions for every structural index as one GeoDataFrame-ready table.

    The grids' ``first_vertical_derivative`` is positive downward (positive over a source), so
    its negative is the upward derivative :func:`euler_solutions` takes.

    ``plane_elevation_m`` is the elevation the grids were predicted at: one value for a
    constant-elevation grid, or the grid of predicted elevations for a terrain-draped one, read
    at the cell under each solution. The equation itself treats the observation surface as
    level, the usual approximation for draped data. Depth below ground uses the ground directly
    above each solution; depth below the observation surface is kept as well because that is
    what the equation delivered. A solution with no terrain above it has no depth below ground,
    so the rule that keeps only sources more than a cell below the ground cannot judge it: it is
    left out, and the table's ``attrs["solutions_without_ground"]`` counts it.
    """

    import pandas as pd

    if "residual_tmi" not in grids or "first_vertical_derivative" not in grids:
        return pd.DataFrame()
    settings = EulerSettings(window_cells=int(window_cells))
    rows: list[dict[str, Any]] = []
    for index in structural_indices:
        for solution in euler_solutions(
            grids["residual_tmi"],
            eastings,
            northings,
            vertical_derivative_up=-np.asarray(grids["first_vertical_derivative"], dtype=float),
            structural_index=float(index),
            settings=settings,
        ):
            rows.append(solution)
    frame = pd.DataFrame(rows)
    if frame.empty:
        frame.attrs["solutions_without_ground"] = 0
        return frame
    ground = np.asarray(
        terrain_of(frame["easting"].to_numpy(float), frame["northing"].to_numpy(float)), dtype=float
    )
    plane = _plane_at(
        plane_elevation_m,
        frame["easting"].to_numpy(float),
        frame["northing"].to_numpy(float),
        eastings,
        northings,
    )
    source_elevation = plane - frame["depth_below_plane_m"].to_numpy(float)
    frame["source_elevation_m"] = source_elevation
    frame["ground_elevation_m"] = ground
    frame["depth_below_ground_m"] = ground - source_elevation
    frame["plane_elevation_m"] = plane
    # A source the equation places above the ground, or within one cell of it, is a fit to
    # noise rather than a body.
    cell = float(abs(eastings[1] - eastings[0])) if len(eastings) > 1 else 0.0
    depth = frame["depth_below_ground_m"].to_numpy(float)
    unsupported = int((~np.isfinite(depth)).sum())
    frame = frame[np.isfinite(depth) & (depth > cell)].reset_index(drop=True)
    frame.attrs["solutions_without_ground"] = unsupported
    frame["meaning"] = [
        STRUCTURAL_INDEX_MEANING.get(float(v), f"structural index {float(v):g}")
        for v in frame["structural_index"].to_numpy(float)
    ]
    return frame


def _plane_at(plane_elevation_m, x, y, eastings, northings) -> np.ndarray:
    """The observation-surface elevation at each solution: a constant, or its nearest cell."""

    surface = np.asarray(plane_elevation_m, dtype=float)
    if surface.ndim == 0:
        return np.full(len(x), float(surface))
    cell = float(eastings[1] - eastings[0]) if len(eastings) > 1 else 1.0
    columns = np.clip(np.rint((x - eastings[0]) / cell).astype(int), 0, len(eastings) - 1)
    rows = np.clip(np.rint((y - northings[0]) / cell).astype(int), 0, len(northings) - 1)
    values = surface[rows, columns]
    # A solution can sit over a cell the grid left blank; the median surface stands in there.
    return np.where(np.isfinite(values), values, float(np.nanmedian(surface)))


def write_euler_solutions(output_dir: Path, prefix: str, epsg: int, frame) -> Path | None:
    """Write the solution cloud as a GeoPackage point layer; None when there is nothing to write."""

    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    if frame is None or len(frame) == 0:
        return None
    path = Path(output_dir) / f"{prefix}{EULER_SUFFIX}.gpkg"
    path.unlink(missing_ok=True)
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=gpd.points_from_xy(frame["easting"], frame["northing"]),
        crs=f"EPSG:{epsg}",
    )
    vector_io.write_layer(points, path, SOLUTIONS_LAYER)
    return path


def load_euler_solutions(directory: Path, prefix: str):
    """The solution cloud written beside a campaign, or None."""

    import geopandas as gpd

    path = Path(directory) / f"{prefix}{EULER_SUFFIX}.gpkg"
    if not path.is_file():
        return None
    frame = gpd.read_file(path, layer=SOLUTIONS_LAYER)
    return frame if len(frame) else None


def depths_near_picks(solutions, picks, *, radius_m: float = 200.0):
    """For each anomaly pick and structural index, the cluster of solutions within reach.

    Returns rows of anomaly id, structural index, count, median and spread of depth below ground:
    the independent estimate a reviewer sets against the inversion's core top.
    """

    import pandas as pd

    rows: list[dict[str, Any]] = []
    if solutions is None or len(solutions) == 0 or picks is None or len(picks) == 0:
        return pd.DataFrame(rows)
    sx = solutions["easting"].to_numpy(float)
    sy = solutions["northing"].to_numpy(float)
    for pick in picks.to_dict("records"):
        geometry = pick.get("geometry")
        if geometry is None:
            continue
        near = np.hypot(sx - geometry.x, sy - geometry.y) <= radius_m
        for index in sorted(set(solutions["structural_index"].astype(float))):
            select = near & (solutions["structural_index"].to_numpy(float) == index)
            if not select.any():
                continue
            depths = solutions["depth_below_ground_m"].to_numpy(float)[select]
            rows.append(
                {
                    "anomaly_id": str(pick.get("anomaly_id", "")),
                    "structural_index": float(index),
                    "meaning": STRUCTURAL_INDEX_MEANING.get(float(index), ""),
                    "solutions": int(select.sum()),
                    "depth_median_m": float(np.nanmedian(depths)),
                    "depth_p25_m": float(np.nanpercentile(depths, 25)),
                    "depth_p75_m": float(np.nanpercentile(depths, 75)),
                }
            )
    return pd.DataFrame(rows)


def walking_grid_note(metrics: dict) -> str:
    """Why a walking survey's grid gets no Euler solutions, with its own gridding numbers.

    An Euler window several cells wide spans more than one walking line, so most of what it
    fits is the grid between lines: the equivalent-source model's interpolation, whose
    depth is that of its own source layer. On the flown blocks the lines are close enough for
    the window to sit on measured field, so Euler is solved there only.
    """

    selection = json.loads(str(metrics.get("grid_equivalent_source_parameter_selection") or "[]"))
    depths = [float(entry["selected"]["depth"]) for entry in selection if entry.get("selected")]
    skill = metrics.get("grid_lolo_skill")
    depth_text = f"{min(depths):,.0f} m" if depths else "about one line spacing"
    tested = (
        f"withheld walking lines are predicted with a skill of only {float(skill):.2f}"
        if skill is not None and np.isfinite(float(skill))
        else "the grid between the lines is untested"
    )
    return (
        "Euler deconvolution is not solved on the walking grid. Between its lines the grid is "
        "the equivalent-source model's interpolation, its sources "
        f"{depth_text} below the sensor, and {tested}. An Euler window spanning several lines "
        "would mostly measure the depth of that source layer, not the depth of a body, so the "
        "depth of the walked anomalies is left to the 3-D inversion."
    )
