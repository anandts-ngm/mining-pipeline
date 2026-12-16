"""The joint 3-D DC/IP models' members on the drill calculation's voxel grid
(``geophysics.ip.volume_models``), and the files a joint model is read with.

A joint model interpolates between its lines, so each of its accepted members is read only
beside the lines whose chargeability it fitted, under the rules the 2.5-D sections are read by
(``ip_members.ip_section_members``) and those every member reader shares
(:mod:`~mining_pipeline.core.interpretation.geophysical_members`): left out where its run
records it diagnostic only, ranked within each chargeability fit, held to that fit's physical
floor where the specification asks, and bounded by a body test where it cannot see.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
from mining_pipeline.core.interpretation.body_tests import ip_volume_test
from mining_pipeline.core.interpretation.geophysical_members import (
    ChargeableLeast,
    _admissions,
    _bounded_counts,
    _BoundPiece,
    _doi_fields,
    _held,
    _line_options,
    _line_posterior,
    _LineCells,
    _listed,
    _member_doi,
    _section_least,
    _states,
    ip_evidence,
    within_line_ranks,
)
from mining_pipeline.core.interpretation.posterior_weight import posterior_reading
from mining_pipeline.core.interpretation.section_cells import BOUND_RULES, volume_set_aside
from mining_pipeline.core.interpretation.target_model import cell_centres, ground_of_cells
from mining_pipeline.core.interpretation.volume_body_test import VolumeTest
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.contracts import (
    CHARGEABILITY_GROUP_FIELD,
    IP3D_SCOPE,
    chargeability_views,
)
from mining_pipeline.core.ip.iris_binary import REMOTE_M
from mining_pipeline.core.ip.model_support import BOUND_RELATIVE_TOLERANCE, FIT_TARGET_REACHED

__all__ = [
    "VOLUME_DATA",
    "VOLUME_METADATA",
    "VOLUME_MODEL",
    "VOLUME_TRACE_COLUMNS",
    "beside_trace",
    "chargeability_traces",
    "ip_volume_members",
    "volume_model_files",
    "volume_model_patterns",
]

#: A joint 3-D DC/IP model's cell model, the record beside it and the readings it fitted
#: (``core/ip/inversion_3d.py``), which a drill specification's ``geophysics.ip.volume_models``
#: names by the first. The readings' pattern is spelled here rather than imported: the module
#: that defines its suffix loads the inversion as it is imported, which this reader does only
#: inside the functions that need it, and ``core/ip/contracts.py``, where shared names otherwise
#: live, is inside the code digest every IP fit's checkpoint is keyed on, so moving it there
#: would make every IP inversion refit from the start. A test holds it equal. The fields marking
#: the cells each fit held at a bound are ``section_cells``'.
VOLUME_MODEL = f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
VOLUME_METADATA = f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
VOLUME_DATA = "*_Phase11_IP_Inversion_3D_Data_v01.parquet"
#: The columns of a joint model's fitted readings that place its lines: each electrode's
#: chainage and position, the remote flags and whether the chargeability fit used the reading.
VOLUME_TRACE_COLUMNS = (
    "line_id",
    "use_ip",
    "remote_b",
    "remote_n",
    *(f"{axis}_{end}" for end in "abmn" for axis in ("x", "e", "n")),
)


def _volume_pieces(
    test: VolumeTest,
    values: list[np.ndarray],
    supports,
    ranks,
    fits,
    picked,
    cells,
    across,
    active,
    reads: list[np.ndarray],
    leasts: list[dict[int, float]],
) -> list[tuple[_BoundPiece, ...]]:
    """Each member's body bound on a joint model's grid ``cells`` whose values it does not read
    (``reads``, over the model's cells: the cells it sees, or held to its floor those it sees
    that may be a target), one piece per chargeability fit: a cube there is tested against the
    fit whose ground holds it, its contrast measured from the member's median where it sees that
    fit's ground and its threshold turned into that fit's chargeability at the threshold's rank,
    never under the least a target of that fit may have (``leasts``, by fit). ``picked`` gives
    each grid cell's model cell, ``fits`` each model cell's fit and ``test`` each grid cell's
    cube."""

    out = []
    for value, ok, rank, read, least in zip(values, supports, ranks, reads, leasts, strict=True):
        parts = []
        for fit in np.unique(test.fit[test.fit > 0]):
            seen = ok & (fits == fit) & np.isfinite(value)
            open_ = ~read[picked] & (test.fit == fit)
            if active is not None:
                open_ &= np.asarray(active, dtype=bool)[cells]
            if not seen.any() or not open_.any():
                continue
            order = np.argsort(rank[seen], kind="stable")
            parts.append(
                _BoundPiece(
                    cells[open_],
                    float(np.median(value[seen])),
                    test.estimate[open_],
                    test.information[open_],
                    rank[seen][order],
                    value[seen][order],
                    across[open_],
                    least.get(int(fit), -np.inf),
                )
            )
        out.append(tuple(parts))
    return out


def volume_model_patterns(spec: dict[str, Any] | None) -> list[str]:
    """The joint 3-D DC/IP models a specification's ``geophysics.ip`` block lists
    (``volume_models``: paths or patterns of model files, each named :data:`VOLUME_MODEL`),
    none where it lists none."""

    declared = (spec or {}).get("volume_models", [])
    if not isinstance(declared, list) or not all(
        isinstance(pattern, str) and Path(pattern).name == VOLUME_MODEL for pattern in declared
    ):
        raise ValueError(
            "geophysics.ip.volume_models must be a list of paths or patterns of joint 3-D IP "
            f"model files, each named {VOLUME_MODEL}"
        )
    return declared


def volume_model_files(path) -> list[Path]:
    """What a joint 3-D model is read with beside its cell model: its record and the readings
    it fitted, which place its lines."""

    folder = Path(path).parent
    data = sorted(folder.glob(VOLUME_DATA))
    if len(data) != 1:
        raise FileNotFoundError(
            f"{folder}: a joint 3-D IP model is read with its one fitted-readings file "
            f"({VOLUME_DATA}), and {len(data)} are there"
        )
    return [folder / VOLUME_METADATA, data[0]]


def chargeability_traces(readings: pd.DataFrame) -> dict[str, np.ndarray]:
    """Each line's grounded electrodes of the readings the chargeability fit used, as (east,
    north) in chainage order. A line inverted for resistivity only used none and has none."""

    traces = {}
    for line_id, part in readings[readings["use_ip"].astype(bool)].groupby("line_id"):
        points = np.vstack(
            [
                (part if end in "am" else part[~part[f"remote_{end}"].astype(bool)])[
                    [f"x_{end}", f"e_{end}", f"n_{end}"]
                ].to_numpy(float)
                for end in "abmn"
            ]
        )
        points = points[np.abs(points[:, 0]) < REMOTE_M]
        _, first = np.unique(points[:, 0], return_index=True)
        if len(first) >= 2:
            traces[str(line_id)] = points[first, 1:]
    return traces


def beside_trace(points: np.ndarray, trace: np.ndarray, reach: float) -> np.ndarray:
    """Each point's horizontal distance from a line's electrodes where it lies within ``reach``
    of them and between the perpendiculars to the line at its first and last electrode, as a
    section cell lies between them along its line; infinite elsewhere."""

    from shapely import distance
    from shapely import points as shapely_points
    from shapely.geometry import LineString

    across = distance(LineString(trace), shapely_points(points[:, 0], points[:, 1]))
    after_first = (points - trace[0]) @ (trace[1] - trace[0]) >= 0.0
    before_last = (points - trace[-1]) @ (trace[-1] - trace[-2]) <= 0.0
    return np.where(after_first & before_last & (across <= reach), across, np.inf)


def _nearest_trace(points: np.ndarray, traces: dict[str, np.ndarray], reach: float) -> np.ndarray:
    return np.min([beside_trace(points, trace, reach) for trace in traces.values()], axis=0)


def _ranks_within_fits(values, supported, volumes, fits) -> np.ndarray:
    """Each value's rank among the supported values of its own chargeability fit, by volume
    (``geophysical_members.within_line_ranks``): a model whose lines measured chargeability
    over more than one decay window fits each window on its own, and their values are not on one
    scale."""

    out = np.full(len(values), np.nan)
    for fit in np.unique(fits[supported]):
        own = supported & (fits == fit)
        out[own] = within_line_ranks(values, own, volumes)[own]
    return out


def _least_within_fits(
    values, supported, volumes, fits, chargeable: dict[int, ChargeableLeast]
) -> dict[str, Any]:
    """``geophysical_members._section_least`` for each chargeability fit of a joint model, each
    by its own floor and error model (``chargeable``, by fit), over the model's cells."""

    rank = np.full(len(values), np.inf)
    positive = np.zeros(len(values), dtype=bool)
    below = np.zeros(len(values), dtype=bool)
    background: dict[int, float | None] = {}
    least: dict[int, float] = {}
    unrecorded = ChargeableLeast(None, 0.0, 0.0, "the model records no view of this fit")
    for fit in np.unique(fits[supported]).astype(int):
        rule = chargeable.get(int(fit), unrecorded)
        own = supported & (fits == fit)
        found = _section_least(values, own, volumes, rule)
        background[int(fit)] = found["background"]
        if found["least"] is not None:
            least[int(fit)] = found["least"]
        rank[fits == fit] = found["rank"]
        positive |= found["positive"]
        below |= found["below"]
    return {
        "background": background,
        "least": least,
        "rank": rank,
        "positive": positive,
        "below": below,
    }


