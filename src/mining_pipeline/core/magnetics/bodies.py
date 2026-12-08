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
from mining_pipeline.core.magnetics.isosurfaces import (
    CROP_MARGIN_CELLS,
    contour_refine,
    contour_samples,
    crop_to_finite,
    extract_isosurface,
    smooth_grid,
)
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.sensitivity_doi import sensitivity_floor
from mining_pipeline.core.spatial.model_surfaces import (
    read_surface,
    surface_geometry,
)
from mining_pipeline.strict_json import finite_or_none, write_json

if TYPE_CHECKING:
    import pandas as pd

BODY_LEVELS: tuple[float, ...] = (90.0, 97.0)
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
    #: How many times finer than the model's cells the shell was contoured (``contour_refine``).
    #: Older manifests lack it; their shells were contoured on the cells themselves.
    contour_refine: int = 1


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


def model_lattice_origin(centres, widths, cell: float) -> np.ndarray:
    """The lower corner of a regular grid of ``cell`` metres that stands on a model's own cells,
    moved down by whole cells until the grid holds every cell.

    In an octree a cell of any size has its faces on whole multiples of that size from the
    mesh's corner, so a cell ``cell`` metres wide, or that times a power of two, has its faces on
    the faces of the grid when the grid starts at one of its corners; along each axis the
    narrowest such cell sets the corner. A smaller cell is no guide: a 12.5 m cell can start
    halfway along a 25 m one, and a 25 m grid laid from it would read every 25 m cell half a
    cell off. A mesh with no such cell (a tensor mesh refined finer than the grid, or padded by
    other steps) is laid from its narrowest cell, which lies where it is resolved.
    """

    centres = np.asarray(centres, dtype=float).reshape(-1, 3)
    widths = np.asarray(widths, dtype=float).reshape(-1, 3)
    cell = float(cell)
    low = centres - widths / 2.0
    doublings = np.log2(np.maximum(widths / cell, 1e-12))
    on_grid = (doublings > -1e-6) & (np.abs(doublings - np.rint(doublings)) < 1e-6)
    anchor = np.empty(3)
    for axis in range(3):
        pool = np.flatnonzero(on_grid[:, axis])
        if not pool.size:
            pool = np.arange(len(low))
        anchor[axis] = low[pool[np.argmin(widths[pool, axis])], axis]
    steps = np.ceil((anchor - low.min(axis=0)) / cell - 1e-6)
    return anchor - np.maximum(steps, 0.0) * cell


def build_regular_grid(centres, widths, values, *, cell: float, lattice=None):
    """Paint octree cells onto a regular (z, y, x) grid of ``cell`` metres; NaN where no cell.

    The grid stands on the model's own cells (:func:`model_lattice_origin`): its cell faces
    lie on the faces of the model's cells of its size, so it holds each of them as one of its
    own cells and moves nothing. A grid laid on whole multiples of ``cell`` from the coordinate
    origin would read each model cell up to half a cell from where it stands and move every
    body drawn from it by as much.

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
        origin = model_lattice_origin(centres[finite], widths[finite], cell)
        extent = np.ceil((high.max(axis=0) - origin) / cell - 1e-6).astype(int)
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


@dataclass(frozen=True)
class ColumnLimits:
    """Where a body may lie in columns of ground (:func:`column_limits`): the highest elevation
    a cell centre may stand at (``ceiling``, the ground; infinite where the terrain is unknown),
    the lowest (``floor``, the ground less the core depth; minus infinity where none is given or
    the terrain is unknown) and whether each column lies in the footprint (``inside``)."""

    ceiling: np.ndarray
    floor: np.ndarray
    inside: np.ndarray

    def holds(self, z) -> np.ndarray:
        """Whether a cell centre at elevation ``z`` in each column lies within the limits."""

        z = np.asarray(z, dtype=float)
        return (z <= self.ceiling) & (z >= self.floor) & self.inside


def column_limits(
    x, y, terrain_of, max_depth_m: float | None = None, footprint=None
) -> ColumnLimits:
    """The limits a body is drawn within in the columns at (``x``, ``y``): no cell centre above
    the ground, none deeper than ``max_depth_m`` below it, none outside ``footprint``.

    Octree cells near the surface can be hundreds of metres across; a cell whose centre is just
    below topography extends well into the air, and painting it onto the regular grid would put
    body material above ground and make depth-to-top negative. So whether a cell is held is
    decided at its centre, on a regular grid's cells (:func:`mask_above_terrain`,
    :func:`mask_outside_core`) and on a model's own cells alike."""

    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    terrain = np.asarray(terrain_of(x.ravel(), y.ravel()), dtype=float).reshape(x.shape)
    known = np.isfinite(terrain)
    ceiling = np.where(known, terrain, np.inf)
    floor = np.full(x.shape, -np.inf)
    if max_depth_m is not None:
        floor = np.where(known, terrain - float(max_depth_m), -np.inf)
    inside = np.ones(x.shape, dtype=bool)
    if footprint is not None and not footprint.is_empty:
        from shapely import contains_xy

        inside = contains_xy(footprint, x.ravel(), y.ravel()).reshape(x.shape)
    return ColumnLimits(ceiling, floor, inside)


