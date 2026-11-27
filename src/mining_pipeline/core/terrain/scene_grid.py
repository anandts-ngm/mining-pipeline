"""The elevation grid a scene drapes its ground on: the terrain raster sampled at its own cell
over the scene's extent, within a vertex cap, with each node's validity.
"""

from __future__ import annotations

import base64
import math

import numpy as np

#: The most vertices a scene's ground grid holds when its cell follows the terrain raster's own.
#: The page carries each vertex's height and four validity flags, about 24 bytes, and draws every
#: vertex in each pass, so 2**18 (512 by 512) keeps the ground within about 6.3 MB of the page;
#: Nudengiin Khar's 12.2 by 6.3 km view on GEDTM30 (0.00025 degrees, 19.6 by 27.8 m there) needs
#: about 143,000.
MAX_TERRAIN_VERTICES = 2**18


#: Nodes along the ground grid's longer side where neither a count is declared nor the terrain
#: reports its cell (a sampler that is a bare function).
DEFAULT_TERRAIN_CELLS = 192


def drawn_ground(grid: dict):
    """``sample(eastings, northings)``: the ground the page draws from ``grid``
    (:func:`terrain_grid`), each cell the two flat triangles the page splits it into, along its
    diagonal from its south-west to its north-east node; NaN off the grid.

    The grid is coarser than the raster where the vertex cap coarsens it, and a flat triangle is
    not the raster read between its nodes, so something hung from the raster can stand above or
    below the drawn ground by metres on a slope. Hung from this, it meets the ground exactly."""

    nx, ny = int(grid["nx"]), int(grid["ny"])
    heights = np.frombuffer(base64.b64decode(grid["z"]), dtype="<f4").astype(float)
    heights = heights.reshape(ny, nx)
    x0, y0, x1, y1 = (float(value) for value in grid["extent"])

    def sample(eastings, northings):
        fx = (np.asarray(eastings, float) - x0) / (x1 - x0) * (nx - 1)
        fy = (np.asarray(northings, float) - y0) / (y1 - y0) * (ny - 1)
        inside = (fx >= 0) & (fx <= nx - 1) & (fy >= 0) & (fy <= ny - 1)
        i = np.clip(np.floor(fx).astype(int), 0, nx - 2)
        j = np.clip(np.floor(fy).astype(int), 0, ny - 2)
        tx, ty = fx - i, fy - j
        south_west, south_east = heights[j, i], heights[j, i + 1]
        north_west, north_east = heights[j + 1, i], heights[j + 1, i + 1]
        below = south_west + tx * (south_east - south_west) + ty * (north_east - south_east)
        above = south_west + ty * (north_west - south_west) + tx * (north_east - north_west)
        return np.where(inside, np.where(tx >= ty, below, above), np.nan)

    return sample