def _read_volume(
    path: str,
    centres: np.ndarray,
    below: np.ndarray,
    *,
    lateral_limit: float,
    doi_limit: float,
    member_doi: str,
    admissions: dict[str, str],
    posterior: str,
    notes: list[str],
    body_test: dict[str, Any] | None = None,
    active: np.ndarray | None = None,
    cache: BodyTestCache,
    floored: bool = False,
    negatives: str = "value",
    posterior_unknown: str = "doi_only",
) -> tuple[_LineCells | None, dict[str, Any]]:
    """One joint 3-D model on the grid, as its members read beside its lines, and its record;
    where no member of it is used, no corridor and the record of why it is left out.

    A model is left out by ``geophysical_members.ip_evidence``, as a section is: diagnostic only
    (its run records it eligible only where every chargeability fit is) unless ``admissions``
    admits it by its run id. With ``body_test`` every member also bounds the grid cells beside
    its lines it cannot see (within ``active``, where given) by a cube at each
    (:func:`_volume_pieces`)."""

    import pyvista as pv

    metadata_path, data_path = volume_model_files(path)
    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    evidence = ip_evidence(meta, path, admissions)
    notes.extend(evidence.notes)
    if evidence.reason is not None:
        return None, evidence.left_out
    volume_id, state, fit, accepted = evidence.name, evidence.state, evidence.fit, evidence.members
    if accepted and any(status != FIT_TARGET_REACHED for status in fit.values()):
        notes.append(
            f"IP joint model {volume_id}: base fit {fit}; {len(accepted)} accepted members used"
        )
    # A model of more than one chargeability fit cannot carry an ensemble (``inversion_3d``),
    # so a model without one is read as its base model, one member, as a magnetic block
    # without an ensemble is (``None`` stands for it).
    members: list[dict[str, Any] | None] = list(accepted) or [None]
    traces = chargeability_traces(pd.read_parquet(data_path, columns=list(VOLUME_TRACE_COLUMNS)))
    if not traces:
        raise ValueError(f"IP joint model {volume_id}: no line of it has a fitted chargeability")
    mesh = pv.read(path)
    fields = mesh.cell_data
    present = set(fields.keys())
    model_centres = np.asarray(mesh.cell_centers().points, dtype=float)
    sizes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
    volumes = np.abs(np.asarray(sizes.cell_data["Volume"], dtype=float))
    beside = np.isfinite(_nearest_trace(model_centres[:, :2], traces, lateral_limit))
    in_core = (
        np.asarray(fields["in_core"], dtype=float) > 0
        if "in_core" in present
        else np.ones(mesh.n_cells, dtype=bool)
    )
    fits = (
        np.asarray(fields[CHARGEABILITY_GROUP_FIELD], dtype=float)
        if CHARGEABILITY_GROUP_FIELD in present
        else np.ones(mesh.n_cells)
    )
    near = np.flatnonzero(below)
    across = _nearest_trace(centres[near, :2], traces, lateral_limit)
    near, across = near[np.isfinite(across)], across[np.isfinite(across)]
    index = (
        np.asarray(mesh.find_containing_cell(centres[near]), dtype=int).reshape(-1)
        if len(near)
        else np.zeros(0, dtype=int)
    )
    held_by = index >= 0

    def values(name: str) -> np.ndarray:
        return np.asarray(fields[name], dtype=float)

    # Each fit's floor and error model, by the value its ground holds in the fit field.
    chargeable = {
        int(view["chargeability_group"]): ChargeableLeast.of(view)
        for view in chargeability_views(meta)
    }
    ranks, supports, charges, judged_by, unbounded, admitted = [], [], [], set(), [], []
    leasts: list[dict[str, Any]] = []
    unknown: dict[str, list[int]] = {
        "outside_line_footprint": [],
        **{rule: [] for rule, _ in BOUND_RULES},
    }
    for item in members:
        suffix = None if item is None else str(item["member_field_suffix"])
        (ip_column, dc_column), label = _doi_fields(member_doi, suffix, present)
        judged_by.add(label)
        judged = in_core & (values(ip_column) <= doi_limit)
        if dc_column is not None:
            judged &= values(dc_column) <= doi_limit
        aside = volume_set_aside(fields, mesh.n_cells, item)
        if not aside.bounded:
            unbounded.append(suffix or "base model")
        chargeability = values(
            "chargeability_mv_v" if suffix is None else f"chargeability_mv_v_{suffix}"
        )
        # Each count is of cells the DOI admits; a cell outside the footprint and at a bound is
        # counted under both.
        admitted.append(int(judged.sum()))
        unknown["outside_line_footprint"].append(int((judged & ~beside).sum()))
        for rule, count in aside.counts(judged).items():
            unknown[rule].append(count)
        ok = judged & beside & ~aside.cells & np.isfinite(chargeability)
        supports.append(ok)
        charges.append(chargeability)
        ranks.append(_ranks_within_fits(chargeability, ok, volumes, fits))
        leasts.append(_least_within_fits(chargeability, ok, volumes, fits, chargeable))
    pieces: list[tuple[_BoundPiece, ...]] = []
    tested = None
    if body_test:
        tested = ip_volume_test(
            str(path), volume_model_files(path), body_test, centres[near[held_by]], cache
        )
        pieces = _volume_pieces(
            tested,
            charges,
            supports,
            ranks,
            fits,
            index[held_by],
            near[held_by],
            across[held_by],
            active,
            [
                np.zeros(len(ok), dtype=bool)
                if negatives == "detection"
                else least["positive"]
                if floored
                else ok
                for least, ok in zip(leasts, supports, strict=True)
            ],
            [least["least"] if floored else {} for least in leasts],
        )
    unfitted = sorted(str(line) for line in meta.get("resistivity_only_lines") or ())
    notes.append(
        f"IP joint model {volume_id}: "
        + ("read as its base model, its run having made no ensemble; " if not accepted else "")
        + f"cells count only within {lateral_limit:g} m of the electrodes of a line whose "
        f"chargeability it fitted ({', '.join(sorted(traces))}), between that line's first "
        "and last such electrode, and where a member is not held at a resistivity bound or "
        f"the chargeability ceiling. Per member, the DOI admits {_listed(admitted)} model "
        f"cells, of which {_listed(unknown['outside_line_footprint'])} lie outside that "
        f"ground, {_listed(unknown['at_resistivity_bound'])} at a resistivity bound and "
        f"{_listed(unknown['at_chargeability_bound'])} at the chargeability ceiling"
        + (
            f"; it fitted {', '.join(unfitted)} for resistivity alone, so no chargeability is "
            "read beside them"
            if unfitted
            else ""
        )
        + (
            f". Ground its members cannot see is tested for a {tested.record['body_size_m']:g} m "
            "cube against the readings of the chargeability fit whose ground holds it; bounded "
            f"grid cells per member {_listed(_bounded_counts(pieces))}"
            if tested is not None
            else ". No body test is declared: ground its members cannot see stays uncommitted."
        )
    )
    if unbounded:
        notes.append(
            f"IP joint model {volume_id}: {', '.join(unbounded)} record no inversion bounds, so "
            "no cell of theirs is set aside for sitting at one"
        )
    information, posterior_record = _line_posterior(
        fields, supports, posterior, meta, unknown=posterior_unknown
    )
    corridor = _LineCells(
        (volume_id, str(path)),
        near[held_by],
        index[held_by],
        across[held_by],
        ranks,
        supports,
        pieces,
        information,
        *_held(leasts, len(fits), floored),
    )
    record = {
        "volume_id": volume_id,
        "path": str(path),
        "members": len(members),
        "ensemble": bool(accepted),
        "fit": fit,
        **state,
        "member_doi": member_doi,
        "judged_by": sorted(judged_by),
        "base_doi_basis": (meta.get("depth_of_investigation") or {}).get("basis"),
        "chargeability_lines": sorted(traces),
        "resistivity_only_lines": unfitted,
        "bound_relative_tolerance": BOUND_RELATIVE_TOLERANCE,
        "members_without_recorded_bounds": unbounded,
        "doi_admitted_model_cells_per_member": admitted,
        "unknown_model_cells_per_member": unknown,
        "supported_model_cells_per_member": [int(ok.sum()) for ok in supports],
        "physical_floor_applied": floored,
        "chargeability_fits": {
            str(fit): {
                **rule.record(),
                "background_mv_v_per_member": [least["background"].get(fit) for least in leasts],
                "least_target_mv_v_per_member": [least["least"].get(fit) for least in leasts],
            }
            for fit, rule in chargeable.items()
        },
        "model_cell_states_per_member": [
            _states(ok, least["positive"], least["below"])
            for ok, least in zip(supports, leasts, strict=True)
        ],
        "grid_cells_beside_lines": int(held_by.sum()),
        "posterior": posterior_record,
        "body_test_applied": tested is not None,
        **(
            {
                "body_test": {
                    **tested.record,
                    "bounded_grid_cells_per_member": _bounded_counts(pieces),
                }
            }
            if tested is not None
            else {}
        ),
    }
    return corridor, record


