"""Belief layers on a common voxel grid, one builder per kind of evidence.

Each builder states where its evidence can speak and how strongly; everything else stays
uncommitted. The reliabilities, thresholds and transition widths are declared by the caller's
methodology, never chosen here, so a ranking can always be traced back to stated choices.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_detection import BodyBound
from mining_pipeline.core.interpretation.detection_capability import NEGATIVE_SUPPORT
from mining_pipeline.core.interpretation.target_model import (
    SourceModel,
    SourceReading,
    cell_centres,
)
from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    belief_from_values,
)

__all__ = [
    "HALO_LOWS",
    "CrushZone",
    "GridMember",
    "HaloGround",
    "ball_minimum",
    "depth_below_ground",
    "downhole_source",
    "exclusion",
    "geophysical_source",
    "grade_source",
    "halo_values",
    "host_rock_source",
    "indicator_source",
    "member_cell_states",
    "member_readings",
    "negative_support_reading",
    "plane_normal",
    "satellite_source",
    "structural_source",
    "surface_source",
    "tested_cells",
]


@dataclass(frozen=True)
class GridMember:
    """One complete model resampled to the grid: its values and where it may be trusted.

    ``bound``, where given, is what the readings say about a target body in cells the member
    cannot see (:class:`~mining_pipeline.core.interpretation.body_detection.BodyBound`).

    ``weight``, where given, is each cell's information from its model's linearised posterior
    (:mod:`~mining_pipeline.core.interpretation.posterior_weight`), between 0 and 1: a supported
    cell commits the source's reliability times it. Without it every supported cell commits the
    whole reliability.

    ``least``, ``positive`` and ``below_floor``, where given, hold a target to the physical
    floor of the member's model and to standing out of its background
    (``geophysical_members``): ``least`` is each cell's least threshold on the member's own scale
    (a rank for a ranked member), under which no option's threshold falls; ``positive`` marks
    the supported cells that reach it, the only ones whose values the member reads
    (:meth:`reads`). A supported cell short of it, under the floor (``below_floor``) or above it
    without standing out of its background, commits nothing from its value and counts against
    a target only through the member's ``bound``, which may hold it: ground is negative only
    where a body there has been shown detectable.

    ``detection``, where given, is the same body test over the cells the member reads, which
    ``bound`` never holds: with it, and the geophysics' ``negative_support`` ``detection``
    (:data:`NEGATIVE_SUPPORT`), a cell the member reads counts against a target only as far as
    the readings would have seen a body at the option's threshold there (:func:`exclusion`).

    ``shown``, where given, is each supported cell's share of its mass against the target that
    its reading has shown, in [0, 1]: a halo or adjacent indicator (:func:`halo_values`) whose
    model holds no high to measure halo ground from, or whose low ground no test shows a high
    would have been seen beside, has shown nothing. Without it every supported cell commits its
    whole mass against.
    """

    label: str
    values: np.ndarray
    supported: np.ndarray
    bound: BodyBound | None = None
    weight: np.ndarray | None = None
    least: np.ndarray | None = None
    positive: np.ndarray | None = None
    below_floor: np.ndarray | None = None
    detection: BodyBound | None = None
    shown: np.ndarray | None = None

    def reads(self) -> np.ndarray:
        """The cells whose values the member reads for or against a target: those it supports
        that reach its least target where it has one (``positive``), and otherwise those it
        supports above its floor."""

        seen = np.asarray(self.supported, bool)
        if self.positive is not None:
            return seen & np.asarray(self.positive, bool)
        if self.below_floor is not None:
            return seen & ~np.asarray(self.below_floor, bool)
        return seen


def negative_support_reading(geophysics: Mapping[str, Any] | None) -> str:
    """The specification's ``geophysics.negative_support``, the processing standard's where it
    sets none (``value``): how a geophysical member's quiet ground counts against a target
    (``detection_capability.NEGATIVE_SUPPORT``, audit findings HYP-04 and DRL-09).

    ``value``, the method of record: a cell the member reads below an option's threshold counts
    against through the logistic step of its value, and a halo or adjacent indicator against
    wherever its member's model holds a high and the cell is not halo ground. ``detection``, off
    in the processing standard until the owner approves it: a mass against the target needs a
    body test that shows a target would have been seen. A cell the member reads counts against
    at most as far as the test rules out a body at the option's threshold there
    (:attr:`GridMember.detection`); a halo or adjacent indicator counts against in a high cell
    the member reads (the high is measured, not missing) and in low ground only as far as the
    test rules out a high within the halo's distance, every cell of that neighbourhood included
    (:func:`halo_values`); any other cell, untested or tested by nothing, stays uncommitted."""

    found = (geophysics or {}).get("negative_support")
    if found is None:
        from mining_pipeline.core.processing_standard import operation_standard

        found = operation_standard("drilling.calculate")["geophysics"]["negative_support"]
    if found not in NEGATIVE_SUPPORT:
        raise ValueError(f"geophysics.negative_support is one of {NEGATIVE_SUPPORT}, not {found!r}")
    return str(found)


def exclusion(member: GridMember, threshold: float) -> np.ndarray:
    """Per grid cell, the belief the member's body test gives that the ground there is below
    ``threshold`` on the member's own scale: its ``bound`` in the cells it does not read, its
    ``detection`` in those it does, and zero in every cell no test reaches, where nothing is
    shown either way."""

    found = np.zeros(len(np.asarray(member.values).reshape(-1)))
    for test in (member.bound, member.detection):
        if test is not None and len(test.cells):
            found[test.cells] = test.against(threshold)
    return found


def tested_cells(member: GridMember) -> np.ndarray:
    """The grid cells some body test of the member reaches (``bound`` or ``detection``)."""

    found = np.zeros(len(np.asarray(member.values).reshape(-1)), dtype=bool)
    for test in (member.bound, member.detection):
        if test is not None:
            found[test.cells] = True
    return found


def member_cell_states(members: Sequence[GridMember]) -> dict[str, dict[str, int]]:
    """For each member, how many grid cells it sees in each state: may be a target (above its
    floor and standing out of its background, the cells it reads), and, seen above its floor
    without standing out or seen under it, reached by its body test (``*_tested``: they count
    against a target as far as the test rules one out) or not (``*_inconclusive``: nothing
    either way); and the unseen cells its body test reaches."""

    found = {}
    for member in members:
        seen = np.asarray(member.supported, bool)
        count = len(seen)
        below = (
            np.zeros(count, bool)
            if member.below_floor is None
            else np.asarray(member.below_floor, bool) & seen
        )
        reads = member.reads()
        quiet = seen & ~below & ~reads
        bounded = np.zeros(count, bool)
        if member.bound is not None:
            bounded[member.bound.cells] = True
        found[member.label] = {
            "may_be_target": int(reads.sum()),
            "above_floor_not_standing_out_tested": int((quiet & bounded).sum()),
            "above_floor_not_standing_out_inconclusive": int((quiet & ~bounded).sum()),
            "below_floor_tested": int((below & bounded).sum()),
            "below_floor_inconclusive": int((below & ~bounded).sum()),
            "unseen_tested": int((~seen & bounded).sum()),
        }
    return found


def _checked_weight(name: str, member: GridMember) -> np.ndarray | None:
    if member.weight is None:
        return None
    weight = np.asarray(member.weight, dtype=float)
    if weight.shape != np.shape(member.values) or not ((weight >= 0.0) & (weight <= 1.0)).all():
        raise ValueError(f"{name}: {member.label}'s weight must hold one value in [0, 1] per cell")
    return weight


def depth_below_ground(grid: VoxelGrid, ground: np.ndarray) -> np.ndarray:
    """(cells,) depth of each cell centre below the ground of its column; negative in air."""

    _, _, z = grid.centres()
    surface = np.asarray(ground, dtype=float).reshape(grid.shape[0], grid.shape[1])
    return (surface[:, :, None] - z[None, None, :]).ravel()


def member_readings(
    description: str, members: Sequence[GridMember], *, favours: str, repeat: int = 1
) -> SourceReading:
    """A source's reading when its options read grid members: each member's own values where it
    is supported, NaN elsewhere, ``repeat`` options in a row reading one member (one per
    threshold bracket, say)."""

    def read(member: GridMember):
        def at(cells: np.ndarray) -> np.ndarray:
            # Indexed before converting, so a member held in single precision is not copied whole.
            values = np.asarray(member.values).reshape(-1)[cells].astype(float)
            return np.where(np.asarray(member.supported).reshape(-1)[cells], values, np.nan)

        return at

    return SourceReading(
        description, favours, tuple(read(member) for member in members for _ in range(repeat))
    )


def _percentile(values, supported, q):
    chosen = np.asarray(values, float)[np.asarray(supported, bool)]
    chosen = chosen[np.isfinite(chosen)]
    if not len(chosen):
        raise ValueError("a member has no supported finite values to set a threshold from")
    return float(np.percentile(chosen, q))


def _level(values, supported, q: float, *, ranked: bool) -> float:
    """A member's value at its q-th percentile: the rank q/100 itself for a ``ranked`` member
    (see :func:`geophysical_source`), else the percentile of its supported values."""

    return q / 100.0 if ranked else _percentile(values, supported, q)


def _member_weights(name: str, members: Sequence[GridMember], weights) -> np.ndarray:
    """Each member's share of a source's prior: ``weights`` where given, else equal."""

    if weights is None:
        return np.ones(len(members))
    if len(weights) != len(members):
        raise ValueError(f"{name}: one weight per member")
    return np.asarray(weights, dtype=float)


def geophysical_source(
    name: str,
    members: Sequence[GridMember],
    *,
    threshold_percentiles: Sequence[float],
    reliability: float,
    width_fraction: float,
    increasing: bool = True,
    groups: Sequence[str] | None = None,
    ranked: bool = False,
    member_weights: Sequence[float] | None = None,
    reading: str | None = None,
    negatives: str = "value",
) -> SourceModel:
    """Options are every accepted member at every threshold bracket, equally weighted unless
    ``member_weights`` gives each member's share of the source's prior, which its brackets then
    divide equally (the IP source's two inversions, ``ip_members.reading_shares``).
    Given ``reading``, the members' values are the source's reading under that description
    (:func:`member_readings`).

    The threshold is that member's own percentile of its supported cells, so a member that is
    smoother or rougher is judged against its own distribution. The logistic width is
    ``width_fraction`` times the spread between the lowest and highest brackets, so the step is
    as soft as the disagreement about where it should be.

    A ``ranked`` member's values are already ranks within each line in (0, 1) (the 2.5-D IP
    sections, ``geophysical_members.within_line_ranks``): its threshold at the q-th percentile
    is the rank q/100 itself, so every line is judged by its own percentile. Taken over the
    member's supported grid cells instead, the percentile would pool the lines, weigh each by
    the grid cells it reaches, and move with every line added elsewhere.

    A member with a ``bound`` also commits mass against the target in the cells it cannot see,
    as far as the readings rule out a body at the option's threshold there; it never commits
    target mass in them. A member with a ``weight`` commits, in each cell it supports, that
    share of what it would commit without one; the cells it bounds are not weighed, the body
    test measuring there what the readings would have seen.

    A member with a ``least`` is never stepped at a threshold under it in a cell, and one with
    ``positive`` reads only the cells it marks: a cell of a line without contrast, or under its
    model's physical floor, is no target however it ranks, and commits nothing from its value;
    where the member's ``bound`` holds it, it counts against the target as far as the readings
    rule out a body there, as an unseen cell does, and elsewhere it is inconclusive (the three
    states of the external review of 10 December 2026: negative only where detectability is
    shown).

    With ``negatives`` ``detection`` (:data:`NEGATIVE_SUPPORT`) a cell the member reads commits
    against the target the smaller of its value's mass and the source's reliability times what
    the member's ``detection`` test rules out at the option's threshold there, and nothing where
    no test reaches it; its mass for the target is unchanged.
    """

    if not members or not threshold_percentiles:
        raise ValueError(f"{name}: at least one member and one threshold bracket are needed")
    if negatives not in NEGATIVE_SUPPORT:
        raise ValueError(f"{name}: negatives is one of {NEGATIVE_SUPPORT}, not {negatives!r}")
    shares = _member_weights(name, members, member_weights)
    options, labels, option_groups, weights = [], [], [], []
    low, high = min(threshold_percentiles), max(threshold_percentiles)

    def level(member: GridMember, q: float) -> float:
        return _level(member.values, member.supported, q, ranked=ranked)

    for index, member in enumerate(members):
        bound = member.bound
        if bound is not None:
            if not increasing:
                raise ValueError(f"{name}: a body bound rules out high values only")
            if member.reads()[bound.cells].any():
                raise ValueError(f"{name}: {member.label}'s body bound covers cells it reads")
        if member.detection is not None and not member.reads()[member.detection.cells].all():
            raise ValueError(
                f"{name}: {member.label}'s detection test covers cells it does not read"
            )
        weight = _checked_weight(name, member)
        spread = level(member, high) - level(member, low)
        width = max(abs(spread) * width_fraction, 1e-12)
        for q in threshold_percentiles:
            threshold = level(member, q)

            def build(member=member, threshold=threshold, width=width, q=q, weight=weight):
                values = np.asarray(member.values, dtype=float)
                if member.least is not None:
                    # Stepping a cell at the higher of the threshold and its least is stepping
                    # its value, lowered by how far its least stands above the threshold.
                    raised = np.fmax(threshold, np.asarray(member.least, dtype=float))
                    values = values - (raised - threshold)
                layer = belief_from_values(
                    f"{name}:{member.label}:P{q:g}",
                    name,
                    values,
                    member.reads(),
                    threshold=threshold,
                    width=width,
                    reliability=reliability,
                    increasing=increasing,
                )
                if weight is not None:
                    layer = replace(
                        layer, target=layer.target * weight, against=layer.against * weight
                    )
                if negatives == "detection":
                    ruled_out = np.zeros(len(values))
                    if member.detection is not None:
                        ruled_out[member.detection.cells] = reliability * member.detection.against(
                            threshold
                        )
                    layer = replace(layer, against=np.minimum(layer.against, ruled_out))
                if member.bound is None:
                    return layer
                against = layer.against.copy()
                against[member.bound.cells] = reliability * member.bound.against(threshold)
                return replace(layer, against=against)

            options.append(build)
            labels.append(f"{member.label}@P{q:g}")
            option_groups.append(groups[index] if groups is not None else "all")
            weights.append(float(shares[index]))
    return SourceModel(
        name,
        options,
        np.asarray(weights),
        labels,
        option_groups=option_groups if groups is not None else None,
        reading=None
        if reading is None
        else member_readings(
            reading,
            members,
            favours="higher" if increasing else "lower",
            repeat=len(threshold_percentiles),
        ),
    )


def indicator_source(
    name: str,
    members: Sequence[GridMember],
    *,
    reliability: float,
    reading: SourceReading | None = None,
    member_weights: Sequence[float] | None = None,
) -> SourceModel:
    """Options are every member whose values already say whether a cell is the target, equally
    weighted unless ``member_weights`` gives each member's share of the source's prior (as
    :func:`geophysical_source` takes it).

    Each member's values are an indicator between 0 and 1 (:func:`halo_values`: 1 in halo
    ground, 0 elsewhere). On its supported cells the target takes ``reliability * indicator``
    and the mass against ``reliability * (1 - indicator)``, so ground the reading rules out
    counts wholly against the target; elsewhere nothing is committed.

    An indicator has no threshold to bracket, so it is not stepped through a percentile of its
    own values (:func:`geophysical_source`). That threshold would be the indicator's median,
    which is 0 wherever less than half of the ground is favourable; every unfavourable cell
    then sits exactly on the step and commits half the reliability for the target.

    A member with a ``weight`` commits ``reliability * weight`` in each cell instead, and one
    with ``shown`` commits against the target only that share of its mass against in each cell:
    ground its reading has not shown not to be the target stays uncommitted
    (:func:`halo_values`).

    An indicator is already an interpretation, so the source's ``reading``, one per member, is
    given by the caller: the values the indicators were made from (a halo's magnetic model).
    """

    if not members:
        raise ValueError(f"{name}: at least one member is needed")
    if not 0.0 <= reliability <= 1.0:
        raise ValueError(f"{name}: reliability must lie in [0, 1]")
    shares = _member_weights(name, members, member_weights)

    def make(member: GridMember):
        weight = _checked_weight(name, member)
        shown = None
        if member.shown is not None:
            shown = np.asarray(member.shown, dtype=float)
            if shown.shape != np.shape(member.values) or not ((shown >= 0) & (shown <= 1)).all():
                raise ValueError(
                    f"{name}: {member.label}'s shown share must hold one value in [0, 1] per cell"
                )

        def build():
            seen = np.asarray(member.supported, bool)
            indicator = np.where(seen, np.asarray(member.values, float), 0.0)
            if not ((indicator >= 0.0) & (indicator <= 1.0)).all():
                raise ValueError(f"{name}: {member.label} is not an indicator between 0 and 1")
            scale = reliability if weight is None else reliability * weight
            against = np.where(seen, scale * (1.0 - indicator), 0.0)
            return BeliefLayer(
                f"{name}:{member.label}",
                name,
                "volume",
                scale * indicator,
                against if shown is None else against * shown,
            )

        return build

    return SourceModel(
        name,
        [make(member) for member in members],
        shares,
        [member.label for member in members],
        reading=reading,
    )


#: The drill calculation's low ground beside a high (``targets.halo_ground.low``): at or below
#: its level, the method of record, or strictly below it, the deposit evidence's
#: (``proximity.low_ground``).
HALO_LOWS = ("at_or_below", "below")


@dataclass(frozen=True)
class HaloGround:
    """How the drill calculation takes the high and the low ground of a halo or adjacent reading
    (``targets.halo_ground``, audit DRL-04; both off in the processing standard until the owner
    approves them): ``low`` one of :data:`HALO_LOWS`, and ``floored_high`` whether a high must
    also be a cell its member reads (``GridMember.positive``: at or above the member's physical
    floor and standing out of its background), which needs the members held to their floors
    (``geophysics.physical_floor``)."""

    low: str = "at_or_below"
    floored_high: bool = False

    def __post_init__(self) -> None:
        if self.low not in HALO_LOWS:
            raise ValueError(f"targets.halo_ground.low is one of {HALO_LOWS}, not {self.low!r}")
        if not isinstance(self.floored_high, bool):
            raise ValueError("targets.halo_ground.floored_high must be true or false")

    @classmethod
    def read(cls, block: Mapping[str, Any] | None, *, floored: bool) -> HaloGround:
        """The specification's ``targets.halo_ground`` (``block``), the method of record where it
        sets none; ``floored`` is its ``geophysics.physical_floor``, without which no member has
        a floor for a high to reach."""

        found = cls(**dict(block or {}))
        if found.floored_high and not floored:
            raise ValueError(
                "targets.halo_ground.floored_high holds a halo's high to its member's physical "
                "floor, but geophysics.physical_floor is off, so no member carries one"
            )
        return found


def halo_values(
    member: GridMember,
    grid: VoxelGrid,
    *,
    high_percentile: float,
    low_percentile: float,
    distance_m: float,
    ranked: bool = False,
    label: str = "halo",
    rule: HaloGround = HaloGround(),
    negatives: str = "value",
) -> GridMember:
    """A competing reading of the same model: low values lying close to high ones.

    For the magnetic reading of a low beside a high, the favourable ground is not the high
    itself but the low ground within ``distance_m`` of it (a magnetite-destructive shell is one
    hypothesis for such a low, not what the model shows); for the IP's reading beside the
    target, ground that is not chargeable within ``distance_m`` of
    chargeable ground. High is at or above the member's ``high_percentile``-th percentile and
    low at or below its ``low_percentile``-th (strictly below it with ``rule.low`` ``below``), each taken as :func:`geophysical_source` takes a
    threshold: the rank q/100 itself for a ``ranked`` member, so every line is judged by its own
    percentile. The result, labelled ``<member>:<label>``, is an indicator (1 favourable, 0 not)
    on the member's own support, read by :func:`indicator_source`, with the member's own
    ``weight``: a cell's reading is as well known as its own low value (judgement: how well the
    readings fix the nearby high is not carried over). Low ground lies close to high ground by
    the deposit evidence's own rule (``proximity.halo``), in three dimensions.

    A high cell stands above the low level as well as at or above its own, as the deposit
    evidence's high does (``proximity.high_ground``), so high and low ground never share a cell.
    A model without contrast, whose two percentiles coincide on a plateau, has no high and no
    halo; without this every cell of it was a high lying at no distance from itself (audit
    DRL-04). ``rule`` (:class:`HaloGround`) says whether the low is strictly below its level,
    as the deposit evidence's is, and whether a high must be a cell the member reads.

    A model that holds no high at all (no contrast, or with ``rule.floored_high`` no high that
    reaches its floor) has no halo ground for the reading to find or rule out, so the indicator
    has shown nothing anywhere (``shown`` zero) and commits nothing either way (audit DRL-09:
    without this a uniform model under its floor, which the direct reading leaves uncommitted,
    counted the whole halo reliability against the target in every cell). With ``negatives``
    ``detection`` (:data:`NEGATIVE_SUPPORT`) a model that holds highs shows each cell not to be
    halo ground only as far as it has measured that: a high the member reads in full, a low
    with no high near it as far as the member's body tests rule out a body at the high's level
    in every cell within ``distance_m`` of it (none where a cell of that neighbourhood is
    untested or off the grid), and any other cell not at all.
    """

    from mining_pipeline.core.interpretation.proximity import halo, high_ground, low_ground

    if negatives not in NEGATIVE_SUPPORT:
        raise ValueError(f"negatives is one of {NEGATIVE_SUPPORT}, not {negatives!r}")
    values = np.asarray(member.values, float)
    supported = np.asarray(member.supported, bool) & np.isfinite(values)
    low_level = _level(values, supported, low_percentile, ranked=ranked)
    high_level = _level(values, supported, high_percentile, ranked=ranked)
    high = high_ground(values, supported, high_level, low_level)
    if rule.floored_high:
        if member.positive is None:
            raise ValueError(
                f"{member.label} is not held to a physical floor, so a high cannot be required "
                "to reach it"
            )
        high &= np.asarray(member.positive, bool)
    low = low_ground(values, supported, low_level, inclusive=rule.low == "at_or_below")
    indicator = halo(cell_centres(grid), high, low, distance_m).astype(float)
    shown = None
    if not high.any():
        shown = np.zeros(len(values))
    elif negatives == "detection":
        shown = np.zeros(len(values))
        shown[high & member.reads()] = 1.0
        lone = low & (indicator == 0.0)
        nearby = ball_minimum(exclusion(member, high_level), grid, distance_m)
        shown[lone] = nearby[lone]
    return GridMember(
        f"{member.label}:{label}", indicator, supported, weight=member.weight, shown=shown
    )


def ball_minimum(values: np.ndarray, grid: VoxelGrid, distance_m: float) -> np.ndarray:
    """Per grid cell, the least of ``values`` over every cell whose centre lies within
    ``distance_m`` of its own, the distance included as ``proximity.within`` includes it; a
    neighbourhood reaching past the grid takes zero there, as ground no test reached."""

    from scipy import ndimage

    from mining_pipeline.core.interpretation.proximity import reach_of

    reach = reach_of(distance_m)
    steps = int(np.floor(reach / grid.cell))
    span = np.arange(-steps, steps + 1)
    i, j, k = np.meshgrid(span, span, span, indexing="ij")
    footprint = np.sqrt(i * i + j * j + k * k) * grid.cell <= reach
    found = ndimage.minimum_filter(
        np.asarray(values, float).reshape(grid.shape),
        footprint=footprint,
        mode="constant",
        cval=0.0,
    )
    return found.reshape(-1)


def host_rock_source(
    name: str,
    classes: np.ndarray,
    weights: np.ndarray,
    labels: Sequence[str],
    grid: VoxelGrid,
    *,
    host_classes: Sequence[int],
    supported: np.ndarray,
    contact_distance_m: float,
    reliability: float,
    absence_reliability: float,
    groups: Sequence[str] | None = None,
) -> SourceModel:
    """Permissive host per geological model: inside a host class or within reach of its contact.

    Each model speaks only where it classifies a cell: a negative class is unknown, so ground a
    model leaves unclassified commits nothing in that model, whatever another model says there.
    A model with no host cell has no contact anywhere, and its classified ground is non-host
    ground like any other; the distance transform of a grid with no host would otherwise find a
    contact at the grid's edge (audit DRL-05).
    """

    from scipy import ndimage

    support = np.asarray(supported, bool)

    def make(row: int):
        def build():
            host = np.isin(classes[row], np.asarray(host_classes))
            seen = support & (np.asarray(classes[row]) >= 0)
            if host.any():
                distance = ndimage.distance_transform_edt(~host.reshape(grid.shape)) * grid.cell
                present = seen & (host | (distance.ravel() <= contact_distance_m))
            else:
                present = np.zeros(host.shape, dtype=bool)
            target = np.where(present, reliability, 0.0)
            against = np.where(seen & ~present, absence_reliability, 0.0)
            return BeliefLayer(f"{name}:{labels[row]}", name, "volume", target, against)

        return build

    return SourceModel(
        name,
        [make(row) for row in range(classes.shape[0])],
        np.asarray(weights, dtype=float),
        list(labels),
        option_groups=list(groups) if groups is not None else None,
    )


def surface_source(
    name: str,
    grid: VoxelGrid,
    *,
    depth: np.ndarray,
    probability: np.ndarray,
    supported: np.ndarray,
    reliability: float,
    decay_lengths_m: Sequence[float],
) -> SourceModel:
    """Surface evidence carried down its column with an exponential decay, one option per length.

    ``probability`` is a per-column (nx, ny) chance of exceeding the anomaly threshold (from
    indicator kriging, say) and ``supported`` where it was estimated with real support; either
    may be stacked per element as (elements, nx, ny), one layer for every element declared. The
    elements of one soil survey are one source, never independent ones, and as in the grade
    model any metal above its fence makes the target: a column's target is the largest chance
    among the elements that support it, and it counts against the target only as far as every
    declared element is known below its fence, so an element that does not reach the column
    leaves it open. Whether a surface anomaly says anything about depth is itself uncertain, so
    each decay length is a competing assumption; a length of zero keeps the evidence in the
    uppermost ground cell only. The source's reading is that largest chance, the same at every
    depth of its column.
    """

    columns = (-1, grid.shape[0], grid.shape[1])
    stacked = np.asarray(probability, float).reshape(columns)
    seen = np.asarray(supported, bool).reshape(columns) & np.isfinite(stacked)
    ok = seen.any(axis=0)
    p = np.where(seen, stacked, -np.inf).max(axis=0)
    # Zero wherever no element is seen, so such a column commits nothing either way.
    known_below = np.where(seen, 1.0 - stacked, 0.0).min(axis=0)
    return _column_source(
        name,
        grid,
        depth=depth,
        target=np.where(ok, p, 0.0),
        against=known_below,
        reliability=reliability,
        decay_lengths_m=decay_lengths_m,
        reading=(
            "the column's largest chance among the soil elements of exceeding its anomaly "
            "threshold, carried down the column",
            np.where(ok, p, np.nan),
        ),
    )


def satellite_source(
    name: str,
    grid: VoxelGrid,
    *,
    depth: np.ndarray,
    support: np.ndarray,
    reliability: float,
    decay_lengths_m: Sequence[float],
) -> SourceModel:
    """Satellite mineral-system evidence carried down its column as soil evidence is.

    ``support`` is per column (nx, ny): the share of the declared assemblage's mineral groups
    anomalous at the surface above it, NaN where none of them is observed. The column's
    uppermost ground cell takes ``reliability * support`` towards the target, carried down by
    each competing decay length as in :func:`surface_source`.

    The source never commits mass against the target. Each group is anomalous only relative to
    its area, above a percentile of its own values there, so a group that is not anomalous is
    weaker than the area's strongest response rather than absent; a group no sensor observed is
    unknown; and cover or weathering can hide an assemblage over mineralisation. None of these
    says the target is not there, so ground without an anomalous group, observed or not, stays
    uncommitted. The source's reading is the column's share, NaN where no group is observed.
    """

    values = np.asarray(support, float).reshape(grid.shape[0], grid.shape[1])
    lent = np.where(np.isfinite(values), np.clip(values, 0.0, 1.0), 0.0)
    return _column_source(
        name,
        grid,
        depth=depth,
        target=lent,
        against=np.zeros_like(lent),
        reliability=reliability,
        decay_lengths_m=decay_lengths_m,
        reading=(
            "the share of the assemblage's mineral groups anomalous at the surface above the "
            "column, carried down the column",
            np.where(np.isfinite(values), np.clip(values, 0.0, 1.0), np.nan),
        ),
    )


def _column_source(
    name: str,
    grid: VoxelGrid,
    *,
    depth: np.ndarray,
    target: np.ndarray,
    against: np.ndarray,
    reliability: float,
    decay_lengths_m: Sequence[float],
    reading: tuple[str, np.ndarray],
) -> SourceModel:
    """Per-column (nx, ny) masses at the surface, carried down each column with an exponential
    decay, one option per length; a length of zero keeps them in the uppermost ground cell.

    ``reading`` describes and gives the per-column (nx, ny) value the masses were made from
    (NaN where none was), which every option reads at every cell below ground of the column."""

    column_target = np.asarray(target, float)[:, :, None]
    column_against = np.asarray(against, float)[:, :, None]
    d = np.asarray(depth, float).reshape(grid.shape)
    below = d > 0
    top = below & ~np.concatenate((below[:, :, 1:], np.zeros_like(below[:, :, :1])), axis=2)
    description, column_reading = reading
    column_values = np.asarray(column_reading, float).reshape(-1)

    def read(cells: np.ndarray) -> np.ndarray:
        # Flat cells run up one column before the next, so a cell's column is its flat index
        # divided by the number of cells in a column.
        cells = np.asarray(cells)
        return np.where(below.reshape(-1)[cells], column_values[cells // grid.shape[2]], np.nan)

    def make(length: float):
        def build():
            if length <= 0:
                weight = top.astype(float)
            else:
                weight = np.where(below, np.exp(-np.maximum(d, 0.0) / length), 0.0)
            scale = reliability * weight
            return BeliefLayer(
                f"{name}:decay{length:g}",
                name,
                "surface",
                (scale * column_target).ravel(),
                (scale * column_against).ravel(),
            )

        return build

    return SourceModel(
        name,
        [make(float(length)) for length in decay_lengths_m],
        np.ones(len(decay_lengths_m)),
        [f"decay {float(length):g} m" for length in decay_lengths_m],
        reading=SourceReading(description, "higher", tuple(read for _ in decay_lengths_m)),
    )


def grade_source(
    name: str,
    *,
    information: np.ndarray,
    probability: np.ndarray,
    reliability: float,
) -> SourceModel:
    """Kriged grades: each element's chance of exceeding its cutoff, committed as far as known.

    ``information`` and ``probability`` are (elements, cells): one minus each element's relative
    kriging variance, and its probability of exceeding its target cutoff. The target is any
    element above its cutoff, so the target mass is the largest ``information * probability``.
    Ground is against the target only where every element is below its cutoff, so the mass
    against is the smallest ``information * (1 - probability)``: an element the data do not
    reach leaves that open rather than counting as below. Where no data reach, nothing is
    committed.
    """

    known = np.clip(np.asarray(information, dtype=float), 0.0, 1.0)
    chance = np.clip(np.asarray(probability, dtype=float), 0.0, 1.0)
    if known.shape != chance.shape or known.ndim != 2 or not known.shape[0]:
        raise ValueError(f"{name}: one information and probability row per element")
    target = reliability * (known * chance).max(axis=0)
    against = reliability * (known * (1.0 - chance)).min(axis=0)
    layer = BeliefLayer(f"{name}:kriged grade", name, "volume", target, against)
    return SourceModel(name, [layer], np.ones(1), ["kriged grade"])


def downhole_source(
    name: str,
    grid: VoxelGrid,
    *,
    cell_draws: np.ndarray,
    favour: np.ndarray,
    reliability: np.ndarray,
    continuity_m: Sequence[float] = (0.0,),
    favour_upper: np.ndarray | None = None,
) -> SourceModel:
    """Downhole samples whose positions are uncertain, as layers of averaged masses.

    ``cell_draws`` is (samples, draws) flat cell indices (-1 outside the grid) for each
    sample's position draws; ``favour`` (samples,) is how strongly each value favours the target
    (0 to 1, e.g. a logistic of the grade against a threshold) and ``reliability`` (samples,)
    its method and verification discount. A sample sits in a cell with the share of draws that
    put it there; within a cell, samples are averaged, so a hole cannot corroborate itself, and
    a cell only partly occupied commits only that share.

    A value partly below detection only bounds the favour: ``favour`` is what the measured value
    supports and ``favour_upper`` (``favour`` when absent) what the value could reach. The target
    takes ``favour`` and the mass against takes one minus ``favour_upper``, so the range between
    them stays uncommitted.

    How far a drilled interval speaks for the ground around it is not known, so each value of
    ``continuity_m`` is a competing option: the sample's share tapers to zero at that distance
    (a compact Wendland kernel), and zero keeps it to the cells it occupies.
    """

    from mining_pipeline.core.geostatistics import wendland

    draws = np.asarray(cell_draws)
    favour = np.asarray(favour, dtype=float)
    upper = favour if favour_upper is None else np.maximum(np.asarray(favour_upper, float), favour)
    count = grid.count
    per_draw = 1.0 / draws.shape[1]
    occupied = [
        np.unique(draws[sample][draws[sample] >= 0], return_counts=True)
        for sample in range(draws.shape[0])
    ]
    layers = []
    for reach in continuity_m:
        steps = int(np.floor(float(reach) / grid.cell))
        span = np.arange(-steps, steps + 1)
        offsets = np.stack(np.meshgrid(span, span, span, indexing="ij"), axis=-1).reshape(-1, 3)
        if reach > 0:
            weights = wendland(np.linalg.norm(offsets, axis=1) * grid.cell, float(reach))
            offsets, weights = offsets[weights > 0], weights[weights > 0]
        else:
            offsets, weights = np.zeros((1, 3), dtype=int), np.ones(1)
        occupancy = np.zeros(count)
        target = np.zeros(count)
        against = np.zeros(count)
        for sample, (cells, hits) in enumerate(occupied):
            if not len(cells):
                continue
            ijk = np.stack(np.unravel_index(cells, grid.shape), axis=1)
            near = ijk[:, None, :] + offsets[None, :, :]
            inside = np.all((near >= 0) & (near < np.asarray(grid.shape)), axis=2)
            safe = np.where(inside[..., None], near, 0)
            flat = np.ravel_multi_index((safe[..., 0], safe[..., 1], safe[..., 2]), grid.shape)
            share = (hits * per_draw)[:, None] * weights[None, :] * inside
            np.add.at(occupancy, flat.ravel(), share.ravel())
            np.add.at(target, flat.ravel(), (share * reliability[sample] * favour[sample]).ravel())
            np.add.at(
                against, flat.ravel(), (share * reliability[sample] * (1 - upper[sample])).ravel()
            )
        # Share-weighted mean of the samples in a cell, times how fully they occupy it.
        seen = occupancy > 0
        scale = np.where(seen, np.minimum(occupancy, 1.0) / np.where(seen, occupancy, 1.0), 0.0)
        layers.append(
            BeliefLayer(
                f"{name}:samples within {float(reach):g} m",
                name,
                "volume",
                target * scale,
                against * scale,
            )
        )
    labels = [f"continuity {float(reach):g} m" for reach in continuity_m]
    return SourceModel(name, layers, np.full(len(layers), 1.0 / len(layers)), labels)


@dataclass(frozen=True, eq=False)
class CrushZone:
    """A crushed or brecciated zone as it was observed, and what is known of its attitude.

    ``path`` holds points (k, 3) along the hole or trench that crossed the zone, at measured
    distances ``along_m`` (k,), so the zone's thickness across any plane follows from the
    direction it was seen in: a vertical hole down a steep fault logs far more metres than the
    fault is thick. ``bounded`` is true where the zone fills the whole observed span (bounds
    drawn on a trench wall); otherwise only an unlocated part of the span is crushed (a log
    description that mentions crushing), and each realisation samples that part's position and
    length within the span.

    ``dip_azimuth_deg``/``dip_deg`` are set only where the zone's own attitude was measured (a
    trench wall); a zone cut by unoriented core leaves them ``None`` and borrows an attitude
    from the measured population in each realisation. ``group`` names the hole or trench that
    saw it, so a held-out hole's own zones can be withheld with its analyses.

    A zone read off a model rather than observed (``modelled_structure``) exists in one
    ``scenario`` only, the option drawn with that model, and commits ``weight`` times the
    source's reliability: its feature's own declared reliability.
    """

    path: np.ndarray
    along_m: np.ndarray
    position_sd_m: float
    group: str
    bounded: bool = True
    dip_azimuth_deg: float | None = None
    dip_deg: float | None = None
    weight: float = 1.0
    scenario: int | None = None

    def __post_init__(self) -> None:
        path = np.asarray(self.path, dtype=float).reshape(-1, 3)
        along = np.asarray(self.along_m, dtype=float).reshape(-1)
        if len(path) < 2 or len(along) != len(path) or (np.diff(along) <= 0).any():
            raise ValueError(f"{self.group}: a zone needs two or more points at rising distances")
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "along_m", along)

    def at(self, distance) -> np.ndarray:
        """Points on the observed path at measured distances (linear between its points)."""

        d = np.asarray(distance, dtype=float)
        return np.stack([np.interp(d, self.along_m, self.path[:, axis]) for axis in range(3)], -1)

    @property
    def observed_length_m(self) -> float:
        return float(self.along_m[-1] - self.along_m[0])


def plane_normal(dip_azimuth_deg, dip_deg) -> np.ndarray:
    """Unit normals (..., 3) of planes dipping ``dip_deg`` towards ``dip_azimuth_deg``."""

    azimuth = np.radians(np.asarray(dip_azimuth_deg, dtype=float))
    dip = np.radians(np.asarray(dip_deg, dtype=float))
    return np.stack(
        (np.sin(dip) * np.sin(azimuth), np.sin(dip) * np.cos(azimuth), np.cos(dip)), axis=-1
    )


def _box_cells(
    axes: Sequence[np.ndarray], shape: tuple[int, int, int], centre: np.ndarray, reach: float
) -> tuple[np.ndarray, np.ndarray]:
    """The cells whose centres lie within ``reach`` of ``centre`` along every axis.

    ``axes`` are the grid's cell-centre coordinates along east, north and up. Returns the
    cells' flat indices, rising, and their (cells, 3) offsets from ``centre``. Each axis is
    searched on its own, so the work grows with the box and not with the grid, however many
    zones and options a large grid holds.
    """

    inside, offsets = [], []
    for axis, middle in zip(axes, centre, strict=True):
        offset = axis - middle
        within = np.flatnonzero(np.abs(offset) <= reach)
        if not within.size:
            return np.zeros(0, dtype=np.int64), np.zeros((0, 3))
        inside.append(within)
        offsets.append(offset[within])
    cells = np.ravel_multi_index(
        tuple(index.ravel() for index in np.meshgrid(*inside, indexing="ij")), shape
    )
    return cells, np.column_stack([o.ravel() for o in np.meshgrid(*offsets, indexing="ij")])


def structural_source(
    name: str,
    grid: VoxelGrid,
    zones: Sequence[CrushZone],
    *,
    attitudes: np.ndarray,
    attitude_sd_deg: float,
    reach_m: Sequence[float],
    draws: int,
    reliability: float,
    minimum_half_width_m: float,
    seed: int = 0,
) -> SourceModel:
    """Ground near an observed crush zone, extended along the zone's plane, supports the target.

    Each zone becomes a plane through the span where it was seen. Its attitude is its own
    measurement or, for unoriented core, one drawn from ``attitudes`` (dip azimuth, dip pairs
    measured on other zones and faults); either is perturbed by ``attitude_sd_deg``. The zone's
    thickness across that plane is the observed span projected on the plane's normal, so the
    apparent length logged down an oblique hole is never taken for true thickness; an unbounded
    zone first draws the crushed part of its span. How far a zone continues is not known, so
    each ``reach_m`` is a competing option. A cell's support is a Gaussian in its distance from
    the plane, with half the true thickness (at least ``minimum_half_width_m``) plus the zone's
    position uncertainty as the width, tapered to zero at the reach beyond the observed span
    along the plane. A crush zone only ever argues for the target: ground with no mapped zone
    is uncommitted, not evidence against. The source's reading is a cell's distance from the
    nearest zone's plane, the plane ending at the option's reach beyond the observed span (NaN
    in a draw of no zone).
    """

    from mining_pipeline.core.geostatistics import wendland

    if not zones:
        raise ValueError("a structural source needs at least one observed zone")
    pool = np.asarray(attitudes, dtype=float).reshape(-1, 2)
    if not len(pool) and any(zone.dip_deg is None for zone in zones):
        raise ValueError("unoriented zones need a measured attitude population to draw from")
    # Cell centres rounded to single precision, which at UTM northings is the nearest half
    # metre. The supports built so far used centres rounded so, and exact ones would shift
    # every zone's support a little, so the rounding is kept to leave results as they are.
    axes = [axis.astype(np.float32).astype(float) for axis in grid.centres()]

    def present(draw: int) -> list[CrushZone]:
        """The zones of this draw: every observed one and the modelled ones of its model."""

        return [zone for zone in zones if zone.scenario is None or zone.scenario == draw]

    def realised(draw: int):
        """Each zone's plane normal and observed crushed segment in one attitude draw."""

        zones = present(draw)
        rng = np.random.default_rng((seed, draw))
        chosen = np.empty((len(zones), 2))
        for index, zone in enumerate(zones):
            if zone.dip_deg is not None and zone.dip_azimuth_deg is not None:
                chosen[index] = (zone.dip_azimuth_deg, zone.dip_deg)
            else:
                chosen[index] = pool[rng.integers(len(pool))]
        chosen += rng.normal(0.0, attitude_sd_deg, chosen.shape)
        # A perturbed dip past vertical is the same plane dipping the other way.
        steep = chosen[:, 1] > 90.0
        chosen[steep, 0] += 180.0
        chosen[steep, 1] = 180.0 - chosen[steep, 1]
        chosen[:, 1] = np.abs(chosen[:, 1])
        normals = plane_normal(chosen[:, 0] % 360.0, chosen[:, 1])
        segments = []
        for zone in zones:
            first, last = float(zone.along_m[0]), float(zone.along_m[-1])
            if not zone.bounded:
                # Somewhere in the span, of some length within it: nothing more is recorded.
                length = rng.uniform(0.0, last - first)
                first = first + rng.uniform(0.0, last - first - length)
                last = first + length
            segments.append(zone.at([first, last]))
        return normals, segments

    def planes(draw: int):
        """Each zone of this draw with its plane's normal, the centre of its crushed segment,
        how far that segment runs along the plane either side of the centre, and the zone's
        half-width across the plane."""

        normals, segments = realised(draw)
        for zone, normal, (start, end) in zip(present(draw), normals, segments, strict=True):
            centre = (start + end) / 2.0
            span = end - start
            across_span = float(span @ normal)
            width = max(abs(across_span) / 2.0, minimum_half_width_m) + zone.position_sd_m
            # How far the observed span itself runs along the plane: the zone is known
            # there, and the reach is counted beyond it.
            in_plane = float(np.linalg.norm(span - across_span * normal)) / 2.0
            yield zone, normal, centre, in_plane, width

    def make(reach: float, draw: int):
        def build():
            support = np.zeros(grid.count)
            for zone, normal, centre, in_plane, width in planes(draw):
                near, offset = _box_cells(axes, grid.shape, centre, reach + in_plane + 3.0 * width)
                if not near.size:
                    continue
                across = offset @ normal
                along = np.linalg.norm(offset - np.outer(across, normal), axis=1)
                value = zone.weight * (
                    np.exp(-0.5 * (across / width) ** 2)
                    * wendland(np.maximum(along - in_plane, 0.0), reach)
                )
                support[near] = np.maximum(support[near], value)
            return BeliefLayer(
                f"{name}:reach {reach:g} m draw {draw}",
                name,
                "volume",
                reliability * support,
                np.zeros(grid.count),
            )

        return build

    def distance(reach: float, draw: int):
        def read(cells: np.ndarray) -> np.ndarray:
            cells = np.asarray(cells)
            index = np.unravel_index(cells.reshape(-1), grid.shape)
            points = np.column_stack([axis[i] for axis, i in zip(axes, index, strict=True)])
            nearest = np.full(len(points), np.inf)
            for _, normal, centre, in_plane, _ in planes(draw):
                offset = points - centre
                across = offset @ normal
                along = np.linalg.norm(offset - np.outer(across, normal), axis=1)
                beyond = np.maximum(along - in_plane - reach, 0.0)
                nearest = np.minimum(nearest, np.hypot(across, beyond))
            return np.where(np.isfinite(nearest), nearest, np.nan).reshape(cells.shape)

        return read

    options, labels, groups, readings = [], [], [], []
    for reach in reach_m:
        for draw in range(int(draws)):
            options.append(make(float(reach), draw))
            readings.append(distance(float(reach), draw))
            labels.append(f"reach {float(reach):g} m, attitudes {draw}")
            groups.append(f"reach {float(reach):g} m")
    return SourceModel(
        name,
        options,
        np.full(len(options), 1.0 / len(options)),
        labels,
        option_groups=groups,
        reading=SourceReading(
            "distance (m) from the cell centre to the nearest zone's plane, the plane carried "
            "along itself as far as the option's reach beyond where the zone was seen",
            "lower",
            tuple(readings),
        ),
    )
