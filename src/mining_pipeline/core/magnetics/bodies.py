"""Smooth 3-D bodies from the inversion voxel models.

The octree inversion mesh is resampled onto a regular grid and contoured with marching cubes: at
fixed levels of the model as inverted, and at percentile levels of the magnetisation amplitude
(or susceptibility) after light smoothing. The result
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
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.body_model_support import body_model_support
from mining_pipeline.core.magnetics import units
from mining_pipeline.core.magnetics.contour_levels import (
    MIN_POPULATION_CELLS,
    SMOOTHED_MODEL,
    UNSMOOTHED_MODEL,
    contour_values,
    core_cells,
    inside_doi,
    level_specs,
)
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.sensitivity_doi import sensitivity_floor
from mining_pipeline.core.spatial.model_surfaces import (
    read_surface,
    surface_geometry,
)

if TYPE_CHECKING:
    import pandas as pd

BODY_LEVELS: tuple[float, ...] = (90.0, 97.0)
MAX_TRIANGLES = 40_000
#: The unit a quantity's cutoff is stated in; anything unlisted is a magnetic property in SI.
QUANTITY_UNITS: dict[str, str] = {
    "chargeability": "mV/V",
    "conductivity": "mS/m",
    "resistivity": "ohm m",
    # A joint IP model's chargeable ground split by its resistivity (``ip.contracts.CLASS_UNIT``):
    # the chargeability over its fit's chargeable threshold.
    "chargeable_conductive": "x threshold",
    "chargeable_resistive": "x threshold",
}
#: How the surfaces are made and what the sensitivity cut is a share of, as a manifest states
#: them.
SURFACE_METHOD = (
    "Cell-centre containment and marching cubes: a fixed level on the model as inverted, "
    "a percentile level on the model after Gaussian smoothing"
)
SENSITIVITY_CUT_BASIS = "share of the core's volume, each cell weighted by its volume"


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
SURFACE_VERTEX_CENTROID_BASIS = "surface_vertex_mean"
SURFACE_VERTEX_CENTROID_DESCRIPTION = (
    "Unweighted arithmetic mean of triangulated surface vertices; depends on surface sampling "
    "and is not a volume-weighted physical or geological centroid."
)
PART_ORIENTATION_BASIS = "horizontal_surface_vertex_pca"
PART_ORIENTATION_DESCRIPTION = (
    "Geometric long-axis bearing from unweighted horizontal PCA of surface vertices; "
    "not measured geological strike or dip. Reported only for sufficiently elongated parts."
)


def _quantity_caveat(quantities):
    descriptions = set()
    for quantity in quantities:
        name = quantity.casefold()
        if name.startswith(("chargeability", "resistivity", "conductivity")):
            descriptions.add(name.split("_")[0] + " contrast")
        elif name.startswith(("mvi", "susceptibility", "magnetization", "magnetisation")):
            descriptions.add("magnetisation contrast")
        else:
            descriptions.add("physical-property contrast")
    contrast = next(iter(descriptions)) if len(descriptions) == 1 else "physical-property contrasts"
    if contrast == "magnetisation contrast":
        return BODY_CAVEAT
    return (
        f"Isosurfaces of a provisional, non-unique inversion; they outline {contrast}, "
        "not mineralisation or ore."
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
    centroid_basis: str = SURFACE_VERTEX_CENTROID_BASIS
    centroid_basis_description: str = SURFACE_VERTEX_CENTROID_DESCRIPTION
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
    #: Which DOI that fraction was judged against: ``reference_pair`` (Oldenburg & Li) or
    #: ``sensitivity`` (Christiansen & Auken); empty where there was none.
    doi_basis: str = ""
    #: The scale the model was contoured on (``contour_levels.CONTOUR_SCALES``); ``level`` stays in ``unit``.
    contour_scale: str = "linear"
    #: The model field marking the cells left out of the contouring because the inversion held
    #: them at a bound it was given (1 where held); empty where no cell was left out for that.
    held_at_bound_field: str = ""
    #: Whether ``level`` is of the model as inverted or of its smoothed copy
    #: (``UNSMOOTHED_MODEL``, ``SMOOTHED_MODEL``); a view contouring the model again reads it.
    level_model: str = SMOOTHED_MODEL
    #: The cells a percentile level was ranked over (``POPULATION_INSIDE_DOI``,
    #: ``POPULATION_CORE``); empty for a fixed level, which is ranked over nothing.
    percentile_population: str = ""
    #: ``volume_m3`` times ``doi_constrained_fraction``: how much of the body the data
    #: constrain, stated beside its volume. ``nan`` where either is unknown.
    volume_inside_doi_m3: float = float("nan")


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

    from mining_pipeline.core.model_support import doi_supported_fraction

    if doi_grid is None:
        return float("nan")
    inside = np.isfinite(grid) & (grid >= level)
    if not inside.any():
        return float("nan")
    return doi_supported_fraction(np.asarray(doi_grid, dtype=float)[inside], threshold)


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


def crop_to_finite(grid: np.ndarray, origin, cell: float, *others: np.ndarray, margin: int):
    """``grid``, and ``others`` of its shape, cut to the box of its finite cells widened by
    ``margin`` cells on every side (as far as the grid reaches), with the cut grid's origin.

    A model painted whole spans its padding, kilometres of cells its masks then blank. Cut to
    the cells left, the same surface is contoured from a small part of the samples. A margin at
    least as wide as a smoothing's reach leaves the smoothing unchanged, since every cell it
    reads beyond the box is blank either way. A grid with no finite cell is returned whole.
    """

    finite = np.isfinite(grid)
    if not finite.any():
        return grid, tuple(float(value) for value in origin), others
    box = []
    for axis in range(grid.ndim):
        present = np.flatnonzero(finite.any(axis=tuple(a for a in range(grid.ndim) if a != axis)))
        box.append(
            slice(
                max(int(present[0]) - margin, 0),
                min(int(present[-1]) + 1 + margin, grid.shape[axis]),
            )
        )
    # The grid's axes run (z, y, x); its origin is (x, y, z).
    shifted = (
        float(origin[0]) + box[2].start * cell,
        float(origin[1]) + box[1].start * cell,
        float(origin[2]) + box[0].start * cell,
    )
    window = tuple(box)
    return grid[window], shifted, tuple(other[window] for other in others)


def refine_grid(
    grid: np.ndarray, origin, cell: float, refine: int
) -> tuple[np.ndarray, tuple[float, ...], float]:
    """``grid`` sampled ``refine`` times finer for contouring a display, with the finer grid's
    origin and cell: a sample at every cell centre and ``refine - 1`` between each pair of
    neighbouring centres.

    Values are interpolated linearly between the cell centres, so a surface follows the field
    between cells instead of cutting each cell corner. Every centre is itself a sample, so a
    cell keeps its own value. Sampled only between the centres a lone cell loses to its
    neighbours: twice as fine, its eight nearest samples each take 27/64 of it, and a cell at
    twice a level falls below it. A sample is blank only where every cell it is interpolated
    from is blank, so a surface closes at the face of the last cell it wraps. Each blank cell
    first takes its nearest value, so the interpolation beside a blank stretch is not dragged
    towards a fill value.
    """

    from scipy import ndimage

    finite = np.isfinite(grid)
    if refine <= 1 or not finite.any():
        return grid, tuple(float(value) for value in origin), cell
    if not finite.all():
        nearest = ndimage.distance_transform_edt(
            ~finite, return_distances=False, return_indices=True
        )
        grid = grid[tuple(nearest)]
    fine, kept = grid, finite
    for axis, size in enumerate(grid.shape):
        sample = np.arange((size - 1) * refine + 1)
        below, above = sample // refine, -(-sample // refine)
        share = ((sample % refine) / refine).reshape(
            [-1 if other == axis else 1 for other in range(grid.ndim)]
        )
        fine = np.take(fine, below, axis=axis) * (1.0 - share) + np.take(fine, above, axis) * share
        kept = np.take(kept, below, axis=axis) | np.take(kept, above, axis=axis)
    # The first sample is the first cell's centre, so the finer grid starts short of the grid's
    # corner by the difference of their half cells.
    shift = (cell - cell / refine) / 2.0
    return (
        np.where(kept, fine, np.nan),
        tuple(float(value) + shift for value in origin),
        cell / refine,
    )


def extract_isosurface(grid: np.ndarray, origin, cell: float, level: float, *, smooth: bool = True):
    """Closed triangulated surface (E, N, Z vertices) where the grid exceeds ``level``.

    The surface crosses between the centre of each cell above the level and the centre of its
    neighbour below, so it lies within half a cell of the faces of the cells it wraps. With
    ``smooth`` it then takes the surface pass (:func:`_tidy_surface`), which is for a model
    already smoothed: the surface of a model as inverted is left as contoured.
    """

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
    except ValueError, RuntimeError:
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
    return _tidy_surface(world, faces, smooth=smooth)


def _tidy_surface(vertices: np.ndarray, faces: np.ndarray, *, smooth: bool = True):
    """The contoured triangles as one clean surface, thinned to ``MAX_TRIANGLES`` and, with
    ``smooth``, passed through a Taubin filter.

    The filter is a low-pass several cells wide, so it also shrinks whatever is as narrow as the
    cells. Measured on blocks of cells contoured as inverted, it leaves a single cell 0.00 of
    its contoured volume, a rod one cell wide 0.13, a cube two cells wide 0.76 and a cube three
    cells wide 0.97. A narrow strong body is what a fixed level exists to show, so the surface
    of a model as inverted is not filtered; a model already smoothed holds nothing that narrow.
    """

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
        if smooth:
            surface = surface.smooth_taubin(n_iter=20, pass_band=0.1)
    except ValueError, RuntimeError:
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
    along horizontal principal axes of the surface vertices. The legacy ``strike_*`` field
    names describe geometric long-axis orientation and extents, not measured geological
    strike, dip or true width. Centroid coordinates are an unweighted surface-vertex mean,
    whose sampling basis is separate from the enclosed-volume calculation.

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
                # The geometric axis has no directed sense; an almost round part cannot
                # establish a stable long-axis bearing, regardless of its vertex count.
                "strike_azimuth_deg": (
                    float(np.degrees(np.arctan2(axes[0, 0], axes[0, 1])) % 180.0)
                    if elongation >= MIN_STRIKE_ELONGATION
                    else None
                ),
                "orientation_basis": PART_ORIENTATION_BASIS,
                "orientation_basis_description": PART_ORIENTATION_DESCRIPTION,
                "elevation_top_m": float(points[:, 2].max()),
                "elevation_base_m": float(points[:, 2].min()),
                "centroid_easting_m": float(centre[0]),
                "centroid_northing_m": float(centre[1]),
                "centroid_elevation_m": float(centre[2]),
                "centroid_basis": SURFACE_VERTEX_CENTROID_BASIS,
                "centroid_basis_description": SURFACE_VERTEX_CENTROID_DESCRIPTION,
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
    doi_basis: Mapping[str, str | None] | None = None,
    level_unit: str = "SI",
    model_support: Mapping[str, ModelSupport] | None = None,
    contour_scale: Mapping[str, str] | None = None,
    held_at_bound: Mapping[str, tuple[str, np.ndarray]] | None = None,
    wrap_most: bool = False,
) -> tuple[Path, ...]:
    """Write isosurfaces, footprints and a manifest for one inversion scope.

    ``level_unit`` names the unit every level is stated in - SI for the magnetic quantities,
    mV/V for chargeability - and goes into each body's record, its label and its file stem.

    ``contour_scale`` per quantity is the scale its values are painted, smoothed, ranked and
    contoured on (``contour_levels.CONTOUR_SCALES``, ``linear`` where unnamed); the levels are
    still recorded in ``level_unit``. ``held_at_bound`` per quantity is the model field marking
    the cells its inversion held at a bound it was given and those cells (one flag per cell);
    they are left out of the percentile population and the shells
    (``contour_levels.contour_values``) and counted in the manifest. Each body records the scale
    and the field, so a view contouring the model again does the same.

    ``quantities`` maps a name (``mvi_amplitude``, ``susceptibility``) to per-cell values;
    ``terrain_of(eastings, northings)`` returns ground elevation for depth-to-top. Cells deeper
    than ``max_depth_m`` below ground or in columns outside ``footprint_geometry`` (the survey
    coverage) are blanked first, so the percentile levels and the bodies describe the constrained
    core of the model rather than its padding. ``footprint_basis`` names where that geometry
    came from, for the manifest. ``sensitivity`` per quantity with ``min_sensitivity_percentile``
    blanks the cells below the sensitivity under which that share of the core's volume lies
    (``sensitivity_doi.sensitivity_floor``), so a shell never extends into the ground the data
    see least.

    ``absolute_levels_si`` adds shells at fixed cutoffs beside the percentile ones. A fixed
    level is contoured on the model as painted, so its shell wraps every cell at or above it
    however narrow the body; a percentile level is ranked and contoured on the model smoothed
    over ``smoothing_cells``. Each body records which (``level_model``). ``wrap_most`` draws a
    fixed level even where most of the quantity's cells reach it (``contour_levels.level_specs``).

    ``vector_components`` with ``inducing_field`` give every part of a magnetisation-amplitude
    body its mean direction. ``doi_index`` with ``doi_threshold`` sets the cells the percentile
    levels are ranked over, those inside the depth of investigation, so a level is a level of
    ground the data constrain, and records per body the fraction of the ground it encloses
    that the data constrain, with that share of its volume - reported, never used to trim the
    shell, because where the magnetisation was inferred to go is itself a thing a reader needs
    to see. ``doi_basis`` per quantity names the DOI that fraction was judged against.
    """

    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    bodies: list[IsoBody] = []
    stems: list[str] = []
    cells_blanked: dict[str, int] = {}
    floors: dict[str, float] = {}
    held_cells: dict[str, dict[str, Any]] = {}
    scales = {quantity: (contour_scale or {}).get(quantity, "linear") for quantity in quantities}
    field_nt = float(inducing_field[0]) if inducing_field is not None else None
    body_rows: list[dict] = []
    part_rows: list[dict] = []
    body_parts: dict[str, list[dict]] = {}
    footprint_frames = []
    grids_meta = {}
    core = core_cells(centres, terrain_of, max_depth_m, footprint_geometry)
    cutoff = float(min_sensitivity_percentile or 0.0)
    # Without smoothing a percentile is ranked and contoured on the model as inverted too.
    percentile_model = SMOOTHED_MODEL if smoothing_cells > 0 else UNSMOOTHED_MODEL
    for quantity, values in quantities.items():
        support = (model_support or {}).get(quantity) or body_model_support({}, quantity)
        scale = scales[quantity]
        held_field, held = (held_at_bound or {}).get(quantity, ("", None))
        values = np.asarray(values, dtype=float)
        if held is not None:
            held = np.asarray(held, dtype=bool)
            held_cells[quantity] = {
                "field": held_field,
                "cells": int((held & np.isfinite(values)).sum()),
            }
        values = contour_values(values, scale=scale, held=held)
        weights = (sensitivity or {}).get(quantity) if cutoff > 0 else None
        if weights is not None and np.isfinite(weights).any():
            floor = sensitivity_floor(weights, np.prod(widths, axis=1), cutoff, core)
            weak = ~(np.asarray(weights, dtype=float) >= floor) & np.isfinite(values)
            cells_blanked[quantity], floors[quantity] = int(weak.sum()), floor
            values = np.where(weak, np.nan, values)
        if np.isfinite(values).sum() < MIN_POPULATION_CELLS:
            continue
        grid, origin, spacing = build_regular_grid(centres, widths, values, cell=cell)
        quantity_doi = doi_index.get(quantity) if isinstance(doi_index, Mapping) else doi_index
        quantity_basis = (
            str((doi_basis or {}).get(quantity) or "") if quantity_doi is not None else ""
        )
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
        if np.isfinite(grid).sum() < MIN_POPULATION_CELLS:
            continue
        # A fixed level is contoured on the model as painted, a percentile on its smoothed copy.
        models = {"absolute": grid, "percentile": smooth_grid(grid, smoothing_cells)}
        grids_meta[quantity] = {
            "origin_easting_m": origin[0],
            "origin_northing_m": origin[1],
            "origin_elevation_m": origin[2],
            "cell_m": spacing,
            "shape_zyx": list(grid.shape),
        }
        resolved = inside_doi(doi_grid, doi_threshold)
        specs, population = level_specs(
            models, resolved, levels, absolute_levels_si, scale, wrap_most=wrap_most
        )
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
        for level_kind, percentile, level, contour in specs:
            if level <= 0 and quantity != "susceptibility":
                continue
            fixed = level_kind == "absolute"
            model = models[level_kind]
            level_model = UNSMOOTHED_MODEL if fixed else percentile_model
            surface = extract_isosurface(
                model, origin, spacing, contour, smooth=level_model == SMOOTHED_MODEL
            )
            if surface is None or surface.n_cells == 0:
                continue
            stem = _body_stem(scope, quantity, percentile, level, level_unit)
            ply = output_dir / f"{stem}.ply"
            obj = output_dir / f"{stem}.obj"
            surface.save(ply, binary=True)
            _write_obj(surface, obj, name=stem)
            outputs.extend((ply, obj))
            points, faces = read_surface(ply)
            measured = part_metrics(
                surface,
                terrain_of,
                voxels=(model, origin, spacing, contour),
                vector_grids=vector_grids,
                field=inducing_field,
            )
            measured = [{**part, **support.fields()} for part in measured]
            watertight = surface.n_open_edges == 0
            volume = float(abs(surface.volume)) if watertight else _summed_volume(measured)
            footprint = footprints(model, origin, spacing, contour, terrain_of, epsg=epsg)
            constrained = constrained_fraction(model, doi_grid, contour, doi_threshold)
            footprint = footprint.assign(
                level=level,
                quantity=quantity,
                percentile=float(percentile) if percentile is not None else np.nan,
                level_kind=level_kind,
                body=stem,
                doi_constrained_fraction=constrained,
                doi_basis=quantity_basis,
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
                volume_inside_doi_m3=volume * constrained,
                elevation_top_m=float(points[:, 2].max()),
                elevation_bottom_m=float(points[:, 2].min()),
                depth_to_top_m=depth_to_top,
                doi_constrained_fraction=constrained,
                doi_basis=quantity_basis,
                contour_scale=scale,
                held_at_bound_field=held_field if held is not None else "",
                level_model=level_model,
                percentile_population="" if fixed else population,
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
                rank=absolute_rank if fixed else 0,
            )
            if fixed:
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
                    "caveat": _quantity_caveat((quantity,)),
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
    manifest = output_dir / f"{scope}_Inversion_Bodies_v01.json"
    manifest.write_text(
        json.dumps(
            _json_safe(
                {
                    "format_version": "1.4.0",
                    "surface_method": SURFACE_METHOD,
                    "sample_coordinates": "origin + (index + 0.5) * cell_m",
                    "boundary_closure": "Surfaces close at terrain, survey, depth and sensitivity limits; these caps are display boundaries",
                    "scientific_metadata": {
                        "centroid_basis": SURFACE_VERTEX_CENTROID_BASIS,
                        "centroid_basis_description": SURFACE_VERTEX_CENTROID_DESCRIPTION,
                        "part_orientation_basis": PART_ORIENTATION_BASIS,
                        "part_orientation_basis_description": PART_ORIENTATION_DESCRIPTION,
                        "part_dimension_basis": (
                            "Surface-vertex coordinate ranges along horizontal PCA axes; "
                            "geometric extents do not establish geological true width."
                        ),
                    },
                    "scope": scope,
                    "crs_epsg": epsg,
                    "levels_percentile": list(levels),
                    "levels_absolute_si": list(absolute_levels_si),
                    "level_unit": level_unit,
                    "display_cutoff": {
                        "min_sensitivity_percentile": min_sensitivity_percentile,
                        "basis": SENSITIVITY_CUT_BASIS,
                        "sensitivity_floor": floors,
                        "cells_blanked": cells_blanked,
                    },
                    "contour_scale": scales,
                    # Per quantity, the model field marking the cells its inversion held at a
                    # bound it was given and how many model cells were left out for it.
                    "held_at_bound": held_cells,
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
                    # The ground the bodies were contoured within, in the scope's CRS, so a
                    # view that contours the model again keeps to the same ground.
                    "footprint_wkt": (
                        None
                        if footprint_geometry is None or footprint_geometry.is_empty
                        else footprint_geometry.wkt
                    ),
                    "terrain_median_m": _terrain_median(grids_meta, terrain_of),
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
                            "caveat": _quantity_caveat((body.quantity,)),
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
                    "caveat": _quantity_caveat(quantities),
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


def _terrain_median(grids_meta: Mapping[str, dict], terrain_of) -> float:
    """The median ground elevation over the first contoured grid, ``nan`` where none samples."""

    if not grids_meta:
        return float("nan")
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
    return float(np.nanmedian(sampled)) if np.isfinite(sampled).any() else float("nan")


def _body_stem(
    scope: str, quantity: str, percentile: float | None, level: float, level_unit: str
) -> str:
    """A body's file stem: its percentile, or for a fixed level the level with its unit."""

    if percentile is not None:
        return f"{scope}_{quantity}_p{int(percentile):02d}_Body_v01"
    token = (
        "si" if level_unit == "SI" else "".join(ch for ch in level_unit if ch.isalnum()).casefold()
    )
    return f"{scope}_{quantity}_{token}{level:.3f}".replace(".", "p") + "_Body_v01"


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
            # A joint 3-D IP model's conductor and resistor shells, and its chargeable ground
            # split by the resistivity (``ip.contracts.CLASS_FIELDS``), are contoured from the
            # same model file.
            ("conductivity", "Chargeability_Model", "conductivity_ms_m"),
            ("resistivity", "Chargeability_Model", "resistivity_ohm_m"),
            ("chargeable_conductive", "Chargeability_Model", "chargeable_conductive_ratio"),
            ("chargeable_resistive", "Chargeability_Model", "chargeable_resistive_ratio"),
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
            body["footprint_wkt"] = manifest.get("footprint_wkt")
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


