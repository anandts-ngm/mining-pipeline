"""The inventory of interpreted geophysical bodies, each with its geometry stated as a range.

A body is drawn exactly as the interpreted-body table draws it (:mod:`target_table`): a
3-D model is masked to the ground the data constrain (its own judged depth of investigation,
the 25th-percentile sensitivity floor and the depth core), painted on a 25 m lattice and cut at
the 90th percentile of what is left, or at the model's floor where that is higher
(``target_table.LevelFloor``); a 2.5-D section zone is the line's chargeable cells at its
recorded chargeable threshold, within the line's judged chargeability depth of investigation.
That base body keeps its identifier.

No single cut is the body, so every body is redrawn in variants that each change one choice:

* ``cutoff``: the level moved to the 80th and 95th percentiles (sections: the threshold times
  0.8 and 1.2), the bracket the interpreted-body table already reports;
* ``doi``: the other depth-of-investigation measure where the model carries both, the
  reference pair and the sensitivity DOI, at the base level;
* ``member``: each accepted member of the inversion's sensitivity ensemble at its own 90th
  percentile (sections: its own chargeable-zone threshold), judged by the base model's judged
  DOI so that the family shows the inversion settings and nothing else.

The same body in a variant is the connected region holding the base body's peak cell, or failing
that the region overlapping most of it. A body no variant region meets is absent there, and the
share of variants it is present in is its persistence; one shared cell makes it present, so each
variant also records the share of the body's cells it keeps. Each geometric quantity is reported as
its base value with the lowest and highest value over the variants it is present in, and the
span of each family separately, so a reader sees which choice moves it.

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

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.interpretation.target_table import (
    BRACKET_PERCENTILES,
    CELL_M,
    LEVEL_PERCENTILE,
    MIN_BODY_CELLS,
    MIN_SECTION_AREA_M2,
    NO_FLOOR,
    SENSITIVITY_PERCENTILE,
    LevelFloor,
    block_prefix,
    magnetic_level_floor,
    mesh_cells,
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
    "SectionModel",
    "VolumeModel",
    "bodies_in_regions",
    "ip_volume_models",
    "json_safe",
    "magnetic_models",
    "open_base_fraction",
    "persistence",
    "plan_footprint",
    "plan_trace",
    "section_doi",
    "section_inventory",
    "section_model",
    "volume_inventory",
]

#: The magnetisation strength a body must reach to count as strong. Judgement: the tighter of
#: the two percentile shells the magnetic campaign draws (``bodies.BODY_LEVELS``), never below
#: the body level its floor sets.
STRONG_PERCENTILE = 97.0
#: Section zones are cut at the line's chargeable threshold. Judgement: the bracket moves it by
#: a fifth either way, as the interpreted-body table does, because the zone's edge is a choice.
SECTION_BRACKET_FACTORS = (0.8, 1.2)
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
    "body's cells that region holds, so a body can be present with little of it left"
)
#: Geometry carried as a range for a 3-D body. The volume is measured to judge separability
#: across the cutoffs but never exported, so no figure in the inventory reads as a resource.
VOLUME_RANGES = (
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
NO_RESOURCE_STATEMENT = (
    "Geometry of an inversion body only: no tonnage, grade or resource is derived from it, and "
    "its model volume is withheld so that none can be."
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
    drawn below ``level_floor``.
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

    @property
    def key(self) -> str:
        return f"{self.scope}:{self.tag}"


@dataclass
class SectionModel:
    """One 2.5-D DC/IP line: its cells, chargeable threshold and depth-of-investigation fields."""

    line_id: str
    path: Path
    metadata: dict
    cells: Any
    threshold_mv_v: float
    chargeable_min_mv_v: float
    dois: dict[str, str]
    judged: str | None
    doi_threshold: float
    members: tuple[str, ...]
    support: ModelSupport
    electrode_spacing_m: float
    resistivity_split_ohm_m: float | None
    doi_notes: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"IP2D:{self.line_id}"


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
    ground the record describes. ``rows`` (sections only) are the indices of the line's model
    cells the zone covers and ``along`` the chainage of each point, one per painted cell.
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


def _ip_doi_fields(basis: str | None, fields) -> tuple[dict[str, str], str | None]:
    """The chargeability DOI measures among a DC/IP model's ``fields`` (a volume's arrays or a
    section's columns) and the one it is judged by, from the ``basis`` its record names."""

    dois: dict[str, str] = {}
    judged_field = "doi_ip_index" if "doi_ip_index" in fields else "doi_index"
    if basis == "reference_pair" and judged_field in fields:
        dois["reference_pair"] = judged_field
    if "sensitivity_doi_ip_index" in fields:
        dois["sensitivity"] = "sensitivity_doi_ip_index"
    elif basis == "sensitivity" and judged_field in fields:
        dois["sensitivity"] = judged_field
    return dois, "reference_pair" if "reference_pair" in dois else next(iter(dois), None)


