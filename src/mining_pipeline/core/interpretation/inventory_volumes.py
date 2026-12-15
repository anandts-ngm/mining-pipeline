"""The 3-D models as the body inventory reads them (:mod:`body_inventory`): a magnetic scope's
scalar and MVI models (:func:`magnetic_models`) and a joint 3-D DC/IP model's chargeability fits
(:func:`ip_volume_models`), each with its depth-of-investigation measures, accepted ensemble
members, physical floor and, for a joint model, the reach of the lines it was fitted to.

A variant reads only the cells the model interprets (:func:`kept_cells`): inside its judged depth of
investigation and depth core, above the sensitivity floor (:func:`sensitivity_admits`) and off
every bound its fit held a cell at. The 2.5-D sections are read by ``inventory_sections``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.interpretation.inventory_sections import ip_doi_fields
from mining_pipeline.core.interpretation.target_table import (
    NO_FLOOR,
    SENSITIVITY_PERCENTILE,
    LevelFloor,
    block_prefix,
    chargeability_level_floor,
    magnetic_level_floor,
    mesh_cells,
)
from mining_pipeline.core.magnetics.model_quality import (
    held_cells,
    magnetic_doi_basis,
    magnetic_model_support,
)
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.sensitivity_doi import (
    ELECTRICAL_DOI_THRESHOLD,
    MAGNETIC_DOI_THRESHOLD,
    model_core,
    sensitivity_floor,
)

__all__ = [
    "BODY_SUPPORTS",
    "DOI_LABELS",
    "SUPPORT_OF_RECORD",
    "BodySupport",
    "VolumeModel",
    "depth_support",
    "held_by_rule",
    "interpretable_cells",
    "ip_volume_models",
    "kept_cells",
    "magnetic_models",
    "sensitivity_admits",
    "supporting_lines",
]

DOI_LABELS = {"reference_pair": "reference-pair DOI", "sensitivity": "sensitivity DOI"}

#: How the body inventory's regular cells stand on a model's support, the ground below the
#: surface and above the depth core's base (audit finding GEO-07, ``body_inventory.SUPPORTS``):
#: ``model_cell``, the method of record, each regular cell taking its model cell's standing, read
#: at the model cell's centre; ``cell_centre``, each regular cell read at its own centre;
#: ``cell_fraction``, each regular cell read where any part of it lies on the support, counting
#: in a body's volume by that part. The two alternatives are a numerical-method change built off
#: by default (the owner's decision of 15 December 2026).
BodySupport = Literal["model_cell", "cell_centre", "cell_fraction"]
BODY_SUPPORTS: tuple[BodySupport, ...] = ("model_cell", "cell_centre", "cell_fraction")
SUPPORT_OF_RECORD: BodySupport = "model_cell"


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
                    f"{DOI_LABELS[judged]}, because the scope declares its reference pair "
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
                doi_threshold=_doi_threshold(record, MAGNETIC_DOI_THRESHOLD),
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
        doi_threshold=threshold if threshold is not None else ELECTRICAL_DOI_THRESHOLD,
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


def supporting_lines(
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


def held_by_rule(model: VolumeModel, field: str) -> dict[str, np.ndarray] | None:
    """The cells of the model field ``field`` its fit held at a bound, by rule, or ``None``
    where the model marks none."""

    if model.held_at_bound is not None:
        rules = model.held_at_bound.get(field)
        return dict(rules) if rules else None
    held = held_cells(model.arrays, field)
    return None if held is None else {"at_bound": held}


def kept_cells(
    model: VolumeModel, field: str, doi: str | None, *, support: BodySupport = SUPPORT_OF_RECORD
) -> np.ndarray:
    """The interpretable cells of one variant, drawn on the model field ``field``: the mask the
    interpreted-body table applies. A cell its fit held at a bound carries the limit's value, not
    the readings', so it is left out where the model marks it (:func:`held_by_rule`), as the model's own
    shells and their percentiles leave it out. ``support`` says how a cell stands on the depth
    core (:func:`depth_support`)."""

    keep = interpretable_cells(model, field, doi, support=support)
    held = held_by_rule(model, field)
    return keep & ~np.logical_or.reduce(list(held.values())) if held else keep


def depth_support(model: VolumeModel, support: BodySupport = SUPPORT_OF_RECORD) -> np.ndarray:
    """The model cells read as lying on the model's support, between the ground and the depth
    core's base: by their centre's depth under the method of record (``model_cell``); where any
    part of their height lies there under ``cell_centre`` and ``cell_fraction``, whose regular
    cells each judge their own place on it (``body_inventory``), so a model cell the ground or
    the core's base cuts gives the regular cells of it that lie on the support and none other."""

    depth = np.asarray(model.depth, dtype=float)
    if support == SUPPORT_OF_RECORD:
        return np.isfinite(depth) & (depth >= 0.0) & (depth <= model.core_depth_m)
    half = np.asarray(model.widths, dtype=float)[:, 2] / 2.0
    return np.isfinite(depth) & (depth + half > 0.0) & (depth - half < model.core_depth_m)


def interpretable_cells(
    model: VolumeModel, field: str, doi: str | None, *, support: BodySupport = SUPPORT_OF_RECORD
) -> np.ndarray:
    """The cells of one variant :func:`kept_cells` reads before the cells held at a bound are left
    out."""

    values = np.asarray(model.arrays[field], dtype=float)
    finite = np.isfinite(model.arrays[model.field])
    keep = finite & np.isfinite(values)
    if (sensitivity := model.arrays.get("sensitivity")) is not None:
        keep &= sensitivity_admits(model, sensitivity, finite)
    if doi is not None:
        index = model.arrays[model.dois[doi]]
        keep &= np.isfinite(index) & (index >= 0) & (index <= model.doi_threshold)
    keep &= depth_support(model, support)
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
