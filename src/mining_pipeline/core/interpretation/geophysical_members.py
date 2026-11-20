"""Accepted geophysical ensemble members resampled onto the common voxel grid.

Each member keeps where it may be trusted: a 2.5-D section only beside its own line, between
its first and last electrode, above its depth of investigation and where the member is not held
at a limit its inversion was given by choice; a joint 3-D DC/IP model under the same rules,
beside the lines whose chargeability it fitted (``geophysics.ip.volume_models``); a magnetic model
only inside its core, its depth-of-investigation threshold and its sensitivity floor. Ground no
member can see stays unsupported. Members never
ran a reference-model pair of their own, so where a run wrote sensitivity DOIs a member is
judged against its sensitivity DOI, unless the specification declares that IP members take
the base model's judged DOI instead (``geophysics.ip.member_doi``). A section or joint model its
run records as diagnostic only is no decision evidence and is left out, unless the specification
admits it with a basis (``geophysics.ip.admit_diagnostic``); :func:`ip_evidence` holds that rule
for every reader of IP models.

Where the specification declares a ``body_test`` for a method, ground a member cannot see still
carries what the readings say against a target body there: each member gets a
:class:`~mining_pipeline.core.interpretation.body_detection.BodyBound` over those cells
(:mod:`~mining_pipeline.core.interpretation.body_detection`).

Where a model holds its linearised posterior and the specification reads it
(``geophysics.posterior``), each member also carries the readings' information in every cell,
which weighs the cells it supports (:mod:`~mining_pipeline.core.interpretation.posterior_weight`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.body_detection import BodyBound
from mining_pipeline.core.interpretation.posterior_weight import (
    IGNORED,
    NO_FIELD,
    cell_information,
    information_record,
    not_read,
    posterior_reading,
)
from mining_pipeline.core.interpretation.section_cells import (
    BOUND_RULES,
    CHARGEABILITY_AT_BOUND,
    RESISTIVITY_AT_BOUND,
    RULES,
    read_electrode_span,
    set_aside,
    volume_set_aside,
)
from mining_pipeline.core.interpretation.target_sources import GridMember
from mining_pipeline.core.interpretation.volume_body_test import VolumeTest, volume_test
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.contracts import (
    CHARGEABILITY_GROUP_FIELD,
    IP3D_SCOPE,
    chargeability_views,
)
from mining_pipeline.core.ip.iris_binary import REMOTE_M
from mining_pipeline.core.ip.model_support import (
    BOUND_RELATIVE_TOLERANCE,
    FIT_TARGET_REACHED,
    member_bounds,
)
from mining_pipeline.core.ip.results import POSTERIOR_RATIO_CHARGEABILITY
from mining_pipeline.core.model_support import ModelSupport

__all__ = [
    "CHARGEABILITY_AT_BOUND",
    "MEMBER_DOI_CHOICES",
    "RESISTIVITY_AT_BOUND",
    "VOLUME_MODEL",
    "IPEvidence",
    "cell_centres",
    "ground_of_cells",
    "ip_evidence",
    "ip_members",
    "ip_section_members",
    "ip_volume_members",
    "magnetic_members",
    "reading_shares",
    "volume_model_files",
    "volume_model_patterns",
    "within_line_ranks",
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

#: Which depth of investigation judges an IP section member: its own sensitivity DOI
#: (``member_sensitivity``, the default), or the DOI the run judged the base model by, the
#: reference pair where usable, either for chargeability and conductivity both
#: (``base_judged``) or for chargeability alone (``base_judged_ip``). A member contributes only
#: its chargeability, and the conductivity pair can call ground unconstrained that the
#: chargeability pair resolves, so a study may judge chargeability by its own DOI. The choices
#: can disagree widely on one line, and the sensitivity DOI's IP calibration is weak (kappa
#: 0.34), so a study declares which it trusts and tests the others as sensitivity variants.
MEMBER_DOI_CHOICES = ("member_sensitivity", "base_judged", "base_judged_ip")


def cell_centres(grid: VoxelGrid) -> np.ndarray:
    """(cells, 3) cell-centre coordinates in the grid's flat order."""

    return np.column_stack([axis.ravel() for axis in np.meshgrid(*grid.centres(), indexing="ij")])


def ground_of_cells(grid: VoxelGrid, ground: np.ndarray) -> np.ndarray:
    """(cells,) the ground elevation of each cell's column."""

    return np.repeat(np.asarray(ground).reshape(-1, 1), grid.shape[2], axis=1).ravel()


def within_line_ranks(values, supported, area):
    """Each value's rank among the supported values of its own line, in (0, 1].

    A cell's rank is the share of the supported section ``area`` whose values are at or below
    its own, so cells of equal value share a rank. A section's cells grow with depth and away
    from the electrodes, and each line's mesh mixes the sizes differently. Ranked by cell
    count, the many small cells near the surface would crowd the ranks, and the ground above
    one percentile would be a different share of the section on every line.
    """

    out = np.full(len(values), np.nan)
    ok = supported & np.isfinite(values)
    if ok.any():
        chosen, weight = values[ok], np.asarray(area, dtype=float)[ok]
        if not (weight > 0).all():
            raise ValueError("every supported section cell needs a positive area to be ranked by")
        order = np.argsort(chosen, kind="stable")
        below = np.cumsum(weight[order])
        last_equal = np.searchsorted(chosen[order], chosen, side="right") - 1
        out[ok] = below[last_equal] / below[-1]
    return out


def _listed(counts: list[int]) -> str:
    return "/".join(str(count) for count in counts)


def _admissions(declared: Any) -> dict[str, str]:
    """The diagnostic sections and joint models a specification reads as decision evidence all
    the same (``geophysics.ip.admit_diagnostic``: each section's line id or joint model's run id,
    with the basis for admitting it), none by default."""

    declared = {} if declared is None else declared
    if not isinstance(declared, dict) or not all(
        isinstance(name, str) and isinstance(basis, str) and basis.strip()
        for name, basis in declared.items()
    ):
        raise ValueError(
            "geophysics.ip.admit_diagnostic maps each admitted section's line id or joint model's "
            "run id to the basis for admitting it"
        )
    return declared


