"""The inventory of interpreted geophysical bodies, each with its geometry stated as a range.

A body is drawn exactly as the interpreted-body table draws it (:mod:`target_table`): a
3-D model is masked to the ground the data constrain (its own judged depth of investigation,
the 25th-percentile sensitivity floor and the depth core), painted on a 25 m lattice and cut at
its nominal level T_nominal: the 90th percentile of what is left, or the model's physical floor
where that is higher, or, for a joint 3-D chargeability fit, its recorded chargeable threshold
where that is higher still (``target_table.LevelFloor``: a magnetic model's lowest fixed body
level, a chargeability fit's definition floor); a 2.5-D section zone is the line's chargeable
cells at its recorded chargeable threshold, within the line's judged chargeability depth of
investigation, among the cells its readings determine (:mod:`inventory_sections`). That base
body keeps its identifier.

No single cut is the body, so every body is redrawn in variants that each change one choice:

* ``cutoff``: the level moved to the 80th and 95th percentiles, never below the physical floor
  but free of the nominal level (T_variant(q) = max(T_physical, Q_q); sections: the threshold
  times 0.8 and 1.2, never below the line's floor), the bracket the interpreted-body table
  already reports. A cutoff whose level coincides with the base level, or with another
  cutoff's, tests nothing: it is kept and marked ``coincides_with``, and counted in neither
  the persistence nor the stability;
* ``doi``: the other depth-of-investigation measure where the model carries both, the
  reference pair and the sensitivity DOI, at the base level;
* ``member``: each accepted member of the inversion's sensitivity ensemble at its own 90th
  percentile (sections: its own chargeable-zone threshold), judged by the base model's judged
  DOI so that the family shows the inversion settings and nothing else.

The same body in a variant is the connected region holding the base body's peak cell, or failing
that the region overlapping most of it. A body no variant region meets is absent there, and the
share of the variants that test something it is present in is its persistence, a share of
detections: one shared cell makes it present. How far its geometry holds is given beside it
(``body_stability.stability``): each variant records the share of the body's cells its region
keeps, their intersection over their union, the ratio of their sizes, how far its centroid
moved, how its long axis and plane turned, and whether the body split or merged there and with
which bodies. Each geometric quantity is reported as its base value with the lowest and highest
value over the variants it is present in, and the span of each family separately, so a reader
sees which choice moves it.

A tabular body (intermediate span at least ``target_geometry.SHEET``, three, times the
shortest, the rule used for drill targets: :meth:`Orientation.shape_class`) gets a plane: the
principal axes of its cells give its dip and dip direction, and its true thickness is its volume
divided by the area of the union of its cubes' shadows on that plane, the mean thickness across
it. The plane's uncertainty is the angle between it and the planes the variants make.
These are properties of a smooth model body, not mapped contacts.

The inventory never multiplies a geophysical body by a density or a grade: no tonnage, grade
or resource figure is produced, and the model volume used to judge separability across the
cutoffs is not exported.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import section_geometry as sg
from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.interpretation.body_dimensions import ANOMALY_STATEMENT, of_cells
from mining_pipeline.core.interpretation.body_stability import (
    PRESENCE_BASIS,
    STABILITY_BASIS,
    attitude_change,
    compared_region,
    marked_absent,
    matched_region,
    plane_spread,
    quantity_change,
    quantity_ranges,
    tested_variants,
    topology,
)
from mining_pipeline.core.interpretation.inventory_sections import SectionModel, section_doi
from mining_pipeline.core.interpretation.inventory_volumes import (
    DOI_LABELS,
    SUPPORT_OF_RECORD,
    BodySupport,
    VolumeModel,
    depth_support,
    held_by_rule,
    interpretable_cells,
    kept_cells,
    supporting_lines,
)
from mining_pipeline.core.interpretation.target_table import (
    BRACKET_PERCENTILES,
    CELL_M,
    LEVEL_PERCENTILE,
    MIN_BODY_CELLS,
    MIN_SECTION_AREA_M2,
    SECTION_BRACKET_FACTORS,
    SENSITIVITY_PERCENTILE,
    section_bracket,
    target_row,
)
from mining_pipeline.core.magnetics.bodies import build_regular_grid
from mining_pipeline.core.model_support import doi_supported_fraction

__all__ = [
    "NO_RESOURCE_STATEMENT",
    "SUPPORTS",
    "VARIANT_CELL_COLUMNS",
    "InventoryBody",
    "Lattice",
    "ModelBodies",
    "open_base_fraction",
    "painted",
    "plan_footprint",
    "plane_of",
    "plane_stands",
    "plan_trace",
    "section_inventory",
    "variant_cell_frame",
    "volume_inventory",
]

#: The magnetisation strength a body must reach to count as strong. Judgement: the tighter of
#: the two percentile shells the magnetic campaign draws (``bodies.BODY_LEVELS``), never below
#: the body level its floor sets.
STRONG_PERCENTILE = 97.0
#: A body is open at depth where at least this share of its columns ends on ground the model
#: does not interpret. Judgement: half, the share at which most of its base is where the data
#: stop seeing and not where the model closes it.
OPEN_BASE_SHARE = 0.5
#: An open body keeps its plane only if it dips at least this steeply. Judgement: at 45 degrees
#: a level cut runs as much along a plane as across it; flatter, the cut sets the thickness.
OPEN_PLANE_MIN_DIP_DEG = 45.0
#: Geometry carried as a range for a 3-D body. The volume is the anomaly's on the model's cells
#: (``NO_RESOURCE_STATEMENT``); it also judges separability across the cutoffs.
VOLUME_RANGES = (
    "volume_m3",
    "depth_to_top_m",
    "depth_to_bottom_m",
    "elevation_top_m",
    "elevation_bottom_m",
    "vertical_extent_m",
    "length_m",
    "width_m",
    "true_thickness_m",
    "dip_deg",
    "plan_area_m2",
)
#: Geometry carried as a range for a 2.5-D zone: only what one vertical plane can show.
SECTION_RANGES = (
    "depth_to_top_m",
    "depth_to_bottom_m",
    "elevation_top_m",
    "elevation_bottom_m",
    "vertical_extent_m",
    "apparent_width_m",
    "apparent_thickness_m",
    "apparent_dip_deg",
    "along_from_m",
    "along_to_m",
)
THICKNESS_BASIS = (
    "volume of the body's cells divided by the area of the union of their cubes' shadows on the "
    "body's own best-fit plane (principal axes of its cells): the mean thickness across the "
    "plane of a smooth model body, not a measured contact or an independently mapped plane"
)
#: Said wherever the inventory gives a body's geometry. Until 2 December 2026 the inventory
#: withheld every body's volume so that no tonnage could be taken from geophysics; the owner
#: then asked for the volume, and the rule that no tonnage is given stands.
NO_RESOURCE_STATEMENT = (
    "Geometry of an inversion body only, its volume measured on its own cells as the "
    "deposit-hypotheses package measures it (core.interpretation.body_dimensions). "
    + ANOMALY_STATEMENT
)


@dataclass(frozen=True)
class Lattice:
    """A regular (z, y, x) lattice of cubic cells; ``origin`` is its lower corner."""

    origin: tuple[float, float, float]
    cell: float
    shape: tuple[int, int, int]

    def centres(self, mask: np.ndarray) -> np.ndarray:
        """(n, 3) easting, northing, elevation of the cells ``mask`` selects."""

        iz, iy, ix = np.nonzero(mask)
        return np.column_stack(
            (
                self.origin[0] + (ix + 0.5) * self.cell,
                self.origin[1] + (iy + 0.5) * self.cell,
                self.origin[2] + (iz + 0.5) * self.cell,
            )
        )

    def centres_at(self, flat: np.ndarray) -> np.ndarray:
        """(n, 3) easting, northing, elevation of the cells at the flat indices ``flat``."""

        iz, iy, ix = np.unravel_index(np.asarray(flat, dtype=np.int64), self.shape)
        return np.column_stack(
            (
                self.origin[0] + (ix + 0.5) * self.cell,
                self.origin[1] + (iy + 0.5) * self.cell,
                self.origin[2] + (iz + 0.5) * self.cell,
            )
        )

    def locate(self, points: np.ndarray) -> np.ndarray:
        """Flat index of the cell holding each point, -1 outside the lattice.

        The lower faces belong to a cell and the upper exterior faces do not, so a point on the
        lattice's outer upper face is outside, as in the body-to-section overlap.
        """

        points = np.asarray(points, dtype=float).reshape(-1, 3)
        lower = np.asarray(self.origin, dtype=float)
        nz, ny, nx = self.shape
        index = np.floor((points - lower) / self.cell)
        inside = (
            np.isfinite(index).all(axis=1)
            & (index >= 0).all(axis=1)
            & (index < np.array([nx, ny, nz])).all(axis=1)
        )
        flat = np.full(len(points), -1, dtype=np.int64)
        ix, iy, iz = index[inside].astype(np.int64).T
        flat[inside] = np.ravel_multi_index((iz, iy, ix), self.shape)
        return flat


@dataclass
class ModelBodies:
    """The bodies of one model and what the joint steps need to read the model where they lie.

    ``facts`` are JSON-safe. A 3-D model also carries its lattice, each lattice cell's owning
    model cell (``owner``, -1 for none), the per-cell interpretable mask of the base variant
    (``keep``), its values and its base and strong levels, and, under a body support other than
    the method of record (:data:`SUPPORTS`), which lattice cells are read on the support
    (``on_support``; ``None`` where each takes its model cell's standing); a section carries its
    painted planes.
    """

    key: str
    bodies: list[InventoryBody]
    facts: dict[str, Any]
    lattice: Lattice | None = None
    owner: np.ndarray | None = None
    keep: np.ndarray | None = None
    values: np.ndarray | None = None
    level: float | None = None
    strong_level: float | None = None
    painted: dict[str, Any] | None = None
    on_support: np.ndarray | None = None


@dataclass
class InventoryBody:
    """One interpreted body: its base record, every variant and the ranges they span.

    ``points`` are the centres of the base body's cells (lattice cells for a 3-D body, painted
    section cells for a 2.5-D zone) and ``cell`` their size, so later steps measure the same
    ground the record describes. ``depths`` (3-D bodies only) are the depth of each point below
    the ground of the model cell that owns it, the ground the body's depths are measured on.
    ``rows`` (sections only) are the indices of the line's model cells the zone covers and
    ``along`` the chainage of each point, one per painted cell. ``variant_cells`` (3-D bodies
    drawn with their variants) gives, by variant name, the flat indices on ``lattice`` of the
    region the body is matched to in that variant (``body_stability.matched_region``), empty
    where it is absent: the cells a hole is measured against in each variant
    (:func:`variant_cell_frame`).
    """

    body_id: str
    kind: str
    method: str
    model_key: str
    model: str
    scope: str
    record: dict[str, Any]
    variants: list[dict[str, Any]]
    ranges: dict[str, dict[str, Any]]
    points: np.ndarray
    cell: float
    attitude: dict[str, Any] = field(default_factory=dict)
    rows: np.ndarray | None = None
    along: np.ndarray | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    depths: np.ndarray | None = None
    variant_cells: dict[str, np.ndarray] = field(default_factory=dict)
    lattice: Lattice | None = None


# --------------------------------------------------------------------------- variants


@dataclass(frozen=True)
class _Variant:
    name: str
    family: str
    field: str
    doi: str | None
    percentile: float | None = None
    level: float | None = None


def _volume_variants(model: VolumeModel) -> list[_Variant]:
    """Every variant of a 3-D model's bodies; the base bodies themselves are no variant."""

    variants = [
        _Variant(f"cutoff p{q:g}", "cutoff", model.field, model.judged, q)
        for q in BRACKET_PERCENTILES
    ]
    variants += [
        _Variant(f"doi {basis}", "doi", model.field, basis)
        for basis in model.dois
        if basis != model.judged
    ]
    variants += [
        _Variant(
            f"member {name.rsplit('_', 1)[-1]}", "member", name, model.judged, LEVEL_PERCENTILE
        )
        for name in model.members
    ]
    return variants