def _grid_columns(grid: np.ndarray, origin, cell: float) -> tuple[np.ndarray, np.ndarray]:
    nz, ny, nx = grid.shape
    xs = origin[0] + (np.arange(nx) + 0.5) * cell
    ys = origin[1] + (np.arange(ny) + 0.5) * cell
    return np.meshgrid(xs, ys)


def mask_above_terrain(grid: np.ndarray, origin, cell: float, terrain_of) -> np.ndarray:
    """Blank regular-grid cells whose centre lies above the ground surface
    (:func:`column_limits`)."""

    limits = column_limits(*_grid_columns(grid, origin, cell), terrain_of)
    z_centres = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    masked = grid.copy()
    masked[z_centres[:, None, None] > limits.ceiling[None, :, :]] = np.nan
    return masked


def mask_outside_core(
    grid: np.ndarray, origin, cell: float, terrain_of, max_depth_m: float | None, footprint
) -> np.ndarray:
    """Blank cells below ``max_depth_m`` under ground or in columns outside ``footprint``
    (:func:`column_limits`)."""

    if max_depth_m is None and footprint is None:
        return grid
    columns = _grid_columns(grid, origin, cell)
    # The terrain is read only where a core depth needs it.
    limits = column_limits(
        *columns,
        terrain_of if max_depth_m is not None else (lambda x, y: np.full(len(x), np.nan)),
        max_depth_m,
        footprint,
    )
    z_centres = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    masked = grid.copy()
    masked[z_centres[:, None, None] < limits.floor[None, :, :]] = np.nan
    masked[:, ~limits.inside] = np.nan
    return masked


def body_surface_geometry(points: np.ndarray, faces: np.ndarray):
    return surface_geometry(points, faces)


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
    refine: int = 1,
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
    whose sampling basis is separate from the enclosed-volume calculation. A part's top is read
    no higher than the ground: the ground mask keeps a cell whose centre is below the ground,
    and a surface closing at that cell's top face can stand up to half a cell above it.

    ``voxels`` is ``(grid, origin, cell, level)``, the model's regular grid the surface was
    contoured from, on its samples ``refine`` times finer (:func:`contour_samples`; 1 where it
    was contoured on the cells themselves). With it, a part whose mesh is not watertight
    (decimated, or cut by the model floor or the survey edge) still gets a volume: the model
    cells whose centres lie in the connected region of samples at or above the level under its
    vertices, flagged in ``volume_basis`` as a lower bound. ``vector_grids`` are the three
    magnetisation components painted on the same grid and ``field`` the inducing field
    ``(amplitude_nt, inclination_deg, declination_deg)``; with both, each part reports its mean
    magnetisation direction, its angle to the field and a transverse-to-parallel ratio.
    """

    import numpy as np
    import pyvista as pv

    if surface is None or surface.n_cells == 0 or not surface.faces.size:
        return []
    surface = pv.PolyData(surface.points, surface.faces).triangulate()
    regions = _threshold_regions(*voxels, refine=refine) if voxels is not None else None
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
                "depth_to_top_m": max(float(np.nanmin(depth)), 0.0)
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


@dataclass(frozen=True)
class _Regions:
    """The connected regions of the samples a surface was contoured on that lie at or above its
    level (numbered from 1, 0 elsewhere), with the samples' origin and spacing, how many samples
    make a model cell along each axis and the sample of the first model cell's centre, and the
    model grid's shape."""

    labels: np.ndarray
    origin: tuple[float, ...]
    cell: float
    refine: int
    first: int
    shape: tuple[int, ...]

    @property
    def cells(self) -> np.ndarray:
        """The region of each model cell, read at the sample on its centre."""

        return self.labels[
            tuple(
                slice(self.first, self.first + size * self.refine, self.refine)
                for size in self.shape
            )
        ]