def load_parts(directory: Path) -> pd.DataFrame:
    """Every inversion body part under ``directory/inversion`` with its body's PLY path."""

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    frames = []
    for package in sorted(Path(directory).glob("inversion/**/*_Inversion_Bodies_v01.gpkg")):
        layers = set(vector_io.layer_names(package))
        if PARTS_LAYER not in layers or BODIES_LAYER not in layers:
            continue
        parts = pd.DataFrame(gpd.read_file(package, layer=PARTS_LAYER))
        surfaces = pd.DataFrame(gpd.read_file(package, layer=BODIES_LAYER))
        if parts.empty:
            continue
        metadata = scope_metadata(package.parent)
        body_records = {str(record["body"]): record for record in _records(surfaces)}
        states = [
            body_model_support(metadata, str(record.get("quantity", ""))).fields()
            if metadata
            else ModelSupport.from_fields(
                {**body_records.get(str(record["body"]), {}), **record}
            ).fields()
            for record in _records(parts)
        ]
        for key in ("fit_status", "doi_state", "decision_use", "decision_basis"):
            parts[key] = [state[key] for state in states]
        ply_by_body = {
            str(record["body"]): str(package.parent / str(record.get("ply", "")))
            for record in _records(surfaces)
        }
        parts = parts.drop(columns=[c for c in ("geometry",) if c in parts.columns])
        if "level_kind" in parts.columns:
            # Absolute-susceptibility shells are display levels, not the percentile bodies
            # the sections are defined on.
            parts = parts[parts["level_kind"].fillna("percentile") == "percentile"]
        if parts.empty:
            continue
        parts["ply_path"] = parts["body"].map(ply_by_body)
        for column in ("doi_constrained_fraction", "doi_basis"):
            if column in surfaces.columns:
                # A part inherits its body's constrained share, and the DOI it was judged
                # against, so a reader of the part can see how much of it the data resolved.
                parts[column] = parts["body"].map(
                    {str(record["body"]): record.get(column) for record in _records(surfaces)}
                )
        parts["part_id"] = [_part_id(record) for record in _records(parts)]
        frames.append(parts)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _records(frame) -> list[dict[Any, Any]]:
    return list(frame.to_dict("records")) if len(frame) else []