#: How a body's cells stand on its model's support (``inventory_volumes.BodySupport``), by setting.
#: Under the method of record (``model_cell``) a model cell is read whole where its centre lies
#: below the ground and inside the depth core, and the inventory's regular cells inherit the
#: status and value of the model cell they fall in (``_owner_lattice``), so where the ground or
#: the core's base cuts a model cell, some of a body's cells have their centres above the ground
#: or below the core. They count in its volume as its model cell does; each body gives their
#: numbers (``cells_above_ground``, ``cells_below_core``), so the convention is never hidden. The
#: two alternatives (audit finding GEO-07) read every model cell any part of whose height lies on
#: the support and judge each regular cell on its own: ``cell_centre`` by its centre, and
#: ``cell_fraction`` by any part of its cube, which then counts in a body's volume by the share
#: of its cube that lies there (``support_share``). Every other rule of the mask (finite value,
#: depth of investigation, sensitivity floor, cells held at a bound, the model's own core) stays
#: the model cell's. The level is a percentile over the regular cells read, each counted once.
SUPPORTS = {
    "model_cell": (
        "Each model cell is read whole where its centre lies below the ground and inside the "
        "{core:g} m depth core; the inventory's {cell:g} m cells inherit the status and value of "
        "the model cell they fall in, so where the ground or the core's base cuts a model cell "
        "some of a body's cells have their centres above the ground or below the core. They "
        "count in its volume as their model cell does, and each body gives their numbers."
    ),
    "cell_centre": (
        "Each of the inventory's {cell:g} m cells takes the value and status of the model cell it "
        "falls in and is read where its own centre lies below the ground and inside the {core:g} "
        "m depth core (body_support cell_centre, a numerical-method change off by default; audit "
        "finding GEO-07), so no body cell is centred above the ground or below the core."
    ),
    "cell_fraction": (
        "Each of the inventory's {cell:g} m cells takes the value and status of the model cell it "
        "falls in and is read where any part of it lies below the ground and inside the {core:g} "
        "m depth core, and counts in a body's volume by the share of it that lies there "
        "(body_support cell_fraction, a numerical-method change off by default; audit finding "
        "GEO-07); the level counts each cell read once."
    ),
}