def _threshold_regions(grid, origin, cell: float, level: float, *, refine: int = 1) -> _Regions:
    """Connected regions of the samples a surface of the model ``grid`` at ``level`` is contoured
    on (:func:`contour_samples`) that lie at or above the level: what an open part's volume is
    counted from. On samples finer than the model's cells a region follows what the surface
    wraps, and a vertex at the face of a cell a mask leaves still falls on a sample of it, where
    on the model's cells it fell in the blank cell beyond."""

    from scipy import ndimage

    samples, corner, spacing = contour_samples(grid, origin, cell, refine)
    above = np.isfinite(samples) & (samples >= level)
    labels, _count = ndimage.label(above)
    first = refine if refine > 1 else 0
    return _Regions(labels, corner, float(spacing), max(int(refine), 1), first, grid.shape)


def _part_volume(component, closed: bool, points, regions: _Regions | None) -> tuple[float, str]:
    """Enclosed mesh volume for a watertight part, else the model cells of the region it bounds.

    Decimating a large surface, or cutting it at the core-depth floor or the survey edge, leaves
    open edges, and an open mesh encloses nothing. The material is still in the grid: the samples
    under the part's vertices name the connected region at or above the threshold, and the count
    of model cells whose centres it holds is the volume, a lower bound because a cut region was
    cut. Every region of samples holds the centre of a cell at or above the level, since a sample
    between cells is a mean of theirs.
    """

    if closed:
        return float(abs(component.volume)), "closed surface"
    if regions is None:
        return float("nan"), "open surface, not measured"
    region = _region_of(points, regions)
    if region is None:
        return float("nan"), "open surface, no voxel region under it"
    model_cell = regions.cell * regions.refine
    return float((regions.cells == region).sum()) * model_cell**3, OPEN_VOLUME_BASIS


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


def _region_of(points, regions: _Regions) -> int | None:
    """The labelled region most of a part's vertices sit on, or None."""

    labels = regions.labels
    nz, ny, nx = labels.shape
    indices, inside = _grid_indices(points, regions.origin, regions.cell, (nx, ny, nz))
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


