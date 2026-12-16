"""Accepted geophysical ensemble members resampled onto the common voxel grid: the rules every
reader of them shares.

The readers are ``ip_members`` (the 2.5-D sections, and the IP source that holds them with the
joint models), ``ip_volume_members`` (the joint 3-D DC/IP models) and ``magnetic_members``. This
module holds what they share: which IP models are decision evidence (:func:`ip_evidence`) and
which depth of investigation judges a member, a section member's ranks within its own line, the
physical floor and least target a member is held to, and how the lines' corridors and the body
test's pieces are pooled into grid members.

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

A target is rock of a physical kind, so a member's percentile alone should never make one. Held
to its floor (``floored``, the specification's ``geophysics.physical_floor``,
:func:`physical_floor_reading`; on since the owner's decision of 15 December 2026), each member
carries the physical floor its model's run recorded (a section's or chargeability fit's
chargeable floor, ``ip.contracts.recorded_chargeable_floor``; a magnetic block's lowest fixed
body level, ``target_table.magnetic_level_floor``) and what its values must stand above their
background by (:class:`ChargeableLeast`, :func:`magnetic_least`). A cell it sees at or above both may be a
target (``GridMember.positive``), and only such a cell is read through the option's threshold.
A cell it sees above the floor without standing out, or under the floor
(``GridMember.below_floor``), is no target, and counts against one only as far as the body
test shows a body at the target's level would have been seen there, the cell then joining the
member's bound; without a body test it stays uncommitted. Ground is negative only where
detectability is shown (the owner's rule for the external review of 10 December 2026, which
found a section of uniform 2 mV/V ranked 1.0 throughout and committing target mass from it).
Whether held or not, every line, joint model and block records its floor, backgrounds, least
targets and the cells it sees in each state.

Where a model holds its linearised posterior and the specification reads it
(``geophysics.posterior``), each member also carries the readings' information in every cell,
which weighs the cells it supports (:mod:`~mining_pipeline.core.interpretation.posterior_weight`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.run_folders import run_identity
from mining_pipeline.core.interpretation.body_detection import BodyBound
from mining_pipeline.core.interpretation.posterior_weight import estimate_check, read_posterior
from mining_pipeline.core.interpretation.section_cells import (
    CHARGEABILITY_AT_BOUND,
    RESISTIVITY_AT_BOUND,
)
from mining_pipeline.core.interpretation.target_sources import GridMember
from mining_pipeline.core.ip.contracts import chargeability_views, recorded_chargeable_floor
from mining_pipeline.core.ip.model_support import FIT_TARGET_REACHED
from mining_pipeline.core.ip.results import POSTERIOR_RATIO_CHARGEABILITY
from mining_pipeline.core.model_support import ModelSupport
from mining_pipeline.core.processing_standard import operation_standard

__all__ = [
    "CHARGEABILITY_AT_BOUND",
    "MEMBER_DOI_CHOICES",
    "RESISTIVITY_AT_BOUND",
    "ChargeableLeast",
    "IPEvidence",
    "ip_evidence",
    "magnetic_least",
    "physical_floor_reading",
    "within_line_rank_of",
    "within_line_ranks",
]


#: Which depth of investigation judges an IP section member: its own sensitivity DOI
#: (``member_sensitivity``, the default), or the DOI the run judged the base model by, the
#: reference pair where usable, either for chargeability and conductivity both
#: (``base_judged``) or for chargeability alone (``base_judged_ip``). A member contributes only
#: its chargeability, and the conductivity pair can call ground unconstrained that the
#: chargeability pair resolves, so a study may judge chargeability by its own DOI. The choices
#: can disagree widely on one line, and the sensitivity DOI's IP calibration is weak (kappa
#: 0.34), so a study declares which it trusts and tests the others as sensitivity variants.
MEMBER_DOI_CHOICES = ("member_sensitivity", "base_judged", "base_judged_ip")


def _area_ladder(values, supported, area) -> tuple[np.ndarray, np.ndarray]:
    """The supported values of a line in rising order and the area at or below each step."""

    ok = supported & np.isfinite(values)
    chosen, weight = values[ok], np.asarray(area, dtype=float)[ok]
    if not (weight > 0).all():
        raise ValueError("every supported section cell needs a positive area to be ranked by")
    order = np.argsort(chosen, kind="stable")
    return chosen[order], np.concatenate([[0.0], np.cumsum(weight[order])])


def _mid_rank(level, ordered: np.ndarray, ladder: np.ndarray) -> np.ndarray:
    below = ladder[np.searchsorted(ordered, level, side="left")]
    equal = ladder[np.searchsorted(ordered, level, side="right")] - below
    return (below + equal / 2.0) / ladder[-1]


def within_line_ranks(values, supported, area):
    """Each value's rank among the supported values of its own line, in (0, 1).

    A cell's rank is its mid-rank by section ``area``: the share of the supported area whose
    values are below its own, plus half the share whose values equal it (the mid-distribution,
    Parzen 2004, Statistical Science 19, 652-662). A section's cells grow with depth and away
    from the electrodes, and each line's mesh mixes the sizes differently. Ranked by cell
    count, the many small cells near the surface would crowd the ranks, and the ground above
    one percentile would be a different share of the section on every line.

    Cells of equal value share a rank, and a line of one value ranks 0.5 throughout. Taken as
    the share at or below its own value, as until 10 December 2026, every cell of a uniform
    line ranked 1.0, the line's top, and a section without contrast read as a target
    everywhere (the external review of that day).
    """

    out = np.full(len(values), np.nan)
    ok = supported & np.isfinite(values)
    if ok.any():
        ordered, ladder = _area_ladder(values, supported, area)
        out[ok] = _mid_rank(values[ok], ordered, ladder)
    return out


def within_line_rank_of(level: float, values, supported, area) -> float:
    """The rank a chargeability ``level`` takes among a line's supported values, by the rule of
    :func:`within_line_ranks`: a cell at that level would take it. A level above every value
    ranks 1, one below every value 0."""

    ordered, ladder = _area_ladder(values, supported, area)
    if not len(ordered):
        return float("nan")
    return float(_mid_rank(np.asarray([float(level)]), ordered, ladder)[0])


@dataclass(frozen=True)
class ChargeableLeast:
    """What a section's or chargeability fit's chargeability must reach for a cell to be a target:
    its physical floor (``floor``, mV/V, ``ip.contracts.recorded_chargeable_floor``; ``None`` where
    its run recorded none), and a resolvable excess over the member's background on its line or
    fit, ``relative`` times the background plus ``noise`` mV/V (:meth:`least`).

    The excess is the run's own error model of one chargeability reading
    (``ip_relative_error`` and ``ip_noise_floor_mv_v``, ``ip.quality``): an apparent chargeability
    is a sensitivity-weighted mean of the ground's chargeabilities, the weights summing to one
    (Seigel 1959, Geophysics 24, 547-565), so a body standing less than one reading's error above
    its surroundings changes no reading by more than that error, and the fit, which tolerates
    misfits of about one error, cannot have put it there. It is a least contrast, not a
    sufficient one. A run without the settings recorded gives none (``basis`` says so).
    """

    floor: float | None
    relative: float
    noise: float
    basis: str

    @classmethod
    def of(cls, meta: dict[str, Any]) -> ChargeableLeast:
        """From a section's record or a chargeability fit's view (``chargeability_views``)."""

        settings = meta.get("settings") or {}
        relative, noise = settings.get("ip_relative_error"), settings.get("ip_noise_floor_mv_v")
        recorded = isinstance(relative, int | float) and isinstance(noise, int | float)
        return cls(
            recorded_chargeable_floor(meta),
            float(relative) if recorded else 0.0,
            float(noise) if recorded else 0.0,
            "one chargeability reading's error under the run's error model "
            "(ip_relative_error times the background plus ip_noise_floor_mv_v)"
            if recorded
            else "the run recorded no chargeability error model, so no excess over the "
            "background is asked beyond standing above it",
        )

    def least(self, background: float) -> float:
        """The least chargeability a target may have where the member's background is
        ``background``: the floor, or the background and its resolvable excess, whichever is
        higher; never the background itself, so a line of one value has no target."""

        excess = self.relative * abs(background) + self.noise
        stands = background + excess if excess > 0 else float(np.nextafter(background, np.inf))
        return stands if self.floor is None else max(self.floor, stands)

    def record(self) -> dict[str, Any]:
        return {
            "chargeable_floor_mv_v": self.floor,
            "least_excess": {
                "relative": self.relative,
                "noise_mv_v": self.noise,
                "basis": self.basis,
            },
        }


def magnetic_least(floor: float | None, background: float) -> float:
    """The least magnetic value a target may have in a block: its physical floor
    (``target_table.magnetic_level_floor``), and above the member's background there (its
    median where it sees the block), whichever is higher. No error model of the magnetic
    readings is held on the model's scale, so the excess asked is only to stand above it."""

    stands = float(np.nextafter(background, np.inf))
    return stands if floor is None else max(float(floor), stands)