@dataclass(frozen=True)
class _Painting:
    """One model painted on its lattice (:func:`_owner_lattice`): each lattice cell's owning
    model cell (``owner``, -1 for none), the depth of its centre below its owner's ground, the
    share of its cube lying between the ground and the depth core's base (``share``), and which
    cells are read on the support (``on_support``: ``None`` under the method of record, where
    every painted cell takes its model cell's standing)."""

    owner: np.ndarray
    lattice: Lattice
    depth: np.ndarray
    share: np.ndarray
    on_support: np.ndarray | None
    support: BodySupport


def _owner_lattice(
    model: VolumeModel, cell: float, support: BodySupport = SUPPORT_OF_RECORD
) -> _Painting:
    """Each lattice cell's owning model cell, the lattice, its depth cube and its standing on the
    support (:class:`_Painting`).

    Every cell the variants could keep is painted once, by index, so every variant's grid is a
    lookup on one lattice and a body can be followed from one variant to the next cell by cell.
    """

    values = np.asarray(model.arrays[model.field], dtype=float)
    candidates = np.isfinite(values) & depth_support(model, support)
    if model.in_core is not None:
        candidates &= np.isfinite(model.in_core) & (model.in_core == 1)
    if not candidates.any():
        raise ValueError(f"{model.key}: no finite model cell inside the depth core")
    chosen = np.flatnonzero(candidates)
    grid, origin, spacing = build_regular_grid(
        model.centres[chosen], model.widths[chosen], np.arange(len(chosen), dtype=float), cell=cell
    )
    owner = np.full(grid.shape, -1, dtype=np.int64)
    painted = np.isfinite(grid)
    owner[painted] = chosen[grid[painted].astype(np.int64)]
    nz, ny, nx = grid.shape
    lattice = Lattice(
        (float(origin[0]), float(origin[1]), float(origin[2])), float(spacing), (nz, ny, nx)
    )
    ground = model.centres[:, 2] + model.depth
    z_centres = origin[2] + (np.arange(nz) + 0.5) * spacing
    depth_cube = np.full(grid.shape, np.nan)
    depth_cube[painted] = (
        ground[owner[painted]] - np.broadcast_to(z_centres[:, None, None], grid.shape)[painted]
    )
    # The share of each cube between the ground (depth 0) and the core's base: its top lies half
    # a cell above its centre's depth and its base half a cell below.
    half = spacing / 2.0
    share = (
        np.clip(
            np.minimum(depth_cube + half, model.core_depth_m) - np.maximum(depth_cube - half, 0.0),
            0.0,
            spacing,
        )
        / spacing
    )
    share[~painted] = 0.0
    on_support = (
        None
        if support == SUPPORT_OF_RECORD
        else painted & (depth_cube >= 0.0) & (depth_cube <= model.core_depth_m)
        if support == "cell_centre"
        else painted & (share > 0.0)
    )
    return _Painting(owner, lattice, depth_cube, share, on_support, support)


def _lookup(
    owner: np.ndarray,
    per_cell: np.ndarray,
    keep: np.ndarray | None = None,
    on_support: np.ndarray | None = None,
) -> np.ndarray:
    cube = np.full(owner.shape, np.nan)
    painted = owner >= 0
    values = np.asarray(per_cell, dtype=float)[owner[painted]]
    if keep is not None:
        values = np.where(keep[owner[painted]], values, np.nan)
    cube[painted] = values
    if on_support is not None:
        cube[~on_support] = np.nan
    return cube


def open_base_fraction(mask: np.ndarray, grid: np.ndarray) -> float:
    """Share of a body's columns whose lowest cell rests on ground the model does not interpret.

    The first axis is elevation, lowest first, on a 3-D lattice and on a painted section alike.
    Below a body's lowest cell lies either a cell the model interprets but that falls short of
    the level (the body closes there) or a cell outside the interpretable mask or the grid (the
    mask, not the model, ends it).
    """

    columns = mask.any(axis=0)
    if not columns.any():
        return float("nan")
    lowest = np.argmax(mask, axis=0)
    index = np.nonzero(columns)
    below = lowest[index] - 1
    cut = below < 0
    inside = ~cut
    cut[inside] = ~np.isfinite(grid[(below[inside], *(axis[inside] for axis in index))])
    return float(cut.mean())


def plane_stands(orientation: tg.Orientation, open_fraction: float) -> bool:
    """Whether the plane of a body whose principal axes give ``orientation``, a share
    ``open_fraction`` of whose columns end on ground the model does not interpret
    (:func:`open_base_fraction`), is the body's own.

    A body open at depth, whose base over at least half its columns is where the interpretable
    ground ends, was cut there by the mask. Where its plane dips under 45 degrees that cut runs
    across its thickness, so the plane and the thickness would describe the depth of
    investigation rather than the body. A steeper plane is cut along its down-dip end, which
    leaves its attitude and thickness standing.
    """

    return open_fraction < OPEN_BASE_SHARE or orientation.dip_deg >= OPEN_PLANE_MIN_DIP_DEG


def plane_of(orientation: tg.Orientation, points: np.ndarray, cell: float) -> dict[str, Any]:
    """The plane of a body of cubic cells of side ``cell`` centred at ``points``, its shortest
    principal axis (``orientation``) taken as its pole: the strike, dip and dip azimuth, the
    upward normal and the true thickness, the body's mean thickness across the plane. A level
    plane has no strike or dip azimuth, and a vertical one no dip azimuth
    (``target_geometry.attitude_of``)."""

    normal = orientation.upward_normal()
    return {
        "strike_deg": orientation.strike_deg,
        "dip_deg": orientation.dip_deg,
        "dip_azimuth_deg": orientation.dip_azimuth_deg,
        "true_thickness_m": tg.mean_thickness_across(points, normal, cell),
        "normal": normal,
    }


