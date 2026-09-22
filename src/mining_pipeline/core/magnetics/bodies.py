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
import io
import json
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import units
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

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


def level_tag(body: dict) -> str:
    """``p97`` for a percentile shell, ``0.02 SI shell`` for an absolute cutoff."""

    percentile = body.get("percentile")
    if percentile is not None:
        return f"p{int(float(percentile))}"
    unit = body.get("unit") or QUANTITY_UNITS.get(str(body.get("quantity") or "").casefold(), "SI")
    return f"{float(body.get('level') or 0.0):.3g} {unit} shell"


def body_label(body: dict, field_nt: float | None = None) -> str:
    """Scene and project label: scope, quantity, level and the cutoff in the quantity's unit.

    A magnetic cutoff is stated in SI and A/m; a chargeability cutoff is mV/V, and running it
    through the magnetic conversion would print a chargeability as a susceptibility.
    """

    level = float(body.get("level") or 0.0)
    quantity = str(body.get("quantity") or "")
    unit = body.get("unit") or QUANTITY_UNITS.get(quantity.casefold(), "SI")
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
    starts = np.floor((low - origin) / cell + 1e-6).astype(int)
    stops = np.ceil((high - origin) / cell - 1e-6).astype(int)
    for index in order:
        sx, sy, sz = starts[index]
        ex, ey, ez = stops[index]
        grid[
            max(sz, 0) : max(ez, sz + 1),
            max(sy, 0) : max(ey, sy + 1),
            max(sx, 0) : max(ex, sx + 1),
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
    """The triangulated surface as a shapely MultiPolygon Z, one polygon per triangle.

    QGIS renders MultiPolygon Z features in its 3-D map with a polygon symbol clamped to the
    vertex elevations, so this is how the smooth body reaches a QGIS user without plugins.
    """

    import shapely

    triangles = np.asarray(points, dtype=float)[np.asarray(faces, dtype=np.int64)]
    if triangles.size == 0:
        return shapely.MultiPolygon()
    return shapely.multipolygons(shapely.polygons(triangles))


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
    # marching_cubes returns (z, y, x) index coordinates; shift for the padding cell.
    world = np.column_stack(
        (
            origin[0] + vertices[:, 2] - cell,
            origin[1] + vertices[:, 1] - cell,
            origin[2] + vertices[:, 0] - cell,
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


def _region_of(points, regions) -> int | None:
    """The labelled voxel region most of a part's vertices sit on, or None."""

    labels, origin, cell = regions
    nz, ny, nx = labels.shape
    # Grid values sit at origin + index * cell (see extract_isosurface), so round, not floor.
    ix = np.clip(np.rint((points[:, 0] - origin[0]) / cell).astype(int), 0, nx - 1)
    iy = np.clip(np.rint((points[:, 1] - origin[1]) / cell).astype(int), 0, ny - 1)
    iz = np.clip(np.rint((points[:, 2] - origin[2]) / cell).astype(int), 0, nz - 1)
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
    """Polygons where the body exceeds ``level`` in any depth, with depth to top."""

    import geopandas as gpd
    from shapely.geometry import Polygon
    from skimage import measure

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
    padded = np.pad(column_hit.astype(float), 1)
    polygons = []
    for contour in measure.find_contours(padded, 0.5):
        if len(contour) < 4:
            continue
        # contour rows/cols index the padded mask; convert to world coordinates of cell edges.
        xs = origin[0] + (contour[:, 1] - 1.0) * cell
        ys = origin[1] + (contour[:, 0] - 1.0) * cell
        polygon = Polygon(zip(xs, ys, strict=True))
        if not polygon.is_valid:
            polygon = polygon.buffer(0)
        if polygon.is_empty or polygon.area < cell * cell:
            continue
        polygons.append(polygon)
    if not polygons:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"level": [], "area_m2": [], "depth_to_top_m": [], "elevation_top_m": []},
            geometry=[],
            crs=f"EPSG:{epsg}",
        )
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
    from shapely import contains_xy

    for polygon in polygons:
        inside = contains_xy(polygon, eastings, northings)
        if not inside.any():
            continue
        finite_depth = depths[inside][np.isfinite(depths[inside])]
        rows.append(
            {
                "level": float(level),
                "area_m2": float(polygon.area),
                "depth_to_top_m": float(finite_depth.min()) if finite_depth.size else float("nan"),
                "elevation_top_m": float(tops[inside].max()),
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

    from mining_pipeline.core import vector_io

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
                build_regular_grid(centres, widths, components[:, axis], cell=cell)[0]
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
            points = np.asarray(surface.points)
            measured = part_metrics(
                surface,
                terrain_of,
                voxels=(grid, origin, spacing, level),
                vector_grids=vector_grids,
                field=inducing_field,
            )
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
            faces = np.asarray(surface.faces).reshape(-1, 4)[:, 1:]
            body_rows.append(
                {
                    "body": stem,
                    "scope": scope,
                    **_json_safe(asdict(body)),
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
                    "format_version": "1.1.0",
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
                    "bodies": [
                        {**asdict(body), "parts": body_parts.get(stem, [])}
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

            if "survey_coverage" not in fiona.listlayers(gpkg):
                continue
            coverage = gpd.read_file(gpkg, layer="survey_coverage")
        except Exception:  # noqa: BLE001 - footprints refine the bodies; they are not required
            continue
        if coverage.empty:
            continue
        footprints["regional"] = coverage.geometry.union_all()
        if "block_id" in coverage:
            for block_id, part in coverage.groupby(coverage["block_id"].astype(str)):
                footprints[f"block_{_safe_token(str(block_id))}"] = part.geometry.union_all()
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
        for body in manifest.get("bodies", []):
            body = dict(body)
            body["scope"] = manifest.get("scope", manifest_path.parent.name)
            body["terrain_median_m"] = manifest.get("terrain_median_m")
            body["core_depth_m"] = manifest.get("core_depth_m")
            body["path"] = manifest_path.parent / body["ply"]
            body["field_nt"] = (manifest.get("inducing_field") or {}).get("amplitude_nt")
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
    try:
        elevation = np.asarray(terrain_of(grid_e.ravel(), grid_n.ravel()), dtype=float).reshape(
            grid_n.shape
        )
    except (OSError, ValueError, TypeError):
        # The ground surface is a convenience; failing to sample it must not void the scene.
        return None
    finite = np.isfinite(elevation)
    if not finite.any():
        return None
    if not finite.all():
        elevation = np.where(finite, elevation, float(np.median(elevation[finite])))
    return {
        "extent": [xmin, ymin, xmax, ymax],
        "nx": count,
        "ny": count,
        "source": str(name),
        "min": float(elevation.min()),
        "max": float(elevation.max()),
        "z": base64.b64encode(elevation.astype("<f4").tobytes()).decode("ascii"),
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

    def sample(eastings, northings):
        eastings = np.asarray(eastings, dtype=float)
        northings = np.asarray(northings, dtype=float)
        values = np.full(len(eastings), float(fallback_elevation), dtype=float)
        if dem_path is None or not Path(dem_path).is_file():
            return values
        import rasterio
        from pyproj import Transformer

        with rasterio.open(dem_path) as dataset:
            x, y = eastings, northings
            if dataset.crs is not None and dataset.crs.to_epsg() != epsg:
                transform = Transformer.from_crs(f"EPSG:{epsg}", dataset.crs, always_xy=True)
                x, y = transform.transform(eastings, northings)
            sampled = np.asarray(
                [item[0] for item in dataset.sample(zip(x, y, strict=True))], dtype=float
            )
            invalid = ~np.isfinite(sampled)
            if dataset.nodata is not None:
                invalid |= np.isclose(sampled, dataset.nodata)
            values[~invalid] = sampled[~invalid] + float(vertical_offset_m)
        return values

    return sample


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


def read_surface(path: Path):
    import pyvista as pv

    surface = pv.read(path)
    points = np.asarray(surface.points, dtype=float)
    faces = np.asarray(surface.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
    return points, faces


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
                "name": body.get("label") or body_label(body, body.get("field_nt")),
                "level_kind": level_kind,
                "level_tag": body.get("level_tag") or level_tag(body),
                "visible_default": level_kind != "absolute",
                "colour": list(colour),
                "vertices": base64.b64encode(points.astype("<f4").tobytes()).decode("ascii"),
                "faces": base64.b64encode(faces.astype("<u4").tobytes()).decode("ascii"),
                "scope": str(body.get("scope") or ""),
                "elevation_shift_m": elevation_shift,
                "stem": Path(body["path"]).stem,
                "quantity": body.get("quantity"),
                "percentile": body.get("percentile"),
                "level": body.get("level"),
                "depth_to_top_m": body.get("depth_to_top_m"),
                "volume_m3": body.get("volume_m3"),
                # The block's share is an average over its whole inverted volume, padding
                # included; a p97 core sits where the data are and scores far higher. The
                # reader picking a body off this list needs that body's number, not the block's.
                "doi_constrained_fraction": body.get("doi_constrained_fraction"),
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
        # hover title carrying depth, register facts and the position basis.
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
                "name": str(unit["name"]),
                "colour": [float(v) for v in unit["colour"]],
                "visible_default": bool(unit.get("visible_default", False)),
                "vertices": base64.b64encode(
                    np.asarray(unit["vertices"], dtype=float).astype("<f4").tobytes()
                ).decode("ascii"),
                "faces": base64.b64encode(np.asarray(unit["faces"]).astype("<u4").tobytes()).decode(
                    "ascii"
                ),
            }
            for unit in geology
        ],
    }
    path = Path(output_dir) / (filename or f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html")
    # Strict JSON: a bare NaN (an unclosed body's volume) makes the browser's parse throw and
    # leaves the page blank.
    payload = json.dumps(_json_safe(scene), allow_nan=False)
    path.write_text(_SCENE_TEMPLATE.replace("__SCENE_JSON__", payload), encoding="utf-8")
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
        return [list(geometry.exterior.coords)]
    if geometry.geom_type == "MultiPolygon":
        return [list(part.exterior.coords) for part in geometry.geoms]
    if geometry.geom_type in {"LineString", "LinearRing"}:
        return [list(geometry.coords)]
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


_SCENE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Geophysical inversion 3-D scene</title>
<style>
html,body{margin:0;height:100%;background:#101418;color:#e6e6e6;font:13px/1.4 system-ui,Segoe UI,Arial}
#c{display:block;width:100vw;height:100vh}
#hud{position:fixed;left:12px;top:12px;background:rgba(16,20,24,.86);padding:10px 12px;border-radius:6px;max-width:360px;max-height:calc(100vh - 24px);overflow-y:auto;box-sizing:border-box}
#hud h1{font-size:14px;margin:0 0 6px}
#hud label{display:block;margin:4px 0}
#hud .row{display:flex;gap:8px;align-items:center}
#hud input[type=range]{width:150px}
#hud .sw{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:6px;vertical-align:middle}
#hud .grp{margin:10px 0 2px;font-weight:600;border-top:1px solid rgba(255,255,255,.2);padding-top:6px}
#hud .grpnote{font-size:11px;opacity:.85;margin:0 0 4px}
#coords{position:fixed;right:12px;bottom:12px;background:rgba(16,20,24,.86);padding:8px 10px;border-radius:6px;font-family:Consolas,monospace;font-size:12px}
#labels{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:1}
#labels div{position:absolute;transform:translate(-50%,-50%);white-space:nowrap;font-family:Consolas,monospace;font-size:11px;text-shadow:0 0 3px #000,0 0 6px #000}
#labels .tick{color:#9fb4c7}
#labels .depth{color:#ffe08a;background:rgba(16,20,24,.7);padding:1px 4px;border-radius:3px}
#labels .strike{color:#8ef0a4;background:rgba(16,20,24,.7);padding:1px 4px;border-radius:3px}
#labels .hole{color:#f6b5f0;background:rgba(16,20,24,.72);padding:1px 4px;border-radius:3px;cursor:help}
#labels .hole.proposed{color:#ff9d93}
#labels .floor{color:#e6b98f;background:rgba(16,20,24,.7);padding:1px 4px;border-radius:3px}
#labels .ground{color:#cfe6ff}
#labels .line{color:#e9c4ff;background:rgba(16,20,24,.72);padding:1px 4px;border-radius:3px;cursor:help}
#panel{position:fixed;right:12px;top:12px;background:rgba(16,20,24,.94);padding:8px 10px;border-radius:6px;max-width:min(560px,52vw);max-height:62vh;overflow:auto;z-index:3}
#hud{z-index:3}
#panel tbody tr.tgt td{background:rgba(255,140,90,.16)}
#panel h2{font-size:12px;margin:0 0 6px;font-weight:600}
#panel table{border-collapse:collapse;font-size:11px;font-family:Consolas,monospace}
#panel th,#panel td{padding:2px 6px;text-align:right;border-bottom:1px solid rgba(255,255,255,.08)}
#panel th{color:#9fb4c7;font-weight:600;position:sticky;top:0;background:#141a20}
#panel td.l,#panel th.l{text-align:left}
#panel tr.sel td{background:rgba(255,224,138,.14)}
#panel .sw{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px}
#panel a{color:#8dd8ff}
#panel .note{color:#9fb4c7;margin-top:6px;font-size:11px;max-width:44em;font-family:system-ui,Segoe UI,Arial}
#toggle{position:fixed;left:12px;bottom:12px;z-index:4;background:rgba(16,20,24,.9);color:#e6e6e6;border:1px solid rgba(255,255,255,.2);border-radius:6px;padding:5px 10px;font:12px system-ui,Segoe UI,Arial;cursor:pointer}
#toggle:hover{background:rgba(44,54,64,.95)}
#warn{position:fixed;left:12px;bottom:12px;background:rgba(120,30,30,.9);padding:8px 10px;border-radius:6px;max-width:420px}
</style></head><body>
<canvas id="c"></canvas>
<div id="hud"></div><div id="panel"></div><div id="labels"></div><div id="coords"></div>
<button id="toggle" type="button">Hide panels</button><div id="warn" hidden></div>
<script id="scene" type="application/json">__SCENE_JSON__</script>
<script>
(function(){
const S=JSON.parse(document.getElementById('scene').textContent);
const ipOnly=S.method==='ip', integrated=S.method==='integrated';document.title=integrated?'Integrated drill programme':(ipOnly?'DC/IP':'Magnetic')+' inversion 3-D scene';
const canvas=document.getElementById('c');const gl=canvas.getContext('webgl',{antialias:true});
if(!gl){document.getElementById('warn').hidden=false;document.getElementById('warn').textContent='WebGL is not available in this viewer.';return;}
function b64f(s){const b=atob(s);const u=new Uint8Array(b.length);for(let i=0;i<b.length;i++)u[i]=b.charCodeAt(i);return new Float32Array(u.buffer);}
function b64u(s){const b=atob(s);const u=new Uint8Array(b.length);for(let i=0;i<b.length;i++)u[i]=b.charCodeAt(i);return new Uint32Array(u.buffer);}
const O=S.origin;const B=S.bounds;
const span=S.view_span_m||Math.max(B.emax-B.emin,B.nmax-B.nmin,1);
let vexag=1.0,zoom=1.6,yaw=0.6,pitch=0.9,panX=0,panY=0,surfaceAlpha=0.6;const visible={};
let showGround=true,showDepths=true,showStrikes=true,labelAll=false;
function shown(p,i){if(!visible[p.body])return false;if(selected>=0)return selected===i;
 return labelAll||p.major;}
const vsrc=`attribute vec3 p;attribute vec3 nrm;attribute vec2 uv;uniform mat4 mvp;uniform mat3 nm;uniform float vex;uniform vec3 org;varying vec3 vn;varying vec2 vuv;varying float vz;
void main(){vec3 q=vec3(p.x-org.x,p.y-org.y,(p.z-org.z)*vex);gl_Position=mvp*vec4(q,1.0);vn=nm*nrm;vuv=uv;vz=p.z;}`;
const fsrc=`precision mediump float;uniform vec4 col;uniform sampler2D tex;uniform int useTex;uniform float alpha;varying vec3 vn;varying vec2 vuv;
void main(){vec3 L=normalize(vec3(0.4,0.3,0.85));float d=abs(dot(normalize(vn),L));vec4 c=col;if(useTex==1){c=texture2D(tex,vuv);}gl_FragColor=vec4(c.rgb*(0.45+0.55*d),alpha*c.a);}`;
function shader(t,s){const sh=gl.createShader(t);gl.shaderSource(sh,s);gl.compileShader(sh);return sh;}
const prog=gl.createProgram();gl.attachShader(prog,shader(gl.VERTEX_SHADER,vsrc));gl.attachShader(prog,shader(gl.FRAGMENT_SHADER,fsrc));gl.linkProgram(prog);gl.useProgram(prog);
const A={p:gl.getAttribLocation(prog,'p'),n:gl.getAttribLocation(prog,'nrm'),uv:gl.getAttribLocation(prog,'uv')};
const U={mvp:gl.getUniformLocation(prog,'mvp'),nm:gl.getUniformLocation(prog,'nm'),vex:gl.getUniformLocation(prog,'vex'),org:gl.getUniformLocation(prog,'org'),col:gl.getUniformLocation(prog,'col'),tex:gl.getUniformLocation(prog,'tex'),useTex:gl.getUniformLocation(prog,'useTex'),alpha:gl.getUniformLocation(prog,'alpha')};
function buf(arr,target){const b=gl.createBuffer();gl.bindBuffer(target||gl.ARRAY_BUFFER,b);gl.bufferData(target||gl.ARRAY_BUFFER,arr,gl.STATIC_DRAW);return b;}
function normals(v,f){const n=new Float32Array(v.length);for(let i=0;i<f.length;i+=3){const a=f[i]*3,b=f[i+1]*3,c=f[i+2]*3;const ux=v[b]-v[a],uy=v[b+1]-v[a+1],uz=v[b+2]-v[a+2];const wx=v[c]-v[a],wy=v[c+1]-v[a+1],wz=v[c+2]-v[a+2];const nx=uy*wz-uz*wy,ny=uz*wx-ux*wz,nz=ux*wy-uy*wx;for(const k of[a,b,c]){n[k]+=nx;n[k+1]+=ny;n[k+2]+=nz;}}return n;}
const meshes=[];
// Geological model unit surfaces (GemPy): translucent, toggled per unit.
const geoMeshes=[];const geoVisible=[];
(S.geology||[]).forEach((gd,i)=>{const v=b64f(gd.vertices);const f=b64u(gd.faces);const idx=new Uint16Array(f.length);let ok=v.length/3<65536;for(let k=0;k<f.length;k++)idx[k]=f[k];
 if(!ok){gl.getExtension('OES_element_index_uint');}
 geoMeshes.push({name:gd.name,colour:gd.colour,vb:buf(v),nb:buf(normals(v,f)),ib:buf(ok?idx:f,gl.ELEMENT_ARRAY_BUFFER),count:f.length,type:ok?gl.UNSIGNED_SHORT:gl.UNSIGNED_INT});geoVisible[i]=gd.visible_default!==false;});
S.bodies.forEach((bd,i)=>{const v=b64f(bd.vertices);const f=b64u(bd.faces);const idx=new Uint16Array(f.length);let ok=v.length/3<65536;for(let k=0;k<f.length;k++)idx[k]=f[k];
 const m={name:bd.name,colour:bd.colour,vb:buf(v),nb:buf(normals(v,f)),ib:buf(ok?idx:f,gl.ELEMENT_ARRAY_BUFFER),count:f.length,type:ok?gl.UNSIGNED_SHORT:gl.UNSIGNED_INT,visible:true,uint:!ok};
 if(!ok){gl.getExtension('OES_element_index_uint');}meshes.push(m);visible[i]=bd.visible_default!==false;});
const SZ=S.surface_elevation_m;
// The ground. With a terrain grid every drape, outline and grid line follows the real
// topography, so a body's depth below ground is what the eye measures; without one they fall
// back to a single flat sheet at the median elevation, and the panel says so.
const TER=S.terrain||null;const TZ=TER?b64f(TER.z):null;
function terrainZ(x,y){if(!TER)return SZ;const e=TER.extent;
 const fx=Math.max(0,Math.min(TER.nx-1,(x-e[0])/(e[2]-e[0])*(TER.nx-1)));
 const fy=Math.max(0,Math.min(TER.ny-1,(y-e[1])/(e[3]-e[1])*(TER.ny-1)));
 const x0=Math.floor(fx),y0=Math.floor(fy),x1=Math.min(TER.nx-1,x0+1),y1=Math.min(TER.ny-1,y0+1);
 const tx=fx-x0,ty=fy-y0;
 const z=(TZ[y0*TER.nx+x0]*(1-tx)+TZ[y0*TER.nx+x1]*tx)*(1-ty)
        +(TZ[y1*TER.nx+x0]*(1-tx)+TZ[y1*TER.nx+x1]*tx)*ty;
 return isFinite(z)?z:SZ;}
// One terrain cell: the step anything drawn on the ground is densified to.
const TSTEP=TER?Math.max((TER.extent[2]-TER.extent[0])/(TER.nx-1),(TER.extent[3]-TER.extent[1])/(TER.ny-1)):0;
const DRAPE_N=TER?160:1;
// Seventeen drapes over four or five distinct extents: the ground mesh is built once per
// extent and shared, so the page does not sample the terrain seventeen times over.
const drapeMeshes={};
const surfaces=(S.surfaces||[]).map(sd=>{const ex=sd.extent;const n1=DRAPE_N+1;
 const key=ex.join(',');const shared=drapeMeshes[key];
 if(shared){const o={name:sd.name,vb:shared.vb,nb:shared.nb,uvb:shared.uvb,ib:shared.ib,count:shared.count,tex:null};
  const tx=gl.createTexture();const im=new Image();im.onload=function(){gl.bindTexture(gl.TEXTURE_2D,tx);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,0);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,im);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);o.tex=tx;draw();};im.src=sd.image;return o;}
 const v=new Float32Array(n1*n1*3),uv=new Float32Array(n1*n1*2),nrm=new Float32Array(n1*n1*3);
 for(let j=0;j<n1;j++)for(let i=0;i<n1;i++){const u=i/DRAPE_N,w=j/DRAPE_N,k=j*n1+i;
  const x=ex[0]+(ex[2]-ex[0])*u,y=ex[1]+(ex[3]-ex[1])*w;
  v[k*3]=x;v[k*3+1]=y;v[k*3+2]=terrainZ(x,y);uv[k*2]=u;uv[k*2+1]=1-w;}
 // Finite-difference normals, so the relief is shaded and the drape reads as ground.
 const dx=(ex[2]-ex[0])/DRAPE_N,dy=(ex[3]-ex[1])/DRAPE_N;
 for(let j=0;j<n1;j++)for(let i=0;i<n1;i++){const k=j*n1+i;
  const zl=v[(j*n1+Math.max(0,i-1))*3+2],zr=v[(j*n1+Math.min(n1-1,i+1))*3+2];
  const zd=v[(Math.max(0,j-1)*n1+i)*3+2],zu=v[(Math.min(n1-1,j+1)*n1+i)*3+2];
  const ax=-(zr-zl)/(2*dx),ay=-(zu-zd)/(2*dy),L=Math.hypot(ax,ay,1);
  nrm[k*3]=ax/L;nrm[k*3+1]=ay/L;nrm[k*3+2]=1/L;}
 const idx=new Uint16Array(DRAPE_N*DRAPE_N*6);let t=0;
 for(let j=0;j<DRAPE_N;j++)for(let i=0;i<DRAPE_N;i++){const a=j*n1+i,b=a+1,c=a+n1,d=c+1;
  idx[t++]=a;idx[t++]=b;idx[t++]=d;idx[t++]=a;idx[t++]=d;idx[t++]=c;}
 const o={name:sd.name,vb:buf(v),nb:buf(nrm),uvb:buf(uv),ib:buf(idx,gl.ELEMENT_ARRAY_BUFFER),count:idx.length,tex:null};
 drapeMeshes[key]={vb:o.vb,nb:o.nb,uvb:o.uvb,ib:o.ib,count:o.count};
 const tex=gl.createTexture();const img=new Image();img.onload=function(){gl.bindTexture(gl.TEXTURE_2D,tex);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,0);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,img);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);o.tex=tex;draw();};img.src=sd.image;return o;});
let surfaceIndex=surfaces.length?0:-1;
// Ground elevation for anything drawn on the surface; without terrain or a drape, the model top.
const GZ=(TER||surfaces.length)?terrainZ:function(){return B.zmax;};
// A trace on the ground is densified to about one terrain cell, so it follows the relief
// instead of cutting through the hill between its vertices.
function densify(pts){const out=[];for(let i=0;i<pts.length;i++){const p=pts[i];
 if(i>0&&TSTEP>0){const q=pts[i-1],d=Math.hypot(p[0]-q[0],p[1]-q[1]),n=Math.min(300,Math.floor(d/TSTEP));
  for(let k=1;k<=n;k++){const t=k/(n+1);out.push([q[0]+(p[0]-q[0])*t,q[1]+(p[1]-q[1])*t]);}}
 out.push([p[0],p[1]]);}return out;}
function onGround(pts,lift){const d=densify(pts),arr=[];
 d.forEach(p=>arr.push(p[0],p[1],GZ(p[0],p[1])+lift));
 return {vb:buf(new Float32Array(arr)),count:d.length};}
const LIFT=Math.max(4,span/700);
const lines=[];S.boundary.forEach(ring=>{lines.push(onGround(ring,LIFT*0.5));});
// Delivered interpretation outlines (a digitised anomaly map, mapped bodies) sit just above the ground image.
// Outlines are ribbons, not lines: WebGL caps line width at one pixel on most platforms, and a
// one-pixel trace over a coloured drape - or under a body drawn at its true elevation - is
// invisible. A ribbon a few tens of metres wide reads at licence scale and at close zoom alike.
const RIBBON_M=Math.max(6,span/300);
function ribbon(pts,lift){const d=densify(pts),v=[],half=RIBBON_M/2;
 for(let i=1;i<d.length;i++){const a=d[i-1],b=d[i];
  const ux=b[0]-a[0],uy=b[1]-a[1],L=Math.hypot(ux,uy);if(L<1e-6)continue;
  const nx=-uy/L*half,ny=ux/L*half,az=GZ(a[0],a[1])+lift,bz=GZ(b[0],b[1])+lift;
  v.push(a[0]-nx,a[1]-ny,az, a[0]+nx,a[1]+ny,az, b[0]+nx,b[1]+ny,bz,
         a[0]-nx,a[1]-ny,az, b[0]+nx,b[1]+ny,bz, b[0]-nx,b[1]-ny,bz);}
 return v.length?{vb:buf(new Float32Array(v)),count:v.length/3,tri:true}:null;}
// One set per source - the IP lines, the walked ground, a delivered interpretation, the
// historical workings - each with its own toggle, because they answer different questions and
// a reader wants one of them at a time.
const overlayBufs=[];const overlayVisible=[];
(S.overlays||[]).forEach((ov,oi)=>{const cols={};ov.classes.forEach(c=>{cols[c.key]=c.colour;});
 overlayVisible[oi]=ov.visible_default!==false;
 ov.rings.forEach(r=>{const o=ribbon(r.pts,LIFT);if(o){o.col=cols[r.cls]||[0.9,0.5,0.1];o.ov=oi;overlayBufs.push(o);}});});
// Ground reference: a grid at the median ground elevation, so depth below surface is readable.
const GEXT=(surfaces.length?surfaces[0]:null)?S.surfaces[0].extent:[B.emin,B.nmin,B.emax,B.nmax];
function niceStep(span){const raw=span/6;const p=Math.pow(10,Math.floor(Math.log10(raw)));const n=raw/p;return (n>=5?5:n>=2?2:1)*p;}
const STEP=niceStep(Math.max(GEXT[2]-GEXT[0],GEXT[3]-GEXT[1]));
const gridE=[],gridN=[];
for(let x=Math.ceil(GEXT[0]/STEP)*STEP;x<=GEXT[2];x+=STEP)gridE.push(x);
for(let y=Math.ceil(GEXT[1]/STEP)*STEP;y<=GEXT[3];y+=STEP)gridN.push(y);
// The grid follows the ground, one segment per terrain cell, so it reads as a surface.
function gridOn(drop){const arr=[];
 function seg(x0,y0,x1,y1){const d=Math.hypot(x1-x0,y1-y0);
  const n=Math.max(1,TSTEP>0?Math.min(400,Math.ceil(d/TSTEP)):1);
  let px=x0,py=y0,pz=GZ(x0,y0)-drop;
  for(let k=1;k<=n;k++){const t=k/n,x=x0+(x1-x0)*t,y=y0+(y1-y0)*t,z=GZ(x,y)-drop;
   arr.push(px,py,pz, x,y,z);px=x;py=y;pz=z;}}
 gridE.forEach(x=>seg(x,GEXT[1],x,GEXT[3]));
 gridN.forEach(y=>seg(GEXT[0],y,GEXT[2],y));
 seg(GEXT[0],GEXT[1],GEXT[2],GEXT[1]);seg(GEXT[2],GEXT[1],GEXT[2],GEXT[3]);
 seg(GEXT[2],GEXT[3],GEXT[0],GEXT[3]);seg(GEXT[0],GEXT[3],GEXT[0],GEXT[1]);
 return {vb:buf(new Float32Array(arr)),count:arr.length/3};}
const groundGrid=gridOn(0);
// Body contouring stops about this far below the ground: a flat base is that cut, not a
// geological contact, so the cut itself is drawn.
const FLOOR_M=(S.core_depth_m!=null&&isFinite(S.core_depth_m))?S.core_depth_m:0;
// The contouring floor hangs below the ground, so it follows the terrain like the ground does.
const floorGrid=FLOOR_M>0?gridOn(FLOOR_M):null;
let showFloor=true;
// One dropper per measured part: a vertical line from its shallowest point up to the ground.
const parts=[];
S.bodies.forEach((bd,bi)=>{if(bd.level_kind==='absolute')return;(bd.parts||[]).forEach(pt=>{
  if(pt.top_elevation_m==null||pt.ground_elevation_m==null)return;
  const label=`${bd.quantity||bd.name} ${bd.level_tag||''} #${pt.part}`;
  parts.push({body:bi,name:bd.name,label:label,colour:bd.colour,p:pt,
              size:(pt.strike_length_m||0)*(pt.across_strike_width_m||0)*(pt.vertical_extent_m||0)});});});
// Every part is listed, but labelling all of them buries the model; rank by size and mark the
// biggest few as the ones worth a dropper until the reader asks for the rest or picks a row.
const ranked=parts.map((p,i)=>i).sort((a,b)=>parts[b].size-parts[a].size);
const LABELLED=8;
ranked.slice(0,LABELLED).forEach(i=>{parts[i].major=true;});
const dropVerts=[];
parts.forEach(p=>{dropVerts.push(p.p.top_easting_m,p.p.top_northing_m,p.p.top_elevation_m,
                                 p.p.top_easting_m,p.p.top_northing_m,p.p.ground_elevation_m);});
const droppers=dropVerts.length?{vb:buf(new Float32Array(dropVerts)),count:dropVerts.length/3}:null;
// Drill holes as thin cylinders from the collar to the toe: historical holes vertical (a 20 m
// stub when the depth is unknown, at the ground where no collar elevation is recorded),
// proposed holes along their planned azimuth and dip. Radius scales with the scene.
const HOLE_R=Math.max(6,span*0.003);
function tube(x0,y0,z0,x1,y1,z1,r,n){const dx=x1-x0,dy=y1-y0,dz=z1-z0;const len=Math.hypot(dx,dy,dz)||1;const ax=dx/len,ay=dy/len,az=dz/len;let ux,uy,uz;if(Math.abs(az)<0.9){ux=-ay;uy=ax;uz=0;}else{ux=1;uy=0;uz=0;}const ul=Math.hypot(ux,uy,uz)||1;ux/=ul;uy/=ul;uz/=ul;const vx=ay*uz-az*uy,vy=az*ux-ax*uz,vz=ax*uy-ay*ux;const pos=[],nrm=[],idx=[];for(let i=0;i<n;i++){const t=i/n*2*Math.PI,c=Math.cos(t),s=Math.sin(t);const nx=ux*c+vx*s,ny=uy*c+vy*s,nz=uz*c+vz*s;pos.push(x0+nx*r,y0+ny*r,z0+nz*r,x1+nx*r,y1+ny*r,z1+nz*r);nrm.push(nx,ny,nz,nx,ny,nz);}for(let i=0;i<n;i++){const a=2*i,b=2*i+1,c=2*((i+1)%n),d=2*((i+1)%n)+1;idx.push(a,b,c,b,d,c);}return {pos:pos,nrm:nrm,idx:idx};}
const holes=(S.drillholes||[]).map(h=>{const z=(h.z!=null&&isFinite(h.z))?h.z:SZ;const d=(h.depth_m!=null&&isFinite(h.depth_m))?h.depth_m:20;const e1=(h.e1!=null&&isFinite(h.e1))?h.e1:h.e,n1=(h.n1!=null&&isFinite(h.n1))?h.n1:h.n,z1=(h.z1!=null&&isFinite(h.z1))?h.z1:z-d;return {h:h,z:z,d:d,e1:e1,n1:n1,z1:z1,kind:h.kind||'historical'};});
function holeMesh(list,colour){if(!list.length)return null;const P=[],N=[],I=[];list.forEach(o=>{const t=tube(o.h.e,o.h.n,o.z,o.e1,o.n1,o.z1,HOLE_R,12);const base=P.length/3;for(let k=0;k<t.pos.length;k++)P.push(t.pos[k]);for(let k=0;k<t.nrm.length;k++)N.push(t.nrm[k]);for(let k=0;k<t.idx.length;k++)I.push(base+t.idx[k]);});const wide=P.length/3>65535;if(wide)gl.getExtension('OES_element_index_uint');return {vb:buf(new Float32Array(P)),nb:buf(new Float32Array(N)),ib:buf(wide?new Uint32Array(I):new Uint16Array(I),gl.ELEMENT_ARRAY_BUFFER),count:I.length,type:wide?gl.UNSIGNED_INT:gl.UNSIGNED_SHORT,colour:colour};}
const histMesh=holeMesh(holes.filter(o=>o.kind!=='proposed'),[0.96,0.55,0.95]);const propMesh=holeMesh(holes.filter(o=>o.kind==='proposed'),[0.95,0.25,0.2]);const holeBuf=(histMesh||propMesh)?true:null;let showHoles=true;
// Strike bar: a horizontal line through each part's centre along its own long axis, as long as the
// part is. Azimuth is a strike, not a bearing, so the line runs both ways and carries no arrow.
const strikeVerts=[];
parts.forEach(p=>{const q=p.p;const az=q.strike_azimuth_deg,len=q.strike_length_m;
 p.strikeOk=az!=null&&isFinite(az)&&len!=null&&len>0&&q.centroid_elevation_m!=null;
 const r=(p.strikeOk?len:0)/2,a=(az||0)*Math.PI/180;
 const dx=Math.sin(a)*r,dy=Math.cos(a)*r,z=q.centroid_elevation_m||0;
 strikeVerts.push(q.centroid_easting_m-dx,q.centroid_northing_m-dy,z,
                  q.centroid_easting_m+dx,q.centroid_northing_m+dy,z);});
const strikes=strikeVerts.length?{vb:buf(new Float32Array(strikeVerts)),count:strikeVerts.length/3}:null;
const ARROW_M=150;
// Magnetisation direction: one arrow per part of the vector model, from the centroid along the
// part's mean magnetisation (inclination down-positive), with a small head; induced bodies point
// along the inducing field; remanence may point along or across it.
const arrowVerts=[];parts.forEach(p=>{const q=p.p;p.arrowOk=q.mean_inclination_deg!=null&&q.mean_declination_deg!=null&&q.centroid_elevation_m!=null;if(!p.arrowOk)return;
 const inc=q.mean_inclination_deg*Math.PI/180,dec=q.mean_declination_deg*Math.PI/180;const L=ARROW_M;
 const dx=Math.cos(inc)*Math.sin(dec)*L,dy=Math.cos(inc)*Math.cos(dec)*L,dz=-Math.sin(inc)*L;const cx=q.centroid_easting_m,cy=q.centroid_northing_m,cz=q.centroid_elevation_m;
 const tx=cx+dx,ty=cy+dy,tz=cz+dz;const hx=cx+dx*0.8,hy=cy+dy*0.8,hz=cz+dz*0.8;const s=L*0.08;
 arrowVerts.push(cx,cy,cz,tx,ty,tz, tx,ty,tz,hx+s,hy,hz, tx,ty,tz,hx-s,hy,hz);});
const arrows=arrowVerts.length?{vb:buf(new Float32Array(arrowVerts)),count:arrowVerts.length/3}:null;let showArrows=false;
let selected=-1;let currentMvp=null,viewW=1,viewH=1;
function mulVec(m,v){const o=[0,0,0,0];for(let i=0;i<4;i++){let s=0;for(let j=0;j<4;j++)s+=m[j*4+i]*v[j];o[i]=s;}return o;}
function project(e,n,z){if(!currentMvp)return null;const c=mulVec(currentMvp,[e-O[0],n-O[1],(z-O[2])*vexag,1]);
 if(c[3]<=0)return null;return {x:(c[0]/c[3]*0.5+0.5)*viewW,y:(1-(c[1]/c[3]*0.5+0.5))*viewH};}
function fmt(v,d){return v==null||!isFinite(v)?'-':v.toFixed(d===undefined?0:d);}
function mat4(){return new Float32Array(16);}
function persp(fov,asp,near,far){const f=1/Math.tan(fov/2),m=mat4();m[0]=f/asp;m[5]=f;m[10]=(far+near)/(near-far);m[11]=-1;m[14]=2*far*near/(near-far);return m;}
function mul(a,b){const o=mat4();for(let i=0;i<4;i++)for(let j=0;j<4;j++){let s=0;for(let k=0;k<4;k++)s+=a[k*4+j]*b[i*4+k];o[i*4+j]=s;}return o;}
function rotX(t){const m=mat4();m[0]=1;m[5]=Math.cos(t);m[6]=Math.sin(t);m[9]=-Math.sin(t);m[10]=Math.cos(t);m[15]=1;return m;}
function rotZ(t){const m=mat4();m[0]=Math.cos(t);m[1]=Math.sin(t);m[4]=-Math.sin(t);m[5]=Math.cos(t);m[10]=1;m[15]=1;return m;}
function trans(x,y,z){const m=mat4();m[0]=m[5]=m[10]=m[15]=1;m[12]=x;m[13]=y;m[14]=z;return m;}
function draw(){const w=canvas.clientWidth,h=canvas.clientHeight;if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;}gl.viewport(0,0,w,h);gl.clearColor(0.06,0.08,0.1,1);gl.enable(gl.DEPTH_TEST);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
 // Near and far follow the camera distance, so zooming to a metre or out to orbit both
 // still render instead of clipping the model away.
 const dist=span*zoom;const near=Math.max(span*1e-5,dist*1e-3),far=Math.max(span*40,dist*20);
 const view=mul(trans(panX,panY,-dist),mul(rotX(-pitch),rotZ(yaw)));const mvp=mul(persp(0.7,w/h,near,far),view);
 currentMvp=mvp;viewW=w;viewH=h;
 gl.uniformMatrix4fv(U.mvp,false,mvp);gl.uniformMatrix3fv(U.nm,false,new Float32Array([view[0],view[1],view[2],view[4],view[5],view[6],view[8],view[9],view[10]]));gl.uniform1f(U.vex,vexag);gl.uniform3f(U.org,O[0],O[1],O[2]);
 gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
 meshes.forEach((m,i)=>{if(!visible[i])return;gl.depthMask(!integrated);gl.uniform1i(U.useTex,0);gl.uniform4f(U.col,m.colour[0],m.colour[1],m.colour[2],1);gl.uniform1f(U.alpha,integrated?0.4:1.0);gl.bindBuffer(gl.ARRAY_BUFFER,m.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.disableVertexAttribArray(A.uv);gl.vertexAttrib2f(A.uv,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,m.ib);gl.drawElements(gl.TRIANGLES,m.count,m.type,0);});
 gl.depthMask(true);
 geoMeshes.forEach((m,i)=>{if(!geoVisible[i])return;gl.depthMask(false);gl.uniform1i(U.useTex,0);gl.uniform4f(U.col,m.colour[0],m.colour[1],m.colour[2],1);gl.uniform1f(U.alpha,0.45);gl.bindBuffer(gl.ARRAY_BUFFER,m.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.disableVertexAttribArray(A.uv);gl.vertexAttrib2f(A.uv,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,m.ib);gl.drawElements(gl.TRIANGLES,m.count,m.type,0);gl.depthMask(true);});
 const surf=surfaceIndex>=0?surfaces[surfaceIndex]:null;
 if(surf&&surf.tex){gl.depthMask(false);gl.uniform1i(U.useTex,1);gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,surf.tex);gl.uniform1i(U.tex,0);gl.uniform1f(U.alpha,surfaceAlpha);gl.bindBuffer(gl.ARRAY_BUFFER,surf.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,surf.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,surf.uvb);gl.enableVertexAttribArray(A.uv);gl.vertexAttribPointer(A.uv,2,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,surf.ib);gl.drawElements(gl.TRIANGLES,surf.count,gl.UNSIGNED_SHORT,0);gl.depthMask(true);}
 gl.uniform1i(U.useTex,0);gl.uniform4f(U.col,0.95,0.2,0.2,1);gl.uniform1f(U.alpha,1.0);gl.disableVertexAttribArray(A.n);gl.vertexAttrib3f(A.n,0,0,1);lines.forEach(l=>{gl.bindBuffer(gl.ARRAY_BUFFER,l.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINE_STRIP,0,l.count);});
 {gl.uniform1f(U.alpha,0.95);overlayBufs.forEach(l=>{if(!overlayVisible[l.ov])return;gl.uniform4f(U.col,l.col[0],l.col[1],l.col[2],1);gl.bindBuffer(gl.ARRAY_BUFFER,l.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(l.tri?gl.TRIANGLES:gl.LINE_STRIP,0,l.count);});}
 if(showGround){gl.uniform4f(U.col,0.55,0.72,0.88,1);gl.uniform1f(U.alpha,0.5);gl.bindBuffer(gl.ARRAY_BUFFER,groundGrid.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINES,0,groundGrid.count);}
 if(floorGrid&&showFloor){gl.uniform4f(U.col,0.90,0.72,0.55,1);gl.uniform1f(U.alpha,0.35);gl.bindBuffer(gl.ARRAY_BUFFER,floorGrid.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINES,0,floorGrid.count);}
 if(arrows&&showArrows){gl.uniform4f(U.col,0.10,0.95,1.0,1);gl.uniform1f(U.alpha,0.95);gl.bindBuffer(gl.ARRAY_BUFFER,arrows.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.drawArrays(gl.LINES,0,arrows.count);}
 if(droppers&&showDepths){gl.uniform4f(U.col,1.0,0.88,0.54,1);gl.uniform1f(U.alpha,0.95);gl.bindBuffer(gl.ARRAY_BUFFER,droppers.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);
  parts.forEach((p,i)=>{if(shown(p,i))gl.drawArrays(gl.LINES,i*2,2);});}
 if(strikes&&showStrikes){gl.uniform4f(U.col,0.35,0.94,0.55,1);gl.uniform1f(U.alpha,1.0);gl.bindBuffer(gl.ARRAY_BUFFER,strikes.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);
  parts.forEach((p,i)=>{if(p.strikeOk&&shown(p,i))gl.drawArrays(gl.LINES,i*2,2);});}
 if(showHoles)[histMesh,propMesh].forEach(m=>{if(!m)return;gl.uniform1i(U.useTex,0);gl.uniform4f(U.col,m.colour[0],m.colour[1],m.colour[2],1);gl.uniform1f(U.alpha,1.0);gl.bindBuffer(gl.ARRAY_BUFFER,m.vb);gl.enableVertexAttribArray(A.p);gl.vertexAttribPointer(A.p,3,gl.FLOAT,false,0,0);gl.bindBuffer(gl.ARRAY_BUFFER,m.nb);gl.enableVertexAttribArray(A.n);gl.vertexAttribPointer(A.n,3,gl.FLOAT,false,0,0);gl.disableVertexAttribArray(A.uv);gl.vertexAttrib2f(A.uv,0,0);gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,m.ib);gl.drawElements(gl.TRIANGLES,m.count,m.type,0);gl.disableVertexAttribArray(A.n);gl.vertexAttrib3f(A.n,0,0,1);});
 document.getElementById('coords').textContent=`EPSG:${S.epsg}  E ${B.emin.toFixed(0)}..${B.emax.toFixed(0)}  N ${B.nmin.toFixed(0)}..${B.nmax.toFixed(0)}  Z ${B.zmin.toFixed(0)}..${B.zmax.toFixed(0)} m  | ground ${SZ.toFixed(0)} m  | vertical x${vexag.toFixed(1)}`;
 drawLabels();}
function drawLabels(){const host=document.getElementById('labels');const out=[];
 function put(cls,text,pos,title){if(!pos||pos.x<-80||pos.y<-40||pos.x>viewW+80||pos.y>viewH+40)return;
  const tip=title?` title="${String(title).replace(/"/g,'&quot;')}"`:'';
  out.push(`<div class="${cls}"${tip} style="left:${pos.x.toFixed(1)}px;top:${pos.y.toFixed(1)}px">${text}</div>`);}
 if(showGround){
  gridE.forEach(x=>put('tick','E '+x.toFixed(0),project(x,GEXT[1],GZ(x,GEXT[1]))));
  gridN.forEach(y=>put('tick','N '+y.toFixed(0),project(GEXT[0],y,GZ(GEXT[0],y))));
  const mx=(GEXT[0]+GEXT[2])/2;
  put('ground',TER?`ground surface (${TER.min.toFixed(0)}-${TER.max.toFixed(0)} m)`:`ground ${SZ.toFixed(0)} m`,
   project(mx,GEXT[3],GZ(mx,GEXT[3])));}
 if(floorGrid&&showFloor){const mx=(GEXT[0]+GEXT[2])/2;
  put('floor',`contouring stops ${FLOOR_M.toFixed(0)} m below ground`,
   project(mx,GEXT[3],GZ(mx,GEXT[3])-FLOOR_M),'Bodies are contoured inside the configured display footprint and depth. A part whose base is flat here was cut by this floor, not by geology.');}
 if(showDepths)parts.forEach((p,i)=>{if(!shown(p,i))return;
  const mid=(p.p.top_elevation_m+p.p.ground_elevation_m)/2;
  put('depth',`${fmt(p.p.depth_to_top_m)} m`,project(p.p.top_easting_m,p.p.top_northing_m,mid));});
 if(showStrikes)parts.forEach((p,i)=>{if(!p.strikeOk||!shown(p,i))return;const q=p.p;
  const a=q.strike_azimuth_deg*Math.PI/180,r=q.strike_length_m/2;
  put('strike',`${fmt(q.strike_azimuth_deg)}&deg;`,
      project(q.centroid_easting_m+Math.sin(a)*r,q.centroid_northing_m+Math.cos(a)*r,q.centroid_elevation_m));});
 if(showHoles)holes.forEach(o=>put(o.kind==='proposed'?'hole proposed':'hole',o.h.label,project(o.h.e,o.h.n,o.z+6),o.h.title));
 // An outline that carries a label (an IP line) is named on the ground at its midpoint.
 (S.overlays||[]).forEach((ov,oi)=>{if(!overlayVisible[oi])return;ov.rings.forEach(r=>{if(!r.label)return;const m=r.pts[Math.floor(r.pts.length/2)];put('line',r.label,project(m[0],m[1],GZ(m[0],m[1])+LIFT),r.title);});});
 host.innerHTML=out.join('');}
let drag=null;canvas.addEventListener('mousedown',e=>{drag={x:e.clientX,y:e.clientY,b:e.button};});window.addEventListener('mouseup',()=>drag=null);
window.addEventListener('mousemove',e=>{if(!drag)return;const dx=e.clientX-drag.x,dy=e.clientY-drag.y;drag.x=e.clientX;drag.y=e.clientY;if(drag.b===2||e.shiftKey){panX+=dx*span*zoom*0.0015;panY-=dy*span*zoom*0.0015;}else{yaw+=dx*0.01;
  // Straight down to straight up: the model can be looked at from underneath.
  pitch=Math.max(-1.5707,Math.min(1.5707,pitch+dy*0.01));}draw();});
canvas.addEventListener('wheel',e=>{e.preventDefault();zoom*=Math.exp(e.deltaY*0.001);
 // Only guarded against zero and infinity: inside a body and far out in orbit both work.
 zoom=Math.max(1e-4,Math.min(1e4,zoom));draw();},{passive:false});canvas.addEventListener('contextmenu',e=>e.preventDefault());
// Which proposed hole tests which part, so a surface and a row can say so.
const targets=holes.filter(o=>o.kind==='proposed'&&o.h.body);
const targetsByBody={};const targetsByPart={};
targets.forEach(o=>{(targetsByBody[o.h.body]=targetsByBody[o.h.body]||[]).push(o.h.id);
 targetsByPart[o.h.body+'#'+o.h.part]=o.h.id;});
function vol(v){return v==null||!isFinite(v)?'-':Math.round(v).toLocaleString('en-US');}
// A base within one base cell of the extraction floor was cut by it rather than by geology.
function onFloor(v){return FLOOR_M>0&&v!=null&&isFinite(v)&&v>=FLOOR_M-30;}
const hud=document.getElementById('hud');let html=`<h1>${S.project} - ${integrated?'drill programme':(ipOnly?'DC/IP':'magnetic')+' inversion bodies'}</h1><div>Run ${S.run_id} | ${S.status}</div><div>Drag: rotate, over the top and under the ground | Shift-drag / right-drag: pan | wheel: zoom, unlimited | R: reset the view | H: panels</div>`;
if(S.scene_notes){const safe=t=>{const d=document.createElement('div');d.textContent=t;return d.innerHTML;};html+=S.scene_notes.map(t=>`<div class="grpnote">${safe(t)}</div>`).join('');}
if(integrated){html+='<div class="grp"><a href="Drill_Programme.html" style="color:#8dd8ff">Open collar table and target sections</a></div>';}
html+=`<div class="row"><label>Vertical exaggeration <input id="vex" type="range" min="1" max="4" step="0.1" value="1"></label></div>`;
html+=`<div class="row"><label>Surface image opacity <input id="alp" type="range" min="0" max="1" step="0.05" value="0.6"></label></div>`;
if(S.surfaces&&S.surfaces.length){html+=`<div class="row"><label>Draped image <select id="drape">${S.surfaces.map((sd,i)=>`<option value="${i}">${sd.name}</option>`).join('')}<option value="-1">None</option></select></label></div>`;
 html+=`<div class="grpnote">${TER?`The image is draped over the terrain (${TER.source}, ${TER.min.toFixed(0)}-${TER.max.toFixed(0)} m), sampled every ${(Math.max((TER.extent[2]-TER.extent[0])/(TER.nx-1),(TER.extent[3]-TER.extent[1])/(TER.ny-1))).toFixed(0)} m, so depth below ground is what you see. Each body's own depth-to-top is measured against the inversion's surface, not against this picture of it.`:`The image is one flat sheet at the median ground elevation, ${SZ.toFixed(0)} m, not draped over the terrain: a body that looks like it rests on a flat surface is resting on this sheet.`}</div>`;}
// Bodies grouped by the flight block they were inverted from. Colour carries the quantity and
// the threshold and repeats in every block by design, so the block heading is what tells two
// identical-looking surfaces apart.
const blockInfo={};(S.blocks||[]).forEach(b=>{blockInfo[b.scope]=b;});
const byScope={};S.bodies.forEach((bd,i)=>{const k=bd.scope||'';(byScope[k]=byScope[k]||[]).push(i);});
Object.keys(byScope).forEach(scope=>{const info=blockInfo[scope];
 if(info){html+=`<div class="grp">${info.title}</div><div class="grpnote">${info.facts}</div>`;}
 else if(scope){html+=`<div class="grp">${scope.replace(/_/g,' ')}</div>`;}
 byScope[scope].forEach(i=>{const bd=S.bodies[i];const c=bd.colour.map(v=>Math.round(v*255));
  const tested=targetsByBody[bd.stem||''];
  html+=`<label><input type="checkbox" data-i="${i}" ${visible[i]?'checked':''}><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${bd.name}${bd.depth_to_top_m!=null&&isFinite(bd.depth_to_top_m)?` - top ${bd.depth_to_top_m.toFixed(0)} m below ground`:''}${bd.doi_constrained_fraction!=null&&isFinite(bd.doi_constrained_fraction)?` - within DOI ${(100*bd.doi_constrained_fraction).toFixed(0)}%`:''}${tested?` - proposed ${tested.join(', ')}`:''}</label>`;});});
(S.blocks||[]).filter(b=>!byScope[b.scope]).forEach(b=>{html+=`<div class="grp">${b.title}</div><div class="grpnote">${b.facts} ${b.note||'Too few lines to invert on their own, so this block has no bodies.'}</div>`;});
html+=integrated?`<div class="grpnote"><b>Reading the surfaces.</b> These are high-response cells retained after acquisition, sensitivity, fit and available DOI filters. IP is intrinsic chargeability; magnetic scalar and vector models are alternative interpretations of the same magnetic survey. The surfaces represent geophysical contrasts. Their boundaries are not established ore contacts.</div>`:ipOnly?`<div class="grpnote"><b>Reading the surfaces.</b> These are smooth-model chargeability contours in mV/V, recovered with conductivity fixed after DC inversion. p90 and p97 are display thresholds, not probabilities. The fixed-threshold shell is off by default. The surfaces include cells beyond the DOI threshold; the fraction within DOI is reported for each body. DOI describes dependence on the reference model; it does not establish resolution, ore content, or continuity between lines. Sparse-model results are delivered separately.</div>`:`<div class="grpnote"><b>Reading the surfaces.</b> susceptibility is the scalar model, which assumes the rock is magnetised along the Earth's field; mvi_amplitude is how strongly the vector model says it is magnetised, with the direction solved, so magnetisation need not align with the inducing field. p90 is the wide halo of a contrast and p97 the tight core inside it: these are display thresholds, not probabilities or independent confirmations. The 0.01/0.02/0.05 SI shells are fixed thresholds, off by default, for comparing one block with another. These surfaces are magnetisation contrasts, not ore: nothing here is a deposit until it is drilled.</div>`;
if(targets.length){html+=`<div class="grp">Where this survey says to test (${targets.length})</div>`;
 targets.forEach(o=>{const idx=parts.findIndex(p=>(S.bodies[p.body].stem||'')===o.h.body&&p.p.part===o.h.part);
  const q=idx>=0?parts[idx].p:null;
  html+=`<div class="grpnote"><b>${o.h.id}</b>${o.h.depth_m?` ${fmt(o.h.depth_m)} m planned`:''}${q?`, into ${parts[idx].label}: top ${fmt(q.depth_to_top_m)} m below ground, ${vol(q.volume_m3)} m3`:''}.</div>`;});}
html+=`<div class="row"><label><input id="grd" type="checkbox" checked> Ground grid and coordinates</label></div>`;
if(floorGrid){html+=`<div class="row"><label><input id="flr" type="checkbox" checked> Extraction floor, ${FLOOR_M.toFixed(0)} m below ground: where body contouring stops, so a flat base is this cut and not geology</label></div>`;}
if(S.overlays&&S.overlays.length){html+=`<div class="grp">Outlines on the ground</div>`;
 S.overlays.forEach((ov,oi)=>{
  html+=`<div class="row"><label><input type="checkbox" data-ov="${oi}" ${overlayVisible[oi]?'checked':''}> ${ov.name||ov.title}</label></div>`;
  if(ov.title&&ov.title!==(ov.name||ov.title))html+=`<div class="grpnote">${ov.title}</div>`;
  ov.classes.forEach(c=>{const k=c.colour.map(v=>Math.round(v*255));html+=`<div class="row" style="font-size:11px;padding-left:16px"><span class="sw" style="background:rgb(${k[0]},${k[1]},${k[2]})"></span>${c.label} (${c.count})</div>`;});});}
html+=`<div class="row"><label><input id="dep" type="checkbox" checked> Depth-to-top droppers</label></div>`;
if(holeBuf){const nh=holes.filter(o=>o.kind!=='proposed').length,np=holes.filter(o=>o.kind==='proposed').length;html+=`<div class="row"><label><input id="hol" type="checkbox" checked> Drill holes as cylinders: ${nh} historical (magenta)${np?`, ${np} proposed (red)`:''}; hover a caption for the record</label></div>`;}
if(geoMeshes.length){html+=`<div class="row" style="font-size:11px;opacity:0.85">Geological model unit surfaces (GemPy, translucent)</div>`;geoMeshes.forEach((m,i)=>{const c=m.colour.map(v=>Math.round(v*255));html+=`<label><input type="checkbox" data-g="${i}" ${geoVisible[i]?'checked':''}><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${m.name}</label>`;});}
html+=`<div class="row"><label><input id="stk" type="checkbox" checked> Strike bars and azimuth</label></div>`;
if(arrows){html+=`<div class="row"><label><input id="arw" type="checkbox"><span class="sw" style="background:rgb(26,242,255)"></span> Magnetisation direction (MVI): a ${ARROW_M} m cyan arrow from each part centroid along the part's mean magnetisation; a body magnetised by induction alone points along the Earth's field, remanent magnetisation may point along or across that field</label></div>`;}
html+=`<div class="row"><label><input id="all" type="checkbox"> Label every part, not the largest ${LABELLED}</label></div>`;
hud.innerHTML=html;
if(integrated){hud.querySelectorAll('.grpnote').forEach(n=>{if(n.textContent.startsWith('Reading the surfaces.'))n.textContent='Reading the surfaces. These are cell boundaries from the supported high-model selection. Thresholds select contrasts within each model, not ore or equivalent physical quantities across methods. DOI filters describe reference dependence; they do not establish resolution. Missing MVI DOI remains an uncertainty.';});}
document.getElementById('vex').addEventListener('input',e=>{vexag=parseFloat(e.target.value);draw();});document.getElementById('alp').addEventListener('input',e=>{surfaceAlpha=parseFloat(e.target.value);draw();});
const drape=document.getElementById('drape');if(drape){drape.addEventListener('change',e=>{surfaceIndex=parseInt(e.target.value,10);draw();});}
document.getElementById('grd').addEventListener('change',e=>{showGround=e.target.checked;draw();});
const flr=document.getElementById('flr');if(flr){flr.addEventListener('change',e=>{showFloor=e.target.checked;draw();});}
document.querySelectorAll('input[data-ov]').forEach(cb=>cb.addEventListener('change',e=>{overlayVisible[+e.target.dataset.ov]=e.target.checked;draw();}));
document.getElementById('dep').addEventListener('change',e=>{showDepths=e.target.checked;draw();});
const hol=document.getElementById('hol');if(hol){hol.addEventListener('change',e=>{showHoles=e.target.checked;draw();});}

document.querySelectorAll('input[data-g]').forEach(cb=>cb.addEventListener('change',e=>{geoVisible[parseInt(e.target.dataset.g,10)]=e.target.checked;draw();}));
document.getElementById('stk').addEventListener('change',e=>{showStrikes=e.target.checked;draw();});
const arw=document.getElementById('arw');if(arw){arw.addEventListener('change',e=>{showArrows=e.target.checked;draw();});}
document.getElementById('all').addEventListener('change',e=>{labelAll=e.target.checked;draw();});
const panel=document.getElementById('panel');
if(parts.length){
 const rows=parts.map((p,i)=>{const c=p.colour.map(v=>Math.round(v*255));const q=p.p;
  const test=targetsByPart[(S.bodies[p.body].stem||'')+'#'+q.part]||'';
  return `<tr data-i="${i}"${test?' class="tgt"':''}><td class="l"><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${p.label}</td><td>${test||'-'}</td>`
   +`<td>${vol(q.volume_m3)}${q.closed?'':'*'}</td><td>${fmt(q.strike_length_m)}</td><td>${fmt(q.across_strike_width_m)}</td><td>${fmt(q.vertical_extent_m)}</td>`
   +`<td>${fmt(q.depth_to_top_m)}</td><td>${fmt(q.depth_to_base_m)}${onFloor(q.depth_to_base_m)?' cut':''}</td><td>${q.strike_azimuth_deg==null?'-':fmt(q.strike_azimuth_deg)}</td><td>${fmt(q.elongation,1)}</td>`
   +`<td>${q.mean_inclination_deg==null?'-':fmt(q.mean_inclination_deg)+'/'+fmt(q.mean_declination_deg)}</td><td>${q.transverse_ratio==null?'-':fmt(q.transverse_ratio,2)}</td>`
   +`<td>${fmt(q.centroid_easting_m)}</td><td>${fmt(q.centroid_northing_m)}</td></tr>`;}).join('');
 panel.innerHTML=`<h2>${ipOnly?'Model body parts':'Measured parts'} (${parts.length}) by body, largest first - click a row to isolate it</h2>`
  +`<table><thead><tr><th class="l" title="Body (quantity and threshold) and the part number within it, largest first">Body / part</th><th title="The proposed scout hole that tests this part, where one is proposed">Test hole</th><th title="Space enclosed by the part's surface, in cubic metres; * = counted from model voxels because the surface is open, so it is a lower bound">Volume m3</th><th title="Extent along strike: the part's long axis in plan">Length m</th><th title="Extent across strike: the part's short axis in plan">Width m</th><th title="Vertical extent, top to base">Height m</th><th title="Depth of the shallowest point of the part below the ground surface directly above it">Top m below ground</th><th title="Depth of the deepest point of the part below the ground surface directly above it; 'cut' means it sits on the extraction floor and the body may continue deeper than this survey resolves">Base m below ground</th><th title="Strike azimuth of the long axis, degrees clockwise from north (0-180); - when the part is too round">Az deg</th><th title="Length to width ratio; how well one direction describes the part">L:W</th><th title="Mean magnetisation direction of the part in the vector model: inclination (down-positive) / declination (clockwise from north), degrees">Mag dir</th><th title="Geometric ratio of perpendicular to absolute parallel magnetisation; not the Koenigsberger ratio">Transverse ratio</th><th title="Plan centroid, projected metres">Easting</th><th title="Plan centroid, projected metres">Northing</th></tr></thead><tbody>${rows}</tbody></table>`
  +`<div class="note"><b>Columns.</b> Test hole: the proposed scout hole aimed at this part; those rows are tinted. Volume: the space enclosed by the part's surface in cubic metres (m3); * marks a part whose smoothed surface is open (decimated, or cut at the ${fmt(S.core_depth_m)} m extraction floor or the survey edge), so its volume is counted from the model voxels above the threshold and is a lower bound. Length: extent along strike, the part's long axis in plan. Width: extent across strike. Height: vertical extent from top to base. Top and Base m below ground: how far the shallowest and deepest points of the part lie below the ground surface directly above them, so 14 and 266 means the part starts 14 m down and reaches 266 m down. A base marked 'cut' sits on the ${fmt(S.core_depth_m)} m extraction floor: body contouring stops there at the configured display depth, so the flat base is the cut and the body may continue. Az: strike azimuth of the long axis, degrees clockwise from north (0-180); a part rounder than ${fmt(S.min_strike_elongation,1)}:1 has no meaningful long axis, so it reads - and gets no strike bar. L:W: length divided by width, how well one direction describes the part. Mag dir: the part's mean magnetisation direction in the vector model, inclination (down-positive) / declination (clockwise from north); Transverse ratio: perpendicular divided by absolute parallel magnetisation; a geometric proxy, not a measurement of remanence (scalar bodies show -). Easting and Northing: plan centroid in projected metres. Hover a column heading for the same key.</div>`;
 if(ipOnly){panel.querySelectorAll('tr').forEach(tr=>{[11,10].forEach(i=>tr.children[i].remove());});
  const note=panel.querySelector('.note');note.innerHTML=note.innerHTML.replace(/Mag dir:.*?Easting and Northing:/,'Easting and Northing:');}
 panel.querySelectorAll('tbody tr').forEach(tr=>tr.addEventListener('click',()=>{
  const i=parseInt(tr.dataset.i,10);selected=selected===i?-1:i;
  panel.querySelectorAll('tbody tr').forEach(o=>o.classList.remove('sel'));
  if(selected>=0)tr.classList.add('sel');draw();}));
}else if(integrated){panel.innerHTML='<h2>Proposed collars - grid bearings, dip below horizontal</h2><table><thead><tr><th>Hole</th><th>Stage</th><th>Easting</th><th>Northing</th><th>Azimuth</th><th>Dip</th><th>Length m</th></tr></thead><tbody>'+holes.map(o=>`<tr><td>${o.h.id}</td><td>${o.h.stage||''}</td><td>${fmt(o.h.e)}</td><td>${fmt(o.h.n)}</td><td>${fmt(o.h.azimuth_deg)}</td><td>${fmt(o.h.dip_deg)}</td><td>${fmt(o.h.depth_m)}</td></tr>`).join('')+'</tbody></table><div class="note">Design coordinates on the DEM. Geophysical target intervals are not confirmed mineralisation. <a href="Drill_Programme.html">Read evidence, model profiles and limitations</a></div>';
}else{panel.hidden=true;}
// One button clears both panels out of the way, for a screenshot or a closer look at the model.
const hasPanel=parts.length>0||integrated;let panelsOn=true;const toggle=document.getElementById('toggle');
function applyPanels(){hud.hidden=!panelsOn;panel.hidden=!(panelsOn&&hasPanel);
 toggle.textContent=panelsOn?'Hide panels':'Show panels';}
toggle.addEventListener('click',()=>{panelsOn=!panelsOn;applyPanels();});
window.addEventListener('keydown',e=>{if(e.key==='h'||e.key==='H'){panelsOn=!panelsOn;applyPanels();}
 // Unlimited zoom makes it easy to end up nowhere; R comes back to the opening view.
 if(e.key==='r'||e.key==='R'){yaw=0.6;pitch=0.9;zoom=1.6;panX=0;panY=0;draw();}});
applyPanels();
hud.querySelectorAll('input[data-i]').forEach(cb=>cb.addEventListener('change',e=>{visible[+e.target.dataset.i]=e.target.checked;draw();}));
window.addEventListener('resize',draw);draw();
})();
</script></body></html>
"""