@dataclass(frozen=True)
class IPEvidence:
    """Whether a 2.5-D section or joint 3-D model is decision evidence (:func:`ip_evidence`).

    ``name`` is the section's line id or the joint model's run id, by which ``admit_diagnostic``
    admits it; ``state`` its decision state as its run recorded it, with ``admitted_diagnostic``
    where the specification admits it while diagnostic only; ``fit`` each base fit's status;
    ``reason`` why it is left out, ``None`` where it is read; ``members`` its ensemble's
    accepted members; ``notes`` what the drill calculation's run notes say of it.
    """

    name: str
    path: str
    joint: bool
    state: dict[str, Any]
    fit: dict[str, Any]
    reason: str | None
    members: tuple[dict[str, Any], ...]
    notes: tuple[str, ...]

    @property
    def left_out(self) -> dict[str, Any]:
        """The record every reader lists a model it leaves out by."""

        key = "volume_id" if self.joint else "line_id"
        return {key: self.name, "path": self.path, **self.state, "reason": self.reason}


def ip_evidence(
    meta: dict[str, Any], path, admit_diagnostic: Any = None, *, line_id: str | None = None
) -> IPEvidence:
    """Whether the 2.5-D section or joint 3-D model at ``path`` is read as decision evidence,
    from its run's record ``meta``: the one rule by which the drill calculation, the drill design
    package and the model check decide which IP models they read.

    A section is named by its ``line_id``; a model given none is a joint model, named by its run
    id. ``admit_diagnostic`` is the specification's admissions (``geophysics.ip.admit_diagnostic``:
    each admitted section's line id or joint model's run id, with the basis for admitting it).
    The model is left out, with ``reason``:

    - ``diagnostic only`` where its run records it so (``model_support.decision_use``; a record
      without a complete decision state is diagnostic only, as ``ModelSupport.from_fields`` reads
      every recorded state) and the specification does not admit it;
    - ``no accepted member`` where its sensitivity ensemble kept no member;
    - ``base fit missed and no ensemble`` where a joint model without an ensemble missed a fit's
      target. A section's run records a missed base fit as diagnostic only itself, while a joint
      model of several chargeability fits can carry no ensemble and is otherwise read as its
      base model.

    A section whose run made no ensemble at all is read here; the drill calculation refuses a
    specification that lists one before it asks.
    """

    admissions = _admissions(admit_diagnostic)
    joint = line_id is None
    name = _volume_id(Path(path)) if joint else str(line_id)
    label = f"IP joint model {name}" if joint else f"IP {name}"
    support = ModelSupport.from_fields(meta.get("model_support") or {})
    state = {"decision_use": support.decision_use, "decision_basis": support.decision_basis}
    if not support.eligible and name in admissions:
        state["admitted_diagnostic"] = admissions[name]
    fit = {"dc": (meta.get("dc") or {}).get("status")}
    if joint:
        for view in chargeability_views(meta):
            fit[str(view["chargeability_scope"])] = (view.get("ip") or {}).get("status")
    else:
        fit["ip"] = (meta.get("ip") or {}).get("status")
    ensemble = meta.get("sensitivity_ensemble") or {}
    members = tuple(
        item
        for item in ensemble.get("members", [])
        if item.get("accepted") and item.get("member_field_suffix")
    )
    recorded = f"{label}: its run records it as {support.decision_use} ({support.decision_basis})"
    notes, reason = [], None
    if "admitted_diagnostic" in state:
        notes.append(
            f"{recorded}; read as decision evidence because the specification admits it: "
            f"{state['admitted_diagnostic']}"
        )
    elif not support.eligible:
        notes.append(
            f"{recorded}, so it is not decision evidence and is left out; "
            "geophysics.ip.admit_diagnostic admits it with a basis"
        )
        reason = "diagnostic only"
    missed = any(status != FIT_TARGET_REACHED for status in fit.values())
    if reason is None and ensemble and not members:
        notes.append(f"{label}: no ensemble member reached its fit; not used")
        reason = "no accepted member"
    elif reason is None and joint and not ensemble and missed:
        notes.append(
            f"{label}: base fit {fit} and no ensemble, so no model of it reached its fit; not used"
        )
        reason = "base fit missed and no ensemble"
    return IPEvidence(name, str(path), joint, state, fit, reason, members, tuple(notes))


def _member_doi(spec: dict[str, Any]) -> str:
    member_doi = str(spec.get("member_doi", "member_sensitivity"))
    if member_doi not in MEMBER_DOI_CHOICES:
        raise ValueError(f"geophysics.ip.member_doi must be one of {MEMBER_DOI_CHOICES}")
    return member_doi


def _doi_fields(member_doi: str, suffix: str | None, present) -> tuple[tuple[str, str | None], str]:
    """The chargeability and conductivity DOI fields that judge one IP member, the second
    ``None`` where chargeability alone judges it, and how the record names them.

    With ``member_sensitivity`` a member is judged against its own sensitivity DOI where the run
    wrote one; older runs hold only the base model's DOI, which every member then shares, and a
    base model read as its own member (``suffix`` ``None``) is judged by the DOI its run judged
    it by. With ``base_judged`` every member takes that judged DOI (the reference pair where
    usable), and with ``base_judged_ip`` only its chargeability index. ``present`` holds the
    model's field names.
    """

    own = (f"sensitivity_doi_ip_index_{suffix}", f"sensitivity_doi_dc_index_{suffix}")
    if member_doi == "base_judged_ip":
        return ("doi_ip_index", None), "base model's judged chargeability DOI"
    if member_doi == "member_sensitivity" and suffix and all(name in present for name in own):
        return own, "member sensitivity DOI"
    return ("doi_ip_index", "doi_dc_index"), "base model's judged DOI"


@dataclass(frozen=True, eq=False)
class _BoundPiece:
    """One line's or block's part of a member's body bound, before options pool them."""

    cells: np.ndarray
    background: float
    estimate: np.ndarray
    information: np.ndarray
    #: Ranks of the member's supported cells on the line and their chargeabilities, both
    #: rising, for turning a rank threshold into a chargeability; empty for magnetics.
    ranks: np.ndarray = field(default_factory=lambda: np.zeros(0))
    values: np.ndarray = field(default_factory=lambda: np.zeros(0))
    #: Each cell's horizontal distance from the line that tested it, which decides between
    #: two lines that both reach the cell; ``None`` where pieces are told apart by their order.
    distance: np.ndarray | None = None


