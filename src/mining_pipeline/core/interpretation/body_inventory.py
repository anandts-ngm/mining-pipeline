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
(:func:`stability`): each variant records the share of the body's cells its region keeps, their
intersection over their union, the ratio of their sizes, how far its centroid moved, how its
long axis and plane turned, and whether the body split or merged there and with which bodies.
Each geometric quantity is reported as its base value with the lowest and highest value over
the variants it is present in, and the span of each family separately, so a reader sees which
choice moves it.

A tabular body (intermediate span at least three times the shortest, the rule used for drill
targets) gets a plane: the principal axes of its cells give its dip and dip direction, and its
true thickness is its volume divided by its area projected onto that plane, the mean thickness
across it. The plane's uncertainty is the angle between it and the planes the variants make.
These are properties of a smooth model body, not mapped contacts.

The inventory never multiplies a geophysical body by a density or a grade: no tonnage, grade
or resource figure is produced, and the model volume used to judge separability across the
cutoffs is not exported.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.interpretation.body_dimensions import ANOMALY_STATEMENT, of_cells
from mining_pipeline.core.interpretation.inventory_sections import (
    SectionModel,
    ip_doi_fields,
    section_doi,
)
from mining_pipeline.core.interpretation.target_table import (
    BRACKET_PERCENTILES,
    CELL_M,
    LEVEL_PERCENTILE,
    MIN_BODY_CELLS,
    MIN_SECTION_AREA_M2,
    NO_FLOOR,
    SECTION_BRACKET_FACTORS,
    SENSITIVITY_PERCENTILE,
    LevelFloor,
    block_prefix,
    chargeability_level_floor,
    magnetic_level_floor,
    mesh_cells,
    section_bracket,
    target_row,
)
from mining_pipeline.core.magnetics.bodies import build_regular_grid
from mining_pipeline.core.magnetics.model_quality import (
    held_cells,
    magnetic_doi_basis,
    magnetic_model_support,
)
from mining_pipeline.core.model_support import ModelSupport, doi_supported_fraction
from mining_pipeline.core.sensitivity_doi import model_core, sensitivity_floor

__all__ = [
    "NO_RESOURCE_STATEMENT",
    "InventoryBody",
    "Lattice",
    "ModelBodies",
    "VolumeModel",
    "ip_volume_models",
    "magnetic_models",
    "open_base_fraction",
    "painted",
    "persistence",
    "plan_footprint",
    "plane_of",
    "plane_stands",
    "plan_trace",
    "section_inventory",
    "sensitivity_admits",
    "stability",
    "tested_variants",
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
#: Why a body counts as present in a variant, recorded with every model's variants.
PRESENCE_BASIS = (
    "a body is present in a variant where the variant's region holds its peak cell or, failing "
    "that, shares at least one cell with it; base_cells_kept_share is the share of the base "
    "body's cells that region holds, so a body can be present with little of it left. "
    "Persistence counts detections over the variants that test something; a cutoff whose level "
    "coincides with the base level or another cutoff's (coincides_with) is not counted. The "
    "geometry's stability is given apart (stability: kept share, intersection over union, size "
    "ratio, centroid shift, turn of the long axis and plane, splits and merges)"
)
#: What the stability summary of a body is, recorded with it.
STABILITY_BASIS = (
    "over the variants that test something (a cutoff coinciding with the base level or another "
    "cutoff's tests nothing and is left out), an absent variant keeping none of the body: the "
    "smallest share of the body's cells a variant's region keeps; the smallest and median "
    "intersection over union of the body's cells and the region's (Jaccard); the smallest and "
    "largest ratio of the region's size to the body's (volume for a 3-D body, section area for "
    "a 2.5-D zone); the farthest the region's centroid lies from the body's; the most its long "
    "axis turned and its plunge changed where both are elongated (longest span at least 1.5 "
    "times the next), and its dip and strike where both keep a plane; how many variants split "
    "the body's cells between regions or merged it with other bodies, and which. No threshold "
    "is applied to any of them: they describe how the geometry moves and decide nothing"
)
#: A long axis is compared between a body and a variant only where both are elongated: their
#: longest span at least this many times the next (``body_characteristics.ELONGATED``, Zingg's
#: class), since a nearly round body's long axis is any direction.
_ELONGATED = 1.5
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
    "volume of the body's cells divided by their area projected onto the body's own best-fit "
    "plane (principal axes of its cells): the mean thickness across the plane of a smooth "
    "model body, not a measured contact or an independently mapped plane"
)
#: Said wherever the inventory gives a body's geometry. Until 2 December 2026 the inventory
#: withheld every body's volume so that no tonnage could be taken from geophysics; the owner
#: then asked for the volume, and the rule that no tonnage is given stands.
NO_RESOURCE_STATEMENT = (
    "Geometry of an inversion body only, its volume measured on its own cells as the "
    "deposit-hypotheses package measures it (core.interpretation.body_dimensions). "
    + ANOMALY_STATEMENT
)
_DOI_LABEL = {"reference_pair": "reference-pair DOI", "sensitivity": "sensitivity DOI"}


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
class VolumeModel:
    """One 3-D model: a magnetic scalar or MVI model, or a 3-D chargeability volume.

    ``dois`` maps each available depth-of-investigation measure (``reference_pair``,
    ``sensitivity``) to its cell array; ``judged`` names the one its run judged the model by.
    ``members`` are the cell arrays of the accepted ensemble members. No body of the model is
    drawn below ``level_floor``. ``held_at_bound`` gives, per model field, the cells its fit held
    at a bound by rule, as a joint DC/IP model's are read (``section_cells.volume_set_aside``);
    ``None`` where they are read from a magnetic model's marks (``model_quality.held_cells``).
    ``line_reach`` gives, for a joint DC/IP model, each line whose readings the field was fitted
    to, as its stations in plan and how far beside them the model's ground reaches
    (:func:`_line_reach`): a body that comes that close to a line is supported by it.
    """

    scope: str
    tag: str
    method: str
    quantity: str
    unit: str
    field: str
    source: str
    prefix: str
    path: Path
    centres: np.ndarray
    widths: np.ndarray
    arrays: dict[str, np.ndarray]
    depth: np.ndarray
    core_depth_m: float
    dois: dict[str, str]
    judged: str | None
    doi_threshold: float
    members: tuple[str, ...]
    support: ModelSupport
    depth_caveat: str
    in_core: np.ndarray | None = None
    acquisition_ids: tuple[str, ...] = ()
    qualification: tuple[str, ...] = ()
    doi_notes: tuple[str, ...] = ()
    level_floor: LevelFloor = NO_FLOOR
    held_at_bound: Mapping[str, Mapping[str, np.ndarray]] | None = None
    line_reach: Mapping[str, tuple[np.ndarray, float]] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.scope}:{self.tag}"