def _part_direction(points, regions: _Regions | None, vector_grids, field) -> dict:
    """Mean magnetisation of the model cells a part bounds, read against the inducing field.

    Inclination is positive down, declination clockwise from north. The angle to the field
    and the across-to-along ratio describe direction, not an induced/remanent decomposition;
    a scalar model has no direction and reports None.
    """

    if regions is None or vector_grids is None or field is None:
        return dict(_NO_DIRECTION)
    region = _region_of(points, regions)
    if region is None:
        return dict(_NO_DIRECTION)
    mask = regions.cells == region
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

    The masked grid is cut to the cells its masks keep (:func:`crop_to_finite`) and every shell
    is contoured on samples ``contour_refine`` times finer (:func:`contour_samples`), which each
    body records (``contour_refine``), so it closes at the face of the last cell it wraps where a
    mask blanks the next cell or the grid ends, as the view's solid of it does
    (``scene_solids.doi_solids``). A body's volume is its shell's where the shell is closed and
    its parts' otherwise, each part's the model cells of the region of samples it wraps; its
    parts' depths and plan dimensions are read on the shell; its footprint, depth to top and
    constrained share on the model's cells.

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
        quantity_doi = doi_index.get(quantity) if isinstance(doi_index, Mapping) else doi_index
        quantity_basis = (
            str((doi_basis or {}).get(quantity) or "") if quantity_doi is not None else ""
        )
        vectors = None
        if quantity == "mvi_amplitude" and vector_components is not None and inducing_field:
            components = np.asarray(vector_components, dtype=float).reshape(-1, 3)
            vectors = tuple(components[:, axis] for axis in range(3))
        prepared = _masked_grids(
            centres,
            widths,
            values,
            cell=cell,
            terrain_of=terrain_of,
            max_depth_m=max_depth_m,
            footprint=footprint_geometry,
            doi=quantity_doi,
            vectors=vectors,
        )
        if prepared is None:
            continue
        grid, origin, spacing, doi_grid, vector_grids, grids_meta[quantity] = prepared
        # A fixed level is contoured on the model as painted, a percentile on its smoothed copy.
        models = {"absolute": grid, "percentile": smooth_grid(grid, smoothing_cells)}
        refine = contour_refine(grid)
        samples: dict[str, tuple[np.ndarray, tuple[float, ...], float]] = {}
        resolved = inside_doi(doi_grid, doi_threshold)
        specs, population = level_specs(
            models, resolved, levels, absolute_levels_si, scale, wrap_most=wrap_most
        )
        absolute_rank = 0
        for level_kind, percentile, level, contour in specs:
            if level <= 0 and quantity != "susceptibility":
                continue
            fixed = level_kind == "absolute"
            model = models[level_kind]
            level_model = UNSMOOTHED_MODEL if fixed else percentile_model
            if level_kind not in samples:
                samples[level_kind] = contour_samples(model, origin, spacing, refine)
            surface = extract_isosurface(
                *samples[level_kind], contour, smooth=level_model == SMOOTHED_MODEL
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
                refine=refine,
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
                contour_refine=refine,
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
                    **finite_or_none(asdict(body)),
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
                        **finite_or_none(part),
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
    write_json(
        manifest,
        {
            "format_version": "1.5.0",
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
            "bodies_geopackage": (f"{scope}_Inversion_Bodies_v01.gpkg" if body_rows else None),
            "bodies_layer": BODIES_LAYER,
            "parts_layer": PARTS_LAYER if part_rows else None,
            "caveat": _quantity_caveat(quantities),
        },
    )
    outputs.append(manifest)
    return tuple(outputs)


def _masked_grids(
    centres, widths, values, *, cell: float, terrain_of, max_depth_m, footprint, doi, vectors
):
    """``values`` painted on a regular grid (:func:`build_regular_grid`), blanked above the
    ground and outside the core (:func:`mask_above_terrain`, :func:`mask_outside_core`) and cut
    to the cells left (:func:`crop_to_finite`), with its origin and cell, the depth-of-
    investigation index ``doi`` and the magnetisation's components ``vectors`` painted on the
    same cells (``None`` where not given) and the painted grid as the manifest records it;
    ``None`` where too few cells are left to contour.

    Painted whole, a model spans its padding. Cut to the cells its masks keep, as the view cuts
    it for its solids (``scene_solids.doi_solids``), a shell is contoured on the same finer
    samples as its solid.
    """

    grid, origin, spacing = build_regular_grid(centres, widths, values, cell=cell)
    lattice = (origin, grid.shape)
    fields = ([] if doi is None else [doi]) + list(vectors or ())
    companions = [
        build_regular_grid(centres, widths, np.asarray(field, float), cell=cell, lattice=lattice)[0]
        for field in fields
    ]
    grid = mask_above_terrain(grid, origin, spacing, terrain_of)
    grid = mask_outside_core(grid, origin, spacing, terrain_of, max_depth_m, footprint)
    if np.isfinite(grid).sum() < MIN_POPULATION_CELLS:
        return None
    painted = {
        "origin_easting_m": origin[0],
        "origin_northing_m": origin[1],
        "origin_elevation_m": origin[2],
        "cell_m": spacing,
        "shape_zyx": list(grid.shape),
    }
    grid, origin, cropped = crop_to_finite(
        grid, origin, spacing, *companions, margin=CROP_MARGIN_CELLS
    )
    doi_grid = None if doi is None else cropped[0]
    vector_grids = None if vectors is None else tuple(cropped[len(fields) - len(vectors) :])
    return grid, origin, spacing, doi_grid, vector_grids, painted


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
            body["sensitivity_floor"] = (
                (manifest.get("display_cutoff") or {}).get("sensitivity_floor") or {}
            ).get(body["quantity"])
            body["path"] = manifest_path.parent / body["ply"]
            body["field_nt"] = (manifest.get("inducing_field") or {}).get("amplitude_nt")
            body["render_method"] = manifest.get("surface_method")
            body["smoothing_cells"] = manifest.get("smoothing_cells")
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