def _pooled_bound(pieces: list[_BoundPiece], supported: np.ndarray) -> BodyBound | None:
    """One member's bound from its pieces, leaving out the cells it supports.

    A cell several pieces hold goes to the piece nearest it (``_BoundPiece.distance``), and
    between pieces as near, or without distances, to the earliest; a cell listed twice within
    one piece keeps its first entry.
    """

    if not pieces:
        return None
    lengths = [len(piece.cells) for piece in pieces]
    cells = np.concatenate([piece.cells for piece in pieces])
    distance = np.concatenate(
        [
            np.zeros(length) if piece.distance is None else piece.distance
            for piece, length in zip(pieces, lengths, strict=True)
        ]
    )
    # Entries sorted by cell, then nearest first, then in the order given: the first entry of
    # each cell is the one that keeps it.
    order = np.lexsort((np.arange(len(cells)), distance, cells))
    leads = np.ones(len(order), dtype=bool)
    leads[1:] = cells[order][1:] != cells[order][:-1]
    keeps = np.zeros(len(cells), dtype=bool)
    keeps[order[leads]] = True
    keeps &= ~np.asarray(supported, dtype=bool)[cells]
    kept = [
        (piece, fresh)
        for piece, fresh in zip(pieces, np.split(keeps, np.cumsum(lengths)[:-1]), strict=True)
        if fresh.any()
    ]
    if not kept:
        return None
    ranked = [piece for piece, _ in kept if len(piece.ranks)]
    if ranked and len(ranked) != len(kept):
        raise ValueError("a member's bound pieces must all or none map ranks to values")

    def absolute(threshold: float) -> np.ndarray:
        return np.concatenate(
            [
                np.full(int(fresh.sum()), np.interp(threshold, piece.ranks, piece.values))
                for piece, fresh in kept
            ]
        )

    return BodyBound(
        cells=np.concatenate([piece.cells[fresh] for piece, fresh in kept]),
        background=np.concatenate(
            [np.full(int(fresh.sum()), piece.background) for piece, fresh in kept]
        ),
        estimate=np.concatenate([piece.estimate[fresh] for piece, fresh in kept]),
        information=np.concatenate([piece.information[fresh] for piece, fresh in kept]),
        absolute=absolute if ranked else None,
    )


@dataclass(frozen=True, eq=False)
class _LineCells:
    """One IP line on the grid: the cells its corridor reaches and what its members say there."""

    #: The line's id and file, which order two lines exactly as near to a cell.
    key: tuple[str, str]
    #: The corridor's flat grid cells, the section cell nearest each, and each cell's
    #: horizontal distance from the line.
    cells: np.ndarray
    picked: np.ndarray
    across: np.ndarray
    #: Per accepted member, over the section's cells: chargeability ranks and support.
    ranks: list[np.ndarray]
    supports: list[np.ndarray]
    #: Per accepted member, its parts of the body bound: a section's one, a joint model's one
    #: per chargeability fit, since each fit's ranks map to its own chargeabilities; empty
    #: without a body test.
    pieces: list[tuple[_BoundPiece, ...]]
    #: The readings' information in each section cell, from the base fit's posterior, which
    #: every member shares; ``None`` where the line's posterior is not read.
    information: np.ndarray | None = None


def _line_options(
    lines: list[_LineCells], count: int, label: str = "ip-option"
) -> list[GridMember]:
    """One grid member per option over ``count`` grid cells, each cell read from one line.

    Lines are independent inversions, so an option pairs one accepted member of every line; a
    line with fewer accepted members cycles through them rather than dropping out.

    Where the corridors of two lines overlap, a cell is read from the nearest line whose member
    sees it there, so a line that cannot see a cell never hides what another sees. A cell no
    line sees is bounded by the nearest line that tested it. Two lines exactly as near go to
    the one whose id sorts first: the result does not depend on the order the specification
    lists the lines in. A cell's information is that of the line it is read from, and 1 from a
    line whose posterior is not read; an option has none where no line's is.
    """

    options = max((len(line.ranks) for line in lines), default=0)
    ordered = sorted(lines, key=lambda line: line.key)
    weighed = any(line.information is not None for line in lines)
    members = []
    for number in range(options):
        value = np.full(count, np.nan)
        support = np.zeros(count, dtype=bool)
        distance = np.full(count, np.inf)
        weight = np.ones(count) if weighed else None
        for line in ordered:
            rank = line.ranks[number % len(line.ranks)][line.picked]
            seen = line.supports[number % len(line.supports)][line.picked] & np.isfinite(rank)
            held = support[line.cells]
            take = (seen & ~held) | ((seen == held) & (line.across < distance[line.cells]))
            chosen = line.cells[take]
            value[chosen], support[chosen] = rank[take], seen[take]
            distance[chosen] = line.across[take]
            if weight is not None:
                weight[chosen] = (
                    1.0 if line.information is None else line.information[line.picked][take]
                )
        pieces = [
            piece
            for line in ordered
            if line.pieces
            for piece in line.pieces[number % len(line.pieces)]
        ]
        bound = _pooled_bound(pieces, support)
        members.append(
            GridMember(f"{label}-{number + 1:02d}", value, support, bound, weight=weight)
        )
    return members


def _line_posterior(
    model, supports: list[np.ndarray], posterior: str
) -> tuple[np.ndarray | None, dict[str, Any]]:
    """A section's or joint model's information per cell from its base fit's chargeability
    posterior, and its record of it; no information where the posterior is ignored or was not
    estimated. ``model`` maps field names to per-cell values: a section's table or a joint
    model's cell data."""

    field = POSTERIOR_RATIO_CHARGEABILITY
    if posterior == "ignore":
        return None, not_read(IGNORED)
    if field not in model:
        return None, not_read(NO_FIELD.format(field=field))
    ratio = np.asarray(model[field], dtype=float)
    seen = np.logical_or.reduce(supports) if supports else np.zeros(len(ratio), dtype=bool)
    return cell_information(ratio), information_record(field, ratio, seen)