def _attitude(
    orientation: tg.Orientation, points: np.ndarray, cell: float, open_fraction: float
) -> dict[str, Any]:
    """Shape, plane and true thickness of one body of cubic cells of side ``cell`` centred at
    ``points``, whose principal axes give ``orientation`` and a share ``open_fraction`` of whose
    columns end on ground the model does not interpret (:func:`open_base_fraction`).

    Tabular, rod-like and blob-like follow :meth:`Orientation.shape_class`; only a tabular body
    has a plane, so only it gets a dip and a true thickness (:func:`plane_of`), and only where
    the plane is its own (:func:`plane_stands`); a tabular body whose plane is the depth of
    investigation's is ``open`` and gets neither.
    """

    shape_class = orientation.shape_class
    tabular = shape_class.startswith("tabular")
    open_at_depth = bool(open_fraction >= OPEN_BASE_SHARE)
    resolved = tabular and plane_stands(orientation, open_fraction)
    record: dict[str, Any] = {
        "shape": "tabular" if resolved else "open" if open_at_depth else "volume",
        "shape_class": shape_class,
        "open_at_depth": open_at_depth,
        "base_open_fraction": open_fraction,
        "length_to_width": orientation.length_to_width,
        "width_to_thickness": orientation.width_to_thickness,
        "long_axis_azimuth_deg": orientation.long_axis_azimuth_deg,
        "long_axis_plunge_deg": orientation.long_axis_plunge_deg,
        "strike_deg": None,
        "dip_deg": None,
        "dip_azimuth_deg": None,
        "true_thickness_m": None,
        "normal": None,
    }
    if resolved:
        record.update(plane_of(orientation, points, cell))
    return record


def _attitude_basis(attitude: Mapping[str, Any]) -> str:
    if attitude["shape"] == "tabular":
        return THICKNESS_BASIS
    if attitude["shape"] == "open":
        return (
            f"open at depth: {100 * attitude['base_open_fraction']:.0f} % of its columns end where "
            "the interpretable ground ends, and its plane dips under "
            f"{OPEN_PLANE_MIN_DIP_DEG:g} degrees, so its dip and thickness would be those of the "
            "depth of investigation; neither is given"
        )
    return "not tabular: a volume has no plane to dip or to be crossed"


def _plan_area(mask: np.ndarray, cell: float) -> float:
    return float(np.count_nonzero(mask.any(axis=0)) * cell * cell)


def painted(
    model: VolumeModel, *, cell: float = CELL_M, support: BodySupport = SUPPORT_OF_RECORD
) -> ModelBodies:
    """``model`` painted on its lattice as :func:`volume_inventory` paints it, with the mask of
    the ground it interprets, and none of its bodies drawn: for reading the model at the cells of
    bodies of other models (``body_coincidence.PaintedModel``)."""

    painting = _owner_lattice(model, cell, support)
    return ModelBodies(
        key=model.key,
        bodies=[],
        facts={},
        lattice=painting.lattice,
        owner=painting.owner,
        keep=kept_cells(model, model.field, model.judged, support=support),
        values=np.asarray(model.arrays[model.field], dtype=float),
        on_support=painting.on_support,
    )


@dataclass(frozen=True)
class _BaseBodies:
    """A model's base bodies as its variants are compared with them: each body's cells
    (``masks``), peak cell, identifier and shape (``shapes``, ``None`` without axes)."""

    masks: list[np.ndarray]
    peaks: list[tuple[int, ...]]
    ids: list[str]
    shapes: list[dict[str, Any] | None]


def _variant_records(
    model: VolumeModel,
    painting: _Painting,
    base_grid: np.ndarray,
    base: _BaseBodies,
    cutoffs: Mapping[str, Mapping[str, Any]],
    level: float,
    facts: dict[str, Any],
    volume_of,
) -> tuple[list[list[dict[str, Any]]], list[dict[str, np.ndarray]]]:
    """Every variant of ``model`` (:func:`_volume_variants`) drawn on its lattice, each base
    body's record in each: present with its region's geometry and how it compares with the body,
    or absent; and each body's cells in each (``InventoryBody.variant_cells``, one array per
    region, shared by the bodies it holds). Each variant's level and the bracket it came from are
    added to ``facts``. ``volume_of`` measures a region's volume where it is not its cells' count
    times a cell's (``cell_fraction``)."""

    lattice, floor = painting.lattice, model.level_floor
    masks, peaks, ids, base_shapes = base.masks, base.peaks, base.ids, base.shapes

    def centroid(mask: np.ndarray) -> np.ndarray:
        return lattice.centres(mask).mean(axis=0)

    measured_variants: list[list[dict[str, Any]]] = [[] for _ in masks]
    cells: list[dict[str, np.ndarray]] = [{} for _ in masks]
    for variant in _volume_variants(model):
        values = np.asarray(model.arrays[variant.field], dtype=float)
        bracketed: Mapping[str, Any] = {}
        if variant.family == "cutoff":
            grid = base_grid
            bracketed = cutoffs[variant.name]
            variant_level = float(bracketed["level"])
        else:
            grid = _lookup(
                painting.owner,
                values,
                kept_cells(model, variant.field, variant.doi, support=painting.support),
                painting.on_support,
            )
            finite = grid[np.isfinite(grid)]
            variant_level = (
                level
                if variant.family == "doi"
                else floor.level(finite, float(variant.percentile or 90.0))
                if finite.size
                else float("nan")
            )
        entry = {
            "name": variant.name,
            "family": variant.family,
            "level": variant_level,
            **(
                {
                    "percentile_value": bracketed["percentile_value"],
                    "set_by": bracketed["set_by"],
                    "coincides_with": bracketed["coincides_with"],
                }
                if bracketed
                else {}
            ),
        }
        facts["variants"].append({**entry, "doi": variant.doi})
        labels, count = tg.label_regions(grid, variant_level)
        sizes = np.bincount(labels.ravel(), minlength=count + 1)
        regions = [
            matched_region(labels, peak, mask) for peak, mask in zip(peaks, masks, strict=True)
        ]
        held: dict[int, np.ndarray] = {}
        for index, mask in enumerate(masks):
            region = regions[index]
            if not region:
                measured_variants[index].append(marked_absent(entry))
                cells[index][variant.name] = np.empty(0, dtype=np.int64)
                continue
            region_mask = labels == region
            if region not in held:
                held[region] = np.flatnonzero(region_mask)
            cells[index][variant.name] = held[region]
            measured = tg.measure_body(
                region_mask,
                grid,
                origin=lattice.origin,
                cell=lattice.cell,
                terrain_of=None,
                doi=None,
                doi_threshold=model.doi_threshold,
                depth_below_surface=painting.depth,
            )
            shape = _attitude(
                measured["orientation"],
                lattice.centres(region_mask),
                lattice.cell,
                open_base_fraction(region_mask, grid),
            )
            compared = compared_region(labels, sizes, region, mask, MIN_BODY_CELLS, centroid)
            base_shape = base_shapes[index]
            measured_variants[index].append(
                {
                    **entry,
                    "present": True,
                    **compared,
                    **topology(
                        compared,
                        [
                            ids[other]
                            for other, found in enumerate(regions)
                            if other != index and found == region
                        ],
                    ),
                    **{name: measured[name] for name in _VOLUME_MEASURES},
                    **({"volume_m3": volume_of(region_mask)} if volume_of is not None else {}),
                    "plan_area_m2": _plan_area(region_mask, lattice.cell),
                    "true_thickness_m": shape["true_thickness_m"],
                    "dip_deg": shape["dip_deg"],
                    "strike_deg": shape["strike_deg"],
                    "long_axis_azimuth_deg": shape["long_axis_azimuth_deg"],
                    "long_axis_plunge_deg": shape["long_axis_plunge_deg"],
                    **(attitude_change(base_shape, shape) if base_shape is not None else {}),
                    "shape": shape["shape"],
                    "shape_class": shape["shape_class"],
                    "base_open_fraction": shape["base_open_fraction"],
                    "normal": shape["normal"],
                }
            )
    return measured_variants, cells