@dataclass
class ModelBodies:
    """The bodies of one model and what the joint steps need to read the model where they lie.

    ``facts`` are JSON-safe. A 3-D model also carries its lattice, each lattice cell's owning
    model cell (``owner``, -1 for none), the per-cell interpretable mask of the base variant
    (``keep``), its values and its base and strong levels; a section carries its painted planes.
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


@dataclass
class InventoryBody:
    """One interpreted body: its base record, every variant and the ranges they span.

    ``points`` are the centres of the base body's cells (lattice cells for a 3-D body, painted
    section cells for a 2.5-D zone) and ``cell`` their size, so later steps measure the same
    ground the record describes. ``depths`` (3-D bodies only) are the depth of each point below
    the ground of the model cell that owns it, the ground the body's depths are measured on.
    ``rows`` (sections only) are the indices of the line's model cells the zone covers and
    ``along`` the chainage of each point, one per painted cell.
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


# --------------------------------------------------------------------------- loading


def _magnetic_doi_fields(
    basis: str | None, record: Any, arrays: Mapping[str, np.ndarray], declared: Mapping | None
) -> tuple[dict[str, str], str | None, list[str]]:
    """The DOI measures a magnetic model carries and the one it is judged by (``basis``, from
    its DOI ``record``).

    ``doi_index`` is the reference pair only where the model's record says it was judged by a
    usable pair. A model judged on its sensitivity DOI by declaration (``doi_basis``
    ``sensitivity``, the standard) keeps a usable pair's index as ``reference_pair_doi_index``,
    which is then the model's other measure. A scope may declare its pair unusable (a model
    rewritten after its record), and then only its sensitivity DOI stands.
    """

    notes: list[str] = []
    dois: dict[str, str] = {}
    pair = record.get("reference_pair") if isinstance(record, Mapping) else None
    kept = isinstance(pair, Mapping) and pair.get("status") == "ESTIMATED"
    if declared is not None and declared.get("usable") is False:
        notes.append(f"Reference pair declared unusable: {declared.get('basis', '')}".strip())
    elif basis == "reference_pair" and "doi_index" in arrays:
        dois["reference_pair"] = "doi_index"
    elif basis == "sensitivity" and kept and "reference_pair_doi_index" in arrays:
        dois["reference_pair"] = "reference_pair_doi_index"
    if "sensitivity_doi_index" in arrays:
        dois["sensitivity"] = "sensitivity_doi_index"
    judged = basis if basis in dois else next(iter(dois), None)
    return dois, judged, notes


def _doi_threshold(record: Any, default: float) -> float:
    if isinstance(record, Mapping):
        for candidate in (
            record.get("threshold"),
            (record.get("sensitivity") or {}).get("threshold"),
        ):
            if isinstance(candidate, int | float) and 0 < float(candidate) < 1:
                return float(candidate)
    return float(default)


