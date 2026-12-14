"""How much a planned hole would tell us: expected information gain over competing models.

Each plausible model (a realisation) predicts what a hole would meet in each depth bin - a
geological class, whether the bin is in the realisation's target - and the realisations are
grouped into the interpretations we want to tell apart. A hole whose log would differ between
interpretations is informative; one that every interpretation predicts the same way is not,
however good its expected intersection. The information gain is the mutual information
between the interpretation and the logged outcome (Lindley, 1956):

    I(K; Y) = sum_k w_k sum_y p(y | k) log[p(y | k) / p(y)]

in nats. What a hole logs is not what a realisation predicts: a class can be misread, and a
realisation's target (where its combined belief reaches the cutoff) is not something core
shows. The log shows whether a bin's analyses are mineralised, which a target bin is more often
than other ground but not always. :class:`LoggingChannel` gives how each bin is read, and the
gain is that of the logged readings, so it measures what the hole's log and assays would tell,
not how far apart the interpretations' belief maps lie. The inner sums run exactly over the
finite set of distinct predicted logs; only the outer expectation over readings is sampled.

Designs are chosen on differences between gains, and those differences are small beside the
sampling error of one estimate. Every estimate therefore draws from a stream fixed by its
``seed``: estimates made on one seed sample the same realisations and read the bins they share
alike, so their sampling errors largely cancel in a difference (common random numbers), and two
identical designs get the same gain.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.values import optional_finite

__all__ = [
    "INFORMATION_MEANING",
    "InformationGain",
    "LoggingChannel",
    "expected_information_gain",
    "information_words",
    "entropy_share",
    "information_cell",
    "interpretation_entropy",
    "joint_predictions",
    "log_likelihoods",
    "logging_channel",
    "read_logs",
    "reading_note",
    "realised_information",
]

#: Sampled outcomes are scored this many at a time. The work arrays hold one row per sampled
#: outcome and one column per distinct predicted log, so scoring them all at once would need
#: memory in proportion to the sample count; in blocks an estimate needs no more than a
#: 512-sample one did, however many samples it takes.
_BLOCK = 512


@dataclass(frozen=True)
class LoggingChannel:
    """How a hole's log reads one bin, given what a realisation predicts there.

    A realisation predicts each bin's class category (a geological class, or outside the model)
    and whether its target is there, coded ``category * 2 + flag``. The log reads the two
    independently:

    - the class is logged right with probability ``1 - class_error`` and otherwise as any one
      of the other class categories, each alike;
    - the target is not logged, because belief at the cutoff is not a probability of
      mineralisation. The log shows whether the bin's analyses are mineralised: with
      probability ``on_target`` where the target is there and ``off_target`` where it is not.

    Declared, the two chances are a base rate ``b`` and a reliability ``r``, the lift of the
    chance on target over it (:meth:`declared`; the measure of
    ``source_calibration.fit_reliability``): ``off_target = b`` and ``on_target = b + r(1 - b)``.
    Estimated from drilled intervals, each is measured on its own (:func:`logging_channel`),
    and ``on_target`` may then fall below ``off_target``.

    The defaults read every bin as predicted.
    """

    class_error: float = 0.0
    on_target: float = 1.0
    off_target: float = 0.0

    def __post_init__(self):
        if not 0.0 <= self.class_error < 1.0:
            raise ValueError("the class error must lie in [0, 1)")
        if not 0.0 <= self.on_target <= 1.0 or not 0.0 <= self.off_target <= 1.0:
            raise ValueError("the chances of a bin logged mineralised must lie in [0, 1]")

    @classmethod
    def declared(cls, class_error: float, base_rate: float, reliability: float) -> LoggingChannel:
        """The channel of a declared base rate and reliability."""

        if not 0.0 <= reliability <= 1.0:
            raise ValueError("a declared reliability must lie in [0, 1]")
        return cls(class_error, base_rate + reliability * (1.0 - base_rate), base_rate)

    @property
    def reliability(self) -> float | None:
        """The lift of the chance on target over the chance off it, ``None`` where the target
        reads worse than chance (or every bin off target is mineralised)."""

        if self.on_target < self.off_target or self.off_target >= 1.0:
            return None
        return (self.on_target - self.off_target) / (1.0 - self.off_target)

    @property
    def exact(self) -> bool:
        """Whether every bin is read as predicted, so that a gain needs no sampling."""

        return self.class_error == 0.0 and self.on_target == 1.0 and self.off_target == 0.0


@dataclass(frozen=True)
class InformationGain:
    """An expected information gain in nats, with the Monte Carlo error of its estimate.

    ``standard_error`` is the standard error of the mean over the ``samples`` sampled outcomes;
    both are zero for a value computed exactly (every bin read as predicted). ``terms`` holds
    each sampled outcome's contribution, whose mean is the estimate.
    """

    nats: float
    standard_error: float = 0.0
    samples: int = 0
    terms: np.ndarray | None = field(default=None, repr=False, compare=False)

    def minus(self, other: InformationGain | None) -> InformationGain:
        """The gain this adds to ``other`` (nothing, when ``other`` is ``None``).

        Where both were estimated on one seed with the same sample count their samples pair, so
        the error of the difference is that of the paired differences, which is what common
        random numbers buy. Otherwise the two errors are independent and combine.
        """

        if other is None:
            return self
        nats = self.nats - other.nats
        mine, theirs = self.terms, other.terms
        if mine is not None and theirs is not None and len(mine) == len(theirs):
            paired = mine - theirs
            return InformationGain(nats, _standard_error(paired), len(paired), paired)
        error = math.hypot(self.standard_error, other.standard_error)
        return InformationGain(nats, error, min(self.samples, other.samples))


def _standard_error(terms: np.ndarray) -> float:
    return float(np.std(terms, ddof=1) / math.sqrt(len(terms))) if len(terms) > 1 else 0.0


def _grouped(predictions, weights, groups):
    """The distinct predicted logs, each realisation's log and group, the normalised weights and
    each log's weight in each group."""

    rows = np.asarray(predictions)
    if rows.ndim != 2:
        raise ValueError("predictions are one row of bin outcomes per realisation")
    w = np.asarray(weights, dtype=float)
    if len(w) != len(rows) or (w < 0).any() or w.sum() <= 0:
        raise ValueError("one nonnegative weight per realisation, with a positive sum")
    w = w / w.sum()
    labels = np.arange(len(rows)) if groups is None else np.asarray(groups)
    _, group_index = np.unique(labels, return_inverse=True)
    patterns, pattern_index = np.unique(rows, axis=0, return_inverse=True)
    pattern_index = pattern_index.ravel()
    by_group = np.zeros((len(patterns), int(group_index.max()) + 1))
    np.add.at(by_group, (pattern_index, group_index), w)
    return patterns, pattern_index, group_index, w, by_group