def volume_inventory(
    model: VolumeModel,
    *,
    cell: float = CELL_M,
    variants: bool = True,
    support: BodySupport = SUPPORT_OF_RECORD,
) -> ModelBodies:
    """Every body of one 3-D model, with its variants and ranges.

    The base bodies are those the interpreted-body table draws from the same model and mask,
    with the same identifiers; the variants are drawn on the same lattice. Without ``variants``
    only the base bodies are drawn, for a reader of their cells and base geometry alone: every
    range is then its base value and separability across the cutoffs is not assessed.
    ``support`` says how the lattice's cells stand on the model's support (:data:`SUPPORTS`);
    the method of record unless a caller's setting names another.
    """

    painting = _owner_lattice(model, cell, support)
    owner, lattice, depth_cube = painting.owner, painting.lattice, painting.depth
    base_values = np.asarray(model.arrays[model.field], dtype=float)
    base_keep = kept_cells(model, model.field, model.judged, support=support)
    base_grid = _lookup(owner, base_values, base_keep, painting.on_support)
    population = base_grid[np.isfinite(base_grid)]
    held = held_by_rule(model, model.field)
    interpretable = interpretable_cells(model, model.field, model.judged, support=support)
    fraction = support == "cell_fraction"

    def volume_of(mask: np.ndarray) -> float:
        # Under cell_fraction a cell counts by the share of its cube on the support.
        return float(painting.share[mask].sum()) * lattice.cell**3

    facts: dict[str, Any] = {
        "model": model.key,
        "path": str(model.path),
        "source": model.source,
        "quantity": model.quantity,
        "unit": model.unit,
        "judged_doi": model.judged,
        "doi_measures": sorted(model.dois),
        "doi_threshold": model.doi_threshold,
        "doi_notes": list(model.doi_notes),
        "members": len(model.members),
        "core_depth_m": model.core_depth_m,
        "body_support": support,
        "support": SUPPORTS[support].format(core=model.core_depth_m, cell=lattice.cell),
        "lattice": {
            "origin": list(lattice.origin),
            "cell_m": lattice.cell,
            "shape_zyx": list(lattice.shape),
        },
        "population_cells": int(population.size),
        "cells_held_at_bound": int(np.logical_or.reduce(list(held.values())).sum())
        if held
        else None,
        # Of the cells the base variant would otherwise read, how many each rule set aside.
        "cells_set_aside": {rule: int((interpretable & mask).sum()) for rule, mask in held.items()}
        if held
        else None,
        "variants": [],
        "variant_presence": PRESENCE_BASIS,
        "variant_stability": STABILITY_BASIS,
        **model.support.fields(),
    }
    result = ModelBodies(
        key=model.key,
        bodies=[],
        facts=facts,
        lattice=lattice,
        owner=owner,
        keep=base_keep,
        values=base_values,
        on_support=painting.on_support,
    )
    if population.size < MIN_BODY_CELLS:
        facts["empty_reason"] = "Too few interpretable cells to draw a body."
        return result
    # No level is drawn below the model's physical floor; the body level and the strong level
    # (so strong ground is never weaker than a body) are not drawn below its nominal floor
    # either, the cutoffs and members are free of it (``LevelFloor``).
    floor = model.level_floor
    level = floor.level(population, LEVEL_PERCENTILE, nominal=True)
    strong = floor.level(population, STRONG_PERCENTILE, nominal=True)
    cutoffs = {item["name"]: item for item in floor.bracket(population, level)}
    result.level, result.strong_level = level, strong
    facts.update(
        level=level,
        strong_level=strong,
        **floor.facts(population),
        threshold_physical=floor.value,
        threshold_nominal=level,
        cutoff_levels=list(cutoffs.values()),
        population_percentiles={
            f"p{q:g}": float(np.percentile(population, q)) for q in (50, 80, 90, 95, 97, 99)
        },
    )
    dois = {basis: _lookup(owner, model.arrays[name]) for basis, name in model.dois.items()}
    judged_cube = dois.get(model.judged) if model.judged else None
    level_basis = (
        f"{floor.lead(population, model.unit)} of the interpretable model "
        f"(sensitivity >= p{SENSITIVITY_PERCENTILE:g}, "
        + (
            f"{DOI_LABELS[model.judged]} <= {model.doi_threshold:g}"
            if model.judged
            else "no DOI mask"
        )
        + f", 0-{model.core_depth_m:g} m depth core"
        + (", cells held at a bound left out" if held is not None else "")
        + f"), {population.size:,} cells"
    )
    targets = tg.volume_targets(
        base_grid,
        origin=lattice.origin,
        cell=lattice.cell,
        level=level,
        quantity=model.quantity,
        unit=model.unit,
        source=model.source,
        level_basis=level_basis,
        doi=judged_cube,
        doi_threshold=model.doi_threshold,
        depth_below_surface=depth_cube,
        min_cells=MIN_BODY_CELLS,
        prefix=model.prefix,
        depth_caveat=model.depth_caveat,
    )
    masks = tg.connected_bodies(base_grid, level, min_cells=MIN_BODY_CELLS)
    peaks = [_peak(base_grid, mask) for mask in masks]
    ids = [target.target_id for target in targets]
    base_shapes = [
        _attitude(
            target.orientation,
            lattice.centres(mask),
            lattice.cell,
            open_base_fraction(mask, base_grid),
        )
        if target.orientation is not None
        else None
        for target, mask in zip(targets, masks, strict=True)
    ]

    measured_variants, variant_cells = (
        _variant_records(
            model,
            painting,
            base_grid,
            _BaseBodies(masks, peaks, ids, base_shapes),
            cutoffs,
            level,
            facts,
            volume_of if fraction else None,
        )
        if variants
        else ([[] for _ in masks], [{} for _ in masks])
    )
    for index, (target, mask) in enumerate(zip(targets, masks, strict=True)):
        variants_here = measured_variants[index]
        cutoff = [item for item in variants_here if item["family"] == "cutoff" and item["present"]]
        own_volume = volume_of(mask) if fraction else target.volume_m3
        volumes = [own_volume, *(item["volume_m3"] for item in cutoff)]
        spans = {"volume_m3": (min(volumes), max(volumes))} if variants else {}
        target = replace(
            target,
            acquisition_ids=model.acquisition_ids,
            qualification=(*target.qualification, *model.qualification),
            **tg.threshold_extent_record(
                spans,
                levels=(level, *(item["level"] for item in cutoffs.values())),
                absent=[
                    item["level"]
                    for item in variants_here
                    if item["family"] == "cutoff" and not item["present"]
                ],
            ),
            **model.support.fields(),
        )
        points = lattice.centres(mask)
        shape = base_shapes[index]
        if shape is None:
            raise ValueError(f"{target.target_id}: a 3-D body was measured without its axes")
        # The volume as the deposit-hypotheses package measures the same cells, so the two agree.
        size = of_cells(points, lattice.cell)
        volume = volume_of(mask) if fraction else size.volume_m3
        base_measured = {
            **{name: getattr(target, name) for name in _VOLUME_MEASURES},
            "volume_m3": volume,
            "plan_area_m2": _plan_area(mask, lattice.cell),
            "true_thickness_m": shape["true_thickness_m"],
            "dip_deg": shape["dip_deg"],
        }
        record = _exportable(target_row(target))
        record.update(
            volume_m3=volume,
            cell_count=size.cells,
            cell_m=size.cell_m,
            strong=bool(target.value_max >= strong),
            **_peak_and_median(base_grid[mask], depth_cube[mask]),
            cells_above_ground=int((depth_cube[mask] < 0.0).sum()),
            cells_below_core=int((depth_cube[mask] > model.core_depth_m).sum()),
            supporting_lines=list(supporting_lines(points, model.line_reach, lattice.cell)),
            **{
                f"doi_constrained_fraction_{basis}": _fraction(cube, mask, model.doi_threshold)
                for basis, cube in dois.items()
            },
        )
        result.bodies.append(
            InventoryBody(
                body_id=target.target_id,
                kind="3-D volume",
                method=model.method,
                model_key=model.key,
                model=model.tag,
                scope=model.scope,
                record=record,
                variants=variants_here,
                ranges=quantity_ranges(
                    base_measured, tested_variants(variants_here), VOLUME_RANGES
                ),
                points=points,
                cell=lattice.cell,
                attitude={
                    **{key: value for key, value in shape.items() if key != "normal"},
                    **plane_spread(shape["normal"], tested_variants(variants_here)),
                    "basis": _attitude_basis(shape),
                    "normal": None
                    if shape["normal"] is None
                    else [float(v) for v in shape["normal"]],
                },
                facts={"peak_index_zyx": [int(v) for v in peaks[index]]},
                # Boolean indexing walks the mask in the order np.nonzero does, the order of
                # ``points`` (``Lattice.centres``).
                depths=depth_cube[mask],
                variant_cells=variant_cells[index],
                lattice=lattice,
            )
        )
    return result