def ip_volume_members(
    spec: dict[str, Any],
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    active: np.ndarray | None = None,
    posterior: str = "information",
    cache: BodyTestCache | None = None,
    floored: bool = False,
    negatives: str = "value",
    posterior_unknown: str = "doi_only",
) -> dict[str, Any]:
    """Every member of the joint 3-D DC/IP models ``spec`` lists (``volume_models``), lifted
    onto the grid beside their lines only, under the rules ``ip_members.ip_section_members``
    reads a section by.

    A joint model interpolates between its lines, and no reading measured the ground there, so a
    grid cell takes the model cell it lies in only within ``lateral_support_m`` of the
    electrodes of a line whose chargeability the model fitted, between the perpendiculars at
    that line's first and last such electrode. A line the model fitted for resistivity alone has
    no such electrode, and the model leaves chargeability blank under it, so it gives none. The
    model cell supports or opposes only inside the model's core, where the DOI that ``member_doi``
    names admits it (a model without an ensemble read as its base model, by the DOI its run
    judged it by) and where the member is not held at a resistivity bound or the chargeability
    ceiling. Chargeability is ranked among the model's cells left, by volume, within each of its
    chargeability fits (:func:`_ranks_within_fits`). Where two models' ground overlaps, a cell
    is read from the model with the line nearest it that sees it
    (``geophysical_members._line_options``). The
    base fit's chargeability posterior weighs every member where ``posterior`` reads it, as for
    the sections. With a ``body_test`` block every member also bounds the grid cells beside its
    lines it cannot see (within ``active``, where given): a cube ``body_test.body_size_m`` on a
    side centred on each, tested against the readings of the chargeability fit whose ground
    holds it (:mod:`~mining_pipeline.core.interpretation.volume_body_test`). A model its run
    records as diagnostic only is left out, as a section is, unless ``admit_diagnostic`` admits
    it by its run id; every model left out is listed under ``left_out`` with why. ``cache`` keeps
    the body tests as for the sections.
    """

    import glob

    posterior_reading({"posterior": posterior})
    cache = BodyTestCache() if cache is None else cache
    centres = cell_centres(grid)
    below = centres[:, 2] < ground_of_cells(grid, ground)
    corridors, records, left_out = [], [], []
    for pattern in volume_model_patterns(spec):
        for path in sorted(glob.glob(str(resolve(pattern)))):
            corridor, record = _read_volume(
                path,
                centres,
                below,
                lateral_limit=float(spec["lateral_support_m"]),
                doi_limit=float(spec["doi_threshold"]),
                member_doi=_member_doi(spec),
                admissions=_admissions(spec.get("admit_diagnostic")),
                posterior=posterior,
                notes=notes,
                body_test=spec.get("body_test"),
                active=active,
                cache=cache,
                floored=floored,
                negatives=negatives,
                posterior_unknown=posterior_unknown,
            )
            if corridor is None:
                left_out.append(record)
            else:
                corridors.append(corridor)
                records.append(record)
    return {
        "members": _line_options(
            corridors, grid.count, label="ip-volume-option", negatives=negatives
        ),
        "volumes": records,
        "left_out": left_out,
    }