#: Fitted line, block and joint-model tests, keyed by their inputs, so sensitivity variants that
#: rebuild the geophysics do not refit what they did not change. They live as long as the
#: process: one run.
_TESTS: dict[tuple, dict[str, Any]] = {}
_VOLUME_TESTS: dict[tuple, VolumeTest] = {}


def _ip_line_test(path: str, body_test: dict[str, Any], offsets: np.ndarray) -> dict[str, Any]:
    """Every section cell's body estimate at each offset across the line, for one line."""

    from mining_pipeline.core.interpretation.body_detection import fit_background
    from mining_pipeline.core.ip.body_response import cube_responses, line_sensitivity

    size = float(body_test["body_size_m"])
    key = ("ip", path, size, tuple(offsets.tolist()))
    if key not in _TESTS:
        line = line_sensitivity(path)
        readings = line.readings
        pseudo_depth = readings["pseudo_depth_m"].to_numpy(float)
        background = fit_background(
            readings[["pseudo_x_m", "pseudo_depth_m"]].to_numpy(float),
            readings["m_mv_v"].to_numpy(float),
            readings["m_uncertainty_mv_v"].to_numpy(float),
            np.column_stack([np.ones(len(readings)), pseudo_depth / 100.0]),
            anisotropic=True,
        )
        rows = np.arange(len(line.core_cells))
        responses = cube_responses(line, rows, size_m=size, offsets_m=offsets)
        estimates = [background.estimates(responses[k]) for k in range(len(offsets))]
        _TESTS[key] = {
            "estimate": np.stack([e for e, _ in estimates]),
            "information": np.stack([i for _, i in estimates]),
            "record": {
                **background.record(),
                "body_size_m": size,
                "offsets_m": offsets.tolist(),
                "rebuilt_section_cells_matched": line.matched,
                "section_cells": len(rows),
            },
        }
    return _TESTS[key]


def _bounded_counts(pieces: list[tuple[_BoundPiece, ...]]) -> list[int]:
    return [sum(len(piece.cells) for piece in parts) for parts in pieces]


def _volume_test(path: str, body_test: dict[str, Any], centres: np.ndarray) -> VolumeTest:
    """A joint model's cube at each grid cell centre in ``centres``, tested against the readings
    of the fit whose ground holds it (``volume_body_test.volume_test``)."""

    size = float(body_test["body_size_m"])
    key = (path, size, hashlib.sha256(np.ascontiguousarray(centres)).hexdigest())
    if key not in _VOLUME_TESTS:
        _VOLUME_TESTS[key] = volume_test(path, volume_model_files(path), size, centres)
    return _VOLUME_TESTS[key]


def _volume_pieces(
    test: VolumeTest, values: list[np.ndarray], supports, ranks, fits, picked, cells, across, active
) -> list[tuple[_BoundPiece, ...]]:
    """Each member's body bound on a joint model's grid ``cells`` it cannot see, one piece per
    chargeability fit: a cube there is tested against the fit whose ground holds it, its
    contrast measured from the member's median where it sees that fit's ground and its
    threshold turned into that fit's chargeability at the threshold's rank. ``picked`` gives each
    grid cell's model cell, ``fits`` each model cell's fit and ``test`` each grid cell's cube."""

    out = []
    for value, ok, rank in zip(values, supports, ranks, strict=True):
        parts = []
        for fit in np.unique(test.fit[test.fit > 0]):
            seen = ok & (fits == fit) & np.isfinite(value)
            open_ = ~ok[picked] & (test.fit == fit)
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
                )
            )
        out.append(tuple(parts))
    return out


def _magnetic_block_test(
    path: str,
    kind: str,
    body_test: dict[str, Any],
    centres: np.ndarray,
    ground: np.ndarray,
    cells: np.ndarray,
) -> dict[str, Any]:
    """The body estimate of every listed cell for one magnetic block's readings.

    ``ground`` is each cell's ground elevation, where its body is cut off. A body whose signature
    is undefined at some reading (a reading on its edge) is left untested: no information.
    """

    from mining_pipeline.core.interpretation.body_detection import fit_background
    from mining_pipeline.core.magnetics.body_response import block_readings, cube_anomalies

    size = float(body_test["body_size_m"])
    # The cells' indices alone would let another grid's cells with the same indices reuse this
    # block's estimates, so the key holds where each cell's body stands and where it is cut off.
    digest = hashlib.sha1()
    for values in (
        np.asarray(cells, dtype=np.int64),
        np.asarray(centres, dtype=float)[cells],
        np.asarray(ground, dtype=float)[cells],
    ):
        digest.update(np.ascontiguousarray(values).tobytes())
    key = ("magnetics", path, kind, size, digest.hexdigest())
    if key not in _TESTS:
        readings = block_readings(path, kind)
        xy = readings.receivers[:, :2]
        centred = (xy - xy.mean(axis=0)) / 1000.0
        background = fit_background(
            xy,
            readings.observed_nt,
            readings.uncertainty_nt,
            np.column_stack([np.ones(len(xy)), centred]),
        )
        vector = kind == "mvi"
        estimates, information = [], []
        untested = 0
        for start in range(0, len(cells), 2000):
            chosen = cells[start : start + 2000]
            responses = cube_anomalies(
                readings, centres[chosen], size, tops=ground[chosen], vector=vector
            )
            broken = ~np.isfinite(responses).all(
                axis=tuple(i for i in range(responses.ndim) if i != 1)
            )
            responses[:, broken] = 0.0
            untested += int(broken.sum())
            estimate, info = background.estimates(responses)
            estimates.append(estimate)
            information.append(info)
        shape = (0, 3) if vector else (0,)
        _TESTS[key] = {
            "estimate": np.concatenate(estimates) if estimates else np.zeros(shape),
            "information": np.concatenate(information)
            if information
            else np.zeros(shape + shape[1:]),
            "record": {
                **background.record(),
                "body_size_m": size,
                "magnetisation": "in any direction (remanence allowed)"
                if vector
                else "along the inducing field",
                "tested_cells": len(cells),
                "untested_cells": untested,
            },
        }
    return _TESTS[key]


