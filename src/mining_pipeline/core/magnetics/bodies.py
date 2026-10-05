"""Smooth 3-D bodies from the inversion voxel models.

The octree inversion mesh is resampled onto a regular grid, lightly smoothed, and contoured with
marching cubes at percentile levels of the magnetisation amplitude (or susceptibility). The result
is a set of closed triangulated surfaces in projected coordinates and metres of elevation, so they
sit exactly beneath the 2-D maps. Each body is written as PLY and OBJ (any 3-D viewer, ParaView,
Blender), as a MultiPolygon Z GeoPackage layer that QGIS draws natively in its 3-D map, its
footprint and depth-to-top are written as GeoPackage polygons, and a self-contained interactive
WebGL scene (no external libraries) shows the bodies under the residual field image. Like the
voxels these are provisional, non-unique interpretations of magnetisation contrast, not ore bodies.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import units
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.model_quality import body_model_support
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.spatial.model_surfaces import (
    read_surface,
    surface_geometry,
)

BODY_LEVELS: tuple[float, ...] = (90.0, 97.0)
MAX_TRIANGLES = 40_000
#: Fallback cycle for a quantity the palette below does not name.
BODY_COLOURS = ((0.98, 0.62, 0.15), (0.80, 0.12, 0.10), (0.45, 0.05, 0.35))
#: Hue by quantity, shade by level: (wider halo, tighter core). Two quantities at two levels make
#: four surfaces, so cycling a three-colour palette by index gave two of them the same colour.
QUANTITY_COLOURS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "mvi_amplitude": ((0.99, 0.74, 0.38), (0.88, 0.30, 0.05)),
    "susceptibility": ((0.55, 0.78, 0.92), (0.10, 0.35, 0.70)),
    # The purple the IP group already uses in the project, so a chargeable body in the scene
    # is the same colour as its zones on the map.
    "chargeability": ((0.76, 0.62, 0.90), (0.38, 0.12, 0.62)),
}


#: Absolute-cutoff shells: the quantity's hue, lighter for the lower cutoffs.
ABSOLUTE_SHADES: dict[str, tuple[tuple[float, float, float], ...]] = {
    "mvi_amplitude": ((0.99, 0.88, 0.66), (0.97, 0.66, 0.30), (0.78, 0.25, 0.08)),
    "susceptibility": ((0.80, 0.90, 0.98), (0.45, 0.68, 0.92), (0.12, 0.32, 0.68)),
    "chargeability": ((0.88, 0.80, 0.96), (0.66, 0.48, 0.86), (0.30, 0.08, 0.52)),
}

#: The unit a quantity's cutoff is stated in; anything unlisted is a magnetic property in SI.
QUANTITY_UNITS: dict[str, str] = {"chargeability": "mV/V"}


def body_colour(
    quantity=None,
    percentile=None,
    index: int = 0,
    *,
    level_kind: str = "percentile",
    rank: int = 0,
) -> tuple[float, float, float]:
    """Display colour for one body surface, consistent across scene, atlas and QGIS.

    The two quantities are told apart by hue and the two levels by shade, so a reader never has to
    check a legend to know whether an orange shell is magnetisation amplitude or susceptibility.
    Absolute-cutoff shells take the same hue in a lighter-to-darker run by ``rank``.
    """

    if level_kind == "absolute":
        absolute = ABSOLUTE_SHADES.get(str(quantity or "").casefold())
        if absolute is None:
            return BODY_COLOURS[index % len(BODY_COLOURS)]
        return absolute[int(rank) % len(absolute)]
    shades = QUANTITY_COLOURS.get(str(quantity or "").casefold())
    if shades is None:
        return BODY_COLOURS[index % len(BODY_COLOURS)]
    core = percentile is not None and float(percentile) >= max(BODY_LEVELS)
    return shades[1] if core else shades[0]


def _body_unit(body: dict) -> str:
    if "unit" in body:
        value = body["unit"]
        return str(value).strip() if value is not None and str(value).strip() else "unit unrecorded"
    return QUANTITY_UNITS.get(str(body.get("quantity") or "").casefold(), "SI")


def level_tag(body: dict) -> str:
    """``p97`` for a percentile shell, ``0.02 SI shell`` for an absolute cutoff."""

    percentile = body.get("percentile")
    if percentile is not None:
        return f"p{int(float(percentile))}"
    unit = _body_unit(body)
    return f"{float(body.get('level') or 0.0):.3g} {unit} shell"


def body_label(body: dict, field_nt: float | None = None) -> str:
    """Scene and project label: scope, quantity, level and the cutoff in the quantity's unit.

    A magnetic cutoff is stated in SI and A/m; a chargeability cutoff is mV/V, and running it
    through the magnetic conversion would print a chargeability as a susceptibility.
    """

    level = float(body.get("level") or 0.0)
    quantity = str(body.get("quantity") or "")
    unit = _body_unit(body)
    # SI is the magnetic case and keeps its A/m companion; any other unit is stated as is.
    cutoff = units.si_and_a_per_m(level, field_nt) if unit == "SI" else f"{level:.3g} {unit}"
    return f"{body.get('scope', '')} {quantity} {level_tag(body)} (>= {cutoff})"


#: GeoPackage layer holding each body as a MultiPolygon Z surface.
BODIES_LAYER = "inversion_bodies"
#: Companion table: one row per connected part of a body, with its measured dimensions.
PARTS_LAYER = "inversion_body_parts"
BODY_CAVEAT = (
    "Isosurfaces of a provisional, non-unique inversion; they outline magnetisation "
    "contrast, not mineralisation or ore."
)


@dataclass(frozen=True)
class IsoBody:
    quantity: str
    level: float
    percentile: float | None
    vertex_count: int
    face_count: int
    volume_m3: float
    elevation_top_m: float
    elevation_bottom_m: float
    depth_to_top_m: float
    centroid_easting_m: float
    centroid_northing_m: float
    centroid_elevation_m: float
    ply: str
    obj: str
    volume_basis: str = "closed surface"
    level_kind: str = "percentile"
    level_tag: str = ""
    label: str = ""
    rank: int = 0
    #: The unit ``level`` is stated in. Older manifests lack it and are magnetic, hence SI.
    unit: str = "SI"
    #: Fraction of the cells this body encloses that the data constrain, by the depth-of-
    #: investigation index. ``nan`` where the inversion was run without a DOI pair. A body
    #: drawn at 0.09 is nine parts regularisation to one part measurement, and every product
    #: that tabulates bodies should say so rather than let the shell imply otherwise.
    doi_constrained_fraction: float = float("nan")


def constrained_fraction(grid, doi_grid, level: float, threshold: float) -> float:
    """How much of the ground a body encloses the data actually see.

    An isosurface is a contour of a model, and a model fills ground the survey never
    resolved: the inversion puts something there because the regularisation asks it to, not
    because a reading required it. The depth-of-investigation index separates the two, and
    this reports the fraction of the body's cells that fall on the measured side.

    It is deliberately not a filter. A body cut down to its constrained core would hide where
    the magnetisation was inferred to go, which a geologist reading a section needs to see;
    what the products were missing is the number beside the shell, not a smaller shell.
    """

    import numpy as np

    if doi_grid is None:
        return float("nan")
    inside = np.isfinite(grid) & (grid >= level)
    if not inside.any():
        return float("nan")
    doi = np.asarray(doi_grid, dtype=float)[inside]
    measured = np.isfinite(doi)
    if not measured.any():
        # Nothing in this body was measured for depth of investigation. That is not a body
        # the data fail to constrain, it is a body with no such measurement, and the two must
        # not be reported as the same number.
        return float("nan")
    # A cell with no DOI value is a cell the data did not resolve, so it belongs in the
    # denominator. Dividing only by the measured cells reports a body sampled in one corner
    # as fully constrained, which is the overstatement this function exists to prevent.
    return float(np.count_nonzero(measured & (doi <= threshold)) / inside.sum())


def build_regular_grid(centres, widths, values, *, cell: float, lattice=None):
    """Paint octree cells onto a regular (z, y, x) grid of ``cell`` metres; NaN where no cell.

    ``lattice`` is ``(origin, shape)`` from a grid already built, for painting a second
    quantity onto the same cells. Without it the extent is taken from the cells whose values
    are finite, which is right for contouring but means two quantities with NaN in different
    places get different shapes - and a second array that has to line up with the first, a
    depth-of-investigation cube against the model it describes, then cannot be indexed by it.
    Given a lattice, an array with no finite value at all is a legitimate "nothing measured
    here" rather than a model that cannot be contoured, and comes back as all-NaN.
    """

    centres = np.asarray(centres, dtype=float)
    widths = np.asarray(widths, dtype=float)
    values = np.asarray(values, dtype=float)
    finite = np.isfinite(values)
    if lattice is not None:
        origin = np.asarray(lattice[0], dtype=float)
        nz, ny, nx = (int(value) for value in lattice[1])
        if not finite.any():
            return (
                np.full((nz, ny, nx), np.nan, dtype=float),
                tuple(float(value) for value in origin),
                float(cell),
            )
    else:
        if not finite.any():
            raise MagneticCampaignError("inversion model has no finite cells to contour")
        low = centres[finite] - widths[finite] / 2.0
        high = centres[finite] + widths[finite] / 2.0
        origin = np.floor(low.min(axis=0) / cell) * cell
        extent = np.ceil((high.max(axis=0) - origin) / cell).astype(int)
        nx, ny, nz = (int(max(1, value)) for value in extent)
    low = centres[finite] - widths[finite] / 2.0
    high = centres[finite] + widths[finite] / 2.0
    # Hoisted out of the loop below, where `values[finite][index]` re-applied the mask on
    # every iteration and so copied the whole array once per cell. That is quadratic in the
    # cell count and invisible at the scale of a test: a 40,000-cell octree took under a
    # second, and the 405,000-cell geological model took 464.
    painted = values[finite]
    grid = np.full((nz, ny, nx), np.nan, dtype=float)
    order = np.argsort(-widths[finite].max(axis=1))  # large cells first, refinements overwrite
    # Sample cell centres inside each half-open native cell. Painting every touched
    # display cell lets adjacent native cells overwrite one another on offset grids.
    starts = np.ceil((low - origin) / cell - 0.5 - 1e-6).astype(int)
    stops = np.ceil((high - origin) / cell - 0.5 - 1e-6).astype(int)
    for index in order:
        sx, sy, sz = starts[index]
        ex, ey, ez = stops[index]
        grid[
            max(sz, 0) : max(ez, 0),
            max(sy, 0) : max(ey, 0),
            max(sx, 0) : max(ex, 0),
        ] = painted[index]
    return grid, tuple(float(value) for value in origin), float(cell)


def mask_above_terrain(grid: np.ndarray, origin, cell: float, terrain_of) -> np.ndarray:
    """Blank regular-grid cells whose centre lies above the ground surface.

    Octree cells near the surface can be hundreds of metres across; a cell whose centre is just
    below topography extends well into the air, and painting it onto the regular grid would put
    body material above ground and make depth-to-top negative.
    """

    nz, ny, nx = grid.shape
    xs = origin[0] + (np.arange(nx) + 0.5) * cell
    ys = origin[1] + (np.arange(ny) + 0.5) * cell
    xx, yy = np.meshgrid(xs, ys)
    terrain = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float).reshape(ny, nx)
    ceiling = np.where(np.isfinite(terrain), terrain, np.inf)
    z_centres = origin[2] + (np.arange(nz) + 0.5) * cell
    above = z_centres[:, None, None] > ceiling[None, :, :]
    masked = grid.copy()
    masked[above] = np.nan
    return masked


def mask_outside_core(
    grid: np.ndarray, origin, cell: float, terrain_of, max_depth_m: float | None, footprint
) -> np.ndarray:
    """Blank cells below ``max_depth_m`` under ground or in columns outside ``footprint``."""

    if max_depth_m is None and footprint is None:
        return grid
    nz, ny, nx = grid.shape
    xs = origin[0] + (np.arange(nx) + 0.5) * cell
    ys = origin[1] + (np.arange(ny) + 0.5) * cell
    xx, yy = np.meshgrid(xs, ys)
    masked = grid.copy()
    if max_depth_m is not None:
        terrain = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float).reshape(ny, nx)
        floor = np.where(np.isfinite(terrain), terrain - float(max_depth_m), -np.inf)
        z_centres = origin[2] + (np.arange(nz) + 0.5) * cell
        masked[z_centres[:, None, None] < floor[None, :, :]] = np.nan
    if footprint is not None and not footprint.is_empty:
        from shapely import contains_xy

        inside = contains_xy(footprint, xx.ravel(), yy.ravel()).reshape(ny, nx)
        masked[:, ~inside] = np.nan
    return masked


def _json_safe(value):
    """Recursively replace non-finite floats with ``None`` so the output is strict JSON.

    ``json.dumps`` writes ``NaN`` by default, which Python reads back but browsers and QGIS
    reject; an unclosed surface has no volume, and that must not break the scene page.
    """

    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, np.integer):
        return int(value)
    return value


def body_surface_geometry(points: np.ndarray, faces: np.ndarray):
    return surface_geometry(points, faces)


def smooth_grid(grid: np.ndarray, sigma_cells: float = 1.0) -> np.ndarray:
    """Normalised Gaussian smoothing that ignores NaN cells and leaves them NaN."""

    from scipy import ndimage

    if sigma_cells <= 0:
        return grid
    finite = np.isfinite(grid)
    filled = np.where(finite, grid, 0.0)
    numerator = ndimage.gaussian_filter(filled, sigma_cells, mode="nearest")
    weight = ndimage.gaussian_filter(finite.astype(float), sigma_cells, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        smoothed = numerator / weight
    smoothed[~finite] = np.nan
    return smoothed


def extract_isosurface(grid: np.ndarray, origin, cell: float, level: float):
    """Closed triangulated surface (E, N, Z vertices) where the grid exceeds ``level``."""

    from skimage import measure

    finite = np.isfinite(grid)
    if not finite.any() or np.nanmax(grid) <= level:
        return None
    floor = min(float(np.nanmin(grid)), level) - abs(level) - 1.0
    volume = np.where(finite, grid, floor)
    volume = np.pad(volume, 1, mode="constant", constant_values=floor)
    try:
        vertices, faces, _normals, _values = measure.marching_cubes(
            volume, level=level, spacing=(cell, cell, cell), allow_degenerate=False
        )
    except (ValueError, RuntimeError):
        return None
    if not len(faces):
        return None
    # Samples lie at cell centres; remove the padding and retain the half-cell offset.
    world = np.column_stack(
        (
            origin[0] + vertices[:, 2] - cell / 2,
            origin[1] + vertices[:, 1] - cell / 2,
            origin[2] + vertices[:, 0] - cell / 2,
        )
    )
    return _tidy_surface(world, faces)


def _tidy_surface(vertices: np.ndarray, faces: np.ndarray):
    import pyvista as pv

    cells = np.column_stack((np.full(len(faces), 3), faces)).ravel()
    surface = pv.PolyData(vertices, cells).clean()
    # Cleaning merges coincident points, which can collapse a sliver triangle into a line or a
    # vertex cell; keep polygon cells only, then make sure every polygon is a triangle.
    surface = pv.PolyData(surface.points, faces=surface.faces).clean().triangulate()
    if surface.n_cells == 0 or not surface.is_all_triangles:
        return None
    try:
        if surface.n_cells > MAX_TRIANGLES:
            surface = surface.decimate_pro(
                1.0 - MAX_TRIANGLES / surface.n_cells, preserve_topology=True
            )
        surface = surface.smooth_taubin(n_iter=20, pass_band=0.1)
    except (ValueError, RuntimeError):
        # Decimation or smoothing is cosmetic; a body that resists them is still a body.
        pass
    surface = surface.compute_normals(consistent_normals=True, auto_orient_normals=True)
    return surface


#: A part smaller than this is a speck of the isosurface, not a body worth measuring.
MIN_PART_CELLS = 8
#: Strike only means something for an elongated part. Below this length-to-width ratio the long
#: axis is set by noise: a brute-force search over directions disagrees with it by tens of degrees
#: on near-round parts while matching within a few degrees on elongated ones.
MIN_STRIKE_ELONGATION = 1.3


def part_metrics(
    surface,
    terrain_of,
    *,
    min_cells: int = MIN_PART_CELLS,
    voxels=None,
    vector_grids=None,
    field=None,
) -> list[dict]:
    """Measure every connected part of an isosurface, largest first.

    An isosurface at one threshold is usually several separate blobs, so a single length and width
    for the whole surface would describe nothing. Each part is measured on its own: enclosed volume
    where the mesh is watertight, depth below the ground directly above it, and plan dimensions
    along the part's own principal axes, which is its strike and the width across it.

    ``voxels`` is ``(grid, origin, cell, level)``, the regular grid the surface was contoured
    from. With it, a part whose mesh is not watertight (decimated, or cut by the model floor or
    the survey edge) still gets a volume: the connected voxel region above the threshold under
    its vertices, flagged in ``volume_basis`` as a lower bound. ``vector_grids`` are the three
    magnetisation components painted on the same grid and ``field`` the inducing field
    ``(amplitude_nt, inclination_deg, declination_deg)``; with both, each part reports its mean
    magnetisation direction, its angle to the field and a transverse-to-parallel ratio.
    """

    import numpy as np
    import pyvista as pv

    if surface is None or surface.n_cells == 0 or not surface.faces.size:
        return []
    surface = pv.PolyData(surface.points, surface.faces).triangulate()
    regions = _threshold_regions(*voxels) if voxels is not None else None
    labelled = surface.connectivity("all")
    ids = np.asarray(labelled.point_data["RegionId"], dtype=int)
    parts: list[dict] = []
    for region in range(int(ids.max()) + 1 if ids.size else 0):
        component = (
            labelled.extract_points(ids == region, adjacent_cells=True)
            .extract_surface(algorithm="dataset_surface")
            .clean()
        )
        if not component.faces.size:
            continue
        # Cleaning can leave lower-dimensional cells and stale cell arrays on extracted parts.
        component = pv.PolyData(component.points, component.faces).triangulate()
        if component.n_cells < min_cells:
            continue
        points = np.asarray(component.points, dtype=float)
        ground = np.asarray(terrain_of(points[:, 0], points[:, 1]), dtype=float)
        depth = ground - points[:, 2]
        centre = points.mean(axis=0)
        plan = points[:, :2] - centre[:2]
        _u, _s, axes = np.linalg.svd(plan - plan.mean(axis=0), full_matrices=False)
        projected = plan @ axes.T
        closed = component.n_open_edges == 0
        shallowest = (
            int(np.nanargmin(depth)) if np.isfinite(depth).any() else int(points[:, 2].argmax())
        )
        length, width = float(np.ptp(projected[:, 0])), float(np.ptp(projected[:, 1]))
        elongation = length / width if width > 0 else float("inf")
        volume, basis = _part_volume(component, closed, points, regions)
        direction = _part_direction(points, regions, vector_grids, field)
        parts.append(
            {
                "volume_m3": volume,
                "volume_basis": basis,
                "closed": closed,
                **direction,
                "face_count": int(component.n_cells),
                "depth_to_top_m": float(np.nanmin(depth))
                if np.isfinite(depth).any()
                else float("nan"),
                "depth_to_base_m": float(np.nanmax(depth))
                if np.isfinite(depth).any()
                else float("nan"),
                "strike_length_m": length,
                "across_strike_width_m": width,
                "vertical_extent_m": float(np.ptp(points[:, 2])),
                "elongation": elongation,
                # Azimuth clockwise from north, modulo 180 because a strike has no sense of
                # direction. Null where the part is too round for a long axis to mean anything.
                "strike_azimuth_deg": (
                    float(np.degrees(np.arctan2(axes[0, 0], axes[0, 1])) % 180.0)
                    if elongation >= MIN_STRIKE_ELONGATION
                    else None
                ),
                "elevation_top_m": float(points[:, 2].max()),
                "elevation_base_m": float(points[:, 2].min()),
                "centroid_easting_m": float(centre[0]),
                "centroid_northing_m": float(centre[1]),
                "centroid_elevation_m": float(centre[2]),
                "top_easting_m": float(points[shallowest, 0]),
                "top_northing_m": float(points[shallowest, 1]),
                "top_elevation_m": float(points[shallowest, 2]),
                "ground_elevation_m": float(ground[shallowest]),
            }
        )
    parts.sort(
        key=lambda part: (
            -(part["strike_length_m"] * part["across_strike_width_m"] * part["vertical_extent_m"])
        )
    )
    for index, part in enumerate(parts, start=1):
        part["part"] = index
    return parts


OPEN_VOLUME_BASIS = "voxels above threshold (surface not watertight; lower bound)"


def _threshold_regions(grid, origin, cell: float, level: float):
    """Connected voxel regions above ``level``: what an open part's volume is counted from."""

    from scipy import ndimage

    above = np.isfinite(grid) & (grid >= level)
    labels, _count = ndimage.label(above)
    return labels, tuple(float(value) for value in origin), float(cell)