def physical_floor_reading(geophysics: dict[str, Any] | None) -> bool:
    """The specification's ``geophysics.physical_floor``: whether a member is held to its
    model's physical floor and to standing out of its background, the three states of the
    external review of 10 December 2026 (the module's docstring). The processing standard's
    value where it sets none (on since 15 December 2026), the one default a specification laid
    over the standard and one read without it share; either way every line, model and block
    records its floor, background, least target and cell states."""

    floored = (geophysics or {}).get("physical_floor")
    if floored is None:
        floored = operation_standard("drilling.calculate")["geophysics"]["physical_floor"]
    if not isinstance(floored, bool):
        raise ValueError("geophysics.physical_floor must be true or false")
    return floored


def _held(leasts: list[dict[str, Any]], count: int, floored: bool) -> tuple[Any, Any, Any]:
    """The least ranks, possible targets and cells under the floor a corridor's members carry
    (``_LineCells``), over ``count`` model cells; none where the floor is not applied."""

    if not floored:
        return None, None, None
    return (
        [np.broadcast_to(least["rank"], count).astype(float) for least in leasts],
        [least["positive"] for least in leasts],
        [least["below"] for least in leasts],
    )


def _states(seen: np.ndarray, positive: np.ndarray, below: np.ndarray) -> dict[str, int]:
    return {
        "may_be_target": int((seen & positive).sum()),
        "above_floor_not_standing_out": int((seen & ~positive & ~below).sum()),
        "below_floor": int((seen & below).sum()),
    }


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
    #: The least value a target may have on the readings' scale (``ChargeableLeast.least``,
    #: :func:`magnetic_least`): the body tested is never weaker than it.
    least: float = -np.inf