#: What :func:`target_geometry.measure_body` gives that a variant keeps. Its volume, the body's
#: cells times a cell's volume, is the one ``body_dimensions.of_cells`` gives.
_VOLUME_MEASURES = (
    "depth_to_top_m",
    "depth_to_bottom_m",
    "elevation_top_m",
    "elevation_bottom_m",
    "vertical_extent_m",
    "length_m",
    "width_m",
    "geometric_minor_axis_extent_m",
    "volume_m3",
)
#: The interpreted-body table's own spread over its bracketing thresholds, which the inventory
#: draws without a bracket, its variants giving every quantity's range instead.
_NOT_RECORDED = ("bands", "band_basis")


def _exportable(record: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key not in _NOT_RECORDED}


def _peak(grid: np.ndarray, mask: np.ndarray) -> tuple[int, ...]:
    flat = int(np.nanargmax(np.where(mask, grid, -np.inf)))
    return tuple(int(v) for v in np.unravel_index(flat, grid.shape))


def _peak_and_median(values: np.ndarray, depths: np.ndarray) -> dict[str, float | None]:
    """A body's median value over its cells and the depth below ground of its peak cell (the
    shallowest of equal peaks), from its cells' ``values`` and ``depths``."""

    values, depths = np.asarray(values, dtype=float), np.asarray(depths, dtype=float)
    good = np.isfinite(values)
    if not good.any():
        return {"value_median": None, "peak_depth_m": None}
    at_peak = good & (values == values[good].max())
    peak_depth = float(np.nanmin(np.where(at_peak, depths, np.nan))) if at_peak.any() else None
    return {
        "value_median": float(np.median(values[good])),
        "peak_depth_m": peak_depth
        if peak_depth is not None and math.isfinite(peak_depth)
        else None,
    }


def _fraction(cube: np.ndarray, mask: np.ndarray, threshold: float) -> float | None:
    value = doi_supported_fraction(cube[mask], threshold)
    return value if math.isfinite(value) else None


#: The columns of a body's variant cells as :func:`variant_cell_frame` gives them: per variant, its
#: family, whether the body is present there, whether the variant tests anything (a cutoff whose
#: level coincides with the base level or another cutoff's tests nothing,
#: ``body_stability.tested_variants``) and whether the body stayed one region of its own there
#: (``topology``: separate, split, merged, or split and merged; ``body_stability.topology``), and
#: each cell of the region matched to the body, by its centre and size; an absent variant has one
#: row with no cell.
VARIANT_CELL_COLUMNS = (
    "target",
    "variant",
    "family",
    "present",
    "tests",
    "topology",
    "easting",
    "northing",
    "elevation_m",
    "cell_m",
)


def variant_cell_frame(body: InventoryBody, target: str):
    """``body``'s variant cells as a table (:data:`VARIANT_CELL_COLUMNS`), keyed by ``target``,
    one row per cell of each variant's region and one for each variant it is absent from;
    ``None`` for a body drawn without its variants or on no lattice (a 2.5-D zone). A record
    only: no selection, weight or score reads it (audit finding GEO-04)."""

    import pandas as pd

    if body.lattice is None or not body.variant_cells:
        return None
    parts = []
    for item in body.variants:
        name = str(item["name"])
        flat = body.variant_cells.get(name)
        points = (
            body.lattice.centres_at(flat)
            if flat is not None and len(flat)
            else np.full((1, 3), np.nan)
        )
        parts.append(
            pd.DataFrame(
                {
                    "target": target,
                    "variant": name,
                    "family": str(item["family"]),
                    "present": bool(item.get("present")),
                    "tests": not item.get("coincides_with"),
                    "topology": item.get("topology"),
                    "easting": points[:, 0],
                    "northing": points[:, 1],
                    "elevation_m": points[:, 2],
                    "cell_m": float(body.cell),
                }
            )
        )
    return pd.concat(parts, ignore_index=True) if parts else None