def _part_volume(component, closed: bool, points, regions) -> tuple[float, str]:
    """Enclosed mesh volume for a watertight part, else the voxel region it bounds.

    Decimating a large surface, or cutting it at the core-depth floor or the survey edge, leaves
    open edges, and an open mesh encloses nothing. The material is still in the grid: the grid
    points under the part's vertices name the connected region above the threshold, and its
    voxel count is the volume, a lower bound because a cut region was cut.
    """

    if closed:
        return float(abs(component.volume)), "closed surface"
    if regions is None:
        return float("nan"), "open surface, not measured"
    region = _region_of(points, regions)
    if region is None:
        return float("nan"), "open surface, no voxel region under it"
    labels, _origin, cell = regions
    return float((labels == region).sum()) * cell**3, OPEN_VOLUME_BASIS


def _grid_indices(points, origin, cell: float, shape):
    """Bounded half-open cell indices in coordinate order (x, y, optionally z)."""

    if not math.isfinite(cell) or cell <= 0:
        raise ValueError("grid cell size must be positive and finite")
    points = np.asarray(points, dtype=float)
    # Compare the represented cell faces directly. Subtracting a large map origin
    # then dividing can move an exact face just below its integer index.
    indices = np.column_stack(
        [
            np.searchsorted(
                origin[axis] + np.arange(size + 1) * cell, points[:, axis], side="right"
            )
            - 1
            for axis, size in enumerate(shape)
        ]
    )
    inside = (
        np.isfinite(points).all(axis=1)
        & (indices >= 0).all(axis=1)
        & (indices < np.asarray(shape)).all(axis=1)
    )
    return indices, inside