def magnetic_models(
    scope: str,
    paths: Mapping[str, Path],
    metadata: Mapping,
    *,
    reference_pair: Mapping | None = None,
) -> list[VolumeModel]:
    """The scalar and MVI models of one magnetic scope, ready for the inventory.

    ``paths`` maps ``scalar`` and ``mvi`` to the scope's model files and ``metadata`` is its
    inversion record. The MVI body is drawn on the amplitude in SI (effective susceptibility),
    the unit its ensemble members are stored in; A/m is that times the inducing field's H, and
    the cut, hence every body, is the same in either unit.
    """

    specs = (
        ("scalar", "SCALAR", "susceptibility", "susceptibility_si"),
        ("mvi", "MVI", "magnetisation amplitude", "magnetization_amplitude_si"),
    )
    core_depth = float((metadata.get("mesh") or {}).get("depth_core_m", 250.0))
    scalar_depth = None
    models: list[VolumeModel] = []
    for kind, tag, quantity, field_name in specs:
        path = paths.get(kind)
        if path is None or not Path(path).is_file():
            continue
        centres, widths, arrays = mesh_cells(Path(path))
        if field_name not in arrays:
            continue
        depth = arrays.get("depth_below_surface_m")
        if depth is None:
            if scalar_depth is None or scalar_depth[0].shape != centres.shape:
                raise ValueError(f"{scope} {tag}: no depth below surface and no scalar model's")
            depth = scalar_depth[1]
        if kind == "scalar":
            scalar_depth = (centres, depth)
        record = metadata.get(
            "depth_of_investigation" if kind == "scalar" else "mvi_depth_of_investigation"
        )
        dois, judged, notes = _magnetic_doi_fields(
            magnetic_doi_basis(metadata, kind), record, arrays, reference_pair
        )
        support = magnetic_model_support(metadata, kind)
        if reference_pair is not None and reference_pair.get("usable") is False and judged:
            support = replace(
                support,
                doi_state="computed",
                decision_basis=(
                    f"{support.decision_basis} The inventory judges this model by its "
                    f"{_DOI_LABEL[judged]}, because the scope declares its reference pair "
                    f"unusable: {reference_pair.get('basis', '')}"
                ).strip(),
            )
        qualification: tuple[str, ...] = ()
        if kind == "scalar":
            assumption = metadata.get("scalar_assumption") or (
                "induced magnetisation along the inducing field (not recorded in the metadata)"
            )
            qualification = (
                f"The scalar model assumes {assumption}: induced magnetisation only; where "
                "remanence matters trust the MVI body.",
            )
        models.append(
            VolumeModel(
                scope=scope,
                tag=tag,
                method="magnetic",
                quantity=quantity,
                unit="SI",
                field=field_name,
                source=f"{scope.removeprefix('block_')} {tag} inversion",
                prefix=f"{block_prefix(scope)}-{tag}-",
                path=Path(path),
                centres=centres,
                widths=widths,
                arrays=arrays,
                depth=np.asarray(depth, dtype=float),
                core_depth_m=core_depth,
                dois=dois,
                judged=judged,
                doi_threshold=_doi_threshold(record, 0.2),
                members=tuple(
                    sorted(name for name in arrays if name.startswith(f"{field_name}_member_"))
                ),
                support=support,
                depth_caveat=tg.MAGNETIC_DEPTH_CAVEAT,
                # Models written before 12 November 2026 carry no core and are read whole.
                in_core=arrays.get("in_core"),
                acquisition_ids=(f"MAG:{scope.removeprefix('block_')}",),
                qualification=qualification,
                doi_notes=tuple(notes),
                level_floor=magnetic_level_floor(metadata),
            )
        )
    return models


def ip_volume_models(path: Path, metadata: Mapping) -> list[VolumeModel]:
    """The chargeability of a joint 3-D DC/IP inversion, one model per chargeability fit
    (``ip.contracts.chargeability_views``), none without its fields. A model whose lines
    measured chargeability over two decay windows holds each fit's values in its own ground
    (``ip.contracts.CHARGEABILITY_GROUP_FIELD``); each is read as a model of its own, so the
    percentiles that draw its bodies are never taken over the other fit's values. The first fit
    keeps the scope and tag of a model of one fit."""

    from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD, chargeability_views

    centres, widths, arrays = mesh_cells(Path(path))
    if "chargeability_mv_v" not in arrays or "depth_below_surface_m" not in arrays:
        return []
    models = []
    for view in chargeability_views(metadata):
        number = int(view["chargeability_group"])
        own = dict(arrays)
        if CHARGEABILITY_GROUP_FIELD in arrays:
            fit = np.asarray(arrays[CHARGEABILITY_GROUP_FIELD], dtype=float)
            charge = np.asarray(arrays["chargeability_mv_v"], dtype=float)
            own["chargeability_mv_v"] = np.where(fit == number, charge, np.nan)
        models.append(_ip_volume_model(Path(path), view, centres, widths, own, number))
    return models