# --------------------------------------------------------------------------- 2.5-D sections


def _section_variants(section: SectionModel) -> list[tuple[_Variant, np.ndarray, float]]:
    from mining_pipeline.core.ip.section_products import chargeable_level

    charge = section.cells["chargeability_mv_v"].to_numpy(float)
    judged = section_doi(section, section.judged)
    readable = ~section.set_aside.base.cells
    base = np.where(judged & readable, charge, np.nan)
    found = [
        (
            _Variant("base", "base", "chargeability_mv_v", section.judged),
            base,
            section.threshold_mv_v,
        )
    ]
    found += [
        (
            _Variant(f"cutoff x{factor:g}", "cutoff", "chargeability_mv_v", section.judged),
            base,
            level,
        )
        for factor, level in zip(
            SECTION_BRACKET_FACTORS,
            section_bracket(section.threshold_mv_v, section.chargeable_min_mv_v),
            strict=True,
        )
    ]
    found += [
        (
            _Variant(f"doi {basis}", "doi", "chargeability_mv_v", basis),
            np.where(section_doi(section, basis) & readable, charge, np.nan),
            section.threshold_mv_v,
        )
        for basis in section.dois
        if basis != section.judged
    ]
    areas = section.cells["cell_m"].to_numpy(float) ** 2
    for suffix in section.members:
        values = section.cells[f"chargeability_mv_v_{suffix}"].to_numpy(float)
        kept = judged & ~section.set_aside.members[suffix].cells
        # A member's own chargeable-zone threshold: the line's floor, or the P90 by area of the
        # member's cells inside the judged DOI that its readings determine.
        own = chargeable_level(values[kept], areas[kept], section.chargeable_min_mv_v)
        found.append(
            (
                _Variant(
                    f"member {suffix.rsplit('_', 1)[-1]}",
                    "member",
                    f"chargeability_mv_v_{suffix}",
                    section.judged,
                ),
                np.where(kept, values, np.nan),
                own,
            )
        )
    return found


def _coinciding(
    variants: Sequence[tuple[_Variant, np.ndarray, float]], threshold: float
) -> dict[str, dict[str, Any]]:
    """Each section cutoff's ``coincides_with``: ``base`` where its level is the line's
    threshold (the floor set both), the earlier cutoff's name where it is that one's, else
    ``None``."""

    found: dict[str, dict[str, Any]] = {}
    seen: list[tuple[str, float]] = []
    for variant, _values, level in variants:
        if variant.family != "cutoff":
            continue
        same = (
            "base"
            if math.isclose(level, threshold, rel_tol=1e-9, abs_tol=0.0)
            else next(
                (name for name, other in seen if math.isclose(level, other, rel_tol=1e-9)), None
            )
        )
        found[variant.name] = {"coincides_with": same}
        seen.append((variant.name, level))
    return found