def ip_section_members(
    spec: dict[str, Any] | None,
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    active: np.ndarray | None = None,
    posterior: str = "information",
) -> dict[str, Any]:
    """Every accepted 2.5-D section member, lifted onto the grid beside its own line only.

    A section its run records as diagnostic only (``model_support.decision_use``) is not decision
    evidence: it is left out, noted, and listed under ``left_out`` with its run's reason, unless
    the specification admits it with a basis (``admit_diagnostic``, by line id), which its line's
    record then carries. A record without a complete decision state counts as diagnostic only.

    A section says nothing about ground away from its line, so cells farther than the declared
    lateral distance stay unsupported. Along the line, a section cell supports or opposes only
    between the first and last electrode of the readings its chargeability fit used, and a
    member's cell its inversion held at a resistivity bound or the chargeability ceiling is
    unknown in that member (:mod:`~mining_pipeline.core.interpretation.section_cells`, the rules
    every reader of section cells applies). Chargeability is
    replaced by its rank within the line and member among the cells left, by section area
    (:func:`within_line_ranks`): lines whose instruments state no chargeability unit, or whose
    levels differ, are then compared on where a cell stands in its own line, not on absolute
    numbers. Where the corridors of two lines overlap, a cell is read from the nearest line
    that sees it (:func:`_line_options`). ``spec`` is the specification's
    ``geophysics.ip`` block, ``None`` for an area no IP line crosses, which declares none and has
    no member; its ``member_doi`` (:data:`MEMBER_DOI_CHOICES`) says which depth of investigation
    judges the members.

    With a ``body_test`` block every member also bounds the cells beside its line it cannot see
    (within ``active``, where given): a cube ``body_test.body_size_m`` on a side under each
    section cell, at the cell's distance across the line, tested against the line's readings.

    With ``posterior`` ``information`` (the specification's ``geophysics.posterior``) a section
    whose run estimated the base fit's posterior gives every member the information of each
    cell (:func:`_line_posterior`); each line's record says whether it was read.
    """

    import glob

    from scipy.spatial import KDTree
    from shapely import distance as shapely_distance
    from shapely import points as shapely_points
    from shapely.geometry import LineString

    posterior_reading({"posterior": posterior})
    if spec is None:
        return {"members": [], "lines": [], "footprints": [], "left_out": []}
    centres = cell_centres(grid)
    below = (centres[:, 2] < ground_of_cells(grid, ground)).ravel()
    lateral_limit = float(spec["lateral_support_m"])
    doi_limit = float(spec["doi_threshold"])
    member_doi = _member_doi(spec)
    admissions = _admissions(spec.get("admit_diagnostic"))
    body_test = spec.get("body_test")
    # Cubes are tested at every half body size across the line, out to the lateral limit.
    step = float(body_test["body_size_m"]) / 2.0 if body_test else 0.0
    offsets = np.arange(0.0, lateral_limit + step / 2.0, step) if body_test else np.zeros(0)
    corridors: list[_LineCells] = []
    lines_used: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    footprints = []
    for pattern in spec["section_models"]:
        for path in sorted(glob.glob(str(resolve(pattern)))):
            model = pd.read_parquet(path)
            line_id = str(model.line_id.iloc[0])
            meta = json.loads(
                Path(path.replace("_Model_v01.parquet", "_Metadata_v01.json")).read_text("utf-8")
            )
            if not meta.get("sensitivity_ensemble"):
                raise ValueError(
                    f"IP {line_id} ({Path(path).name}): its run made no sensitivity ensemble, and "
                    "a drill calculation reads only a section's accepted ensemble members; "
                    "invert the line again with sensitivity_ensemble on"
                )
            evidence = ip_evidence(meta, path, admissions, line_id=line_id)
            notes.extend(evidence.notes)
            if evidence.reason is not None:
                left_out.append(evidence.left_out)
                continue
            state, fit, accepted_members = evidence.state, evidence.fit, evidence.members
            # A line whose base model missed its target is diagnostic only, so it is read only
            # where the specification admits it: its members, fitted under a larger error scale,
            # say the assumed error was too small, not that the line carries no information.
            # Only accepted members are used.
            if any(status != FIT_TARGET_REACHED for status in fit.values()):
                notes.append(
                    f"IP {line_id}: base fit {fit}; {len(accepted_members)} accepted members used"
                )
            first, last = span = read_electrode_span(path)
            line = LineString(model.sort_values("along_m")[["easting", "northing"]].to_numpy())
            footprints.append(line)
            across = shapely_distance(line, shapely_points(centres[:, 0], centres[:, 1]))
            near = (across <= lateral_limit) & below
            tree = KDTree(model[["easting", "northing", "elevation_m"]].to_numpy(float))
            gap, nearest = tree.query(centres[near])
            # A cell farther from every section cell than one section cell width is outside the
            # section's own extent (below its depth or past its ends), not merely beside the line.
            inside = (
                gap <= np.maximum(model.cell_m.to_numpy(float)[nearest], 1.0) * 1.5 + lateral_limit
            )
            in_core = model.in_core.astype(bool).to_numpy()

            def section_ok(ip_column, dc_column, model=model, in_core=in_core):
                ok = in_core & (model[ip_column].to_numpy(float) <= doi_limit)
                if dc_column is not None:
                    ok &= model[dc_column].to_numpy(float) <= doi_limit
                return ok

            supports, judged_by, unbounded, admitted = [], set(), [], []
            unknown: dict[str, list[int]] = {rule: [] for rule in RULES}
            for item in accepted_members:
                suffix = item["member_field_suffix"]
                columns, label = _doi_fields(member_doi, suffix, model)
                judged_by.add(label)
                judged = section_ok(*columns)
                aside = set_aside(model, span, member_bounds(item), suffix)
                if not aside.bounded:
                    unbounded.append(suffix)
                # Each count is of cells the DOI admits; a cell outside the span and at a bound
                # is counted under both.
                admitted.append(int(judged.sum()))
                for rule, count in aside.counts(judged).items():
                    unknown[rule].append(count)
                supports.append(judged & ~aside.cells)
            notes.append(
                f"IP {line_id}: section cells count only between the first and last electrode "
                f"with chargeability readings ({first:g} to {last:g} m along) and where a member "
                "is not held at a resistivity bound or the chargeability ceiling (within "
                f"{BOUND_RELATIVE_TOLERANCE:.0%} of it; zero chargeability stays evidence). Per "
                f"member, the DOI admits {_listed(admitted)} cells, of which "
                f"{_listed(unknown['outside_electrode_span'])} lie outside that span, "
                f"{_listed(unknown['at_resistivity_bound'])} at a resistivity bound and "
                f"{_listed(unknown['at_chargeability_bound'])} at the chargeability ceiling"
            )
            if unbounded:
                notes.append(
                    f"IP {line_id}: {', '.join(unbounded)} record no inversion bounds, so no cell "
                    "of theirs is set aside for sitting at one"
                )
            # The section's cells are squares ``cell_m`` on a side.
            area = model.cell_m.to_numpy(float) ** 2
            ranks = [
                within_line_ranks(
                    model[f"chargeability_mv_v_{item['member_field_suffix']}"].to_numpy(float),
                    ok,
                    area,
                )
                for item, ok in zip(accepted_members, supports, strict=True)
            ]
            cells = np.flatnonzero(near)[inside]
            picked = nearest[inside]
            pieces: list[tuple[_BoundPiece, ...]] = []
            line_test = None
            if body_test:
                line_test = _ip_line_test(path, body_test, offsets)
                offset_index = np.abs(across[cells][:, None] - offsets[None, :]).argmin(axis=1)
                for item, ok, rank in zip(accepted_members, supports, ranks, strict=True):
                    value = model[f"chargeability_mv_v_{item['member_field_suffix']}"]
                    value = value.to_numpy(float)
                    seen = ok & np.isfinite(value)
                    open_ = ~ok[picked]
                    if active is not None:
                        open_ &= np.asarray(active, dtype=bool)[cells]
                    if not seen.any() or not open_.any():
                        pieces.append(())
                        continue
                    order = np.argsort(rank[seen], kind="stable")
                    pieces.append(
                        (
                            _BoundPiece(
                                cells[open_],
                                float(np.median(value[seen])),
                                line_test["estimate"][offset_index[open_], picked[open_]],
                                line_test["information"][offset_index[open_], picked[open_]],
                                rank[seen][order],
                                value[seen][order],
                                across[cells][open_],
                            ),
                        )
                    )
            information, posterior_record = _line_posterior(model, supports, posterior)
            corridors.append(
                _LineCells(
                    (line_id, path),
                    cells,
                    picked,
                    across[cells],
                    ranks,
                    supports,
                    pieces,
                    information,
                )
            )
            lines_used.append(
                {
                    "line_id": line_id,
                    "members": len(ranks),
                    "fit": fit,
                    **state,
                    "member_doi": member_doi,
                    "judged_by": sorted(judged_by),
                    "base_doi_basis": (meta.get("depth_of_investigation") or {}).get("basis"),
                    "electrode_span_m": [first, last],
                    "bound_relative_tolerance": BOUND_RELATIVE_TOLERANCE,
                    "members_without_recorded_bounds": unbounded,
                    "doi_admitted_section_cells_per_member": admitted,
                    "unknown_section_cells_per_member": unknown,
                    "supported_section_cells_per_member": [int(ok.sum()) for ok in supports],
                    "posterior": posterior_record,
                    **(
                        {
                            "body_test": {
                                **line_test["record"],
                                "bounded_grid_cells_per_member": _bounded_counts(pieces),
                            }
                        }
                        if line_test is not None
                        else {}
                    ),
                }
            )
    return {
        "members": _line_options(corridors, grid.count),
        "lines": lines_used,
        "footprints": footprints,
        "left_out": left_out,
    }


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