def _ip_volume_model(path: Path, metadata: Mapping, centres, widths, arrays, number: int):
    """One chargeability fit of a joint 3-D model, read from the view of its own record."""

    from mining_pipeline.core.interpretation.section_cells import volume_set_aside
    from mining_pipeline.core.ip.model_support import (
        electrical_model_support,
        ip_doi_basis,
        recorded_doi_threshold,
    )

    dois, judged = ip_doi_fields(ip_doi_basis(metadata), arrays)
    threshold = recorded_doi_threshold(metadata)
    members = tuple(
        sorted(name for name in arrays if name.startswith("chargeability_mv_v_member_"))
    )
    records = {
        f"chargeability_mv_v_{item.get('member_field_suffix')}": item
        for item in (metadata.get("sensitivity_ensemble") or {}).get("members", [])
    }
    count = len(centres)
    # A member its run kept no record of has no bounds to judge it by, and nothing is set aside.
    held = {
        "chargeability_mv_v": volume_set_aside(arrays, count),
        **{name: volume_set_aside(arrays, count, records.get(name, {})) for name in members},
    }
    # The chargeability comes from the lines whose chargeability was inverted.
    lines = [
        str(line.get("line_id"))
        for line in metadata.get("lines", [])
        if line.get("line_id") and line.get("chargeability_inverted") is not False
    ]
    tag = "IP3D" if number == 1 else f"IP3D{number}"
    return VolumeModel(
        scope=str(metadata.get("chargeability_scope") or "IP_3D"),
        tag=tag,
        method="electrical",
        quantity="chargeability",
        unit="mV/V",
        field="chargeability_mv_v",
        source="joint 3-D DC/IP inversion",
        prefix=f"{tag}-",
        path=Path(path),
        centres=centres,
        widths=widths,
        arrays=arrays,
        depth=arrays["depth_below_surface_m"],
        core_depth_m=float(
            metadata.get("depth_core_m") or (metadata.get("mesh") or {}).get("depth_core_m", 300.0)
        ),
        dois=dois,
        judged=judged,
        doi_threshold=threshold if threshold is not None else 0.4,
        members=members,
        support=electrical_model_support(metadata),
        depth_caveat=tg.ELECTRICAL_DEPTH_CAVEAT,
        in_core=arrays.get("in_core"),
        acquisition_ids=tuple(f"IP:{line}" for line in lines),
        level_floor=chargeability_level_floor(metadata),
        held_at_bound={name: aside.by_rule for name, aside in held.items() if aside.bounded},
        line_reach=_line_reach(metadata, lines),
    )


def _line_reach(metadata: Mapping, lines: Sequence[str]) -> dict[str, tuple[np.ndarray, float]]:
    """Each of ``lines`` of a joint DC/IP model as its stations in plan, with how far beside its
    lines the model's ground reaches: the width its run widened its footprint by
    (``ip.chargeability_groups.footprint_width``), from those lines' spacing alone."""

    from mining_pipeline.core.ip.chargeability_groups import footprint_width

    wanted = set(lines)
    facts = [item for item in metadata.get("lines") or () if str(item.get("line_id")) in wanted]
    spacings = [float(item.get("electrode_spacing_m") or 0.0) for item in facts]
    spacings = [value for value in spacings if value > 0]
    if not spacings:
        return {}
    separations = [
        pair
        for pair in metadata.get("line_separations_m") or ()
        if {str(line) for line in pair.get("lines", ())} <= wanted
    ]
    width, _between = footprint_width(separations, float(np.median(spacings)))
    reach = {}
    for item in facts:
        stations = sorted(item.get("stations") or (), key=lambda s: float(s.get("station_m", 0)))
        plan = np.array([[s.get("easting"), s.get("northing")] for s in stations], dtype=float)
        plan = plan[np.isfinite(plan).all(axis=1)] if len(plan) else plan
        if len(plan):
            reach[str(item["line_id"])] = (plan, width)
    return reach


def _supporting_lines(
    points: np.ndarray, reach: Mapping[str, tuple[np.ndarray, float]], cell: float
) -> tuple[str, ...]:
    """The lines a body's cell centres ``points`` come within reach of in plan, sorted: within
    the line's reach (:func:`_line_reach`) of the line drawn through its stations, plus half a
    cell, since a centre stands for its whole cell."""

    from shapely import LineString, MultiPoint, Point

    if not reach or not len(points):
        return ()
    body = MultiPoint([tuple(point) for point in np.unique(points[:, :2], axis=0)])
    found = []
    for line, (plan, width) in reach.items():
        trace = LineString(plan) if len(plan) > 1 else Point(plan[0])
        if trace.distance(body) <= width + cell / 2.0:
            found.append(line)
    return tuple(sorted(found))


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


def _owner_lattice(model: VolumeModel, cell: float) -> tuple[np.ndarray, Lattice, np.ndarray]:
    """Each lattice cell's owning model cell (-1 for none), the lattice and its depth cube.

    Every cell the variants could keep is painted once, by index, so every variant's grid is a
    lookup on one lattice and a body can be followed from one variant to the next cell by cell.
    """

    values = np.asarray(model.arrays[model.field], dtype=float)
    candidates = np.isfinite(values) & np.isfinite(model.depth)
    candidates &= (model.depth >= 0.0) & (model.depth <= model.core_depth_m)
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
    return owner, lattice, depth_cube


def _lookup(owner: np.ndarray, per_cell: np.ndarray, keep: np.ndarray | None = None) -> np.ndarray:
    cube = np.full(owner.shape, np.nan)
    painted = owner >= 0
    values = np.asarray(per_cell, dtype=float)[owner[painted]]
    if keep is not None:
        values = np.where(keep[owner[painted]], values, np.nan)
    cube[painted] = values
    return cube