def _ip_volume_model(path: Path, metadata: Mapping, centres, widths, arrays, number: int):
    """One chargeability fit of a joint 3-D model, read from the view of its own record."""

    from mining_pipeline.core.ip.model_support import (
        electrical_model_support,
        ip_doi_basis,
        recorded_doi_threshold,
    )

    dois, judged = _ip_doi_fields(ip_doi_basis(metadata), arrays)
    threshold = recorded_doi_threshold(metadata)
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
        members=tuple(
            sorted(name for name in arrays if name.startswith("chargeability_mv_v_member_"))
        ),
        support=electrical_model_support(metadata),
        depth_caveat=tg.ELECTRICAL_DEPTH_CAVEAT,
        in_core=arrays.get("in_core"),
        acquisition_ids=tuple(f"IP:{line}" for line in lines),
    )


def section_model(path: Path) -> SectionModel:
    """One 2.5-D line from its model table and the metadata written beside it."""

    import pandas as pd

    from mining_pipeline.core.ip.model_support import (
        electrical_model_support,
        ip_doi_basis,
        recorded_doi_threshold,
    )

    path = Path(path)
    cells = pd.read_parquet(path).reset_index(drop=True)
    metadata = json.loads(
        Path(str(path).replace("_Model_v01.parquet", "_Metadata_v01.json")).read_text("utf-8")
    )
    line_id = str(metadata.get("line_id") or cells["line_id"].iloc[0])
    if "in_core" in cells:
        cells = cells[cells["in_core"].eq(True)].reset_index(drop=True)
    dois, judged = _ip_doi_fields(ip_doi_basis(metadata), cells)
    settings = metadata.get("settings") or {}
    classes = metadata.get("class_section") or {}
    threshold = (metadata.get("chargeable_zones") or {}).get("threshold_mv_v")
    if threshold is None:
        threshold = classes.get("chargeable_threshold_mv_v")
    if threshold is None:
        raise ValueError(f"{line_id}: the section records no chargeable threshold")
    members = tuple(
        str(item["member_field_suffix"])
        for item in (metadata.get("sensitivity_ensemble") or {}).get("members", [])
        if item.get("accepted")
        and item.get("member_field_suffix")
        and f"chargeability_mv_v_{item['member_field_suffix']}" in cells
    )
    held = recorded_doi_threshold(metadata)
    return SectionModel(
        line_id=line_id,
        path=path,
        metadata=metadata,
        cells=cells,
        threshold_mv_v=float(threshold),
        chargeable_min_mv_v=float(settings.get("chargeable_min_mv_v", 0.0)),
        dois=dois,
        judged=judged,
        doi_threshold=held if held is not None else 0.4,
        members=members,
        support=electrical_model_support(metadata),
        electrode_spacing_m=float(metadata.get("electrode_spacing_m") or float("nan")),
        resistivity_split_ohm_m=classes.get("resistivity_split_ohm_m"),
    )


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