def terrain_grid(
    terrain_of,
    extent,
    *,
    cells: int | None = None,
    name: str = "the registered DEM",
    max_vertices: int = MAX_TERRAIN_VERTICES,
) -> dict | None:
    """An elevation grid over ``extent``, so the scene drapes its ground on the terrain.

    One flat sheet at the median elevation is wrong by the relief of the survey - at Nergui
    Undur the walked ground stands about 100 m above that median - and everything referenced to
    the sheet then sits at the wrong height: outlines disappear under bodies drawn at their true
    elevation, and depth below surface cannot be measured by eye, which is the one thing a 3-D
    view is for. Returns ``None`` when no terrain can be sampled, and the page falls back to the
    flat sheet and says so.

    ``cells`` declares the nodes along the longer side, the cells square. Without it the grid
    takes the terrain raster's own cell, one node per raster column and row
    (``terrain_of.cell_xy_m``, else a square ``resolution_m``), so the drawn ground holds every
    relief the raster resolves; it is coarsened evenly where that would exceed ``max_vertices``.
    A sampler that reports no cell takes ``DEFAULT_TERRAIN_CELLS`` along the longer side.
    """

    xmin, ymin, xmax, ymax = (float(value) for value in extent)
    if not (xmax > xmin and ymax > ymin):
        return None
    nx, ny, basis = _grid_nodes(xmax - xmin, ymax - ymin, terrain_of, cells, max_vertices)
    eastings = np.linspace(xmin, xmax, nx)
    northings = np.linspace(ymin, ymax, ny)
    grid_e, grid_n = np.meshgrid(eastings, northings)
    metadata = None
    try:
        if hasattr(terrain_of, "sample_metadata"):
            metadata = terrain_of.sample_metadata(grid_e.ravel(), grid_n.ravel())
            sampled = metadata["elevation"]
        else:
            sampled = terrain_of(grid_e.ravel(), grid_n.ravel())
        elevation = np.asarray(sampled, dtype=float).reshape(grid_n.shape)
    except OSError, ValueError, TypeError:
        # The ground surface is a convenience; failing to sample it must not void the scene.
        return None
    finite = np.isfinite(elevation)
    if not finite.any():
        return None
    if not finite.all():
        elevation = np.where(finite, elevation, float(np.median(elevation[finite])))
    observed = (
        finite if metadata is None else np.asarray(metadata["observed_valid"]).reshape(finite.shape)
    )
    interpolated = (
        np.zeros_like(finite)
        if metadata is None
        else np.asarray(metadata["derived_interpolated"]).reshape(finite.shape)
    )
    sources = (
        np.where(finite, 0, -1)
        if metadata is None
        else np.asarray(metadata["source_index"]).reshape(finite.shape)
    )
    return {
        "extent": [xmin, ymin, xmax, ymax],
        "nx": nx,
        "ny": ny,
        "cell_m": [(xmax - xmin) / (nx - 1), (ymax - ymin) / (ny - 1)],
        "cell_basis": basis,
        "source": str(name),
        "min": float(elevation.min()),
        "max": float(elevation.max()),
        "z": base64.b64encode(elevation.astype("<f4").tobytes()).decode("ascii"),
        "observed_valid": observed.ravel().tolist(),
        "derived_interpolated": interpolated.ravel().tolist(),
        "display_fallback": (~finite).ravel().tolist(),
        "source_index": sources.ravel().tolist(),
        "source_metadata": getattr(terrain_of, "source_metadata", []),
        "planning_authority": False,
        "display_fill_method": "Median display elevation; unsupported triangles omitted",
    }


def _grid_nodes(
    width: float, height: float, terrain_of, cells: int | None, max_vertices: int
) -> tuple[int, int, str]:
    """The ground grid's nodes across and up an extent of ``width`` by ``height``, and why."""

    def nodes(step_x: float, step_y: float) -> tuple[int, int]:
        return max(2, round(width / step_x) + 1), max(2, round(height / step_y) + 1)

    longer = max(width, height)
    raster = getattr(terrain_of, "cell_xy_m", None)
    if raster is None and getattr(terrain_of, "resolution_m", None) is not None:
        raster = (terrain_of.resolution_m,) * 2
    if cells is not None:
        step = longer / (int(max(8, cells)) - 1)
        return *nodes(step, step), f"declared: {int(max(8, cells))} nodes along the longer side"
    if raster is None or not all(math.isfinite(float(v)) and float(v) > 0 for v in raster):
        step = longer / (DEFAULT_TERRAIN_CELLS - 1)
        return *nodes(step, step), f"{DEFAULT_TERRAIN_CELLS} nodes along the longer side"
    step_x, step_y = (float(value) for value in raster)
    basis = f"the terrain raster's own cell, {step_x:.3g} by {step_y:.3g} m"
    nx, ny = nodes(step_x, step_y)
    scale = 1.0
    while nx * ny > max_vertices:
        scale *= max(1.001, math.sqrt(nx * ny / max_vertices))
        nx, ny = nodes(step_x * scale, step_y * scale)
        basis = (
            f"the terrain raster's {step_x:.3g} by {step_y:.3g} m cell coarsened to "
            f"{step_x * scale:.3g} by {step_y * scale:.3g} m to stay within {max_vertices} vertices"
        )
    return nx, ny, basis