def _one_hot(rows, categories: int) -> np.ndarray:
    count, bins = rows.shape
    encoded = np.zeros((count, bins * categories), dtype=np.float32)
    encoded[np.arange(count)[:, None], np.arange(bins)[None, :] * categories + rows] = 1.0
    return encoded


def _counted(count: np.ndarray, probability: float) -> np.ndarray:
    """``count * log(probability)``: nothing where nothing is counted, and minus infinity where
    a reading the channel cannot make is counted."""

    if probability > 0.0:
        return np.asarray(count, dtype=np.float64) * math.log(probability)
    return np.where(count > 0, -np.inf, 0.0)


@dataclass(frozen=True)
class _Encoded:
    """The distinct predicted logs as the likelihood reads them, encoded once per estimate."""

    classes: np.ndarray
    flags: np.ndarray
    flag_counts: np.ndarray

    @classmethod
    def of(cls, patterns: np.ndarray, classes: int) -> _Encoded:
        flags = (patterns % 2).astype(np.float32)
        return cls(_one_hot(patterns // 2, classes).T, flags.T, flags.sum(axis=1))


def _log_likelihood(observed, encoded: _Encoded, channel: LoggingChannel, classes: int):
    """log p(observed | pattern) for every observed row against every pattern (N, U).

    The log-likelihood is the sum over bins of the log channel probability of the bin's reading
    given the pattern's bin. The channel reads class and flag independently, so the sum needs
    only how many bins' classes match (``same``) and how many bins fall in each of the four
    combinations of logged mineralised and predicted target, which follow from the bins both
    logged and predicted (``both``) and the two totals. ``same`` and ``both`` are counted by
    products of one-hot encodings, a matrix multiply each instead of an (N, U, B) comparison;
    they are whole numbers, which single precision holds exactly whatever the order of the sum.
    """

    bins = observed.shape[1]
    logged = (observed % 2).astype(np.float32)
    both = logged @ encoded.flags
    logged_count = logged.sum(axis=1, dtype=np.float64)[:, None]
    target_count = encoded.flag_counts.astype(np.float64)[None, :]
    same = _one_hot(observed // 2, classes) @ encoded.classes if classes > 1 else None
    # With one class category no class can be misread (the class error must then be zero), so
    # the class term is nothing: log 1 for "wrong" keeps it out of the constant below.
    rates = {
        "right": 1.0 - channel.class_error,
        "wrong": channel.class_error / (classes - 1) if classes > 1 else 1.0,
        "hit": channel.on_target,
        "miss": 1.0 - channel.on_target,
        "false": channel.off_target,
        "barren": 1.0 - channel.off_target,
    }
    if min(rates.values()) > 0.0:
        # With every reading possible the sum is linear in the counts, which takes a few
        # passes over the (N, U) array where the term-by-term sum below takes three times as
        # many; the estimate's time is mostly these passes.
        log = {key: math.log(value) for key, value in rates.items()}
        log_like = both * np.float64(log["hit"] - log["false"] - log["miss"] + log["barren"])
        if same is not None:
            log_like += same * np.float64(log["right"] - log["wrong"])
        log_like += logged_count * (log["false"] - log["barren"])
        log_like += target_count * (log["miss"] - log["barren"]) + bins * (
            log["wrong"] + log["barren"]
        )
        return log_like
    log_like = np.zeros((len(observed), encoded.flags.shape[1]))
    if same is not None:
        log_like += _counted(same, rates["right"])
        log_like += _counted(bins - same, rates["wrong"])
    log_like += _counted(both, rates["hit"])
    log_like += _counted(logged_count - both, rates["false"])
    log_like += _counted(target_count - both, rates["miss"])
    log_like += _counted(bins - logged_count - target_count + both, rates["barren"])
    return log_like


def _read(truth, class_uniform, flag_uniform, channel: LoggingChannel, classes: int):
    """The logged outcome of each predicted bin, read through ``channel`` with the uniform
    numbers given for each bin."""

    category, flag = truth // 2, truth % 2
    if channel.class_error > 0.0:
        misread = class_uniform < channel.class_error
        # Below the error, the number's place within it names which other category is logged.
        shift = 1 + np.floor(class_uniform / channel.class_error * (classes - 1)).astype(np.int64)
        category = np.where(misread, (category + shift) % classes, category)
    # One number reads the bin whether the target is there or not, so two logs that differ only
    # in a bin's flag read it alike unless the number falls between the two chances.
    mineralised = flag_uniform < np.where(flag == 1, channel.on_target, channel.off_target)
    return category * 2 + mineralised


def read_logs(predicted, uniform, channel: LoggingChannel, classes: int) -> np.ndarray:
    """What a hole logs where its realisations predict ``predicted`` (N, B), read bin by bin
    through ``channel`` with ``uniform`` (at least B bins, 2, N): the numbers of a bin's class
    and of its flag, laid out as :func:`expected_information_gain` draws them."""

    predicted = np.asarray(predicted)
    bins = predicted.shape[1]
    return _read(predicted, uniform[:bins, 0].T, uniform[:bins, 1].T, channel, classes)


def log_likelihoods(observed, patterns, channel: LoggingChannel, classes: int) -> np.ndarray:
    """``log p(observed | pattern)`` of every logged row of ``observed`` (N, B) under every
    predicted log of ``patterns`` (U, B), read through ``channel``: (N, U)."""

    patterns = np.asarray(patterns)
    return _log_likelihood(np.asarray(observed), _Encoded.of(patterns, classes), channel, classes)


def expected_information_gain(
    predictions,
    weights,
    groups=None,
    *,
    classes: int,
    channel: LoggingChannel = LoggingChannel(),
    samples: int = 4096,
    seed=0,
) -> InformationGain:
    """Mutual information (nats) between the interpretation group and the logged outcome.

    ``predictions`` is (R, B) integers ``category * 2 + flag``, with ``category`` one of
    ``classes`` class categories and ``flag`` 1 where the realisation's target is in the bin.
    With ``groups=None`` every realisation is its own group, which measures how much the hole
    narrows the whole set of plausible models. Where ``channel`` reads every bin as predicted
    the value is exact; otherwise the expectation over the readings is estimated from
    ``samples`` draws and returned with its standard error.

    ``seed`` fixes the stream the draws come from (anything ``numpy.random.default_rng``
    takes). Each draw is a realisation, taken by its weight, whose predicted log is read bin by
    bin. Estimates made on one seed over the same realisations and weights draw the same
    realisations, and a bin at the same place in two logs is read with the same random numbers,
    so designs to be compared, and a programme with and without one more hole, must share a
    seed.
    """

    if classes < 1:
        raise ValueError("an outcome needs at least one class category")
    if channel.class_error and not channel.class_error < (classes - 1) / classes:
        raise ValueError("the class error must be below the rate of a random guess")
    patterns, pattern_index, group_index, w, by_group = _grouped(predictions, weights, groups)
    if patterns.size and ((patterns < 0) | (patterns >= 2 * classes)).any():
        raise ValueError("predicted outcomes must lie in [0, 2 * classes)")
    pattern_weights = by_group.sum(axis=1)
    group_weights = by_group.sum(axis=0)
    if channel.exact:
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = by_group / (pattern_weights[:, None] * group_weights[None, :])
            terms = np.where(by_group > 0, by_group * np.log(ratio), 0.0)
        return InformationGain(float(max(terms.sum(), 0.0)))
    if samples < 2:
        raise ValueError("an estimate and its standard error need at least two samples")
    generator = np.random.default_rng(seed)
    # A drawn realisation brings its predicted log and its group together, in proportion to
    # that log's weight in that group, and is the same draw for every design on this seed.
    realisation = generator.choice(len(w), size=samples, p=w)
    # Two uniform numbers per bin and draw, one for the class and one for the flag. Filled bin
    # by bin, the numbers of a log's first bins do not depend on how many bins follow them, so
    # two logs that begin with the same bins (a programme, and the programme with one more
    # hole) have those bins read alike.
    uniform = generator.random((patterns.shape[1], 2, samples))
    observed = read_logs(patterns[pattern_index[realisation]], uniform, channel, classes)
    group_of = group_index[realisation]
    conditional_weights = by_group / group_weights[None, :]
    encoded = _Encoded.of(patterns, classes)
    terms = np.empty(samples)
    for start in range(0, samples, _BLOCK):
        block = slice(start, start + _BLOCK)
        # A reading always has a finite likelihood under the log it was read from, so every
        # row's peak is finite and the impossible patterns fall to zero weight.
        log_like = _log_likelihood(observed[block], encoded, channel, classes)
        peak = log_like.max(axis=1, keepdims=True)
        scaled = np.exp(log_like - peak)
        marginal = np.log(scaled @ pattern_weights)
        conditional = np.log(np.sum(scaled * conditional_weights[:, group_of[block]].T, axis=1))
        terms[block] = conditional - marginal
    return InformationGain(
        float(max(terms.mean(), 0.0)), _standard_error(terms), int(samples), terms
    )


def logging_channel(
    search, target_fraction=None, mineralised=None
) -> tuple[LoggingChannel, dict[str, Any]]:
    """The channel a run reads its logs through, and the record of where its values came from.

    ``search`` holds the declared settings (``contracts.TrajectorySearch``): ``logging_error``
    for the classes, and ``mineralised_base_rate`` (``b``), ``target_reliability`` (``r``) and
    ``target_prior_count`` (``k``) for the target. ``target_fraction`` is, for each drilled
    interval, the share ``f`` of the realisations of a model built without that interval's hole
    whose target covers it, and ``mineralised`` (``y``) whether the interval's analyses reach
    the outcome level (``drill_holdout.holdout_predictions``). Each chance is the mineralised
    share of the intervals on its side of the target, an interval counting on each side in
    proportion to its cover, shrunk towards its declared value by ``k`` intervals::

        on_target  = (sum f y + k (b + r (1 - b))) / (sum f + k)
        off_target = (sum (1 - f) y + k b) / (sum (1 - f) + k)

    the means of Beta priors of strength ``k`` centred on the declared chances. With no prior
    and no interval on one side, that side's declared chance stands. The intervals are
    withheld because a model built with a hole's analyses puts its target where those analyses
    are mineralised, and would grade itself. Without a withheld interval inside the grid both
    declared chances stand, and the record says why.

    An ``on_target`` below ``off_target`` says the target reads worse than chance, and is
    kept: the gain still measures how far the logs set the interpretations apart, and the
    record and the run's note say so.

    Judgement: intervals are composites of the analyses while a log is read in ``bin_m`` bins,
    and the chances are taken to hold for a bin as for an interval.
    """

    declared_off = float(search.mineralised_base_rate)
    declared_reliability = float(search.target_reliability)
    prior = float(search.target_prior_count)
    declared_on = declared_off + declared_reliability * (1.0 - declared_off)
    record: dict[str, Any] = {
        "class_error": float(search.logging_error),
        "declared_base_rate": declared_off,
        "declared_reliability": declared_reliability,
        "declared_on_target": declared_on,
        "prior_count": prior,
    }
    fraction = np.asarray([] if target_fraction is None else target_fraction, dtype=float)
    scored = np.isfinite(fraction)
    if not scored.any():
        channel = LoggingChannel(record["class_error"], declared_on, declared_off)
        reason = (
            "no withheld interval lies inside the grid"
            if len(fraction)
            else "no drilled interval was withheld and predicted"
        )
        return channel, {
            **record,
            "target_reading": "declared",
            "on_target": channel.on_target,
            "off_target": channel.off_target,
            "implied_reliability": declared_reliability,
            "worse_than_chance": False,
            "basis": f"Declared in designs.search, because {reason}: the drilling measures "
            "neither chance.",
        }
    f = np.clip(fraction[scored], 0.0, 1.0)
    y = np.asarray(mineralised, dtype=bool)[scored].astype(float)

    def shrunk(hits: float, support: float, centre: float) -> float:
        total = support + prior
        return (hits + prior * centre) / total if total > 0 else centre

    support = {
        "target_support": float(f.sum()),
        "target_support_mineralised": float((f * y).sum()),
        "outside_support": float((1.0 - f).sum()),
        "outside_support_mineralised": float(((1.0 - f) * y).sum()),
    }
    channel = LoggingChannel(
        record["class_error"],
        shrunk(support["target_support_mineralised"], support["target_support"], declared_on),
        shrunk(support["outside_support_mineralised"], support["outside_support"], declared_off),
    )
    worse = channel.on_target < channel.off_target
    basis = (
        "Estimated on the drilled intervals, each predicted by a model built without its hole: "
        "the chance on target is the mineralised share of the intervals weighted by the share of "
        "realisations whose target covers them, the chance off target the share weighted by the "
        "rest, each shrunk towards its declared value by the prior count."
    )
    if worse:
        basis += (
            " The target reads worse than chance, mineralised less often inside it than outside;"
            " the gains still measure how far the logs set the interpretations apart."
        )
    return channel, {
        **record,
        "target_reading": "fitted",
        "on_target": channel.on_target,
        "off_target": channel.off_target,
        "implied_reliability": channel.reliability,
        "worse_than_chance": worse,
        "intervals": int(scored.sum()),
        "mineralised_intervals": int(y.sum()),
        **support,
        "basis": basis,
    }


#: What a gain in nats means, said once where a sheet gives several (:func:`information_words`).
INFORMATION_MEANING = (
    "the expected information gain is how much the logging is expected to lower the uncertainty "
    "among the competing interpretations, measured as the entropy of their weights in nats "
    "(natural-logarithm units; Lindley 1956): 0 nats tells nothing about them, and a gain as "
    "large as their whole entropy would settle them; where a run records that entropy, the "
    "gain's share of it is the part of the uncertainty the logging is expected to remove"
)


def interpretation_entropy(weights, groups=None) -> float:
    """The entropy (nats) of the interpretation groups' weights, each group weighing the sum of
    its realisations' ``weights`` (every realisation its own group where ``groups`` is None):
    all the uncertainty an information gain about them could remove, the largest gain any
    logging could have."""

    w = np.asarray(weights, dtype=float)
    labels = np.arange(len(w)) if groups is None else np.asarray(groups)
    _, index = np.unique(labels, return_inverse=True)
    mass = np.bincount(index.ravel(), weights=w / w.sum())
    mass = mass[mass > 0]
    return float(-(mass * np.log(mass)).sum())


def information_words(
    nats: Any,
    spec: str = ".3f",
    *,
    what: str = "the competing interpretations",
    error: Any = None,
    entropy: Any = None,
    groups: Any = None,
) -> str:
    """An expected information gain in words a geologist reads: how many nats of information a
    hole's or a trench's logging is expected to give about the competing interpretations
    (``what``, "them" where the sentence has named them), with its standard ``error`` where
    given. A gain that rounds to nought at ``spec`` tells nothing about them.

    Given the interpretations' prior ``entropy`` (:func:`interpretation_entropy`) over their
    number of ``groups``, the words also give the gain's share of that entropy, I/H, the part of
    all the uncertainty among them that the logging is expected to remove (:func:`entropy_share`).
    The gain is stated in nats and as that share only: no other share of the interpretations is
    defined by it."""

    value = optional_finite(nats)
    if value is None:
        return "information gain not recorded"
    spread = optional_finite(error)
    error_words = f"standard error {spread:{spec}} nats" if spread is not None else ""
    if float(format(value, spec)) <= 0.0:
        return f"expected to tell nothing about {what} (information gain {value:{spec}} nats" + (
            f", {error_words})" if error_words else ")"
        )
    words = f"expected to give {value:{spec}} nats of information about {what}" + (
        f" ({error_words})" if error_words else ""
    )
    share = entropy_share(value, entropy)
    if share is None:
        return words
    counted = f" among {int(groups):,} interpretation groups" if groups else ""
    return f"{words}, {share} of the {float(entropy):.2f} nats of uncertainty{counted}"


def information_cell(nats: Any, spec: str = ".3f", *, entropy: Any = None) -> str:
    """A table's cell for an expected information gain, as :func:`information_words` states
    it: its nats, with its share of the interpretations' prior ``entropy`` where given
    ("2.584 nats; 38% of 6.81"), "none (0.000 nats)" where it rounds to nought at ``spec``,
    and a dash where it is not recorded."""

    value = optional_finite(nats)
    if value is None:
        return "-"
    if float(format(value, spec)) <= 0.0:
        return f"none ({value:{spec}} nats)"
    share = entropy_share(value, entropy)
    return f"{value:{spec}} nats" + (f"; {share} of {float(entropy):.2f}" if share else "")


def entropy_share(nats: float, entropy: Any) -> str | None:
    """An expected information gain's share of the interpretations' prior ``entropy``, I/H, as a
    percentage ("38%", "under 1%"); ``None`` where no positive entropy is given. A gain cannot
    exceed the entropy it is about, so a share past one (sampling error) is stated as 100%."""

    prior = optional_finite(entropy)
    if prior is None or prior <= 0.0:
        return None
    share = min(nats / prior, 1.0)
    return "under 1%" if 0.0 < share < 0.005 else f"{share:.0%}"


def reading_note(reading: dict[str, Any]) -> str:
    """How the information gains read a logged bin, and where that came from, in words."""

    rates = (
        f"a bin inside a realisation's target logged mineralised with probability "
        f"{reading['on_target']:.3f} and any other bin with {reading['off_target']:.3f}"
    )
    if reading["target_reading"] != "fitted":
        return f"Information gains read {rates}. {reading['basis']}"
    estimated = (
        f"Information gains read {rates}, estimated on {reading['intervals']} withheld drilled "
        f"intervals ({reading['mineralised_intervals']} mineralised): "
        f"{reading['target_support_mineralised']:.1f} of {reading['target_support']:.1f} "
        f"intervals' worth inside the target and {reading['outside_support_mineralised']:.1f} "
        f"of {reading['outside_support']:.1f} outside it, each shrunk towards the declared "
        f"{reading['declared_on_target']:.3f} and {reading['declared_base_rate']:.3f} by "
        f"{reading['prior_count']:g} intervals."
    )
    if reading["worse_than_chance"]:
        return (
            f"{estimated} The target reads worse than chance, mineralised less often inside it "
            "than outside; the gains still measure how far the logs set the interpretations "
            "apart."
        )
    return (
        f"{estimated} The implied reliability is {reading['implied_reliability']:.3f} against "
        f"the declared {reading['declared_reliability']:g}."
    )


def joint_predictions(*holes):
    """Predicted logs of several holes side by side, so their joint information can be scored."""

    if not holes:
        raise ValueError("at least one hole's predictions are needed")
    rows = {np.asarray(h).shape[0] for h in holes}
    if len(rows) != 1:
        raise ValueError("every hole must be predicted by the same realisations")
    return np.concatenate([np.asarray(h) for h in holes], axis=1)


def realised_information(posterior, prior=None) -> float:
    """How far evidence moved a set of weights: KL(posterior || prior) in nats.

    ``sum_r w_r log(w_r / p_r)`` (Kullback and Leibler 1951, Annals of Mathematical Statistics
    22, 79-86), with ``prior`` even weights where it is ``None``; both are normalised first. It is
    the realised counterpart of :func:`expected_information_gain`, which averages it over the
    outcomes a hole could log (Lindley 1956). It is zero where the weights did not move and at
    most ``log n`` from even weights, where one of ``n`` takes all the weight.
    """

    w = np.asarray(posterior, dtype=float)
    w = w / w.sum()
    p = np.full(len(w), 1.0 / len(w)) if prior is None else np.asarray(prior, dtype=float)
    if len(p) != len(w):
        raise ValueError("one prior weight per posterior weight")
    p = p / p.sum()
    moved = w > 0
    if (p[moved] <= 0).any():
        return math.inf
    return float(max(np.sum(w[moved] * np.log(w[moved] / p[moved])), 0.0))