def _keep(model: VolumeModel, field: str, doi: str | None) -> np.ndarray:
    """The interpretable cells of one variant, drawn on the model field ``field``: the mask the
    interpreted-body table applies. A cell its fit held at a bound carries the limit's value, not
    the readings', so it is left out where the model marks it (``model_quality.held_cells``), as
    the model's own shells and their percentiles leave it out."""

    values = np.asarray(model.arrays[field], dtype=float)
    finite = np.isfinite(model.arrays[model.field])
    keep = finite & np.isfinite(values)
    if (sensitivity := model.arrays.get("sensitivity")) is not None:
        core = finite & model_core(model.in_core, model.depth, model.core_depth_m)
        volumes = np.prod(model.widths, axis=1)
        keep &= sensitivity >= sensitivity_floor(sensitivity, volumes, SENSITIVITY_PERCENTILE, core)
    if doi is not None:
        index = model.arrays[model.dois[doi]]
        keep &= np.isfinite(index) & (index >= 0) & (index <= model.doi_threshold)
    keep &= np.isfinite(model.depth) & (model.depth >= 0.0) & (model.depth <= model.core_depth_m)
    if model.in_core is not None:
        keep &= np.isfinite(model.in_core) & (model.in_core == 1)
    held = held_cells(model.arrays, field)
    return keep & ~held if held is not None else keep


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


def _kept(region: np.ndarray, base_mask: np.ndarray) -> float:
    """The share of a base body's cells that a variant's region holds."""

    return float(np.count_nonzero(region & base_mask) / np.count_nonzero(base_mask))


def persistence(body: InventoryBody) -> float | None:
    """The share of a body's variants it is present in, ``None`` where it has no variant."""

    if not body.variants:
        return None
    return sum(1 for variant in body.variants if variant.get("present")) / len(body.variants)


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