def _region_of(points, regions) -> int | None:
    """The labelled voxel region most of a part's vertices sit on, or None."""

    labels, origin, cell = regions
    nz, ny, nx = labels.shape
    indices, inside = _grid_indices(points, origin, cell, (nx, ny, nz))
    ix, iy, iz = indices[inside].T
    hits = labels[iz, iy, ix]
    hits = hits[hits > 0]
    if not hits.size:
        return None
    return int(np.argmax(np.bincount(hits)))


_NO_DIRECTION = {
    "mean_inclination_deg": None,
    "mean_declination_deg": None,
    "angle_to_field_deg": None,
    "transverse_ratio": None,
    "amplitude_a_per_m_mean": None,
}


def _part_direction(points, regions, vector_grids, field) -> dict:
    """Mean magnetisation of the voxels a part bounds, read against the inducing field.

    Inclination is positive down, declination clockwise from north. The angle to the field
    and the across-to-along ratio describe direction, not an induced/remanent decomposition;
    a scalar model has no direction and reports None.
    """

    if regions is None or vector_grids is None or field is None:
        return dict(_NO_DIRECTION)
    region = _region_of(points, regions)
    if region is None:
        return dict(_NO_DIRECTION)
    labels = regions[0]
    mask = labels == region
    vectors = np.column_stack([np.asarray(grid, dtype=float)[mask] for grid in vector_grids])
    summary = units.mean_direction(vectors)
    if summary is None:
        return dict(_NO_DIRECTION)
    inclination, declination, mean = summary
    unit = units.field_unit_vector(float(field[1]), float(field[2]))
    norm = float(np.linalg.norm(mean))
    along = float(mean @ unit)
    across = float(np.linalg.norm(mean - along * unit))
    finite = vectors[np.isfinite(vectors).all(axis=1)]
    amplitude = float(np.mean(np.linalg.norm(finite, axis=1))) if len(finite) else float("nan")
    return {
        "mean_inclination_deg": float(inclination),
        "mean_declination_deg": float(declination),
        "angle_to_field_deg": float(np.degrees(np.arccos(np.clip(along / norm, -1.0, 1.0)))),
        "transverse_ratio": float(min(across / max(abs(along), 1e-9 * norm), 99.0)),
        "amplitude_a_per_m_mean": float(units.magnetisation_a_per_m(amplitude, float(field[0]))),
    }


def _summed_volume(parts) -> float:
    """A body's volume as the sum of its parts, NaN when no part could be measured."""

    volumes = [float(part["volume_m3"]) for part in parts if np.isfinite(part["volume_m3"])]
    return float(sum(volumes)) if volumes else float("nan")


def footprints(grid: np.ndarray, origin, cell: float, level: float, terrain_of, *, epsg: int):
    """Exact cell-edge footprint of above-threshold columns, preserving holes and islands."""

    import geopandas as gpd
    from affine import Affine
    from rasterio.features import shapes
    from scipy import ndimage
    from shapely.geometry import shape

    finite = np.isfinite(grid)
    above = finite & (grid >= level)
    column_hit = above.any(axis=0)
    if not column_hit.any():
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"level": [], "area_m2": [], "depth_to_top_m": [], "elevation_top_m": []},
            geometry=[],
            crs=f"EPSG:{epsg}",
        )
    nz = grid.shape[0]
    z_index = np.arange(nz)[:, None, None]
    top_index = np.where(above, z_index, -1).max(axis=0)
    elevation_top = origin[2] + (top_index + 1) * cell
    labels, count = ndimage.label(column_hit)
    rows = []
    ys, xs = np.nonzero(column_hit)
    eastings = origin[0] + (xs + 0.5) * cell
    northings = origin[1] + (ys + 0.5) * cell
    terrain = np.asarray(terrain_of(eastings, northings), dtype=float)
    tops = elevation_top[ys, xs]
    # A cell is kept when its centre is below ground, so its upper face can sit up to half a cell
    # above the surface; the body itself cannot be above ground.
    tops = np.where(np.isfinite(terrain), np.minimum(tops, terrain), tops)
    depths = terrain - tops
    minimum_depth = np.full(count + 1, np.inf)
    maximum_top = np.full(count + 1, -np.inf)
    regions = labels[ys, xs]
    np.minimum.at(minimum_depth, regions, np.where(np.isfinite(depths), depths, np.inf))
    np.maximum.at(maximum_top, regions, tops)
    transform = Affine(cell, 0, origin[0], 0, cell, origin[1])
    for geometry, region in shapes(labels, mask=column_hit, connectivity=4, transform=transform):
        polygon = shape(geometry)
        index = int(region)
        rows.append(
            {
                "level": float(level),
                "area_m2": float(polygon.area),
                "depth_to_top_m": float(minimum_depth[index])
                if np.isfinite(minimum_depth[index])
                else float("nan"),
                "elevation_top_m": float(maximum_top[index]),
                "geometry": polygon,
            }
        )
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]


