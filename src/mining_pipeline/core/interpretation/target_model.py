"""Target volumes from an ensemble of plausible models of the ground.

No single inversion, geological model or threshold is the ground. A *realisation* picks one
plausible option from every independent source - a weighted geological model, one accepted
member of each geophysical ensemble with one of its competing interpretations, one threshold
bracket - and combines their belief masses cell by cell (see :mod:`volume_stack`). Repeating
that over a stratified sample of realisations gives, for every cell:

* the weighted share of realisations in which its belief reaches the target threshold (its
  *persistence*);
* its mean belief, plausibility and conflict;
* each source's mean committed masses, so a target can say which evidence holds it up.

Target volumes are connected groups of persistent cells. Persistence is a frequency over the
stated set of plausible models, conditional on the priors and weights given to them; it is not
the probability that the ground is mineralised.

A persistence drawn from a finite number of realisations carries a Monte Carlo error, and a
cell near the bar can fall on either side of it with another draw. With a
:class:`PersistenceRule` a cell counts towards a target volume only where its persistence is
decided: the lower end of its interval reaches the bar. Cells that could reach it but are not
decided make *undecided* volumes, reported beside the target volumes and never searched for
holes. Drawn as one stratified design (``systematic``, the method of record), the interval is a
Wilson score interval that treats the realisations as independent draws, which they are not:
a heuristic guard against deciding on too few realisations, not a calibrated confidence. Drawn
as independent replicate designs (``replicates``), it is a Student t interval on the
replicates' persistences, the error estimate of a replicated randomised design.

With :class:`DepositTypes` every realisation also carries a deposit type, drawn first by the
types' prior, and the sources linked to the types draw their options given it: a type that
seldom shows magnetite draws the magnetic reading of a magnetite core seldom. Options are then
no longer drawn independently of each other across the linked sources, and meeting the target
can be likelier under one type than under another.
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import NormalDist

import numpy as np

from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    target_components,
)

__all__ = [
    "ActiveCells",
    "DepositTypes",
    "PackedTargets",
    "PERSISTENCE_SAMPLERS",
    "PersistenceRule",
    "READING_ENDS",
    "VOLUME_ARRAYS",
    "RealisationSet",
    "SourceModel",
    "SourceReading",
    "build_realisations",
    "cell_centres",
    "draw_options",
    "ground_of_cells",
    "grid_cell_index",
    "model_volume_labels",
    "persistence_errors",
    "persistence_rule",
    "realisation_family",
    "stored_volume_labels",
    "target_labels",
    "target_regions",
    "undecided_regions",
    "volume_labels",
]


#: How a run draws its realisations (``targets.persistence_decision.sampler``): ``systematic``,
#: one stratified design whose persistence interval is a Wilson interval, the method of record;
#: or ``replicates``, independent stratified designs whose persistences give a t interval
#: (audit DRL-03).
PERSISTENCE_SAMPLERS = ("systematic", "replicates")


@dataclass(frozen=True)
class PersistenceRule:
    """When a cell's persistence decides whether it reaches the bar.

    A cell is decided above the bar where the lower end of its two-sided ``confidence``
    interval reaches it, and below where the upper end does not; the run draws at least
    :meth:`realisations` so the standard error at the bar is within ``maximum_standard_error``.

    With ``sampler`` ``systematic`` the realisations are one stratified design
    (:func:`draw_options`) and the interval is the Wilson score interval of a binomial share of
    n draws, sqrt(p(1-p)/n) its standard error. The design's draws are not independent: the
    interval is a heuristic guard against deciding on too few realisations, not a calibrated
    confidence (audit DRL-03). With ``replicates`` they are ``replicates`` independent stratified
    designs of equal size, and the interval is the Student t interval (``replicates`` - 1
    degrees of freedom) about their mean persistence, from the spread of the replicates'
    persistences (:attr:`RealisationSet.replicate_error`): the error estimate of a replicated
    randomised design, which needs no assumption of independence within a design.
    """

    maximum_standard_error: float
    confidence: float
    basis: str = ""
    sampler: str = "systematic"
    replicates: int = 20

    def __post_init__(self) -> None:
        if not 0.0 < self.maximum_standard_error < 0.5:
            raise ValueError("the maximum standard error must lie between 0 and 0.5")
        if not 0.0 < self.confidence < 1.0:
            raise ValueError("the confidence must lie strictly between 0 and 1")
        if self.sampler not in PERSISTENCE_SAMPLERS:
            raise ValueError(
                f"the persistence sampler is one of {PERSISTENCE_SAMPLERS}, not {self.sampler!r}"
            )
        if isinstance(self.replicates, bool) or not isinstance(self.replicates, int):
            raise ValueError("the number of replicate designs must be a whole number")
        if self.replicates < 2:
            raise ValueError("a spread needs at least two replicate designs")

    @property
    def z(self) -> float:
        return NormalDist().inv_cdf(0.5 + self.confidence / 2.0)

    @property
    def designs(self) -> int:
        """How many independent designs the realisations are drawn as: one for ``systematic``."""

        return self.replicates if self.sampler == "replicates" else 1

    def whole(self, count: int) -> int:
        """``count`` realisations rounded up to whole designs, each of equal size."""

        return -(-int(count) // self.designs) * self.designs

    def realisations(self, bar: float) -> int:
        """The fewest realisations whose standard error at ``bar`` is within the maximum, in
        whole designs."""

        return self.whole(math.ceil(bar * (1.0 - bar) / self.maximum_standard_error**2))

    def interval(self, model: RealisationSet) -> tuple[np.ndarray, np.ndarray]:
        """Each cell's persistence interval in ``model``, by the rule's sampler."""

        drawn = int(getattr(model, "replicates", 1))
        if drawn != self.designs:
            raise ValueError(
                f"the realisations were drawn as {drawn} design(s) and the {self.sampler} rule "
                f"reads {self.designs}"
            )
        if self.sampler == "systematic":
            return self.bounds(model.persistence, model.count)
        assert model.replicate_error is not None
        from scipy.stats import t

        half = float(t.ppf(0.5 + self.confidence / 2.0, self.designs - 1)) * np.asarray(
            model.replicate_error, dtype=float
        )
        p = np.asarray(model.persistence, dtype=float)
        return np.clip(p - half, 0.0, 1.0), np.clip(p + half, 0.0, 1.0)

    def bounds(self, persistence, count: int) -> tuple[np.ndarray, np.ndarray]:
        """The Wilson score interval of each persistence drawn from ``count`` realisations."""

        p = np.clip(np.asarray(persistence, dtype=float), 0.0, 1.0)
        z2 = self.z**2
        centre = (p + z2 / (2.0 * count)) / (1.0 + z2 / count)
        half = (self.z / (1.0 + z2 / count)) * np.sqrt(
            p * (1.0 - p) / count + z2 / (4.0 * count**2)
        )
        return np.clip(centre - half, 0.0, 1.0), np.clip(centre + half, 0.0, 1.0)

    @staticmethod
    def standard_error(persistence, count: int) -> np.ndarray:
        p = np.asarray(persistence, dtype=float)
        return np.sqrt(p * (1.0 - p) / count)

    def record(self, bar: float, count: int) -> dict:
        return {
            "maximum_standard_error": self.maximum_standard_error,
            "confidence": self.confidence,
            "z": self.z,
            "realisations_required": self.realisations(bar),
            "realisations": count,
            "standard_error_at_bar": float(math.sqrt(bar * (1.0 - bar) / count)),
            "sampler": self.sampler,
            "designs": self.designs,
            "interval": (
                "Wilson score interval over the realisations as if independent: a heuristic "
                "guard, not a calibrated confidence"
                if self.sampler == "systematic"
                else f"Student t interval over {self.designs} independent replicate designs"
            ),
            "basis": self.basis,
        }


def persistence_errors(model: RealisationSet, rule: PersistenceRule | None) -> np.ndarray:
    """Each cell's Monte Carlo standard error of its persistence: the replicates' where the
    realisations were drawn as replicate designs, else that of a binomial share."""

    if rule is not None and rule.sampler == "replicates":
        assert model.replicate_error is not None
        return np.asarray(model.replicate_error, dtype=float)
    return PersistenceRule.standard_error(model.persistence, model.count)


def persistence_rule(targets=None) -> PersistenceRule:
    """The rule of a drill specification's ``targets`` block laid over the processing standard
    (``targets.persistence_decision``); the standard's own where the block holds none (a
    specification read without the standard laid under it, as a fixture builds one)."""

    from mining_pipeline.core.processing_standard import operation_standard, processing_standard

    if targets is None or "persistence_decision" not in targets:
        targets = operation_standard("drilling.calculate")["targets"]
    block = targets["persistence_decision"]
    reasons = processing_standard()["operations"]["drilling.calculate"]["basis"]
    basis = " ".join(
        str(reasons[f"targets.persistence_decision.{key}"])
        for key in ("maximum_standard_error", "confidence", "sampler", "replicates")
        if f"targets.persistence_decision.{key}" in reasons
    )
    return PersistenceRule(
        float(block["maximum_standard_error"]),
        float(block["confidence"]),
        basis,
        sampler=str(block.get("sampler", "systematic")),
        replicates=block.get("replicates", 20),
    )


@dataclass(frozen=True, eq=False)
class ActiveCells:
    """The cells a model build combines: their flat indices and a digest that names the set.

    A source holds its options' masses on one set of cells at a time
    (:meth:`SourceModel.compact`) and must tell another set from it. The digest is taken once
    here, when the set is made: taken in every lookup, hashing the whole index cost more than
    the lookups themselves on a large grid.
    """

    index: np.ndarray
    key: tuple[int, str]

    @classmethod
    def where(cls, mask) -> ActiveCells:
        """The cells at which the flat ``mask`` holds."""

        index = np.flatnonzero(np.asarray(mask, dtype=bool))
        digest = hashlib.blake2b(index.tobytes(), digest_size=16).hexdigest()
        return cls(index, (index.size, digest))


#: Which end of a source's reading the source takes as favourable to the target; ``either`` for
#: a source whose options read it both ways (the magnetics' high and the low beside it).
READING_ENDS = ("higher", "lower", "either")


@dataclass(frozen=True, eq=False)
class SourceReading:
    """What a source reads at a cell before it turns it into belief, option by option.

    ``options`` holds one entry per option of the source, in its order: a function from flat
    cell indices to the reading there (NaN where the option reads nothing), or ``None`` for an
    option that reads nothing anywhere (the magnetics' non-magnetic reading). ``favours`` says
    which end the source takes as favourable (:data:`READING_ENDS`). A reading is only measured
    against the drilled intervals (``core.drilling.source_skill``); no belief is built from it.
    """

    description: str
    favours: str
    options: tuple[Callable[[np.ndarray], np.ndarray] | None, ...]

    def __post_init__(self) -> None:
        if self.favours not in READING_ENDS:
            raise ValueError(f"a reading favours one of {READING_ENDS}, not {self.favours!r}")
        object.__setattr__(self, "options", tuple(self.options))

    def at(self, option: int, cells: np.ndarray) -> np.ndarray:
        """Option ``option``'s reading at the flat ``cells``, as floats, NaN where it has none."""

        cells = np.asarray(cells)
        read = self.options[option]
        if read is None:
            return np.full(cells.shape, np.nan)
        return np.asarray(read(cells), dtype=float).reshape(cells.shape)


@dataclass
class SourceModel:
    """One independent source and its mutually exclusive plausible options.

    Each option is a belief layer or a function that builds one on demand (a geological
    model's host-rock layer, say), so large ensembles need not be held in memory at once.
    ``option_weights`` are the prior or posterior weights of the options; ``option_groups``
    names the interpretation each option belongs to, when telling interpretations apart is part
    of what a drill hole should do (for example, two competing readings of the magnetics).
    """

    name: str
    options: Sequence[BeliefLayer | Callable[[], BeliefLayer]]
    option_weights: np.ndarray
    option_labels: Sequence[str]
    option_groups: Sequence[str] | None = None
    #: Discounting applied to the target mass of every option when the masses are combined. A
    #: rescaled copy (``dataclasses.replace``) shares the stored layers, so refitting a
    #: reliability per hold-out fold does not rebuild them.
    scale: float = 1.0
    #: The same for the mass against the target. Shafer's discounting scales both sides alike;
    #: a source whose non-anomalous reading is weaker evidence than its anomaly (its absence
    #: reliability, ``evidence_sources.absence_share``) scales this side on its own.
    against_scale: float = 1.0
    #: A source whose options were built from the options of another (``follows`` names it):
    #: block ``k`` of its options holds one option per option of that source, in its order, so
    #: a realisation takes the option of the leader's draw in the block its own draw falls in.
    #: The geology's modelled structure follows the geology, so both read one geological model.
    follows: str | None = None
    #: What each option reads at a cell (:class:`SourceReading`), for measuring the source's
    #: skill on its own; ``None`` for a source with no reading but its masses.
    reading: SourceReading | None = None
    _cache: dict[int, BeliefLayer] = field(default_factory=dict, repr=False)
    cache_limit: int = 64
    #: Compact layers by (cell set, option); see :meth:`_hold`.
    _compact: dict[tuple[tuple[int, str], int], tuple[np.ndarray, np.ndarray]] = field(
        default_factory=dict, repr=False
    )
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        weights = np.asarray(self.option_weights, dtype=float)
        if len(weights) != len(self.options) or len(self.option_labels) != len(self.options):
            raise ValueError(f"{self.name}: one weight and one label per option")
        if (weights < 0).any() or weights.sum() <= 0:
            raise ValueError(f"{self.name}: option weights must be nonnegative and not all zero")
        self.option_weights = weights / weights.sum()
        if self.option_groups is not None and len(self.option_groups) != len(self.options):
            raise ValueError(f"{self.name}: one interpretation group per option")
        if not (self.scale >= 0.0 and self.against_scale >= 0.0):
            raise ValueError(f"{self.name}: the discounting scale cannot be negative")
        if self.reading is not None and len(self.reading.options) != len(self.options):
            raise ValueError(f"{self.name}: one reading per option")

    def layer(self, index: int) -> BeliefLayer:
        option = self.options[index]
        if isinstance(option, BeliefLayer):
            return option
        with self._lock:
            if index not in self._cache:
                if len(self._cache) >= self.cache_limit:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[index] = option()
            return self._cache[index]

    def compact(self, index: int, active: ActiveCells) -> tuple[np.ndarray, np.ndarray]:
        """An option's (target, against) masses on the ``active`` cells only, as float32.

        Every option is kept this way once built, so a large grid holds each layer at a fraction
        of its full size and hold-out folds sharing this source build it only once. The full
        layer is not kept. A different ``active`` set clears the store.
        """

        with self._lock:
            if (active.key, index) not in self._compact:
                option = self.options[index]
                self._hold(index, option if isinstance(option, BeliefLayer) else option(), active)
            return self._compact[active.key, index]

    def full_layer(self, index: int, *, keep_for: ActiveCells | None = None) -> BeliefLayer:
        """An option's layer on the whole grid, built for this call and not held here.

        With ``keep_for`` the layer's masses on those cells go into the compact store as it is
        built. A reader that needs the whole layer once (a reliability measured at drilled
        intervals, which can lie outside the cells combined) then does not leave the
        realisations that follow to build the option a second time.
        """

        option = self.options[index]
        if isinstance(option, BeliefLayer):
            return option
        if keep_for is None:
            return option()
        with self._lock:
            layer = option()
            if (keep_for.key, index) not in self._compact:
                self._hold(index, layer, keep_for)
            return layer

    def _hold(self, index: int, layer: BeliefLayer, active: ActiveCells) -> None:
        """Keep a built layer's masses on the ``active`` cells; the caller holds the lock.

        The store holds one set of cells at a time, so layers kept for another set are dropped
        first. Which set it holds is read from its own keys, not from a field of this object: a
        rescaled copy shares the store, and a field would be copied with whatever it held when
        the copy was made, so a copy made before the first layer was stored would empty the
        store the first time it was used.
        """

        if self._compact and next(iter(self._compact))[0] != active.key:
            self._compact.clear()
        self._compact[active.key, index] = (
            np.asarray(layer.target, dtype=float).reshape(-1)[active.index].astype(np.float32),
            np.asarray(layer.against, dtype=float).reshape(-1)[active.index].astype(np.float32),
        )


def draw_options(
    weights_by_source: dict[str, np.ndarray], count: int, rng
) -> dict[str, np.ndarray]:
    """A stratified joint sample: each source's options in proportion to their weights.

    Systematic resampling fixes how often each option appears (to within one draw); an
    independent shuffle per source then pairs them at random, a Latin-hypercube design over
    discrete options. Every draw carries equal weight afterwards.
    """

    if count < 1:
        raise ValueError("at least one realisation is needed")
    return {name: _stratified(weights, count, rng) for name, weights in weights_by_source.items()}


def _stratified(weights, count: int, rng) -> np.ndarray:
    """``count`` draws of one set of options by systematic resampling, in random order."""

    p = np.asarray(weights, dtype=float)
    p = p / p.sum()
    positions = (rng.random() + np.arange(count)) / count
    chosen = np.minimum(np.searchsorted(np.cumsum(p), positions), len(p) - 1)
    return rng.permutation(chosen)


@dataclass(frozen=True, eq=False)
class DepositTypes:
    """The deposit types a realisation is drawn from, and the sources whose options follow them.

    ``names`` are the types and ``prior`` their weights. ``linked`` gives, for each source whose
    options follow the type, the probability of each of its option groups under each type
    (``{source: {group: (types,) array}}``), every type's probabilities summing to one over the
    source's groups. A linked source draws a group by the realisation's type and an option
    within the group by the options' own weights (:meth:`option_weights`), so where the
    source's group shares are the types' mixture of these rows, the options are drawn as often
    over all realisations as the source's own weights draw them.
    """

    names: tuple[str, ...]
    prior: np.ndarray
    linked: Mapping[str, Mapping[str, np.ndarray]]

    def __post_init__(self) -> None:
        if not self.names or len(set(self.names)) != len(self.names):
            raise ValueError("deposit types must be named, each once")
        prior = np.asarray(self.prior, dtype=float)
        if prior.shape != (len(self.names),):
            raise ValueError("one prior weight per deposit type")
        if not np.isfinite(prior).all() or (prior < 0).any() or prior.sum() <= 0:
            raise ValueError("deposit type priors must be finite, nonnegative and not all zero")
        object.__setattr__(self, "prior", prior / prior.sum())
        for source, groups in self.linked.items():
            if not groups:
                raise ValueError(f"{source}: a linked source names its option groups")
            rows = np.array([np.asarray(given, dtype=float) for given in groups.values()])
            if rows.shape != (len(groups), len(self.names)):
                raise ValueError(f"{source}: one probability per deposit type for each group")
            if not np.isfinite(rows).all() or (rows < 0).any():
                raise ValueError(f"{source}: group probabilities must be finite and nonnegative")
            if not np.allclose(rows.sum(axis=0), 1.0, atol=1e-9):
                raise ValueError(f"{source}: every type's group probabilities must sum to one")

    def option_weights(self, source: SourceModel) -> np.ndarray:
        """(types, options): each option's probability under each type, its group's probability
        under the type times its share of its group's weight."""

        if source.option_groups is None:
            raise ValueError(f"{source.name} has no option groups for the deposit types to choose")
        declared = self.linked[source.name]
        labels = np.asarray(source.option_groups, dtype=object)
        present = set(source.option_groups)
        missing = sorted(set(declared) - present)
        if missing:
            raise ValueError(f"the deposit-type link names {missing}, which {source.name} lacks")
        unnamed = sorted(present - set(declared))
        if unnamed:
            raise ValueError(f"the deposit-type link does not name {source.name}'s {unnamed}")
        weights = np.asarray(source.option_weights, dtype=float)
        out = np.zeros((len(self.names), len(weights)))
        for group, given in declared.items():
            members = labels == group
            share = weights[members]
            # A group its source was given no share of keeps its options but not their relative
            # weights; they are drawn alike, as every grouped source weighs its own options.
            within = share / share.sum() if share.sum() > 0 else np.full(share.size, 1 / share.size)
            out[:, members] = np.outer(np.asarray(given, dtype=float), within)
        return out

    def draw(
        self, sources: Sequence[SourceModel], count: int, rng
    ) -> tuple[np.ndarray, dict[str, np.ndarray]]:
        """Each realisation's type and each source's option.

        The types are drawn stratified by the prior. A linked source's options are drawn
        stratified within each type's realisations by :meth:`option_weights`, so each type
        meets each of its readings as often as its row gives it; any other source is drawn as
        :func:`draw_options` draws it.
        """

        if count < 1:
            raise ValueError("at least one realisation is needed")
        kinds = _stratified(self.prior, count, rng)
        draws: dict[str, np.ndarray] = {}
        for source in sources:
            if source.name not in self.linked:
                draws[source.name] = _stratified(source.option_weights, count, rng)
                continue
            given = self.option_weights(source)
            chosen = np.zeros(count, dtype=np.intp)
            for kind in range(len(self.names)):
                rows = np.flatnonzero(kinds == kind)
                if rows.size:
                    chosen[rows] = _stratified(given[kind], rows.size, rng)
            draws[source.name] = chosen
        return kinds, draws


def grid_cell_index(grid: VoxelGrid, xyz) -> np.ndarray:
    """Flat cell index of each point in a voxel grid (east, north, up order), -1 outside."""

    points = np.asarray(xyz, dtype=float).reshape(-1, 3)
    origin = np.asarray(grid.origin, dtype=float)
    shape = np.asarray(grid.shape)
    with np.errstate(invalid="ignore"):
        ijk = np.floor((points - origin) / grid.cell)
    finite = np.isfinite(ijk).all(axis=1)
    ijk = np.where(finite[:, None], ijk, -1).astype(np.int64)
    inside = ((ijk >= 0) & (ijk < shape)).all(axis=1) & finite
    flat = np.full(len(points), -1, dtype=np.int64)
    i, j, k = ijk[inside].T
    flat[inside] = (i * shape[1] + j) * shape[2] + k
    return flat


def cell_centres(grid: VoxelGrid) -> np.ndarray:
    """(cells, 3) cell-centre coordinates in the grid's flat order."""

    return np.column_stack([axis.ravel() for axis in np.meshgrid(*grid.centres(), indexing="ij")])


def ground_of_cells(grid: VoxelGrid, ground: np.ndarray) -> np.ndarray:
    """(cells,) the ground elevation of each cell's column."""

    return np.repeat(np.asarray(ground).reshape(-1, 1), grid.shape[2], axis=1).ravel()


@dataclass(frozen=True, eq=False)
class PackedTargets:
    """Whether each cell is a target in each realisation, held as one bit per cell.

    As booleans the table takes a byte per cell per realisation, 2.5 GB for a million cells
    and 2,500 realisations; packed it takes an eighth of that. It is read like the
    (realisations, cells) boolean array it stands for: ``targets[rows, cells]`` takes any row
    index numpy does with an array of flat cell indices, and returns booleans.
    """

    #: (R, ceil(cells / 8)) uint8: bit ``c % 8`` of byte ``c // 8`` is cell ``c``.
    bits: np.ndarray
    cells: int

    @classmethod
    def empty(cls, count: int, cells: int) -> PackedTargets:
        return cls(np.zeros((count, (cells + 7) // 8), dtype=np.uint8), cells)

    def set_row(self, row: int, target: np.ndarray) -> None:
        """Store one realisation's (cells,) booleans."""

        self.bits[row] = np.packbits(target, bitorder="little")

    @property
    def shape(self) -> tuple[int, int]:
        return int(self.bits.shape[0]), self.cells

    def __getitem__(self, key) -> np.ndarray:
        if not isinstance(key, tuple) or len(key) != 2:
            raise TypeError("a realisation table is read as targets[rows, cells]")
        rows, cells = key
        cells = np.asarray(cells)
        if cells.dtype == bool:
            cells = np.flatnonzero(cells)
        # A dense array would wrap a negative index round to the last cells; here it would read
        # a padding bit of the last byte, so it is refused.
        if cells.size and (cells.min() < 0 or cells.max() >= self.cells):
            raise IndexError("cell indices must lie within the grid")
        bit = np.left_shift(np.uint8(1), (cells & 7).astype(np.uint8))
        return (self.bits[rows, cells >> 3] & bit) != 0

    def __array__(self, dtype=None, copy=None) -> np.ndarray:
        """The whole table as booleans, for comparing small models."""

        dense = np.unpackbits(self.bits, axis=1, count=self.cells, bitorder="little")
        return dense.astype(bool if dtype is None else dtype)


@dataclass(frozen=True)
class RealisationSet:
    grid: VoxelGrid
    #: (R, cells): whether each realisation's combined belief reaches ``belief_threshold``.
    target: PackedTargets
    #: (R,): the geological model each realisation used; indexes ``classes``.
    geology_index: np.ndarray
    #: (G, cells): the loggable class each geological model puts in each cell, -1 where none.
    classes: np.ndarray
    class_names: tuple[str, ...]
    weights: np.ndarray
    #: (R,): which competing interpretation each realisation belongs to.
    groups: np.ndarray
    group_names: tuple[str, ...]
    belief_mean: np.ndarray
    plausibility_mean: np.ndarray
    conflict_mean: np.ndarray
    persistence: np.ndarray
    below_ground: np.ndarray
    source_target_mean: dict[str, np.ndarray]
    source_against_mean: dict[str, np.ndarray]
    belief_threshold: float
    draws: dict[str, np.ndarray]
    #: Per source, the largest target mass any realisation committed in any cell: the most
    #: belief that source can give a cell on its own, to compare with ``belief_threshold``.
    source_largest_target: dict[str, float] = field(default_factory=dict)
    #: The realisation families (:func:`realisation_family`) and each realisation's, as an index
    #: into them; per family, each source's largest target mass and the largest combined belief
    #: any cell reached in any of its realisations.
    families: tuple[str, ...] = ()
    family: np.ndarray | None = None
    family_largest_target: dict[str, dict[str, float]] = field(default_factory=dict)
    family_largest_belief: dict[str, float] = field(default_factory=dict)
    #: The most belief the sources could give any one cell together, each at the largest target
    #: mass it committed in that cell in any realisation (``attainability.attainable_belief``).
    largest_in_one_cell: float = 0.0
    #: The groups of sources combined by the cautious rule before Dempster's rule.
    dependent: tuple[tuple[str, ...], ...] = ()
    #: The deposit types the realisations were drawn from (:class:`DepositTypes`), and each
    #: realisation's, as an index into them; empty and ``None`` where none were.
    deposit_types: tuple[str, ...] = ()
    deposit_type: np.ndarray | None = None
    #: (cells,): each cell's largest combined belief over the realisations, nought above the
    #: ground; ``None`` for a set built before it was kept.
    largest_belief: np.ndarray | None = None
    #: How many independent stratified designs of equal size the realisations were drawn as,
    #: one after another (:class:`PersistenceRule`), and with more than one, (cells,) the
    #: standard error of each cell's persistence from the spread of the designs' persistences.
    replicates: int = 1
    replicate_error: np.ndarray | None = None

    @property
    def count(self) -> int:
        return int(self.target.shape[0])

    def share_by_type(self, flags) -> dict[str, float]:
        """The weighted share of each deposit type's realisations in which ``flags`` (one per
        realisation) holds; types no realisation was drawn as are left out, and without
        deposit types there are none."""

        if self.deposit_type is None:
            return {}
        size = len(self.deposit_types)
        total = np.bincount(self.deposit_type, weights=self.weights, minlength=size)
        held = np.bincount(
            self.deposit_type,
            weights=self.weights * np.asarray(flags, dtype=float),
            minlength=size,
        )
        return {
            name: float(held[k] / total[k])
            for k, name in enumerate(self.deposit_types)
            if total[k] > 0
        }

    def cell_index(self, xyz) -> np.ndarray:
        """Flat cell index of each point, -1 outside the grid."""

        return grid_cell_index(self.grid, xyz)

    def centres(self) -> np.ndarray:
        """(cells, 3) cell-centre coordinates in flat order."""

        e, n, z = self.grid.centres()
        mesh = np.meshgrid(e, n, z, indexing="ij")
        return np.column_stack([axis.ravel() for axis in mesh])


def _follow(sources: Sequence[SourceModel], draws: dict[str, np.ndarray]) -> None:
    """Each following source's draws moved onto its leader's options: the block its own
    stratified draw chose, the leader's option within it."""

    by_name = {source.name: source for source in sources}
    for source in sources:
        if source.follows is None:
            continue
        leader = by_name.get(source.follows)
        if leader is None:
            raise ValueError(f"{source.name} follows {source.follows}, which is not a source")
        size = len(leader.options)
        if len(source.options) % size:
            raise ValueError(f"{source.name}: one block of options per {leader.name} option")
        draws[source.name] = (draws[source.name] // size) * size + draws[leader.name]


def realisation_family(
    sources: Sequence[SourceModel], draws: Mapping[str, np.ndarray], row: int, *, geology: str
) -> str:
    """The family of realisation ``row``: its sources' competing readings (the option groups of
    every grouped source but the geological models and the sources that follow them, such as
    the magnetic readings or a structure's continuity), every geological scenario taken
    together; empty where no source has competing readings."""

    return "; ".join(
        f"{s.name}={s.option_groups[draws[s.name][row]]}"
        for s in sources
        if s.option_groups is not None and geology not in (s.name, s.follows)
    )


def build_realisations(
    grid: VoxelGrid,
    *,
    below_ground: np.ndarray,
    geology: SourceModel,
    classes: np.ndarray,
    class_names: Sequence[str],
    sources: Sequence[SourceModel],
    count: int,
    belief_threshold: float,
    rng,
    progress: Callable[[int, int], None] | None = None,
    dependent: Sequence[Sequence[str]] = (),
    deposit_types: DepositTypes | None = None,
    replicates: int = 1,
) -> RealisationSet:
    """Sample realisations, combine their sources, and summarise every cell.

    ``geology`` is a source like any other whose options are the geological models; its option
    index is also the row of ``classes`` used to predict what a hole would log. ``dependent``
    names groups of sources that are not independent evidence; each group is combined by the
    cautious rule before Dempster's rule (``volume_stack.combine_sources``). The realisations
    are combined on every core (:mod:`combination_kernel`), each cell's numbers those of
    ``combine_sources`` bit for bit.

    With ``deposit_types`` each realisation draws a deposit type first and the linked sources
    their options given it (:meth:`DepositTypes.draw`); the type then leads the realisation's
    interpretation group, so an information gain is about the type as well as the readings.

    With ``replicates`` above one the ``count`` realisations are that many independent designs
    of equal size, each stratified on its own, one after another, and the set keeps each cell's
    standard error from their spread (:attr:`RealisationSet.replicate_error`); with one, the
    single design the method of record draws, bit for bit.
    """

    cells = grid.count
    if replicates < 1 or count % replicates:
        raise ValueError(f"{count} realisations are not {replicates} designs of equal size")
    size = count // replicates
    below = np.asarray(below_ground, bool).reshape(cells)
    if classes.shape != (len(geology.options), cells):
        raise ValueError("classes must hold one row per geological model, one value per cell")
    if not 0.0 < belief_threshold < 1.0:
        raise ValueError("the belief threshold must lie strictly between zero and one")
    every = [geology, *sources]
    names = [source.name for source in every]
    if len(set(names)) != len(names):
        raise ValueError("source names must be unique")
    unknown = sorted({name for group in dependent for name in group} - set(names))
    if unknown:
        raise ValueError(f"dependent sources name no declared source: {', '.join(unknown)}")
    kinds = None
    type_names: tuple[str, ...] = ()
    if deposit_types is None:
        by_source = {s.name: s.option_weights for s in every}
        drawn = [(None, draw_options(by_source, size, rng)) for _ in range(replicates)]
    else:
        unlinked = sorted(set(deposit_types.linked) - set(names))
        if unlinked:
            raise ValueError(f"deposit types are linked to no declared source: {unlinked}")
        type_names = tuple(deposit_types.names)
        drawn = [deposit_types.draw(every, size, rng) for _ in range(replicates)]
        kinds = np.concatenate([found for found, _ in drawn])
    draws = {name: np.concatenate([d[name] for _, d in drawn]) for name in names}
    _follow(every, draws)
    group_labels = []
    for r in range(count):
        parts = [
            f"{s.name}={s.option_groups[draws[s.name][r]]}"
            for s in every
            if s.option_groups is not None
        ]
        if kinds is not None:
            parts.insert(0, f"deposit type={type_names[kinds[r]]}")
        group_labels.append("; ".join(parts) or "all")
    group_names, groups = np.unique(np.asarray(group_labels), return_inverse=True)
    family_labels = []
    for r in range(count):
        parts = [realisation_family(every, draws, r, geology=geology.name)]
        if kinds is not None:
            parts.insert(0, f"deposit type={type_names[kinds[r]]}")
        family_labels.append("; ".join(part for part in parts if part) or "all")
    family_names, family_of = np.unique(np.asarray(family_labels), return_inverse=True)
    # Only cells below ground are combined; everything above stays uncommitted. Working on
    # them alone keeps a large grid's layers and sums in memory. The cells that are not
    # combined are never set in the target table, so they stay false throughout.
    from mining_pipeline.core.interpretation.combination_kernel import combine_realisations

    active = ActiveCells.where(below)
    target = PackedTargets.empty(count, cells)
    sums = combine_realisations(
        every,
        draws,
        family_of,
        len(family_names),
        active,
        target.bits,
        threshold=belief_threshold,
        dependent=dependent,
        progress=progress,
    )
    family_target, family_belief = sums.family_target, sums.family_belief

    def full(values: np.ndarray) -> np.ndarray:
        out = np.zeros(cells)
        out[active.index] = values / count
        return out

    from mining_pipeline.core.interpretation.attainability import attainable_belief

    together = tuple(tuple(group) for group in dependent)
    # Each source's largest target mass in each cell over the realisations, for the most belief
    # the sources could give one cell together.
    cell_largest = {name: sums.largest[k] for k, name in enumerate(names)}
    one_cell = attainable_belief(cell_largest, together)
    weights = np.full(count, 1.0 / count)
    most = np.zeros(cells)
    most[active.index] = sums.largest_belief
    spread = None
    if replicates > 1:
        spread = np.zeros(cells)
        spread[active.index] = _replicate_error(
            target, active.index, replicates, sums.reached / count
        )
    return RealisationSet(
        grid=grid,
        target=target,
        geology_index=np.asarray(draws[geology.name]),
        classes=np.asarray(classes, dtype=np.int8),
        class_names=tuple(class_names),
        weights=weights,
        groups=groups,
        group_names=tuple(str(g) for g in group_names),
        belief_mean=full(sums.belief),
        plausibility_mean=full(sums.plausibility),
        conflict_mean=full(sums.conflict),
        persistence=full(sums.reached),
        below_ground=below,
        source_target_mean={name: full(sums.target[k]) for k, name in enumerate(names)},
        source_against_mean={name: full(sums.against[k]) for k, name in enumerate(names)},
        belief_threshold=belief_threshold,
        draws=draws,
        source_largest_target={
            name: float(family_target[:, k].max()) for k, name in enumerate(names)
        },
        families=tuple(str(name) for name in family_names),
        family=np.asarray(family_of),
        family_largest_target={
            str(family): {name: float(family_target[f, k]) for k, name in enumerate(names)}
            for f, family in enumerate(family_names)
        },
        family_largest_belief={
            str(family): float(family_belief[f]) for f, family in enumerate(family_names)
        },
        largest_in_one_cell=float(np.max(one_cell)) if np.size(one_cell) else 0.0,
        dependent=together,
        deposit_types=type_names,
        deposit_type=kinds,
        largest_belief=most,
        replicates=replicates,
        replicate_error=spread,
    )


def _replicate_error(
    target: PackedTargets, cells: np.ndarray, replicates: int, persistence: np.ndarray
) -> np.ndarray:
    """The standard error of each of ``cells``' persistence (``persistence``, the mean of the
    designs') from the spread of the ``replicates`` equal designs' own, read design by design
    from the target table so that no more than one design is ever unpacked."""

    size = target.shape[0] // replicates
    squares = np.zeros(len(cells))
    for design in range(replicates):
        rows = slice(design * size, (design + 1) * size)
        dense = np.unpackbits(target.bits[rows], axis=1, count=target.cells, bitorder="little")
        own = dense[:, cells].sum(axis=0, dtype=np.int64) / size
        squares += np.square(own - persistence)
    return np.sqrt(squares / (replicates - 1) / replicates)


def decided_cells(
    model: RealisationSet, persistence_threshold: float, rule: PersistenceRule | None
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Each cell's persistence interval (lower, upper) and whether it is decided at or above
    the bar; without a rule the interval is the persistence itself."""

    if rule is None:
        p = np.asarray(model.persistence, dtype=float)
        return p, p, p >= persistence_threshold
    lower, upper = rule.interval(model)
    return lower, upper, lower >= persistence_threshold


#: The arrays of ``Target_Model.npz`` that hold each cell's target and undecided volume number
#: (:func:`volume_labels`). A run written before 11 December 2026 holds neither, and its volumes
#: are outlined again from its persistence (:func:`stored_volume_labels`).
VOLUME_ARRAYS = ("target_volume", "undecided_volume")


def _numbered(
    mask: np.ndarray,
    shape: tuple[int, ...],
    minimum_cells: int,
    *,
    exclude: np.ndarray | None = None,
) -> np.ndarray:
    """Each cell's group number, flat: the 26-connected groups of ``mask`` of at least
    ``minimum_cells`` cells (:func:`~volume_stack.target_components`), numbered from one largest
    first, leaving out every group that holds a cell of ``exclude``."""

    labels, kept = target_components(
        np.asarray(mask, bool).reshape(shape), minimum_cells=minimum_cells
    )
    flat = labels.ravel()
    if exclude is not None:
        held = set(np.unique(flat[exclude]).tolist())
        kept = [label for label in kept if label not in held]
    number = np.zeros(int(flat.max(initial=0)) + 1, np.int32)
    number[kept] = np.arange(1, len(kept) + 1, dtype=np.int32)
    return number[flat]


def target_labels(
    lower: np.ndarray,
    shape: tuple[int, ...],
    *,
    persistence_threshold: float,
    minimum_cells: int,
) -> np.ndarray:
    """Each cell's target volume number, flat in the grid's cell order: ``r`` in every cell of
    ``TV<r>`` and zero elsewhere (:func:`volume_labels`)."""

    return _numbered(np.asarray(lower) >= persistence_threshold, shape, minimum_cells)


def volume_labels(
    lower: np.ndarray,
    upper: np.ndarray,
    shape: tuple[int, ...],
    *,
    persistence_threshold: float,
    minimum_cells: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Each cell's target volume and undecided volume number, the one rule by which the
    calculation and every reader of its run outline them.

    Both are flat in the grid's cell order, ``r`` in every cell of ``TV<r>`` (``UV<r>``) and zero
    elsewhere. A target volume is a 26-connected group of at least ``minimum_cells`` cells whose
    ``lower`` end of the persistence interval reaches ``persistence_threshold``; an undecided
    volume is such a group of cells whose ``upper`` end reaches it, holding no cell of a target
    volume. Each kind is numbered largest first (ties in scan order). Without an interval the
    persistence is both ends, and there is no undecided volume.
    """

    target = target_labels(
        lower, shape, persistence_threshold=persistence_threshold, minimum_cells=minimum_cells
    )
    undecided = _numbered(
        np.asarray(upper) >= persistence_threshold, shape, minimum_cells, exclude=target > 0
    )
    return target, undecided


def model_volume_labels(
    model: RealisationSet,
    *,
    persistence_threshold: float,
    minimum_cells: int,
    rule: PersistenceRule | None,
) -> tuple[np.ndarray, np.ndarray]:
    """:func:`volume_labels` of a realisation set's cells, decided by ``rule``
    (:func:`decided_cells`)."""

    lower, upper, _ = decided_cells(model, persistence_threshold, rule)
    return volume_labels(
        lower,
        upper,
        model.grid.shape,
        persistence_threshold=persistence_threshold,
        minimum_cells=minimum_cells,
    )


def stored_volume_labels(
    arrays, *, persistence_threshold: float, minimum_cells: int
) -> tuple[np.ndarray, np.ndarray | None]:
    """The target and undecided volume numbers of a run's ``Target_Model.npz`` (``arrays``, as
    ``np.load`` gives it).

    A run that stored them (:data:`VOLUME_ARRAYS`) is read as it stored them. A run written before
    is outlined again by :func:`volume_labels` from the interval it stored, with the run's own bar
    and minimum cells; one written before the interval drew its target volumes on the persistence
    itself and outlined no undecided volume, so its undecided numbers are None.
    """

    if VOLUME_ARRAYS[0] in arrays.files:
        return (
            np.asarray(arrays[VOLUME_ARRAYS[0]], np.int32),
            np.asarray(arrays[VOLUME_ARRAYS[1]], np.int32),
        )
    shape = tuple(int(v) for v in arrays["shape"])
    # The run stored its interval in single precision, so a cell within that rounding of the bar
    # can fall on the other side of it than the run decided; that is why a run now stores its
    # numbers. The lower end is compared as stored and the upper end in double precision, as the
    # drill and trench packages read them before, so a sealed run's packages draw the volumes
    # they drew.
    lower = np.asarray(
        arrays["persistence_lower" if "persistence_lower" in arrays.files else "persistence"]
    )
    rule = {"persistence_threshold": persistence_threshold, "minimum_cells": minimum_cells}
    if "persistence_upper" not in arrays.files:
        return target_labels(lower, shape, **rule), None
    return volume_labels(lower, np.asarray(arrays["persistence_upper"], float), shape, **rule)


def target_regions(
    model: RealisationSet,
    *,
    persistence_threshold: float,
    minimum_cells: int,
    known_mass: float = 0.05,
    rule: PersistenceRule | None = None,
):
    """Connected groups of persistent cells, largest first, with what supports each.

    With a ``rule`` a cell counts only where its persistence is decided at or above the bar
    (:func:`decided_cells`). A source *supports* a region where its mean target mass exceeds
    its mean mass against, *opposes* it where the reverse holds by more than ``known_mass``, and
    is *unknown* where it committed less than ``known_mass`` either way.
    """

    import pandas as pd

    lower, _upper, _decided = decided_cells(model, persistence_threshold, rule)
    errors = persistence_errors(model, rule)
    number = target_labels(
        lower,
        model.grid.shape,
        persistence_threshold=persistence_threshold,
        minimum_cells=minimum_cells,
    )
    centres = model.centres()
    regions, rows = [], []
    for rank in range(1, int(number.max(initial=0)) + 1):
        cells = np.flatnonzero(number == rank)
        weight = model.persistence[cells]
        centroid = (centres[cells] * weight[:, None]).sum(axis=0) / weight.sum()
        evidence = {}
        for name in model.source_target_mean:
            t = float(model.source_target_mean[name][cells].mean())
            a = float(model.source_against_mean[name][cells].mean())
            evidence[name] = (
                "unknown"
                if t + a < known_mass
                else "supports"
                if t > a
                else "opposes"
                if a - t > known_mass
                else "neutral"
            )
        elevations = centres[cells, 2]
        region_id = f"TV{rank:02d}"
        regions.append({"region_id": region_id, "cells": cells, "centroid": centroid})
        rows.append(
            {
                "region_id": region_id,
                "cells": int(len(cells)),
                "volume_m3": float(len(cells) * model.grid.cell**3),
                "centroid_easting": float(centroid[0]),
                "centroid_northing": float(centroid[1]),
                "centroid_elevation_m": float(centroid[2]),
                "elevation_p10_m": float(np.percentile(elevations, 10)),
                "elevation_p50_m": float(np.percentile(elevations, 50)),
                "elevation_p90_m": float(np.percentile(elevations, 90)),
                "persistence_mean": float(weight.mean()),
                "persistence_max": float(weight.max()),
                "persistence_lower_min": float(lower[cells].min()),
                "persistence_standard_error_max": float(errors[cells].max()),
                "belief_mean": float(model.belief_mean[cells].mean()),
                "plausibility_mean": float(model.plausibility_mean[cells].mean()),
                "conflict_mean": float(model.conflict_mean[cells].mean()),
                "sources_supporting": sum(v == "supports" for v in evidence.values()),
                "sources_opposing": sum(v == "opposes" for v in evidence.values()),
                "sources_unknown": sum(v == "unknown" for v in evidence.values()),
                **{f"evidence_{name}": state for name, state in evidence.items()},
            }
        )
    columns = [
        "region_id",
        "cells",
        "volume_m3",
        "centroid_easting",
        "centroid_northing",
        "centroid_elevation_m",
        "elevation_p10_m",
        "elevation_p50_m",
        "elevation_p90_m",
        "persistence_mean",
        "persistence_max",
        "persistence_lower_min",
        "persistence_standard_error_max",
        "belief_mean",
        "plausibility_mean",
        "conflict_mean",
        "sources_supporting",
        "sources_opposing",
        "sources_unknown",
        *(f"evidence_{name}" for name in model.source_target_mean),
    ]
    return regions, pd.DataFrame(rows, columns=columns)


#: The columns of :func:`undecided_regions`, so a run with none still writes them.
UNDECIDED_COLUMNS = (
    "region_id",
    "status",
    "cells",
    "decided_cells",
    "centroid_easting",
    "centroid_northing",
    "centroid_elevation_m",
    "persistence_max",
    "persistence_lower_max",
    "persistence_upper_max",
    "persistence_standard_error_max",
)


def undecided_regions(
    model: RealisationSet,
    *,
    persistence_threshold: float,
    minimum_cells: int,
    rule: PersistenceRule,
):
    """Groups of cells that could make a target volume but are not decided to.

    A group is the 26-connected cells whose persistence interval reaches the bar at its upper
    end, at least ``minimum_cells`` of them, holding no target volume (:func:`target_regions`):
    the realisations cannot tell whether a volume is there, so it is reported as undecided
    (``UV01``, largest first) and searched for no hole.
    """

    import pandas as pd

    lower, upper, decided = decided_cells(model, persistence_threshold, rule)
    errors = persistence_errors(model, rule)
    _, number = volume_labels(
        lower,
        upper,
        model.grid.shape,
        persistence_threshold=persistence_threshold,
        minimum_cells=minimum_cells,
    )
    centres = model.centres()
    rows = []
    for rank in range(1, int(number.max(initial=0)) + 1):
        cells = np.flatnonzero(number == rank)
        weight = np.maximum(model.persistence[cells], 1e-9)
        centroid = (centres[cells] * weight[:, None]).sum(axis=0) / weight.sum()
        rows.append(
            {
                "region_id": f"UV{rank:02d}",
                "status": "undecided",
                "cells": int(len(cells)),
                "decided_cells": int(decided[cells].sum()),
                "centroid_easting": float(centroid[0]),
                "centroid_northing": float(centroid[1]),
                "centroid_elevation_m": float(centroid[2]),
                "persistence_max": float(model.persistence[cells].max()),
                "persistence_lower_max": float(lower[cells].max()),
                "persistence_upper_max": float(upper[cells].max()),
                "persistence_standard_error_max": float(errors[cells].max()),
            }
        )
    return pd.DataFrame(rows, columns=list(UNDECIDED_COLUMNS))