def _attitude(
    measured: Mapping[str, Any], points: np.ndarray, cell: float, open_fraction: float
) -> dict[str, Any]:
    """Shape, plane and true thickness of one measured body.

    Tabular, rod-like and blob-like follow :meth:`Orientation.shape_class`; only a tabular body
    has a plane, so only it gets a dip and a true thickness. A body open at depth, whose base
    over at least half its columns is where the interpretable ground ends, was cut there by
    the mask. Where its plane dips under 45 degrees that cut runs across its thickness, so the
    plane and the thickness would describe the depth of investigation rather than the body;
    such a body is ``open`` and gets neither. A steeper plane is cut along its down-dip end,
    which leaves its attitude and thickness standing.
    """

    orientation = measured["orientation"]
    shape_class = orientation.shape_class
    tabular = shape_class.startswith("tabular")
    open_at_depth = bool(open_fraction >= OPEN_BASE_SHARE)
    resolved = tabular and (not open_at_depth or orientation.dip_deg >= OPEN_PLANE_MIN_DIP_DEG)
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
        normal = _upward_normal(orientation.dip_deg, orientation.dip_azimuth_deg)
        record.update(
            strike_deg=orientation.strike_deg,
            dip_deg=orientation.dip_deg,
            dip_azimuth_deg=orientation.dip_azimuth_deg,
            true_thickness_m=tg.mean_thickness_across(points, normal, cell),
            normal=normal,
        )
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
    """Base, low and high of each quantity over the variants the body is present in."""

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
    held = held_cells(model.arrays, model.field)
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
        "cells_held_at_bound": int(held.sum()) if held is not None else None,
        "variants": [],
        "variant_presence": PRESENCE_BASIS,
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
    # No level is drawn below the model's floor: the body level, the strong level (so strong
    # ground is never weaker than a body) and every cutoff and member level alike.
    floor = model.level_floor
    level = floor.level(population, LEVEL_PERCENTILE)
    strong = floor.level(population, STRONG_PERCENTILE)
    result.level, result.strong_level = level, strong
    facts.update(
        level=level,
        strong_level=strong,
        **floor.facts(population),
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
    measured_variants: list[list[dict[str, Any]]] = [[] for _ in masks]
    for variant in _volume_variants(model) if variants else ():
        values = np.asarray(model.arrays[variant.field], dtype=float)
        if variant.family == "cutoff":
            grid = base_grid
            variant_level = floor.level(population, float(variant.percentile or 90.0))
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
        entry = {"name": variant.name, "family": variant.family, "level": variant_level}
        facts["variants"].append({**entry, "doi": variant.doi})
        labels = tg.label_regions(grid, variant_level)[0]
        peak_labels = [int(labels[peak]) for peak in peaks]
        for index, mask in enumerate(masks):
            region = _matched(labels, peaks[index], mask)
            if not region:
                absent = {**entry, "present": False, "base_cells_kept_share": 0.0}
                measured_variants[index].append(absent)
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
            attitude = _attitude(
                measured,
                lattice.centres(region_mask),
                lattice.cell,
                open_base_fraction(region_mask, grid),
            )
            measured_variants[index].append(
                {
                    **entry,
                    "present": True,
                    "base_cells_kept_share": _kept(region_mask, mask),
                    "merged_with": sum(
                        1
                        for other, label in enumerate(peak_labels)
                        if other != index and label == region
                    ),
                    **{name: measured[name] for name in _VOLUME_MEASURES},
                    "plan_area_m2": _plan_area(region_mask, lattice.cell),
                    "true_thickness_m": attitude["true_thickness_m"],
                    "dip_deg": attitude["dip_deg"],
                    "shape": attitude["shape"],
                    "shape_class": attitude["shape_class"],
                    "base_open_fraction": attitude["base_open_fraction"],
                    "normal": attitude["normal"],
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
            **tg.threshold_extent_record(spans),
            **model.support.fields(),
        )
        points = lattice.centres(mask)
        attitude = _attitude(
            {"orientation": target.orientation},
            points,
            lattice.cell,
            open_base_fraction(mask, base_grid),
        )
        base_measured = {
            **{name: getattr(target, name) for name in _VOLUME_MEASURES},
            "plan_area_m2": _plan_area(mask, lattice.cell),
            "true_thickness_m": attitude["true_thickness_m"],
            "dip_deg": attitude["dip_deg"],
        }
        record = _exportable(target_row(target))
        record.update(
            strong=bool(target.value_max >= strong),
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
                variants=[_without_volume(item) for item in variants_here],
                ranges=_ranges(base_measured, variants_here, VOLUME_RANGES),
                points=points,
                cell=lattice.cell,
                attitude={
                    **{key: value for key, value in attitude.items() if key != "normal"},
                    **_plane_spread(attitude["normal"], variants_here),
                    "basis": _attitude_basis(attitude),
                    "normal": None
                    if attitude["normal"] is None
                    else [float(v) for v in attitude["normal"]],
                },
                facts={"peak_index_zyx": [int(v) for v in peaks[index]]},
            )
        )
    return result


#: What :func:`target_geometry.measure_body` gives that a variant keeps. The volume is kept
#: only to judge separability across the cutoffs and is dropped before anything is written.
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
#: Record fields that would let a reader rebuild a model volume, and so are never exported.
_WITHHELD = ("volume_m3", "cross_section_area_m2", "cell_count", "bands", "band_basis")


def _exportable(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.items()
        if not any(key == name or key.startswith(f"{name}_") for name in _WITHHELD)
    }


def _without_volume(item: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if key not in _WITHHELD}


def _peak(grid: np.ndarray, mask: np.ndarray) -> tuple[int, ...]:
    flat = int(np.nanargmax(np.where(mask, grid, -np.inf)))
    return tuple(int(v) for v in np.unravel_index(flat, grid.shape))


def _fraction(cube: np.ndarray, mask: np.ndarray, threshold: float) -> float | None:
    value = doi_supported_fraction(cube[mask], threshold)
    return value if math.isfinite(value) else None


# --------------------------------------------------------------------------- 2.5-D sections


def section_doi(section: SectionModel, basis: str | None) -> np.ndarray:
    """Cells of the line within one of its chargeability DOI measures (all without one)."""

    cells = section.cells
    if basis is None:
        return np.ones(len(cells), dtype=bool)
    index = cells[section.dois[basis]].to_numpy(float)
    return np.isfinite(index) & (index >= 0) & (index <= section.doi_threshold)


def _section_variants(section: SectionModel) -> list[tuple[_Variant, np.ndarray, float]]:
    from mining_pipeline.core.ip.section_products import chargeable_level

    charge = section.cells["chargeability_mv_v"].to_numpy(float)
    judged = section_doi(section, section.judged)
    base = np.where(judged, charge, np.nan)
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
            section.threshold_mv_v * factor,
        )
        for factor in SECTION_BRACKET_FACTORS
    ]
    found += [
        (
            _Variant(f"doi {basis}", "doi", "chargeability_mv_v", basis),
            np.where(section_doi(section, basis), charge, np.nan),
            section.threshold_mv_v,
        )
        for basis in section.dois
        if basis != section.judged
    ]
    areas = section.cells["cell_m"].to_numpy(float) ** 2
    for suffix in section.members:
        values = section.cells[f"chargeability_mv_v_{suffix}"].to_numpy(float)
        # A member's own chargeable-zone threshold: the line's floor, or the P90 by area of the
        # member's cells inside the judged DOI.
        own = chargeable_level(values[judged], areas[judged], section.chargeable_min_mv_v)
        found.append(
            (
                _Variant(
                    f"member {suffix.rsplit('_', 1)[-1]}",
                    "member",
                    f"chargeability_mv_v_{suffix}",
                    section.judged,
                ),
                np.where(judged, values, np.nan),
                own,
            )
        )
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
        "variants": [
            {"name": variant.name, "family": variant.family, "level": level, "doi": variant.doi}
            for variant, _values, level in variants
        ],
        "variant_presence": PRESENCE_BASIS,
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
    measured_variants: list[list[dict[str, Any]]] = [[] for _ in masks]
    for number, (variant, _values, level) in enumerate(variants):
        if variant.family == "base":
            continue
        labels = tg.label_regions(painted[f"_v{number}"], level)[0]
        peak_labels = [int(labels[peak]) for peak in peaks]
        for index, mask in enumerate(masks):
            region = _matched(labels, peaks[index], mask)
            entry = {"name": variant.name, "family": variant.family, "level": level}
            if not region:
                absent = {**entry, "present": False, "base_cells_kept_share": 0.0}
                measured_variants[index].append(absent)
                continue
            measured = tg.measure_section(
                labels == region, painted, along_axis, elevation_axis, pixel, f"_v{number}", None
            )
            measured_variants[index].append(
                {
                    **entry,
                    "present": True,
                    "base_cells_kept_share": _kept(labels == region, mask),
                    "merged_with": sum(
                        1
                        for other, label in enumerate(peak_labels)
                        if other != index and label == region
                    ),
                    **{name: measured[name] for name in SECTION_RANGES},
                    "base_open_fraction": open_base_fraction(
                        labels == region, painted[f"_v{number}"]
                    ),
                }
            )
    for rank, mask in enumerate(masks, start=1):
        measured = tg.measure_section(mask, painted, along_axis, elevation_axis, pixel, "_v0", None)
        open_fraction = open_base_fraction(mask, base_plane)
        body_id = f"{section.line_id}-IP{rank:02d}"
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
                + "; bracketed at 0.8 and 1.2 times"
            ),
            **_exportable(
                {
                    key: value
                    for key, value in measured.items()
                    if isinstance(value, int | float | str)
                }
            ),
            "resistivity_median_ohm_m": float(np.median(resistivity)) if resistivity.size else None,
            "depth_caveat": tg.ELECTRICAL_DEPTH_CAVEAT,
            "not_estimable": "length_m, strike_deg, dip_deg, true_thickness_m",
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
                ranges=_ranges(measured, measured_variants[rank - 1], SECTION_RANGES),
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