def _chargeability_traces(readings: pd.DataFrame) -> dict[str, np.ndarray]:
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


def _beside_trace(points: np.ndarray, trace: np.ndarray, reach: float) -> np.ndarray:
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
    return np.min([_beside_trace(points, trace, reach) for trace in traces.values()], axis=0)


def _ranks_within_fits(values, supported, volumes, fits) -> np.ndarray:
    """Each value's rank among the supported values of its own chargeability fit, by volume
    (:func:`within_line_ranks`): a model whose lines measured chargeability over more than one
    decay window fits each window on its own, and their values are not on one scale."""

    out = np.full(len(values), np.nan)
    for fit in np.unique(fits[supported]):
        own = supported & (fits == fit)
        out[own] = within_line_ranks(values, own, volumes)[own]
    return out


def _volume_id(path: Path) -> str:
    parts = path.parts
    return parts[parts.index("runs") + 1] if "runs" in parts[:-1] else str(path)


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
) -> tuple[_LineCells | None, dict[str, Any]]:
    """One joint 3-D model on the grid, as its members read beside its lines, and its record;
    where no member of it is used, no corridor and the record of why it is left out.

    A model is left out by :func:`ip_evidence`, as a section is: diagnostic only (its run records
    it eligible only where every chargeability fit is) unless ``admissions`` admits it by its run
    id. With ``body_test`` every member also bounds the grid cells beside its lines it cannot see
    (within ``active``, where given) by a cube at each (:func:`_volume_pieces`)."""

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
    traces = _chargeability_traces(pd.read_parquet(data_path, columns=list(VOLUME_TRACE_COLUMNS)))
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

    ranks, supports, charges, judged_by, unbounded, admitted = [], [], [], set(), [], []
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
    pieces: list[tuple[_BoundPiece, ...]] = []
    tested = None
    if body_test:
        tested = _volume_test(str(path), body_test, centres[near[held_by]])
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
    information, posterior_record = _line_posterior(fields, supports, posterior)
    corridor = _LineCells(
        (volume_id, str(path)),
        near[held_by],
        index[held_by],
        across[held_by],
        ranks,
        supports,
        pieces,
        information,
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
) -> dict[str, Any]:
    """Every member of the joint 3-D DC/IP models ``spec`` lists (``volume_models``), lifted
    onto the grid beside their lines only, under the rules :func:`ip_section_members` reads a
    section by.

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
    is read from the model with the line nearest it that sees it (:func:`_line_options`). The
    base fit's chargeability posterior weighs every member where ``posterior`` reads it, as for
    the sections. With a ``body_test`` block every member also bounds the grid cells beside its
    lines it cannot see (within ``active``, where given): a cube ``body_test.body_size_m`` on a
    side centred on each, tested against the readings of the chargeability fit whose ground
    holds it (:mod:`~mining_pipeline.core.interpretation.volume_body_test`). A model its run
    records as diagnostic only is left out, as a section is, unless ``admit_diagnostic`` admits
    it by its run id; every model left out is listed under ``left_out`` with why.
    """

    import glob

    posterior_reading({"posterior": posterior})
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
            )
            if corridor is None:
                left_out.append(record)
            else:
                corridors.append(corridor)
                records.append(record)
    return {
        "members": _line_options(corridors, grid.count, label="ip-volume-option"),
        "volumes": records,
        "left_out": left_out,
    }