def _held(model: VolumeModel, field: str) -> dict[str, np.ndarray] | None:
    """The cells of the model field ``field`` its fit held at a bound, by rule, or ``None``
    where the model marks none."""

    if model.held_at_bound is not None:
        rules = model.held_at_bound.get(field)
        return dict(rules) if rules else None
    held = held_cells(model.arrays, field)
    return None if held is None else {"at_bound": held}


def _keep(model: VolumeModel, field: str, doi: str | None) -> np.ndarray:
    """The interpretable cells of one variant, drawn on the model field ``field``: the mask the
    interpreted-body table applies. A cell its fit held at a bound carries the limit's value, not
    the readings', so it is left out where the model marks it (:func:`_held`), as the model's own
    shells and their percentiles leave it out."""

    keep = _interpretable(model, field, doi)
    held = _held(model, field)
    return keep & ~np.logical_or.reduce(list(held.values())) if held else keep


def _interpretable(model: VolumeModel, field: str, doi: str | None) -> np.ndarray:
    """The cells of one variant :func:`_keep` reads before the cells held at a bound are left
    out."""

    values = np.asarray(model.arrays[field], dtype=float)
    finite = np.isfinite(model.arrays[model.field])
    keep = finite & np.isfinite(values)
    if (sensitivity := model.arrays.get("sensitivity")) is not None:
        keep &= sensitivity_admits(model, sensitivity, finite)
    if doi is not None:
        index = model.arrays[model.dois[doi]]
        keep &= np.isfinite(index) & (index >= 0) & (index <= model.doi_threshold)
    keep &= np.isfinite(model.depth) & (model.depth >= 0.0) & (model.depth <= model.core_depth_m)
    if model.in_core is not None:
        keep &= np.isfinite(model.in_core) & (model.in_core == 1)
    return keep


def sensitivity_admits(model: VolumeModel, sensitivity, finite: np.ndarray) -> np.ndarray:
    """Which of ``model``'s cells reach the sensitivity floor the inventory reads every model
    above: the ``SENSITIVITY_PERCENTILE``-th percentile, by volume, of ``sensitivity`` over the
    model's core cells that hold a value (``finite``; ``sensitivity_doi.sensitivity_floor``),
    so the ground its readings barely reach is not interpreted. ``sensitivity`` is the fit's
    own: a chargeability fit's for its chargeability, the DC fit's for the resistivity."""

    sensitivity = np.asarray(sensitivity, dtype=float)
    core = finite & model_core(model.in_core, model.depth, model.core_depth_m)
    volumes = np.prod(model.widths, axis=1)
    return sensitivity >= sensitivity_floor(sensitivity, volumes, SENSITIVITY_PERCENTILE, core)


def _matched(labels: np.ndarray, peak: tuple[int, ...], base_mask: np.ndarray) -> int:
    """The variant region that is the same body: the one at its peak, else the largest overlap.
    One shared cell is enough, so :func:`_kept` says how much of the body the region holds."""

    at_peak = int(labels[peak])
    if at_peak:
        return at_peak
    shared = labels[base_mask]
    shared = shared[shared > 0]
    if not shared.size:
        return 0
    return int(np.argmax(np.bincount(shared)))


def _compared(
    labels: np.ndarray,
    sizes: np.ndarray,
    region: int,
    mask: np.ndarray,
    min_cells: int,
    centroid,
) -> dict[str, Any]:
    """How the variant region numbered ``region`` (of ``labels``, whose regions hold ``sizes``
    cells) compares with the base body ``mask``: the share of the body's cells it keeps, their
    intersection over their union, the ratio of its size to the body's, how far its centroid
    lies from the body's (``centroid`` gives a mask's) and into how many regions at least
    ``min_cells`` in size, the least a body is drawn of, the body's cells fall."""

    within = labels == region
    shared = int(np.count_nonzero(within & mask))
    base = int(np.count_nonzero(mask))
    size = int(sizes[region])
    held = np.unique(labels[mask])
    held = held[held > 0]
    return {
        "base_cells_kept_share": shared / base,
        "jaccard": shared / (base + size - shared),
        "size_ratio": size / base,
        "centroid_shift_m": float(np.linalg.norm(centroid(within) - centroid(mask))),
        "split_into": int(np.count_nonzero(sizes[held] >= min_cells)),
    }