def _part_id(record: Mapping[Any, Any]) -> str:
    scope = str(record.get("scope", "")).removeprefix("block_").replace("_", "-")
    quantity = {"mvi_amplitude": "MVI", "susceptibility": "SUS"}.get(
        str(record.get("quantity")), str(record.get("quantity"))
    )
    percentile = record.get("percentile")
    if percentile is not None and math.isfinite(float(percentile)):
        level = f"p{int(float(percentile))}"
    else:
        # An absolute-susceptibility shell: its level is in the body stem (…_si0p020_…).
        match = re.search(r"_(si\d+p\d+)_", str(record.get("body", "")))
        level = match.group(1) if match else "abs"
    return f"{scope}-{quantity}-{level}-{int(record['part'])}"


#: The most vertices a scene's ground grid holds when its cell follows the terrain raster's own.
#: The page carries each vertex's height and four validity flags, about 24 bytes, and draws every
#: vertex in each pass, so 2**18 (512 by 512) keeps the ground within about 6.3 MB of the page;
#: Nudengiin Khar's 12.2 by 6.3 km view on GEDTM30 (0.00025 degrees, 19.6 by 27.8 m there) needs
#: about 143,000.
MAX_TERRAIN_VERTICES = 2**18
#: Nodes along the ground grid's longer side where neither a count is declared nor the terrain
#: reports its cell (a sampler that is a bare function).
DEFAULT_TERRAIN_CELLS = 192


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


def terrain_sampler(
    dem_path: Path | None,
    *,
    epsg: int,
    fallback_elevation: float,
    vertical_offset_m: float = 0.0,
):
    """``terrain_of(eastings, northings)`` from a DEM, falling back to one elevation.

    ``vertical_offset_m`` is the campaign's DEM datum alignment (the inversion builds its mesh
    against DEM + offset); sampling the DEM without it would put the ground tens of metres off
    the model's own surface and misreport depth-to-top.
    """

    if dem_path is not None:
        from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain

        return SceneRasterTerrain(
            dem_path, epsg=epsg, fallback=fallback_elevation, offset=vertical_offset_m
        )
    return lambda eastings, northings: np.full(
        np.broadcast_shapes(np.shape(eastings), np.shape(northings)), float(fallback_elevation)
    )


def scope_metadata(scope_dir: Path) -> dict:
    """The inversion metadata written beside a scope's models, or an empty dict."""

    path = Path(scope_dir) / f"{Path(scope_dir).name}_Inversion_Metadata_v01.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