def reading_shares(counts: list[int]) -> list[float] | None:
    """Each option's share of the IP source's prior where the source holds options of both
    inversions of the readings (``counts``: the sections' options, then the joint models');
    ``None`` where it holds options of one, which all weigh the same.

    Judgement: the 2.5-D sections and the joint 3-D models invert the same readings under two
    models of the ground, one taking it to continue unchanged across each line and the other
    not, and neither is preferred, so each inversion takes half the source's prior and its
    options share that half equally. Counted per option instead, as the magnetic source counts
    its scalar and vector members, an inversion's share would be set by how many sensitivity
    scenarios its run made: a joint model of two chargeability fits can make none, and would
    weigh one part in ten beside nine section members.
    """

    filled = [count for count in counts if count]
    if len(filled) < 2:
        return None
    return [1.0 / (len(filled) * count) for count in counts for _ in range(count)]


def _note_unused_admissions(
    spec: dict[str, Any] | None, read: list[dict[str, Any]], notes: list[str]
) -> None:
    """Note each ``admit_diagnostic`` entry that admitted none of the ``read`` sections and joint
    models: a name no model bears, or one whose run records it eligible, admits nothing."""

    used = {
        str(record.get("line_id") or record.get("volume_id"))
        for record in read
        if "admitted_diagnostic" in record
    }
    unused = sorted(set(_admissions((spec or {}).get("admit_diagnostic"))) - used)
    if unused:
        notes.append(
            f"IP: geophysics.ip.admit_diagnostic names {', '.join(unused)}, which no section or "
            "joint model read here that its run records as diagnostic only bears; it admits "
            "nothing"
        )


def ip_members(
    spec: dict[str, Any] | None,
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    active: np.ndarray | None = None,
    posterior: str = "information",
) -> dict[str, Any]:
    """The IP source's members: the sections' options (:func:`ip_section_members`) and, where
    the specification lists joint 3-D models, theirs (:func:`ip_volume_members`, recorded under
    ``volumes``).

    Both invert the same readings, so they are options of the one source, never two sources
    that Dempster's rule would let corroborate each other: each realisation draws one option of
    one inversion, and how often the realisations hold a cell as target (its persistence) says
    how far the inversions agree there. ``member_weights`` gives each option's share of the
    source's prior (:func:`reading_shares`). A specification without ``volume_models`` reads
    exactly the sections, as before. An entry of ``admit_diagnostic`` that admits no section or
    joint model read here is noted, since it admits nothing.
    """

    sections = ip_section_members(
        spec, grid, ground, resolve=resolve, notes=notes, active=active, posterior=posterior
    )
    if spec is None or "volume_models" not in spec:
        _note_unused_admissions(spec, [*sections["lines"], *sections["left_out"]], notes)
        return sections
    volumes = ip_volume_members(
        spec, grid, ground, resolve=resolve, notes=notes, active=active, posterior=posterior
    )
    found = {
        **sections,
        "members": sections["members"] + volumes["members"],
        "volumes": volumes["volumes"],
        "left_out": sections["left_out"] + volumes["left_out"],
    }
    _note_unused_admissions(
        spec, [*sections["lines"], *volumes["volumes"], *found["left_out"]], notes
    )
    counts = [len(sections["members"]), len(volumes["members"])]
    shares = reading_shares(counts)
    if shares is not None:
        found["member_weights"] = shares
        notes.append(
            f"IP: the 2.5-D sections' {counts[0]} options and the joint 3-D models' {counts[1]} "
            "are options of one source, since both invert the same readings; each inversion "
            "takes half the source's prior, shared equally among its options"
        )
    return found