def section_inventory(section: SectionModel) -> ModelBodies:
    """Every chargeable zone of one line, with its variants and ranges.

    Each variant is painted on the one section lattice the zones are drawn on, so a zone is
    followed from variant to variant by its cells.
    """

    import pandas as pd

    variants = _section_variants(section)
    cells = section.cells
    columns = {f"_v{number}": values for number, (_v, values, _l) in enumerate(variants)}
    frame = pd.concat(
        [
            cells,
            pd.DataFrame(
                {**columns, "_row": np.arange(len(cells), dtype=float)}, index=cells.index
            ),
        ],
        axis=1,
    )
    wanted = [*columns, "easting", "northing", "depth_m", "_row", "resistivity_ohm_m"]
    painted, along_axis, elevation_axis, pixel = sg.paint_section(frame, wanted)
    min_cells = max(1, int(round(MIN_SECTION_AREA_M2 / pixel**2)))
    coinciding = _coinciding(variants, section.threshold_mv_v)
    facts: dict[str, Any] = {
        "model": section.key,
        "path": str(section.path),
        "line_id": section.line_id,
        "threshold_mv_v": section.threshold_mv_v,
        "judged_doi": section.judged,
        "doi_measures": sorted(section.dois),
        "doi_threshold": section.doi_threshold,
        "doi_notes": list(section.doi_notes),
        "members": len(section.members),
        "electrode_spacing_m": section.electrode_spacing_m,
        "painted_cell_m": pixel,
        "threshold_physical": section.chargeable_min_mv_v or None,
        "threshold_nominal": section.threshold_mv_v,
        "variants": [
            {
                "name": variant.name,
                "family": variant.family,
                "level": level,
                "doi": variant.doi,
                **coinciding.get(variant.name, {}),
            }
            for variant, _values, level in variants
        ],
        "variant_presence": PRESENCE_BASIS,
        "variant_stability": STABILITY_BASIS,
        **section.set_aside.record(section_doi(section, section.judged)),
        **section.support.fields(),
    }
    base_plane = painted["_v0"]
    result = ModelBodies(
        key=section.key,
        bodies=[],
        facts=facts,
        level=section.threshold_mv_v,
        painted={
            **{name: painted[name] for name in ("easting", "northing", "_row", "_v0")},
            "along_axis": along_axis,
            "elevation_axis": elevation_axis,
            "cell": pixel,
        },
    )
    masks = sg.section_regions(base_plane, section.threshold_mv_v, min_cells)
    peaks = [_peak(base_plane, mask) for mask in masks]
    ids = [f"{section.line_id}-IP{rank:02d}" for rank in range(1, len(masks) + 1)]
    base_measures = [
        sg.measure_section(mask, painted, along_axis, elevation_axis, pixel, "_v0", None)
        for mask in masks
    ]
    elevations = np.broadcast_to(elevation_axis[:, None], base_plane.shape)

    def centroid(mask: np.ndarray) -> np.ndarray:
        return np.array(
            [
                float(np.nanmean(painted["easting"][mask])),
                float(np.nanmean(painted["northing"][mask])),
                float(np.mean(elevations[mask])),
            ]
        )

    measured_variants: list[list[dict[str, Any]]] = [[] for _ in masks]
    for number, (variant, _values, level) in enumerate(variants):
        if variant.family == "base":
            continue
        labels, count = tg.label_regions(painted[f"_v{number}"], level)
        sizes = np.bincount(labels.ravel(), minlength=count + 1)
        regions = [
            matched_region(labels, peak, mask) for peak, mask in zip(peaks, masks, strict=True)
        ]
        entry = {
            "name": variant.name,
            "family": variant.family,
            "level": level,
            **coinciding.get(variant.name, {}),
        }
        for index, mask in enumerate(masks):
            region = regions[index]
            if not region:
                measured_variants[index].append(marked_absent(entry))
                continue
            measured = sg.measure_section(
                labels == region, painted, along_axis, elevation_axis, pixel, f"_v{number}", None
            )
            compared = compared_region(labels, sizes, region, mask, min_cells, centroid)
            measured_variants[index].append(
                {
                    **entry,
                    "present": True,
                    **compared,
                    **topology(
                        compared,
                        [
                            ids[other]
                            for other, found in enumerate(regions)
                            if other != index and found == region
                        ],
                    ),
                    **{name: measured[name] for name in SECTION_RANGES},
                    # The dip a single section shows is apparent (``SECTION_BLIND``): its change
                    # is the only turn a 2.5-D zone can show.
                    "dip_change_deg": quantity_change(
                        base_measures[index].get("apparent_dip_deg"),
                        measured.get("apparent_dip_deg"),
                    ),
                    "base_open_fraction": open_base_fraction(
                        labels == region, painted[f"_v{number}"]
                    ),
                }
            )
    for rank, mask in enumerate(masks, start=1):
        measured = base_measures[rank - 1]
        open_fraction = open_base_fraction(mask, base_plane)
        body_id = ids[rank - 1]
        rows = painted["_row"][mask]
        rows = rows[np.isfinite(rows)].astype(np.int64)
        resistivity = painted["resistivity_ohm_m"][mask]
        resistivity = resistivity[np.isfinite(resistivity)]
        points = np.column_stack(
            (
                painted["easting"][mask],
                painted["northing"][mask],
                np.broadcast_to(elevation_axis[:, None], mask.shape)[mask],
            )
        )
        record = {
            "target_id": body_id,
            "source": f"{section.line_id} 2.5-D DC/IP inversion",
            "line_id": section.line_id,
            "quantity": "chargeability",
            "unit": "mV/V",
            "dimensionality": "2.5-D section (one vertical plane)",
            "level": section.threshold_mv_v,
            "level_basis": (
                f"{section.threshold_mv_v:.2f} mV/V, the line's chargeable threshold, within its "
                + (
                    f"{DOI_LABELS[section.judged]} <= {section.doi_threshold:g}"
                    if section.judged
                    else "model (no DOI)"
                )
                + "; bracketed at 0.8 and 1.2 times, never below the line's floor"
                + (
                    f" of {section.chargeable_min_mv_v:g} mV/V"
                    if section.chargeable_min_mv_v
                    else ""
                )
            ),
            **_exportable(
                {
                    key: value
                    for key, value in measured.items()
                    if isinstance(value, int | float | str)
                }
            ),
            "resistivity_median_ohm_m": float(np.median(resistivity)) if resistivity.size else None,
            **_peak_and_median(base_plane[mask], painted["depth_m"][mask]),
            "supporting_lines": [section.line_id],
            "depth_caveat": tg.ELECTRICAL_DEPTH_CAVEAT,
            "not_estimable": "length_m, strike_deg, dip_deg, true_thickness_m, volume_m3",
            "not_estimable_reason": sg.SECTION_BLIND,
            "depth_to_top_meaning": tg.DEPTH_TO_TOP_MEANING,
            "acquisition_ids": (f"IP:{section.line_id}",),
            **section.support.fields(),
            **{
                f"doi_constrained_fraction_{basis}": _section_fraction(section, basis, rows)
                for basis in section.dois
            },
        }
        result.bodies.append(
            InventoryBody(
                body_id=body_id,
                kind="2.5-D section",
                method="electrical",
                model_key=section.key,
                model=section.line_id,
                scope=section.line_id,
                record=record,
                variants=measured_variants[rank - 1],
                ranges=quantity_ranges(
                    measured, tested_variants(measured_variants[rank - 1]), SECTION_RANGES
                ),
                points=points,
                cell=pixel,
                attitude={
                    "shape": "section",
                    "open_at_depth": bool(open_fraction >= OPEN_BASE_SHARE),
                    "base_open_fraction": open_fraction,
                    "shape_class": "2.5-D zone: shape off the line is not estimable",
                    "apparent_dip_deg": measured["apparent_dip_deg"],
                    "basis": sg.SECTION_BLIND,
                },
                rows=rows,
                along=np.broadcast_to(along_axis[None, :], mask.shape)[mask],
                facts={"peak_index_elevation_along": [int(v) for v in peaks[rank - 1]]},
            )
        )
    return result


def _section_fraction(section: SectionModel, basis: str, rows: np.ndarray) -> float | None:
    if not len(rows):
        return None
    value = doi_supported_fraction(
        section.cells[section.dois[basis]].to_numpy(float)[rows], section.doi_threshold
    )
    return value if math.isfinite(value) else None


def plan_footprint(points: np.ndarray, cell: float):
    """The cell-edge outline, in plan, of the columns a 3-D body occupies. ``points`` are its
    cells' centres, which stand on its model's own lattice (``bodies.build_regular_grid``), so
    each column is drawn around its centre rather than on whole multiples of ``cell``."""

    from affine import Affine
    from rasterio.features import shapes
    from shapely.geometry import MultiPolygon, shape
    from shapely.ops import unary_union

    plan = np.asarray(points, dtype=float)[:, :2]
    corner = plan.min(axis=0) - cell / 2.0
    columns = np.unique(np.rint((plan - corner) / cell - 0.5).astype(np.int64), axis=0)
    size = columns.max(axis=0) + 1
    raster = np.zeros((int(size[1]), int(size[0])), dtype=np.uint8)
    raster[columns[:, 1], columns[:, 0]] = 1
    transform = Affine(cell, 0.0, corner[0], 0.0, cell, corner[1])
    polygons = [
        shape(geometry)
        for geometry, value in shapes(raster, mask=raster == 1, transform=transform)
        if value == 1
    ]
    merged = unary_union(polygons)
    return merged if isinstance(merged, MultiPolygon) else MultiPolygon([merged])


def plan_trace(points: np.ndarray):
    """A 2.5-D zone's trace in plan: the line between its two plan extremes along the line."""

    from shapely.geometry import LineString

    plan = np.asarray(points)[:, :2]
    centre = plan.mean(axis=0)
    _u, _s, axes = np.linalg.svd(plan - centre, full_matrices=False)
    along = (plan - centre) @ axes[0]
    first, last = plan[int(np.argmin(along))], plan[int(np.argmax(along))]
    if np.allclose(first, last):
        last = first + np.array([0.01, 0.0])
    return LineString([tuple(first), tuple(last)])