def write_scope_bodies(
    *,
    centres,
    widths,
    quantities: dict[str, np.ndarray],
    output_dir: Path,
    scope: str,
    cell: float,
    epsg: int,
    terrain_of,
    levels: Sequence[float] = BODY_LEVELS,
    smoothing_cells: float = 1.0,
    max_depth_m: float | None = None,
    footprint_geometry=None,
    footprint_basis: str | None = None,
    sensitivity: dict[str, np.ndarray] | None = None,
    min_sensitivity_percentile: float | None = None,
    absolute_levels_si: Sequence[float] = (),
    vector_components=None,
    inducing_field: tuple[float, float, float] | None = None,
    doi_index=None,
    doi_threshold: float = 0.2,
    level_unit: str = "SI",
    model_support: Mapping[str, ModelSupport] | None = None,
) -> tuple[Path, ...]:
    """Write isosurfaces, footprints and a manifest for one inversion scope.

    ``level_unit`` names the unit every level is stated in - SI for the magnetic quantities,
    mV/V for chargeability - and goes into each body's record, its label and its file stem.

    ``quantities`` maps a name (``mvi_amplitude``, ``susceptibility``) to per-cell values;
    ``terrain_of(eastings, northings)`` returns ground elevation for depth-to-top. Cells deeper
    than ``max_depth_m`` below ground or in columns outside ``footprint_geometry`` (the survey
    coverage) are blanked first, so the percentile levels and the bodies describe the constrained
    core of the model rather than its padding. ``footprint_basis`` names where that geometry
    came from, for the manifest. ``sensitivity`` per quantity with ``min_sensitivity_percentile``
    blanks the least-constrained cells before contouring, the same cutoff the voxel view uses, so a
    shell never extends into ground the data do not see. ``absolute_levels_si`` adds shells at
    fixed cutoffs beside the percentile ones. ``vector_components`` with ``inducing_field`` give
    every part of a magnetisation-amplitude body its mean direction. ``doi_index`` with
    ``doi_threshold`` records, per body, the fraction of the ground it encloses that the data
    constrain - reported, never used to trim the shell, because where the magnetisation was
    inferred to go is itself a thing a reader needs to see.
    """

    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    bodies: list[IsoBody] = []
    stems: list[str] = []
    cells_blanked: dict[str, int] = {}
    field_nt = float(inducing_field[0]) if inducing_field is not None else None
    body_rows: list[dict] = []
    part_rows: list[dict] = []
    body_parts: dict[str, list[dict]] = {}
    footprint_frames = []
    grids_meta = {}
    for quantity, values in quantities.items():
        support = (model_support or {}).get(quantity) or body_model_support({}, quantity)
        values = np.asarray(values, dtype=float)
        if sensitivity and quantity in sensitivity and min_sensitivity_percentile:
            weights = np.asarray(sensitivity[quantity], dtype=float)
            finite_weights = weights[np.isfinite(weights)]
            if finite_weights.size:
                threshold = float(np.percentile(finite_weights, float(min_sensitivity_percentile)))
                weak = ~(weights >= threshold) & np.isfinite(values)
                cells_blanked[quantity] = int(weak.sum())
                values = np.where(weak, np.nan, values)
        finite = values[np.isfinite(values)]
        if finite.size < 8:
            continue
        grid, origin, spacing = build_regular_grid(centres, widths, values, cell=cell)
        quantity_doi = doi_index.get(quantity) if isinstance(doi_index, dict) else doi_index
        doi_grid = (
            None
            if quantity_doi is None
            else build_regular_grid(
                centres,
                widths,
                np.asarray(quantity_doi, dtype=float),
                cell=cell,
                lattice=(origin, grid.shape),
            )[0]
        )
        grid = mask_above_terrain(grid, origin, spacing, terrain_of)
        grid = mask_outside_core(grid, origin, spacing, terrain_of, max_depth_m, footprint_geometry)
        grid = smooth_grid(grid, smoothing_cells)
        finite = grid[np.isfinite(grid)]
        if finite.size < 8:
            continue
        grids_meta[quantity] = {
            "origin_easting_m": origin[0],
            "origin_northing_m": origin[1],
            "origin_elevation_m": origin[2],
            "cell_m": spacing,
            "shape_zyx": list(grid.shape),
        }
        level_specs: list[tuple[str, float | None, float]] = [
            ("percentile", float(percentile), float(np.percentile(finite, percentile)))
            for percentile in levels
        ]
        for cutoff in absolute_levels_si:
            cutoff = float(cutoff)
            # A cutoff below the median would wrap most of the model; above the maximum, nothing.
            if finite.min() < cutoff < finite.max() and float((finite >= cutoff).mean()) < 0.5:
                level_specs.append(("absolute", None, cutoff))
        vector_grids = None
        if quantity == "mvi_amplitude" and vector_components is not None and inducing_field:
            components = np.asarray(vector_components, dtype=float).reshape(-1, 3)
            vector_grids = tuple(
                build_regular_grid(
                    centres, widths, components[:, axis], cell=cell, lattice=(origin, grid.shape)
                )[0]
                for axis in range(3)
            )
        absolute_rank = 0
        for level_kind, percentile, level in level_specs:
            if level <= 0 and quantity != "susceptibility":
                continue
            surface = extract_isosurface(grid, origin, spacing, level)
            if surface is None or surface.n_cells == 0:
                continue
            if level_kind == "percentile" and percentile is not None:
                stem = f"{scope}_{quantity}_p{int(percentile):02d}_Body_v01"
            else:
                token = (
                    "si"
                    if level_unit == "SI"
                    else "".join(ch for ch in level_unit if ch.isalnum()).casefold()
                )
                stem = f"{scope}_{quantity}_{token}{level:.3f}".replace(".", "p") + "_Body_v01"
            ply = output_dir / f"{stem}.ply"
            obj = output_dir / f"{stem}.obj"
            surface.save(ply, binary=True)
            _write_obj(surface, obj, name=stem)
            outputs.extend((ply, obj))
            points, faces = read_surface(ply)
            measured = part_metrics(
                surface,
                terrain_of,
                voxels=(grid, origin, spacing, level),
                vector_grids=vector_grids,
                field=inducing_field,
            )
            measured = [{**part, **support.fields()} for part in measured]
            watertight = surface.n_open_edges == 0
            volume = float(abs(surface.volume)) if watertight else _summed_volume(measured)
            footprint = footprints(grid, origin, spacing, level, terrain_of, epsg=epsg)
            constrained = constrained_fraction(grid, doi_grid, level, doi_threshold)
            footprint = footprint.assign(
                quantity=quantity,
                percentile=float(percentile) if percentile is not None else np.nan,
                level_kind=level_kind,
                body=stem,
                doi_constrained_fraction=constrained,
                **support.fields(),
            )
            footprint_frames.append(footprint)
            depth_to_top = (
                float(np.nanmin(footprint["depth_to_top_m"])) if len(footprint) else float("nan")
            )
            body = IsoBody(
                quantity=quantity,
                level=level,
                unit=level_unit,
                percentile=percentile,
                vertex_count=int(surface.n_points),
                face_count=int(surface.n_cells),
                volume_m3=volume,
                elevation_top_m=float(points[:, 2].max()),
                elevation_bottom_m=float(points[:, 2].min()),
                depth_to_top_m=depth_to_top,
                doi_constrained_fraction=constrained,
                centroid_easting_m=float(points[:, 0].mean()),
                centroid_northing_m=float(points[:, 1].mean()),
                centroid_elevation_m=float(points[:, 2].mean()),
                ply=ply.name,
                obj=obj.name,
                volume_basis="closed surface"
                if watertight
                else "sum of parts; " + OPEN_VOLUME_BASIS,
                level_kind=level_kind,
                level_tag=level_tag({"percentile": percentile, "level": level, "unit": level_unit}),
                label=body_label(
                    {
                        "scope": scope,
                        "quantity": quantity,
                        "percentile": percentile,
                        "level": level,
                        "unit": level_unit,
                    },
                    field_nt,
                ),
                rank=absolute_rank if level_kind == "absolute" else 0,
            )
            if level_kind == "absolute":
                absolute_rank += 1
            bodies.append(body)
            stems.append(stem)
            body_parts[stem] = measured
            body_rows.append(
                {
                    "body": stem,
                    "scope": scope,
                    **_json_safe(asdict(body)),
                    **support.fields(),
                    "part_count": len(measured),
                    "caveat": BODY_CAVEAT,
                    "geometry": body_surface_geometry(points, faces),
                }
            )
            for part in measured:
                part_rows.append(
                    {
                        "body": stem,
                        "scope": scope,
                        "quantity": quantity,
                        "percentile": percentile,
                        "level_kind": level_kind,
                        **_json_safe(part),
                        **support.fields(),
                    }
                )
    if body_rows:
        import geopandas as gpd

        bodies_gpkg = output_dir / f"{scope}_Inversion_Bodies_v01.gpkg"
        # Start clean: a rebuild must replace the package, not append another copy of every part.
        bodies_gpkg.unlink(missing_ok=True)
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            body_rows, geometry="geometry", crs=f"EPSG:{epsg}"
        )
        vector_io.write_layer(frame, bodies_gpkg, BODIES_LAYER)
        if part_rows:
            vector_io.write_attribute_table(pd.DataFrame(part_rows), bodies_gpkg, PARTS_LAYER)
        outputs.append(bodies_gpkg)
    if footprint_frames:
        merged = pd.concat(footprint_frames, ignore_index=True)
        if len(merged):
            gpkg = output_dir / f"{scope}_Inversion_Body_Footprints_v01.gpkg"
            vector_io.write_layer(merged, gpkg, "inversion_body_footprints")
            outputs.append(gpkg)
    terrain_median = float("nan")
    if grids_meta:
        meta = next(iter(grids_meta.values()))
        ny, nx = meta["shape_zyx"][1], meta["shape_zyx"][2]
        sample_x = (
            meta["origin_easting_m"] + (np.arange(0, nx, max(1, nx // 25)) + 0.5) * meta["cell_m"]
        )
        sample_y = (
            meta["origin_northing_m"] + (np.arange(0, ny, max(1, ny // 25)) + 0.5) * meta["cell_m"]
        )
        xx, yy = np.meshgrid(sample_x, sample_y)
        sampled = np.asarray(terrain_of(xx.ravel(), yy.ravel()), dtype=float)
        if np.isfinite(sampled).any():
            terrain_median = float(np.nanmedian(sampled))
    manifest = output_dir / f"{scope}_Inversion_Bodies_v01.json"
    manifest.write_text(
        json.dumps(
            _json_safe(
                {
                    "format_version": "1.2.0",
                    "surface_method": "Cell-centre containment, Gaussian smoothing, marching cubes",
                    "sample_coordinates": "origin + (index + 0.5) * cell_m",
                    "boundary_closure": "Surfaces close at terrain, survey, depth and sensitivity limits; these caps are display boundaries",
                    "scope": scope,
                    "crs_epsg": epsg,
                    "levels_percentile": list(levels),
                    "levels_absolute_si": list(absolute_levels_si),
                    "level_unit": level_unit,
                    "display_cutoff": {
                        "min_sensitivity_percentile": min_sensitivity_percentile,
                        "cells_blanked": cells_blanked,
                    },
                    "inducing_field": (
                        {
                            "amplitude_nt": float(inducing_field[0]),
                            "inclination_deg": float(inducing_field[1]),
                            "declination_deg": float(inducing_field[2]),
                        }
                        if inducing_field is not None
                        else None
                    ),
                    "smoothing_cells": smoothing_cells,
                    "core_depth_m": max_depth_m,
                    "footprint_basis": footprint_basis,
                    "terrain_median_m": terrain_median,
                    "grids": grids_meta,
                    "model_support": {
                        quantity: (
                            (model_support or {}).get(quantity) or body_model_support({}, quantity)
                        ).fields()
                        for quantity in quantities
                    },
                    "bodies": [
                        {
                            **asdict(body),
                            **(
                                (model_support or {}).get(body.quantity)
                                or body_model_support({}, body.quantity)
                            ).fields(),
                            "parts": body_parts.get(stem, []),
                        }
                        for body, stem in zip(bodies, stems, strict=True)
                    ],
                    "bodies_geopackage": (
                        f"{scope}_Inversion_Bodies_v01.gpkg" if body_rows else None
                    ),
                    "bodies_layer": BODIES_LAYER,
                    "parts_layer": PARTS_LAYER if part_rows else None,
                    "caveat": BODY_CAVEAT,
                }
            ),
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )
    outputs.append(manifest)
    return tuple(outputs)


def _write_obj(surface, path: Path, *, name: str) -> None:
    points = np.asarray(surface.points)
    faces = np.asarray(surface.faces).reshape(-1, 4)[:, 1:]
    with path.open("w", encoding="ascii") as handle:
        handle.write(f"# {name}\n# coordinates: projected easting northing elevation (metres)\n")
        handle.write(f"o {name}\n")
        for point in points:
            handle.write(f"v {point[0]:.3f} {point[1]:.3f} {point[2]:.3f}\n")
        for face in faces + 1:
            handle.write(f"f {face[0]} {face[1]} {face[2]}\n")


# --------------------------------------------------------------------------- interactive scene


def _safe_token(value: str) -> str:
    """The inversion's scope tag, ``MAG-B01`` becoming ``MAG_B01`` (see ``block_<token>``)."""

    return "".join(character if character.isalnum() else "_" for character in value).strip("_")


def scope_footprints(deliverables: Path) -> dict[str, object]:
    """Survey-coverage footprints keyed by inversion scope name, from the campaign GeoPackage.

    The inversion bounds each block scope by that block's coverage polygon and the regional scope
    by the whole coverage. Rebuilding bodies inside the voxel convex hull instead admits the
    low-value margin (44 % more cells at zuun) and shifts every percentile level.
    """

    footprints: dict[str, object] = {}
    for gpkg in sorted(Path(deliverables).glob("*_Phase11_Magnetic_Campaign_Data_v01.gpkg")):
        try:
            import fiona
            import geopandas as gpd

            available = set(fiona.listlayers(gpkg))
            for layer in ("survey_coverage", "ground_magnetic_coverage"):
                if layer not in available:
                    continue
                coverage = gpd.read_file(gpkg, layer=layer)
                if coverage.empty:
                    continue
                if layer == "survey_coverage":
                    footprints["regional"] = coverage.geometry.union_all()
                if "block_id" in coverage:
                    for block_id, part in coverage.groupby(coverage["block_id"].astype(str)):
                        footprints[f"block_{_safe_token(str(block_id))}"] = (
                            part.geometry.union_all()
                        )
        except Exception:  # noqa: BLE001 - footprints refine the bodies; they are not required
            continue
        if footprints:
            break
    return footprints


def _scope_constraints(scope_dir: Path, footprint=None):
    """Core depth from the inversion metadata and a footprint to contour within.

    ``footprint`` is the scope's survey coverage when the caller has it; otherwise the convex
    hull of the saved voxels stands in. Returns ``(max_depth_m, footprint, basis)``.
    """

    max_depth_m = None
    metadata = scope_dir / f"{scope_dir.name}_Inversion_Metadata_v01.json"
    if metadata.is_file():
        try:
            max_depth_m = float(json.loads(metadata.read_text(encoding="utf-8"))["depth_core_m"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            max_depth_m = None
    if footprint is not None and not footprint.is_empty:
        return max_depth_m, footprint, "survey coverage of the inversion scope"
    footprint = None
    basis = None
    # A scope that is not a magnetic block - the joint IP inversion - has no survey-coverage
    # polygon; it records the footprint it contoured within, so a rebuild contours the same.
    if metadata.is_file():
        try:
            recorded = json.loads(metadata.read_text(encoding="utf-8"))
            wkt = recorded.get("footprint_wkt")
            if wkt:
                from shapely import wkt as shapely_wkt

                return (
                    max_depth_m,
                    shapely_wkt.loads(wkt),
                    recorded.get("footprint_basis") or "footprint recorded by the inversion",
                )
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    voxels = scope_dir / f"{scope_dir.name}_Inversion_Voxels_v01.gpkg"
    if voxels.is_file():
        try:
            import geopandas as gpd

            points = gpd.read_file(voxels, layer="inversion_voxels", columns=["cell_dx_m"])
            if len(points):
                pad = float(points["cell_dx_m"].median()) if "cell_dx_m" in points else 0.0
                footprint = points.geometry.union_all().convex_hull.buffer(pad)
                basis = "convex hull of the saved inversion voxels"
        except Exception:  # noqa: BLE001 - the hull is a convenience, not a requirement
            footprint = None
    return max_depth_m, footprint, basis


def load_bodies(inversion_dir: Path) -> list[dict]:
    """Every body manifest under an inversion folder with its PLY resolved to a path."""

    bodies = []
    for manifest_path in sorted(Path(inversion_dir).rglob("*_Inversion_Bodies_v01.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assets = {}
        for quantity, stem, field in (
            ("susceptibility", "Scalar_Susceptibility_Model", "susceptibility_si"),
            ("mvi_amplitude", "MVI_Sparse_Spherical_Model", "magnetization_amplitude_si"),
            ("chargeability", "Chargeability_Model", "chargeability_mv_v"),
        ):
            path = manifest_path.parent / f"{manifest_path.parent.name}_{stem}_v01.vtu"
            if path.is_file():
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                assets[quantity] = {"path": str(path.resolve()), "sha256": digest, "field": field}
        for body in manifest.get("bodies", []):
            body = dict(body)
            body["scope"] = manifest.get("scope", manifest_path.parent.name)
            body["crs_epsg"] = manifest.get("crs_epsg")
            for key in ("scientific_metadata", "dataset_manifest", "vertical_datum"):
                if key not in body and key in manifest:
                    body[key] = manifest[key]
            if body["quantity"] in assets and not body.get("authoritative_vtu"):
                asset = assets[body["quantity"]]
                body["authoritative_vtu"] = {"path": asset["path"], "sha256": asset["sha256"]}
                body["quantity_field"] = asset["field"]
            body["terrain_median_m"] = manifest.get("terrain_median_m")
            body["core_depth_m"] = manifest.get("core_depth_m")
            body["path"] = manifest_path.parent / body["ply"]
            body["field_nt"] = (manifest.get("inducing_field") or {}).get("amplitude_nt")
            body["render_method"] = manifest.get("surface_method")
            body["boundary_closure"] = manifest.get("boundary_closure")
            body["display_cell_m"] = (manifest.get("grids", {}).get(body["quantity"], {})).get(
                "cell_m"
            )
            body.setdefault("level_kind", "percentile")
            body.setdefault("level_tag", level_tag(body))
            body.setdefault("label", body_label(body, body["field_nt"]))
            if body["path"].is_file():
                bodies.append(body)
    return bodies


def terrain_grid(
    terrain_of, extent, *, cells: int = 192, name: str = "the registered DEM"
) -> dict | None:
    """A coarse elevation grid over ``extent``, so the scene drapes its ground on the terrain.

    One flat sheet at the median elevation is wrong by the relief of the survey - at Nergui
    Undur the walked ground stands about 100 m above that median - and everything referenced to
    the sheet then sits at the wrong height: outlines disappear under bodies drawn at their true
    elevation, and depth below surface cannot be measured by eye, which is the one thing a 3-D
    view is for. Returns ``None`` when no terrain can be sampled, and the page falls back to the
    flat sheet and says so.
    """

    xmin, ymin, xmax, ymax = (float(value) for value in extent)
    if not (xmax > xmin and ymax > ymin):
        return None
    count = int(max(8, cells))
    eastings = np.linspace(xmin, xmax, count)
    northings = np.linspace(ymin, ymax, count)
    grid_e, grid_n = np.meshgrid(eastings, northings)
    metadata = None
    try:
        if hasattr(terrain_of, "sample_metadata"):
            metadata = terrain_of.sample_metadata(grid_e.ravel(), grid_n.ravel())
            sampled = metadata["elevation"]
        else:
            sampled = terrain_of(grid_e.ravel(), grid_n.ravel())
        elevation = np.asarray(sampled, dtype=float).reshape(grid_n.shape)
    except (OSError, ValueError, TypeError):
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
        "nx": count,
        "ny": count,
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


def surface_elevation_for(bodies: Sequence[dict], fallback: float | None = None) -> float:
    """Ground elevation to hang the 2-D image at: the bodies' terrain median, else the fallback."""

    values = [
        float(body["terrain_median_m"])
        for body in bodies
        if body.get("terrain_median_m") is not None
        and math.isfinite(float(body["terrain_median_m"]))
    ]
    if values:
        return float(np.median(values))
    if fallback is not None and math.isfinite(fallback):
        return float(fallback)
    tops = [float(body["elevation_top_m"]) for body in bodies if "elevation_top_m" in body]
    return float(max(tops)) + 50.0 if tops else 0.0


def terrain_sampler(
    dem_path: Path | None,
    *,
    epsg: int,
    fallback_elevation: float,
    vertical_offset_m: float = 0.0,
):
    """``terrain_of(eastings, northings)`` from a DEM, falling back to one elevation.

    ``vertical_offset_m`` is the campaign's DEM datum alignment (the inversion builds its mesh
    against DEM + offset); rebuilding bodies without it would put the ground tens of metres off
    the model's own surface and misreport depth-to-top.
    """

    if dem_path is not None:
        from mining_pipeline.products.scene_terrain import SceneRasterTerrain

        return SceneRasterTerrain(
            dem_path, epsg=epsg, fallback=fallback_elevation, offset=vertical_offset_m
        )
    return lambda eastings, northings: np.full(
        np.broadcast_shapes(np.shape(eastings), np.shape(northings)), float(fallback_elevation)
    )


def campaign_dem_vertical_offset(deliverables: Path) -> float:
    """The DEM datum offset the campaign inverted with, from its manifest (0 when unrecorded)."""

    for manifest_path in sorted(
        Path(deliverables).glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json")
    ):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for section in ("settings", "metrics"):
            block = manifest.get(section)
            if isinstance(block, dict):
                value = block.get("dem_vertical_offset_m")
                if isinstance(value, int | float) and math.isfinite(float(value)):
                    return float(value)
    return 0.0


def bodies_from_models(
    inversion_dir: Path,
    *,
    epsg: int,
    terrain_of,
    levels: Sequence[float] = BODY_LEVELS,
    footprints: dict[str, object] | None = None,
) -> tuple[Path, ...]:
    """Rebuild bodies for every scope under ``inversion_dir`` from the saved voxel models.

    ``footprints`` maps scope names to the coverage geometry the inversion used; when omitted it
    is read from the campaign GeoPackage beside ``inversion_dir`` (see :func:`scope_footprints`).
    """

    import pyvista as pv

    if footprints is None:
        footprints = scope_footprints(Path(inversion_dir).parent)
    outputs: list[Path] = []
    for scope_dir in sorted(path for path in Path(inversion_dir).iterdir() if path.is_dir()):
        quantities: dict[str, np.ndarray] = {}
        sensitivities: dict[str, np.ndarray] = {}
        vector_components = None
        centres = widths = None
        doi_index = {}
        for stem, array_name, quantity in (
            ("Scalar_Susceptibility_Model", "susceptibility_si", "susceptibility"),
            ("MVI_Sparse_Spherical_Model", "magnetization_amplitude_si", "mvi_amplitude"),
            # The joint 3-D IP scope: one model, chargeability in mV/V.
            ("Chargeability_Model", "chargeability_mv_v", "chargeability"),
        ):
            path = scope_dir / f"{scope_dir.name}_{stem}_v01.vtu"
            if not path.is_file():
                continue
            grid = pv.read(path)
            if array_name not in grid.cell_data:
                continue
            values = np.asarray(grid.cell_data[array_name], dtype=float)
            if "sensitivity" in grid.cell_data:
                sensitivities[quantity] = np.asarray(grid.cell_data["sensitivity"], dtype=float)
            if "doi_index" in grid.cell_data and quantity != "mvi_amplitude":
                # The scalar model carries the DOI cube when the inversion was run with a
                # reference pair, so a rebuild reports the same constrained share as the run.
                doi_index[quantity] = np.asarray(grid.cell_data["doi_index"], dtype=float)
            if quantity == "mvi_amplitude" and all(
                f"magnetization_{axis}_si" in grid.cell_data for axis in "xyz"
            ):
                vector_components = np.column_stack(
                    [
                        np.asarray(grid.cell_data[f"magnetization_{axis}_si"], dtype=float)
                        for axis in "xyz"
                    ]
                )
            if centres is None:
                centres = np.asarray(grid.cell_centers().points, dtype=float)
                edge = np.cbrt(np.abs(np.asarray(grid.compute_cell_sizes()["Volume"], dtype=float)))
                widths = np.column_stack((edge, edge, edge))
            quantities[quantity] = values
        if not quantities or centres is None or widths is None:
            continue
        # Same order as the inversion writes them, so body colours match across both paths.
        quantities = {
            name: quantities[name]
            for name in ("mvi_amplitude", "susceptibility", "chargeability")
            if name in quantities
        }
        electrical = "chargeability" in quantities
        finite_widths = widths[np.isfinite(widths[:, 0])]
        cell = float(np.median(finite_widths[:, 0])) if len(finite_widths) else 25.0
        max_depth_m, footprint, basis = _scope_constraints(
            scope_dir, footprints.get(scope_dir.name)
        )
        metadata = scope_metadata(scope_dir)
        field = metadata.get("inducing_field") or {}
        inducing_field = (
            (
                float(field["amplitude_nt"]),
                float(field["inclination_deg"]),
                float(field["declination_deg"]),
            )
            if {"amplitude_nt", "inclination_deg", "declination_deg"} <= set(field)
            else None
        )
        cutoff = (metadata.get("display_cutoff") or {}).get("min_sensitivity_percentile")
        if cutoff is None:
            cutoff = (metadata.get("depth_of_investigation") or {}).get(
                "display_min_sensitivity_percentile"
            )
        outputs.extend(
            write_scope_bodies(
                centres=centres,
                widths=widths,
                quantities=quantities,
                output_dir=scope_dir,
                scope=scope_dir.name,
                cell=cell,
                epsg=epsg,
                terrain_of=terrain_of,
                levels=levels,
                max_depth_m=max_depth_m,
                footprint_geometry=footprint,
                footprint_basis=basis,
                sensitivity=sensitivities or None,
                min_sensitivity_percentile=float(cutoff) if cutoff is not None else None,
                absolute_levels_si=(
                    tuple(
                        float(v)
                        for v in ([metadata.get("chargeable_threshold_mv_v")] if electrical else [])
                        if v is not None
                    )
                    if electrical
                    else tuple(metadata.get("body_absolute_levels_si") or ())
                ),
                vector_components=vector_components,
                inducing_field=inducing_field,
                doi_index=doi_index,
                doi_threshold=float(
                    metadata.get("depth_of_investigation", {}).get("threshold", 0.2)
                ),
                level_unit="mV/V" if electrical else "SI",
                model_support={
                    quantity: body_model_support(metadata, quantity) for quantity in quantities
                },
            )
        )
    return tuple(outputs)


def scope_metadata(scope_dir: Path) -> dict:
    """The inversion metadata written beside a scope's models, or an empty dict."""

    path = Path(scope_dir) / f"{Path(scope_dir).name}_Inversion_Metadata_v01.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _bearing_word(dx: float, dy: float, span: float) -> str:
    """``north-west of the survey centre`` for an offset, or ``at the survey centre``."""

    if math.hypot(dx, dy) < max(span * 0.1, 100.0):
        return "at the centre of the survey"
    angle = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    names = (
        "north",
        "north-east",
        "east",
        "south-east",
        "south",
        "south-west",
        "west",
        "north-west",
    )
    return f"{names[int(((angle + 22.5) % 360.0) // 45)]} of the survey centre"


def block_summaries(
    lines, metrics=None, *, label: str = "Flight block", note: str = ""
) -> tuple[dict[str, Any], ...]:
    """One record per survey block: where it is, how it was flown and how well the model fitted.

    The scene groups its body surfaces under these. Colour carries the quantity and the threshold,
    which repeat in every block by design, so only the block itself tells two identical-looking
    surfaces apart; a reader needs to know what a block is before that helps.
    """

    if lines is None or not len(lines) or "block_id" not in getattr(lines, "columns", ()):
        return ()
    import pandas as pd

    metrics = dict(metrics or {})
    walked = label.casefold().startswith("walk")
    whole = lines.total_bounds
    centre = ((whole[0] + whole[2]) / 2.0, (whole[1] + whole[3]) / 2.0)
    span = max(whole[2] - whole[0], whole[3] - whole[1])
    records: list[dict[str, Any]] = []
    for block_id, frame in lines.groupby("block_id"):
        scope = f"block_{str(block_id).replace('-', '_')}"
        # A block the run inverted carries its observation count in the metrics; the note
        # explains a block with no bodies, so an inverted block does not get it.
        inverted = isinstance(metrics.get(f"{scope}_observations"), int | float)
        bounds = frame.total_bounds
        facts: list[str] = []
        spacing = metrics.get(f"{scope}_representative_line_spacing_m")
        facts.append(
            f"{len(frame)} line"
            + ("s" if len(frame) != 1 else "")
            + (f" about {float(spacing):,.0f} m apart" if isinstance(spacing, int | float) else "")
        )
        days = (
            pd.to_datetime(frame["start_utc"], errors="coerce", utc=True).dropna()
            if "start_utc" in frame.columns
            else pd.Series(dtype="datetime64[ns, UTC]")
        )
        flights = frame["source_stem"].nunique() if "source_stem" in frame.columns else 0
        if len(days):
            first, last = days.min().date(), days.max().date()
            verb, unit = ("walked", "rover file(s)") if walked else ("flown", "flight file(s)")
            span_text = f"{verb} {first}" + (f" to {last}" if last != first else "")
            facts.append(span_text + (f", {flights} {unit}" if flights else ""))
        observations = metrics.get(f"{scope}_observations")
        if isinstance(observations, int | float):
            facts.append(f"{float(observations):,.0f} block-averaged readings inverted")
        scalar = metrics.get(f"{scope}_scalar_normalized_rmse")
        mvi = metrics.get(f"{scope}_mvi_normalized_rmse")
        if isinstance(scalar, int | float):
            fit = f"fit {float(scalar):.2f} x the noise floor (susceptibility)"
            if isinstance(mvi, int | float):
                fit += f", {float(mvi):.2f} x (MVI)"
            facts.append(fit)
        for kind in ("scalar", "mvi"):
            status = metrics.get(f"{scope}_{kind}_fit_status")
            if status is not None:
                facts.append(f"{kind} fit assessment: {status}")
        # A block's surfaces are grouped under this record in the scene, so the share of the
        # model the data actually constrain belongs here rather than only in a metrics file.
        # A reader who sees bodies and no such number will read the shells as measured.
        constrained = metrics.get(f"{scope}_doi_constrained_fraction")
        if isinstance(constrained, int | float) and math.isfinite(float(constrained)):
            depth = metrics.get(f"{scope}_doi_depth_m")
            fact = f"Scalar reference-model DOI: {100 * float(constrained):.0f}% of the scalar core volume below the threshold"
            if isinstance(depth, int | float) and math.isfinite(float(depth)):
                # The depth is the top of the first bin where under half the cells are
                # constrained. Zero means that is already true at the surface, and reporting
                # it as "to about 0 m" reads as a formatting fault rather than as the finding.
                fact += (
                    ", with under half of them constrained even in the shallowest bin"
                    if float(depth) <= 0.0
                    else f", to about {float(depth):,.0f} m"
                )
            facts.append(fact + "; vector DOI not estimated")
        facts.append(
            f"E {bounds[0] / 1000:.1f}-{bounds[2] / 1000:.1f} km, "
            f"N {bounds[1] / 1000:.1f}-{bounds[3] / 1000:.1f} km"
        )
        records.append(
            {
                "scope": scope,
                "id": str(block_id),
                "note": "" if inverted else note,
                "bounds": [float(v) for v in bounds],
                "title": f"{label} {str(block_id).removeprefix('GROUND-')}, "
                + _bearing_word(
                    (bounds[0] + bounds[2]) / 2.0 - centre[0],
                    (bounds[1] + bounds[3]) / 2.0 - centre[1],
                    span,
                ),
                "facts": "; ".join(facts) + ".",
            }
        )
    return tuple(records)


#: Why a walking block shows no body surfaces: the ground campaign is levelled, gridded and
#: picked, and a walked block is inverted like a flown one when it has enough lines - this
#: note is kept only for a block the metrics show no inversion for.
WALKING_NOTE = (
    "Walked, not flown, and not inverted: this block had too few lines for a 3-D inversion or "
    "the inversion was off, so it has no bodies; its field is the 'ground walking survey only' "
    "drape."
)


def campaign_block_summaries(campaign_dir: Path, prefix: str) -> tuple[dict[str, Any], ...]:
    """:func:`block_summaries` read back from a finished campaign folder."""

    import geopandas as gpd

    campaign_dir = Path(campaign_dir)
    gpkg = campaign_dir / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    manifest_path = campaign_dir / f"{prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json"
    if not gpkg.is_file():
        return ()
    metrics = {}
    if manifest_path.is_file():
        metrics = json.loads(manifest_path.read_text(encoding="utf-8")).get("metrics", {})
    try:
        frame = gpd.read_file(gpkg, layer="flight_lines")
    except Exception:  # noqa: BLE001 - a folder without flight lines simply has no blocks
        frame = None
    # The walking blocks belong in the same list: they carry no bodies, but a reader looking for
    # the ground survey in the scene has to find it named somewhere.
    try:
        walked = gpd.read_file(gpkg, layer="ground_magnetic_lines")
    except Exception:  # noqa: BLE001 - an airborne-only campaign simply has none
        walked = None
    ground_metrics = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        ground_metrics = (manifest.get("ground_campaign") or {}).get("metrics", {}) or {}
    return (
        *(block_summaries(frame, metrics) if frame is not None else ()),
        *(
            # A walked block's inversion fit lives in the run metrics like a flown block's;
            # the ground metrics say how it was walked and gridded.
            block_summaries(
                walked, {**ground_metrics, **metrics}, label="Walking block", note=WALKING_NOTE
            )
            if walked is not None
            else ()
        ),
    )


def scene_proposed_holes(collars) -> list[dict]:
    """Proposed scout holes as scene drill-hole records: collar, planned toe, caption, facts.

    ``collars`` is the proposal's collar layer (``rl_m``, ``azimuth_deg``, ``dip_deg``,
    ``planned_depth_m``, ``end_*``); the toe comes from the planned end when recorded,
    else from azimuth, dip and length.
    """

    if collars is None or not len(collars):
        return []

    def number(value):
        try:
            out = float(value)
        except (TypeError, ValueError):
            return None
        return out if math.isfinite(out) else None

    holes = []
    for record in collars.to_dict("records"):
        geometry = record.get("geometry")
        if geometry is None or geometry.is_empty:
            continue
        e, n = float(geometry.x), float(geometry.y)
        rl = number(record.get("rl_m"))
        length = number(record.get("planned_depth_m"))
        azimuth = number(record.get("azimuth_deg"))
        dip = number(record.get("dip_deg"))
        e1, n1, z1 = (
            number(record.get(k)) for k in ("end_easting", "end_northing", "end_elevation_m")
        )
        if (e1 is None or n1 is None or z1 is None) and None not in (rl, length, azimuth, dip):
            plan = length * math.cos(math.radians(abs(dip)))
            e1 = e + plan * math.sin(math.radians(azimuth))
            n1 = n + plan * math.cos(math.radians(azimuth))
            z1 = rl - length * math.sin(math.radians(abs(dip)))
        tail = str(record.get("source_part") or "").rsplit("-", 1)[-1]
        part = int(tail) if tail.isdigit() else None
        hole_id = str(record.get("drill_hole_id") or "")
        facts = [
            f"{hole_id}: proposed scout hole (magnetics only, for review)",
            f"azimuth {azimuth:.0f}, dip {dip:.0f}, planned {length:.0f} m"
            if None not in (azimuth, dip, length)
            else "geometry incomplete",
            f"on {record.get('source_body', '')} part {record.get('source_part', '')}, aim {number(record.get('aim_depth_m')) or 0:.0f} m down",
        ]
        if record.get("nearest_anomaly"):
            facts.append(f"near pick {record['nearest_anomaly']}")
        holes.append(
            {
                "id": hole_id,
                "label": f"{hole_id} {length:.0f} m (proposed)"
                if length
                else f"{hole_id} (proposed)",
                "title": " | ".join(facts),
                "e": e,
                "n": n,
                "z": rl,
                "depth_m": length,
                "e1": e1,
                "n1": n1,
                "z1": z1,
                "kind": "proposed",
                "azimuth_deg": azimuth,
                "dip_deg": dip,
                "stage": record.get("stage"),
                "rig": record.get("rig"),
                "core_size": record.get("core_size"),
                "body": str(record.get("source_body") or ""),
                "part": part,
            }
        )
    return holes


def write_scene_html(
    output_dir: Path,
    prefix: str,
    *,
    project_name: str,
    run_id: str,
    epsg: int,
    bodies: Sequence[dict],
    surface_rgb: np.ndarray | None,
    surface_extent: tuple[float, float, float, float] | None,
    surface_elevation_m: float,
    boundary,
    status: str,
    context_drapes: Sequence[tuple[str, np.ndarray, tuple[float, float, float, float]]] = (),
    surface_name: str = "Residual magnetic field",
    overlays: Sequence[dict] = (),
    drillholes: Sequence[dict] = (),
    geology: Sequence[dict] = (),
    blocks: Sequence[dict] = (),
    terrain_of=None,
    terrain_name: str = "the registered DEM",
    terrain_cells: int = 192,
    filename: str | None = None,
    method: str = "magnetics",
    scene_notes: Sequence[str] = (),
    initial_focus=None,
) -> Path:
    """A self-contained WebGL page: bodies at true coordinates beneath the residual-field image.

    ``context_drapes`` are further named images over the same ground - satellite composite, DEM
    hillshade, ASTER alteration ratios - that the page can swap in for the residual field, so the
    bodies can be read against imagery as well as against the magnetics.
    """

    from mining_pipeline.products.scientific_scene import (
        ScientificScene,
        encode_display_surface,
        scene_body_context,
    )

    body_records = []
    all_points = []
    for index, body in enumerate(bodies):
        points, faces = read_surface(body["path"])
        elevation_shift = float(body.get("elevation_shift_m", 0))
        if not np.isfinite(elevation_shift):
            raise ValueError("body elevation shift must be finite")
        points = points.copy()
        points[:, 2] += elevation_shift
        all_points.append(points)
        level_kind = str(body.get("level_kind") or "percentile")
        colour = body_colour(
            body.get("quantity"),
            body.get("percentile"),
            index,
            level_kind=level_kind,
            rank=int(body.get("rank") or 0),
        )
        body_records.append(
            {
                "node_id": str(
                    body.get("node_id")
                    or f"body:{body.get('scope') or ''}:{Path(body['path']).stem}"
                ),
                "name": body.get("label") or body_label(body, body.get("field_nt")),
                "level_kind": level_kind,
                "level_tag": body.get("level_tag") or level_tag(body),
                "visible_default": level_kind != "absolute",
                "colour": list(colour),
                **encode_display_surface(points, faces),
                **scene_body_context(body, epsg=epsg),
                "scope": str(body.get("scope") or ""),
                "elevation_shift_m": elevation_shift,
                "stem": Path(body["path"]).stem,
                "quantity": body.get("quantity"),
                "unit": body["unit"]
                if "unit" in body
                else (body.get("scientific_metadata") or {}).get(
                    "unit", QUANTITY_UNITS.get(str(body.get("quantity") or "").casefold())
                ),
                "percentile": body.get("percentile"),
                "level": body.get("level"),
                "depth_to_top_m": body.get("depth_to_top_m"),
                "volume_m3": body.get("volume_m3"),
                # The block's share is an average over its whole inverted volume, padding
                # included; a p97 core sits where the data are and scores far higher. The
                # reader picking a body off this list needs that body's number, not the block's.
                "doi_constrained_fraction": body.get("doi_constrained_fraction"),
                "render_method": body.get("render_method"),
                "boundary_closure": body.get("boundary_closure"),
                "display_cell_m": body.get("display_cell_m"),
                "parts": [
                    {
                        key: value + elevation_shift
                        if key
                        in {
                            "elevation_top_m",
                            "elevation_base_m",
                            "centroid_elevation_m",
                            "top_elevation_m",
                            "ground_elevation_m",
                        }
                        and value is not None
                        else value
                        for key, value in part.items()
                    }
                    for part in body.get("parts") or []
                ],
            }
        )
    if surface_extent is not None:
        xmin, ymin, xmax, ymax = surface_extent
        all_points.append(
            np.array(
                [
                    [xmin, ymin, surface_elevation_m],
                    [xmax, ymax, surface_elevation_m],
                ]
            )
        )
    if not all_points:
        raise MagneticCampaignError("the 3-D scene has neither bodies nor a surface image")
    stacked = np.vstack(all_points)
    origin = stacked.mean(axis=0)
    view_span_m = None
    if initial_focus is not None:
        focus = np.asarray(initial_focus, dtype=float)
        if focus.ndim != 2 or focus.shape[1] != 3 or not len(focus) or not np.isfinite(focus).all():
            raise ValueError("initial scene focus must contain finite XYZ points")
        origin = (focus.min(axis=0) + focus.max(axis=0)) / 2
        view_span_m = max(800.0, float(np.ptp(focus[:, :2], axis=0).max()) * 1.4)
    bounds = {
        "emin": float(stacked[:, 0].min()),
        "emax": float(stacked[:, 0].max()),
        "nmin": float(stacked[:, 1].min()),
        "nmax": float(stacked[:, 1].max()),
        "zmin": float(stacked[:, 2].min()),
        "zmax": float(max(stacked[:, 2].max(), surface_elevation_m)),
    }
    surfaces = []
    if surface_rgb is not None and surface_extent is not None:
        surfaces.append(
            {
                "name": str(surface_name),
                "extent": [float(value) for value in surface_extent],
                "image": _png_data_uri(surface_rgb),
            }
        )
    for name, rgb, extent in context_drapes:
        if rgb is None:
            continue
        surfaces.append(
            {
                "name": str(name),
                "extent": [float(value) for value in extent],
                "image": _png_data_uri(rgb),
            }
        )
    boundary_lines = []
    if boundary is not None:
        for geometry in boundary.geometry:
            for ring in _rings(geometry):
                boundary_lines.append([[float(x), float(y)] for x, y in ring])
    scene = {
        "project": project_name,
        "method": method,
        "scene_notes": list(scene_notes),
        "run_id": run_id,
        "status": status,
        "epsg": epsg,
        "origin": [float(value) for value in origin],
        "view_span_m": view_span_m,
        "bounds": bounds,
        "surface_elevation_m": float(surface_elevation_m),
        "min_strike_elongation": MIN_STRIKE_ELONGATION,
        "core_depth_m": next(
            (
                float(body["core_depth_m"])
                for body in bodies
                if body.get("core_depth_m") is not None
            ),
            None,
        ),
        "surfaces": surfaces,
        # The ground the page draws everything on. Sampled over the union of the draped images
        # so every drape, outline and grid line sits on the same surface.
        "terrain": _scene_terrain(terrain_of, surfaces, bounds, terrain_name, cells=terrain_cells),
        "boundary": boundary_lines,
        "overlays": list(overlays),
        # Historical holes: collar, toe and caption, drawn as vertical lines with a
        # detail text carrying depth, register facts and the position basis.
        "drillholes": list(drillholes),
        # What each inverted block is, so the reader knows which survey a surface came from.
        "blocks": [
            {
                "scope": str(block.get("scope") or ""),
                "id": str(block.get("id") or ""),
                "title": str(block.get("title") or ""),
                "facts": str(block.get("facts") or ""),
                "note": str(block.get("note") or ""),
            }
            for block in blocks
        ],
        "bodies": body_records,
        # Geological model unit surfaces (GemPy), drawn translucent so the bodies stay legible.
        "geology": [
            {
                "node_id": str(unit.get("node_id") or f"geology:{unit['name']}"),
                "name": str(unit["name"]),
                "colour": [float(v) for v in unit["colour"]],
                "visible_default": bool(unit.get("visible_default", False)),
                **encode_display_surface(unit["vertices"], unit["faces"]),
                **scene_body_context(unit, epsg=epsg),
            }
            for unit in geology
        ],
    }
    scene = ScientificScene.from_portable(scene).payload
    path = Path(output_dir) / (filename or f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html")
    # Strict JSON: a bare NaN (an unclosed body's volume) makes the browser's parse throw and
    # leaves the page blank.
    path.write_text(render_scene_html(scene), encoding="utf-8")
    return path


def _scene_terrain(terrain_of, surfaces, bounds, name: str, cells: int = 192) -> dict | None:
    """The terrain grid for a scene: over every drape, or over the bodies when there is none."""

    if terrain_of is None:
        return None
    boxes = [tuple(float(value) for value in item["extent"]) for item in surfaces]
    if not boxes:
        boxes = [(bounds["emin"], bounds["nmin"], bounds["emax"], bounds["nmax"])]
    extent = (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )
    return terrain_grid(terrain_of, extent, cells=cells, name=name)


def _rings(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [list(geometry.exterior.coords), *(list(ring.coords) for ring in geometry.interiors)]
    if geometry.geom_type == "MultiPolygon":
        return [ring for part in geometry.geoms for ring in _rings(part)]
    if geometry.geom_type in {"LineString", "LinearRing"}:
        return [list(geometry.coords)]
    if geometry.geom_type in {"MultiLineString", "GeometryCollection"}:
        return [ring for part in geometry.geoms for ring in _rings(part)]
    return []


def _png_data_uri(rgb: np.ndarray) -> str:
    from PIL import Image

    mode = "RGBA" if np.shape(rgb)[-1] == 4 else "RGB"
    image = Image.fromarray(np.ascontiguousarray(rgb.astype(np.uint8)), mode=mode)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def oblique_projection(yaw_deg: float = 35.0, tilt_deg: float = 32.0):
    """Return ``project(e, n, z) -> (x, y, depth)`` for an orthographic oblique view."""

    yaw = math.radians(yaw_deg)
    tilt = math.radians(tilt_deg)

    def project(e, n, z):
        e = np.asarray(e, dtype=float)
        n = np.asarray(n, dtype=float)
        z = np.asarray(z, dtype=float)
        x = e * math.cos(yaw) - n * math.sin(yaw)
        y = e * math.sin(yaw) + n * math.cos(yaw)
        screen_y = z * math.cos(tilt) + y * math.sin(tilt)
        depth = y * math.cos(tilt) - z * math.sin(tilt)
        return x, screen_y, depth

    return project


def render_scene_html(scene: dict) -> str:
    """Compatibility entry point for the product-layer portable renderer."""
    from mining_pipeline.products.scene_browser import render_scene_html as render

    return render(scene)