def magnetic_members(
    spec: dict[str, Any],
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    active: np.ndarray | None = None,
    posterior: str = "information",
) -> dict[str, Any]:
    """Every accepted magnetic ensemble member resampled onto the grid with its support.

    A cell is supported where it lies inside the inversion's core, below ground, above the
    stated depth limit, inside the depth-of-investigation threshold and above the sensitivity
    floor. Every model is judged against its own DOI: members against the sensitivity DOI, a
    base model without members against the DOI its run judged it by. Runs from before the
    sensitivity DOI hold only the scalar reference-model DOI, which ``doi_from_replace`` lends
    to their vector models. ``spec`` is the specification's ``geophysics.magnetics`` block.

    With a ``body_test`` block every member also bounds the cells inside its model and above the
    depth limit that it cannot see (within ``active``, where given): a cube
    ``body_test.body_size_m`` on a side centred on each, magnetised along the inducing field for
    a scalar model and in any direction for a vector one, tested against the block's readings.

    With ``posterior`` ``information`` (the specification's ``geophysics.posterior``) a model
    holding its base fit's posterior ratio (the susceptibility's, or the MVI amplitude's) gives
    every member of it the information of each cell; each scope's record says whether it was
    read.
    """

    import glob

    import pyvista as pv

    from mining_pipeline.core.magnetics.bodies import scope_metadata
    from mining_pipeline.core.magnetics.model_quality import IN_CORE
    from mining_pipeline.core.magnetics.posterior import AMPLITUDE_RATIO, SUSCEPTIBILITY_RATIO
    from mining_pipeline.core.sensitivity_doi import recorded_core, sensitivity_floor

    posterior_reading({"posterior": posterior})
    ratio_fields = {"scalar": SUSCEPTIBILITY_RATIO, "mvi": AMPLITUDE_RATIO}
    centres = cell_centres(grid)
    depth = ground_of_cells(grid, ground) - centres[:, 2]
    merged: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    weighed: set[tuple[str, str]] = set()
    body_test = spec.get("body_test")
    tested: dict[tuple[str, str], list[_BoundPiece]] = {}
    scopes = []
    for item in spec["models"]:
        for path in sorted(glob.glob(str(resolve(item["pattern"])))):
            mesh = pv.read(path)
            if item["quantity"] not in mesh.cell_data:
                continue
            index = np.asarray(mesh.find_containing_cell(centres)).reshape(-1)
            inside = index >= 0
            safe = np.maximum(index, 0)
            support = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"]))
            doi_mesh = mesh
            own_doi = {"doi_index", "sensitivity_doi_index"} & set(mesh.cell_data.keys())
            if item.get("doi_from_replace") and not own_doi:
                old, new = item["doi_from_replace"]
                doi_path = Path(path.replace(old, new))
                doi_mesh = pv.read(doi_path) if doi_path.is_file() else mesh
            doi_masks = {
                name: np.where(
                    inside,
                    np.asarray(doi_mesh.cell_data[name], dtype=float)[safe]
                    <= float(spec["doi_threshold"]),
                    False,
                )
                for name in ("doi_index", "sensitivity_doi_index")
                if name in doi_mesh.cell_data
            }
            # A model that marks its core is read inside it alone: the padding of its mesh is not
            # ground its readings cover.
            if IN_CORE in mesh.cell_data:
                in_core = np.asarray(mesh.cell_data[IN_CORE], dtype=float) > 0
                support &= np.where(inside, in_core[safe], False)
            sensitivity_field = item.get("sensitivity_field")
            if sensitivity_field and sensitivity_field in mesh.cell_data:
                sensitivity = np.asarray(mesh.cell_data[sensitivity_field], dtype=float)
                sizes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
                # The floor is a share of the model's core by volume, as every other reader of
                # the model takes it, so the padding cannot move it.
                floor = sensitivity_floor(
                    sensitivity,
                    np.abs(np.asarray(sizes.cell_data["Volume"], dtype=float)),
                    float(spec["sensitivity_percentile"]),
                    recorded_core(mesh.cell_data, scope_metadata(Path(path).parent)),
                )
                support &= np.where(inside, sensitivity[safe] >= floor, False)
            # A block whose ensemble kept no member still has its base model: one reading, not
            # none.
            fields = sorted(
                name for name in mesh.cell_data if name.startswith(f"{item['quantity']}_member_")
            ) or [item["quantity"]]
            # The base model is judged against its own DOI (the reference pair where one was
            # usable). No member had a reference pair of its own, so members are judged against
            # the sensitivity DOI, which a linear inversion shares with every member.
            members = fields != [item["quantity"]]
            preference = (
                ("sensitivity_doi_index", "doi_index")
                if members
                else ("doi_index", "sensitivity_doi_index")
            )
            doi_field = next((name for name in preference if name in doi_masks), None)
            if doi_field is not None:
                support = support & doi_masks[doi_field]
            block_test = None
            if body_test:
                open_ = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"])) & ~support
                if active is not None:
                    open_ &= np.asarray(active, dtype=bool)
                open_cells = np.flatnonzero(open_)
                block_test = _magnetic_block_test(
                    path, item["kind"], body_test, centres, centres[:, 2] + depth, open_cells
                )
                for name in fields:
                    tested.setdefault((item["kind"], name), []).append(
                        _BoundPiece(
                            open_cells, 0.0, block_test["estimate"], block_test["information"]
                        )
                    )
            ratio_field = ratio_fields.get(item["kind"], "")
            information = None
            if posterior == "ignore":
                posterior_record = not_read(IGNORED)
            elif ratio_field in mesh.cell_data:
                ratio = np.where(
                    inside, np.asarray(mesh.cell_data[ratio_field], dtype=float)[safe], np.nan
                )
                information = cell_information(ratio)
                posterior_record = information_record(ratio_field, ratio, support)
            else:
                posterior_record = not_read(NO_FIELD.format(field=ratio_field))
            for name in fields:
                values = np.where(
                    inside, np.asarray(mesh.cell_data[name], dtype=float)[safe], np.nan
                )
                ok = support & np.isfinite(values)
                # One realisation uses member n of every block, so blocks are merged per member;
                # where blocks overlap, the first block listed keeps its cells.
                value, kept, weight = merged.setdefault(
                    (item["kind"], name),
                    (
                        np.full(grid.count, np.nan),
                        np.zeros(grid.count, dtype=bool),
                        np.ones(grid.count),
                    ),
                )
                fresh = ok & ~kept
                value[fresh] = values[fresh]
                if information is not None:
                    weight[fresh] = information[fresh]
                    weighed.add((item["kind"], name))
                kept |= fresh
            scopes.append(
                {
                    "path": path,
                    "kind": item["kind"],
                    "members": len(fields),
                    "supported_cells": int(support.sum()),
                    "doi_field": doi_field,
                    "doi_borrowed": doi_mesh is not mesh,
                    "posterior": posterior_record,
                    **({"body_test": block_test["record"]} if block_test is not None else {}),
                }
            )
    out: dict[str, list] = {"scalar": [], "mvi": []}
    for (kind, name), (value, kept, weight) in sorted(merged.items()):
        bound = None
        if body_test and kept.any():
            # The body's contrast is measured from the member's typical value where it can see.
            typical = float(np.median(value[kept]))
            bound = _pooled_bound(
                [
                    _BoundPiece(piece.cells, typical, piece.estimate, piece.information)
                    for piece in tested.get((kind, name), [])
                ],
                kept,
            )
        member_weight = weight if (kind, name) in weighed else None
        out[kind].append(GridMember(f"{kind}:{name}", value, kept, bound, weight=member_weight))
    return {"members": out, "scopes": scopes}