def _pooled_bound(pieces: list[_BoundPiece], supported: np.ndarray) -> BodyBound | None:
    """One member's bound from its pieces, leaving out the cells ``supported`` marks: those the
    member reads for itself, a cell it sees that may not be a target, held to its floor, not
    among them.

    A cell several pieces hold goes to the piece nearest it (``_BoundPiece.distance``), and
    between pieces as near, or without distances, to the earliest; a cell listed twice within
    one piece keeps its first entry. The body tested at a threshold is at least each piece's
    ``least``: a body weaker than a target may be is not what the test rules out.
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
    floored = any(np.isfinite(piece.least) for piece, _ in kept)

    def absolute(threshold: float) -> np.ndarray:
        return np.concatenate(
            [
                np.full(
                    int(fresh.sum()),
                    max(
                        piece.least,
                        float(np.interp(threshold, piece.ranks, piece.values))
                        if ranked
                        else float(threshold),
                    ),
                )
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
        absolute=absolute if ranked or floored else None,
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
    #: Per accepted member, over the section's cells: the least rank a target may have
    #: (``ChargeableLeast``), the cells at or above it and the cells it sees under its floor;
    #: ``None`` where no floor is read, every seen cell then being a possible target.
    least: list[np.ndarray] | None = None
    positive: list[np.ndarray] | None = None
    below: list[np.ndarray] | None = None


def _line_options(
    lines: list[_LineCells], count: int, label: str = "ip-option", negatives: str = "value"
) -> list[GridMember]:
    """One grid member per option over ``count`` grid cells, each cell read from one line.

    Lines are independent inversions, so an option pairs one accepted member of every line; a
    line with fewer accepted members cycles through them rather than dropping out.

    Where the corridors of two lines overlap, a cell is read from the nearest line whose member
    sees it there, so a line that cannot see a cell never hides what another sees. A cell no
    line sees is bounded by the nearest line that tested it. Two lines exactly as near go to
    the one whose id sorts first: the result does not depend on the order the specification
    lists the lines in. A cell's information is that of the line it is read from, and 1 from a
    line whose posterior is not read; an option has none where no line's is. So are its least
    target rank, whether it may be a target and whether it lies under the floor
    (``GridMember.least``, ``positive``, ``below_floor``); a cell its line sees that may not be a
    target is bounded, where a piece holds it, as a cell no line sees is. With ``negatives``
    ``detection`` (``target_sources.NEGATIVE_SUPPORT``) the pieces also hold the cells an option
    reads, which make its ``detection`` test.
    """

    options = max((len(line.ranks) for line in lines), default=0)
    ordered = sorted(lines, key=lambda line: line.key)
    weighed = any(line.information is not None for line in lines)
    floored = any(line.least is not None for line in lines)
    members = []
    for number in range(options):
        value = np.full(count, np.nan)
        support = np.zeros(count, dtype=bool)
        distance = np.full(count, np.inf)
        weight = np.ones(count) if weighed else None
        least = np.full(count, -np.inf)
        positive = np.zeros(count, dtype=bool)
        below = np.zeros(count, dtype=bool)
        for line in ordered:
            member = number % len(line.ranks)
            rank = line.ranks[member][line.picked]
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
            if line.least is None or line.positive is None or line.below is None:
                least[chosen], positive[chosen], below[chosen] = -np.inf, seen[take], False
            else:
                least[chosen] = line.least[member][line.picked][take]
                positive[chosen] = line.positive[member][line.picked][take] & seen[take]
                below[chosen] = line.below[member][line.picked][take] & seen[take]
        pieces = [
            piece
            for line in ordered
            if line.pieces
            for piece in line.pieces[number % len(line.pieces)]
        ]
        bound = _pooled_bound(pieces, support & positive)
        detection = (
            _pooled_bound(pieces, ~(support & positive)) if negatives == "detection" else None
        )
        members.append(
            GridMember(
                f"{label}-{number + 1:02d}",
                value,
                support,
                bound,
                weight=weight,
                detection=detection,
                **({"least": least, "positive": positive, "below_floor": below} if floored else {}),
            )
        )
    return members


def _line_posterior(
    model,
    supports: list[np.ndarray],
    posterior: str,
    metadata: Mapping[str, Any] | None = None,
    *,
    unknown: str = "doi_only",
) -> tuple[np.ndarray | None, dict[str, Any]]:
    """A section's or joint model's information per cell from its base fit's chargeability
    posterior, and its record of it (``posterior_weight.read_posterior``). ``model`` maps field
    names to per-cell values: a section's table or a joint model's cell data, whose
    :data:`CHARGEABILITY_AT_BOUND` explains a cell without a ratio; ``metadata`` is its run's
    record, which says whether the estimate was verified; ``unknown`` how a cell whose
    information is not known is read (``geophysics.posterior_unknown``)."""

    field = POSTERIOR_RATIO_CHARGEABILITY
    if posterior == "ignore" or field not in model:
        return read_posterior(posterior, field, None, [], None)
    ratio = np.asarray(model[field], dtype=float)
    seen = np.logical_or.reduce(supports) if supports else np.zeros(len(ratio), dtype=bool)
    held = (
        np.asarray(model[CHARGEABILITY_AT_BOUND], dtype=float) > 0.5
        if CHARGEABILITY_AT_BOUND in model
        else None
    )
    return read_posterior(
        posterior,
        field,
        ratio,
        seen,
        estimate_check(metadata, "ip"),
        held=held,
        unknown=unknown,
    )


def _bounded_counts(pieces: list[tuple[_BoundPiece, ...]]) -> list[int]:
    return [sum(len(piece.cells) for piece in parts) for parts in pieces]


def _section_least(
    values: np.ndarray, ok: np.ndarray, area: np.ndarray, chargeable: ChargeableLeast
) -> dict[str, Any]:
    """What one member of one line (or one chargeability fit) must reach to be a target there:
    its background (the median of what it sees), the least chargeability a target may have
    (:meth:`ChargeableLeast.least`) and the rank that takes in the line, with the cells it sees
    at or above it (``positive``) and under the floor (``below``)."""

    seen = ok & np.isfinite(values)
    if not seen.any():
        empty = np.zeros(len(values), dtype=bool)
        return {
            "background": None,
            "least": None,
            "rank": np.inf,
            "positive": empty,
            "below": empty,
        }
    background = float(np.median(values[seen]))
    least = chargeable.least(background)
    floor = -np.inf if chargeable.floor is None else chargeable.floor
    return {
        "background": background,
        "least": least,
        "rank": within_line_rank_of(least, values, ok, area),
        "positive": seen & (values >= least),
        "below": seen & (values < floor),
    }


def _volume_id(path: Path) -> str:
    return run_identity(path, otherwise=str(path))