def _absent(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {**entry, "present": False, "base_cells_kept_share": 0.0, "jaccard": 0.0}


def _topology(compared: Mapping[str, Any], merged_with: Sequence[str]) -> dict[str, Any]:
    """Whether the body stayed one region of its own in a variant, split between regions of a
    drawable size, merged into the region of other bodies (``merged_with``: their ids), or both."""

    split = compared["split_into"] > 1
    merged = bool(merged_with)
    return {
        "merged_with": list(merged_with),
        "topology": "split and merged"
        if split and merged
        else "split"
        if split
        else "merged"
        if merged
        else "separate",
    }


def _axis(trend: Any, plunge: Any) -> np.ndarray | None:
    if not isinstance(plunge, int | float) or not math.isfinite(float(plunge)):
        return None
    dip = math.radians(float(plunge))
    if not isinstance(trend, int | float) or not math.isfinite(float(trend)):
        return np.array((0.0, 0.0, -1.0))
    bearing = math.radians(float(trend))
    return np.array(
        (math.sin(bearing) * math.cos(dip), math.cos(bearing) * math.cos(dip), -math.sin(dip))
    )


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | np.floating):
        return None
    return float(value) if math.isfinite(float(value)) else None


def _turned(base: Mapping[str, Any], variant: Mapping[str, Any]) -> dict[str, float | None]:
    """How a 3-D body's attitude moved in a variant (both ``_attitude`` records): the angle
    between their long axes and the change in plunge where both are elongated, and the change
    in dip and in strike (as a line, so 10 and 190 degrees are the same) where both keep a
    plane. Each is ``None`` where it is not defined for both."""

    found: dict[str, float | None] = dict.fromkeys(
        ("long_axis_turn_deg", "plunge_change_deg", "dip_change_deg", "strike_change_deg")
    )
    elongated = all(
        (_finite(item.get("length_to_width")) or 0.0) >= _ELONGATED for item in (base, variant)
    )
    first = _axis(base.get("long_axis_azimuth_deg"), base.get("long_axis_plunge_deg"))
    second = _axis(variant.get("long_axis_azimuth_deg"), variant.get("long_axis_plunge_deg"))
    if elongated and first is not None and second is not None:
        cosine = float(np.clip(abs(first @ second), 0.0, 1.0))
        found["long_axis_turn_deg"] = math.degrees(math.acos(cosine))
        found["plunge_change_deg"] = abs(
            float(variant["long_axis_plunge_deg"]) - float(base["long_axis_plunge_deg"])
        )
    found["dip_change_deg"] = _change(base.get("dip_deg"), variant.get("dip_deg"))
    turn = _change(base.get("strike_deg"), variant.get("strike_deg"))
    if found["dip_change_deg"] is not None and turn is not None:
        found["strike_change_deg"] = min(turn % 180.0, 180.0 - turn % 180.0)
    else:
        found["dip_change_deg"] = None
    return found


def _change(before: Any, after: Any) -> float | None:
    """How far a quantity moved, ``None`` where either value is missing."""

    first, second = _finite(before), _finite(after)
    return abs(second - first) if first is not None and second is not None else None


