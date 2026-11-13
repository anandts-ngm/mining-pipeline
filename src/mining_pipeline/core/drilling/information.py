"""How much a planned hole would tell us: expected information gain over competing models.

Each plausible model (a realisation) predicts what a hole would log in each depth bin - a
geological class, whether the bin is in the target - and the realisations are grouped into the
interpretations we want to tell apart. A hole whose predicted log differs between
interpretations is informative; one that every interpretation predicts the same way is not,
however good its expected intersection. The information gain is the mutual information
between the interpretation and the logged outcome (Lindley, 1956):

    I(K; Y) = sum_k w_k sum_y p(y | k) log[p(y | k) / p(y)]

in nats. Logging is imperfect, so each bin is read correctly with probability ``1 - error``
and as any other category otherwise. The inner sums run exactly over the finite set of
realisations; only the outer expectation over noisy outcomes is sampled.

Designs are chosen on differences between gains, and those differences are small beside the
sampling error of one estimate. Every estimate therefore draws from a stream fixed by its
``seed``: estimates made on one seed sample the same realisations and misread the bins they
share alike, so their sampling errors largely cancel in a difference (common random numbers),
and two identical designs get the same gain.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

__all__ = ["InformationGain", "expected_information_gain", "joint_predictions", "unique_patterns"]

#: Sampled outcomes are scored this many at a time. The work arrays hold one row per sampled
#: outcome and one column per distinct predicted log, so scoring them all at once would need
#: memory in proportion to the sample count; in blocks an estimate needs no more than a
#: 512-sample one did, however many samples it takes.
_BLOCK = 512


@dataclass(frozen=True)
class InformationGain:
    """An expected information gain in nats, with the Monte Carlo error of its estimate.

    ``standard_error`` is the standard error of the mean over the ``samples`` sampled outcomes;
    both are zero for a value computed exactly (no logging error). ``terms`` holds each sampled
    outcome's contribution, whose mean is the estimate.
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


def unique_patterns(predictions, weights, groups):
    """Distinct predicted logs with their weight in each interpretation group.

    Returns ``(patterns, by_group, group_weights)``: ``patterns`` is (U, B), ``by_group`` is
    (U, G) and sums to one, ``group_weights`` is (G,).
    """

    patterns, _, _, _, by_group = _grouped(predictions, weights, groups)
    return patterns, by_group, by_group.sum(axis=0)


def _one_hot(rows, categories: int) -> np.ndarray:
    count, bins = rows.shape
    encoded = np.zeros((count, bins * categories), dtype=np.float32)
    encoded[np.arange(count)[:, None], np.arange(bins)[None, :] * categories + rows] = 1.0
    return encoded


def _log_likelihood(observed, patterns, error: float, categories: int):
    """log p(observed | pattern) for every observed row against every pattern (N, U).

    Matching bins are counted as a product of one-hot encodings, which is one matrix multiply
    instead of an (N, U, B) comparison.
    """

    bins = patterns.shape[1]
    matches = _one_hot(observed, categories) @ _one_hot(patterns, categories).T
    mismatches = bins - np.rint(matches)
    if error <= 0:
        return np.where(mismatches == 0, 0.0, -np.inf)
    return (bins - mismatches) * np.log1p(-error) + mismatches * np.log(error / (categories - 1))


def expected_information_gain(
    predictions,
    weights,
    groups=None,
    *,
    categories: int,
    error: float = 0.0,
    samples: int = 4096,
    seed=0,
) -> InformationGain:
    """Mutual information (nats) between the interpretation group and the logged outcome.

    ``predictions`` is (R, B) integer categories in ``[0, categories)``. With ``groups=None``
    every realisation is its own group, which measures how much the hole narrows the whole set
    of plausible models. With ``error=0`` the value is exact; otherwise the expectation over
    misread logs is estimated from ``samples`` draws and returned with its standard error.

    ``seed`` fixes the stream the draws come from (anything ``numpy.random.default_rng``
    takes). Each draw is a realisation, taken by its weight, whose predicted log is misread bin
    by bin. Estimates made on one seed over the same realisations and weights draw the same
    realisations, and a bin at the same place in two logs is misread in the same draws, so
    designs to be compared, and a programme with and without one more hole, must share a seed.
    """

    if categories < 2:
        raise ValueError("an outcome needs at least two categories")
    if not 0.0 <= error < (categories - 1) / categories:
        raise ValueError("the logging error must be below the rate of a random guess")
    patterns, pattern_index, group_index, w, by_group = _grouped(predictions, weights, groups)
    if patterns.size and ((patterns < 0) | (patterns >= categories)).any():
        raise ValueError("predicted categories must lie in [0, categories)")
    pattern_weights = by_group.sum(axis=1)
    group_weights = by_group.sum(axis=0)
    if error <= 0:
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
    # One uniform number per bin and draw, bin by bin, decides both whether the bin is misread
    # and as which other category. Filled bin by bin, the numbers of a log's first bins do not
    # depend on how many bins follow them, so two logs that begin with the same bins (a
    # programme, and the programme with one more hole) have those bins misread alike.
    uniform = generator.random((patterns.shape[1], samples)).T
    misread = uniform < error
    shift = 1 + np.floor(uniform / error * (categories - 1)).astype(np.int64)
    truth = patterns[pattern_index[realisation]]
    observed = np.where(misread, (truth + np.where(misread, shift, 0)) % categories, truth)
    group_of = group_index[realisation]
    conditional_weights = by_group / group_weights[None, :]
    terms = np.empty(samples)
    for start in range(0, samples, _BLOCK):
        block = slice(start, start + _BLOCK)
        log_like = _log_likelihood(observed[block], patterns, error, categories)
        peak = log_like.max(axis=1, keepdims=True)
        scaled = np.exp(log_like - peak)
        marginal = np.log(scaled @ pattern_weights)
        conditional = np.log(np.sum(scaled * conditional_weights[:, group_of[block]].T, axis=1))
        terms[block] = conditional - marginal
    return InformationGain(
        float(max(terms.mean(), 0.0)), _standard_error(terms), int(samples), terms
    )


def joint_predictions(*holes):
    """Predicted logs of several holes side by side, so their joint information can be scored."""

    if not holes:
        raise ValueError("at least one hole's predictions are needed")
    rows = {np.asarray(h).shape[0] for h in holes}
    if len(rows) != 1:
        raise ValueError("every hole must be predicted by the same realisations")
    return np.concatenate([np.asarray(h) for h in holes], axis=1)