def json_safe(value: Any) -> Any:
    """A JSON-safe copy: arrays become lists and non-finite numbers ``None``."""

    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [json_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        return json_safe(value.tolist())
    if isinstance(value, np.integer | np.bool_):
        return value.item()
    if isinstance(value, float | np.floating):
        return float(value) if math.isfinite(float(value)) else None
    return value


def plan_footprint(points: np.ndarray, cell: float):
    """The cell-edge outline, in plan, of the columns a 3-D body occupies."""

    from affine import Affine
    from rasterio.features import shapes
    from shapely.geometry import MultiPolygon, shape
    from shapely.ops import unary_union

    columns = np.unique(np.floor(np.asarray(points)[:, :2] / cell).astype(np.int64), axis=0)
    low = columns.min(axis=0)
    size = columns.max(axis=0) - low + 1
    raster = np.zeros((int(size[1]), int(size[0])), dtype=np.uint8)
    raster[columns[:, 1] - low[1], columns[:, 0] - low[0]] = 1
    transform = Affine(cell, 0.0, low[0] * cell, 0.0, cell, low[1] * cell)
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


REGION_BODY_COLUMNS = (
    "region_id",
    "body_id",
    "kind",
    "shared_cells",
    "body_share_in_region",
    "region_share_in_body",
    "gap_m",
    "top_hypothesis",
    "hypothesis_summary",
    "relation",
    "rock_class_dominant",
    "shape",
    "dip_deg",
    "decision_use",
)
_SUMMARY_COLUMNS = REGION_BODY_COLUMNS[7:]


def bodies_in_regions(cells, regions: Mapping[str, np.ndarray], grid, *, reach_m: float = 0.0):
    """The inventory bodies inside, or within ``reach_m`` of, each drill-target region.

    ``cells`` are the inventory's body cell centres (``body_id``, ``kind``, ``easting``,
    ``northing``, ``elevation_m``) with each body's summary in ``cells.attrs["bodies"]``;
    ``regions`` map a region id to its flat cell indices on ``grid``. A body cell is shared
    where it falls in one of the region's cells. The table relates a drill target to the bodies
    it meets; it adds no evidence to the target.
    """

    import pandas as pd
    from scipy.spatial import KDTree

    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    summary = cells.attrs.get("bodies", {})
    axes = np.meshgrid(*grid.centres(), indexing="ij")
    centres = np.column_stack([axis.ravel() for axis in axes])
    groups = {
        str(body): block[["easting", "northing", "elevation_m"]].to_numpy(float)
        for body, block in cells.groupby("body_id")
    }
    kinds = {str(key): value for key, value in cells.groupby("body_id")["kind"].first().items()}
    rows = []
    for region_id, region_cells in regions.items():
        region_cells = np.asarray(region_cells, dtype=np.int64)
        if not len(region_cells):
            continue
        tree = KDTree(centres[region_cells])
        for body_id, points in groups.items():
            flat = grid_cell_index(grid, points)
            inside = np.isin(flat, region_cells)
            gap = 0.0
            if not inside.any():
                distance, _index = tree.query(points, k=1, distance_upper_bound=reach_m + grid.cell)
                nearest = float(np.min(distance))
                if not math.isfinite(nearest):
                    continue
                gap = max(0.0, nearest - grid.cell / 2.0)
                if gap > reach_m:
                    continue
            facts = summary.get(body_id, {})
            rows.append(
                {
                    "region_id": region_id,
                    "body_id": body_id,
                    "kind": kinds.get(body_id),
                    "shared_cells": int(inside.sum()),
                    "body_share_in_region": float(inside.sum() / len(points)),
                    "region_share_in_body": float(len(np.unique(flat[inside])) / len(region_cells)),
                    "gap_m": gap,
                    **{key: facts.get(key) for key in _SUMMARY_COLUMNS},
                }
            )
    return pd.DataFrame(rows, columns=list(REGION_BODY_COLUMNS))