def tested_variants(variants: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The variants that test something: every one but a cutoff whose level coincides with the
    base level or with another cutoff's (``coincides_with``), which draws nothing new."""

    return [item for item in variants if not item.get("coincides_with")]


def persistence(body: InventoryBody) -> float | None:
    """The share of the variants that test something (:func:`tested_variants`) a body is
    present in, a share of detections that says nothing of how much of it is kept
    (:func:`stability`); ``None`` where no variant tests anything."""

    tested = tested_variants(body.variants)
    if not tested:
        return None
    return sum(1 for variant in tested if variant.get("present")) / len(tested)


def stability(body: InventoryBody) -> dict[str, Any]:
    """How a body's geometry holds over the variants that test something
    (:data:`STABILITY_BASIS`): the least of each overlap and the most of each move, ``None``
    where no variant gives one. An absent variant keeps none of the body."""

    tested = tested_variants(body.variants)
    present = [item for item in tested if item.get("present")]

    def values(name: str, items) -> list[float]:
        return [value for item in items if (value := _finite(item.get(name))) is not None]

    kept = values("base_cells_kept_share", tested)
    jaccard = values("jaccard", tested)
    ratio = values("size_ratio", present)

    def most(name: str) -> float | None:
        found = values(name, present)
        return max(found) if found else None

    return {
        "variants_tested": len(tested),
        "variants_coinciding": len(body.variants) - len(tested),
        "kept_share_min": min(kept) if kept else None,
        "jaccard_min": min(jaccard) if jaccard else None,
        "jaccard_median": float(np.median(jaccard)) if jaccard else None,
        "size_ratio_low": min(ratio) if ratio else None,
        "size_ratio_high": max(ratio) if ratio else None,
        "centroid_shift_max_m": most("centroid_shift_m"),
        "long_axis_turn_max_deg": most("long_axis_turn_deg"),
        "plunge_change_max_deg": most("plunge_change_deg"),
        "dip_change_max_deg": most("dip_change_deg"),
        "strike_change_max_deg": most("strike_change_deg"),
        "variants_split": sum(1 for item in present if item.get("split_into", 0) > 1),
        "variants_merged": sum(1 for item in present if item.get("merged_with")),
        "merged_with": sorted({other for item in present for other in item.get("merged_with", ())}),
    }


def _upward_normal(dip_deg: float, dip_azimuth_deg: float) -> np.ndarray:
    dip, azimuth = math.radians(dip_deg), math.radians(dip_azimuth_deg)
    return np.array(
        (math.sin(dip) * math.sin(azimuth), math.sin(dip) * math.cos(azimuth), math.cos(dip))
    )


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
    upward normal and the true thickness, the body's mean thickness across the plane."""

    normal = _upward_normal(orientation.dip_deg, orientation.dip_azimuth_deg)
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


def _ranges(base: Mapping[str, Any], variants: Sequence[Mapping[str, Any]], names) -> dict:
    """Base, low and high of each quantity over ``variants`` (those that test something) the
    body is present in."""

    found: dict[str, dict[str, Any]] = {}
    present = [item for item in variants if item.get("present")]
    for name in names:
        values = [
            (item["family"], float(item[name]))
            for item in present
            if isinstance(item.get(name), int | float) and math.isfinite(float(item[name]))
        ]
        base_value = base.get(name)
        base_value = (
            float(base_value)
            if isinstance(base_value, int | float) and math.isfinite(float(base_value))
            else None
        )
        if base_value is not None:
            values.append(("base", base_value))
        if not values:
            found[name] = {"base": None, "low": None, "high": None, "families": {}}
            continue
        families: dict[str, list[float]] = {}
        for family, value in values:
            families.setdefault(family, []).append(value)
        found[name] = {
            "base": base_value,
            "low": min(value for _family, value in values),
            "high": max(value for _family, value in values),
            "families": {
                family: [min(items), max(items)]
                for family, items in families.items()
                if family != "base"
            },
        }
    return found


def _plane_spread(base_normal, variants: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    normals = [
        np.asarray(item["normal"], dtype=float)
        for item in variants
        if item.get("present") and item.get("normal") is not None
    ]
    if base_normal is None or not normals:
        return {
            "plane_spread_deg_p50": None,
            "plane_spread_deg_p90": None,
            "planar_variants": len(normals),
        }
    angles = np.degrees(
        np.arccos(np.clip(np.abs(np.asarray(normals) @ np.asarray(base_normal)), 0.0, 1.0))
    )
    return {
        "plane_spread_deg_p50": float(np.percentile(angles, 50)),
        "plane_spread_deg_p90": float(np.percentile(angles, 90)),
        "planar_variants": len(normals),
    }


def _plan_area(mask: np.ndarray, cell: float) -> float:
    return float(np.count_nonzero(mask.any(axis=0)) * cell * cell)


def painted(model: VolumeModel, *, cell: float = CELL_M) -> ModelBodies:
    """``model`` painted on its lattice as :func:`volume_inventory` paints it, with the mask of
    the ground it interprets, and none of its bodies drawn: for reading the model at the cells of
    bodies of other models (``body_coincidence.PaintedModel``)."""

    owner, lattice, _ = _owner_lattice(model, cell)
    return ModelBodies(
        key=model.key,
        bodies=[],
        facts={},
        lattice=lattice,
        owner=owner,
        keep=_keep(model, model.field, model.judged),
        values=np.asarray(model.arrays[model.field], dtype=float),
    )


def volume_inventory(
    model: VolumeModel, *, cell: float = CELL_M, variants: bool = True
) -> ModelBodies:
    """Every body of one 3-D model, with its variants and ranges.

    The base bodies are those the interpreted-body table draws from the same model and mask,
    with the same identifiers; the variants are drawn on the same lattice. Without ``variants``
    only the base bodies are drawn, for a reader of their cells and base geometry alone: every
    range is then its base value and separability across the cutoffs is not assessed.
    """

    owner, lattice, depth_cube = _owner_lattice(model, cell)
    base_values = np.asarray(model.arrays[model.field], dtype=float)
    base_keep = _keep(model, model.field, model.judged)
    base_grid = _lookup(owner, base_values, base_keep)
    population = base_grid[np.isfinite(base_grid)]
    held = _held(model, model.field)
    interpretable = _interpretable(model, model.field, model.judged)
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
            f"{_DOI_LABEL[model.judged]} <= {model.doi_threshold:g}"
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

    def centroid(mask: np.ndarray) -> np.ndarray:
        return lattice.centres(mask).mean(axis=0)

    measured_variants: list[list[dict[str, Any]]] = [[] for _ in masks]
    for variant in _volume_variants(model) if variants else ():
        values = np.asarray(model.arrays[variant.field], dtype=float)
        bracketed: Mapping[str, Any] = {}
        if variant.family == "cutoff":
            grid = base_grid
            bracketed = cutoffs[variant.name]
            variant_level = float(bracketed["level"])
        else:
            grid = _lookup(owner, values, _keep(model, variant.field, variant.doi))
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
        regions = [_matched(labels, peak, mask) for peak, mask in zip(peaks, masks, strict=True)]
        for index, mask in enumerate(masks):
            region = regions[index]
            if not region:
                measured_variants[index].append(_absent(entry))
                continue
            region_mask = labels == region
            measured = tg.measure_body(
                region_mask,
                grid,
                origin=lattice.origin,
                cell=lattice.cell,
                terrain_of=None,
                doi=None,
                doi_threshold=model.doi_threshold,
                depth_below_surface=depth_cube,
            )
            shape = _attitude(
                measured["orientation"],
                lattice.centres(region_mask),
                lattice.cell,
                open_base_fraction(region_mask, grid),
            )
            compared = _compared(labels, sizes, region, mask, MIN_BODY_CELLS, centroid)
            base_shape = base_shapes[index]
            measured_variants[index].append(
                {
                    **entry,
                    "present": True,
                    **compared,
                    **_topology(
                        compared,
                        [
                            ids[other]
                            for other, found in enumerate(regions)
                            if other != index and found == region
                        ],
                    ),
                    **{name: measured[name] for name in _VOLUME_MEASURES},
                    "plan_area_m2": _plan_area(region_mask, lattice.cell),
                    "true_thickness_m": shape["true_thickness_m"],
                    "dip_deg": shape["dip_deg"],
                    "strike_deg": shape["strike_deg"],
                    "long_axis_azimuth_deg": shape["long_axis_azimuth_deg"],
                    "long_axis_plunge_deg": shape["long_axis_plunge_deg"],
                    **(_turned(base_shape, shape) if base_shape is not None else {}),
                    "shape": shape["shape"],
                    "shape_class": shape["shape_class"],
                    "base_open_fraction": shape["base_open_fraction"],
                    "normal": shape["normal"],
                }
            )
    for index, (target, mask) in enumerate(zip(targets, masks, strict=True)):
        variants_here = measured_variants[index]
        cutoff = [item for item in variants_here if item["family"] == "cutoff" and item["present"]]
        volumes = [target.volume_m3, *(item["volume_m3"] for item in cutoff)]
        spans = {"volume_m3": (min(volumes), max(volumes))} if variants else {}
        target = replace(
            target,
            acquisition_ids=model.acquisition_ids,
            qualification=(*target.qualification, *model.qualification),
            **tg.threshold_extent_record(
                spans, levels=(level, *(item["level"] for item in cutoffs.values()))
            ),
            **model.support.fields(),
        )
        points = lattice.centres(mask)
        shape = base_shapes[index]
        if shape is None:
            raise ValueError(f"{target.target_id}: a 3-D body was measured without its axes")
        # The volume as the deposit-hypotheses package measures the same cells, so the two agree.
        size = of_cells(points, lattice.cell)
        base_measured = {
            **{name: getattr(target, name) for name in _VOLUME_MEASURES},
            "volume_m3": size.volume_m3,
            "plan_area_m2": _plan_area(mask, lattice.cell),
            "true_thickness_m": shape["true_thickness_m"],
            "dip_deg": shape["dip_deg"],
        }
        record = _exportable(target_row(target))
        record.update(
            volume_m3=size.volume_m3,
            cell_count=size.cells,
            cell_m=size.cell_m,
            strong=bool(target.value_max >= strong),
            **_peak_and_median(base_grid[mask], depth_cube[mask]),
            supporting_lines=list(_supporting_lines(points, model.line_reach, lattice.cell)),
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
                ranges=_ranges(base_measured, tested_variants(variants_here), VOLUME_RANGES),
                points=points,
                cell=lattice.cell,
                attitude={
                    **{key: value for key, value in shape.items() if key != "normal"},
                    **_plane_spread(shape["normal"], tested_variants(variants_here)),
                    "basis": _attitude_basis(shape),
                    "normal": None
                    if shape["normal"] is None
                    else [float(v) for v in shape["normal"]],
                },
                facts={"peak_index_zyx": [int(v) for v in peaks[index]]},
                # Boolean indexing walks the mask in the order np.nonzero does, the order of
                # ``points`` (``Lattice.centres``).
                depths=depth_cube[mask],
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
    painted, along_axis, elevation_axis, pixel = tg.paint_section(frame, wanted)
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
    masks = tg.section_regions(base_plane, section.threshold_mv_v, min_cells)
    peaks = [_peak(base_plane, mask) for mask in masks]
    ids = [f"{section.line_id}-IP{rank:02d}" for rank in range(1, len(masks) + 1)]
    base_measures = [
        tg.measure_section(mask, painted, along_axis, elevation_axis, pixel, "_v0", None)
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
        regions = [_matched(labels, peak, mask) for peak, mask in zip(peaks, masks, strict=True)]
        entry = {
            "name": variant.name,
            "family": variant.family,
            "level": level,
            **coinciding.get(variant.name, {}),
        }
        for index, mask in enumerate(masks):
            region = regions[index]
            if not region:
                measured_variants[index].append(_absent(entry))
                continue
            measured = tg.measure_section(
                labels == region, painted, along_axis, elevation_axis, pixel, f"_v{number}", None
            )
            compared = _compared(labels, sizes, region, mask, min_cells, centroid)
            measured_variants[index].append(
                {
                    **entry,
                    "present": True,
                    **compared,
                    **_topology(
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
                    "dip_change_deg": _change(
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
                    f"{_DOI_LABEL[section.judged]} <= {section.doi_threshold:g}"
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
            "not_estimable_reason": tg.SECTION_BLIND,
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
                ranges=_ranges(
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
                    "basis": tg.SECTION_BLIND,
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
