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
"""

from __future__ import annotations

import numpy as np

__all__ = ["expected_information_gain", "joint_predictions", "unique_patterns"]


def unique_patterns(predictions, weights, groups):
    """Distinct predicted logs with their weight in each interpretation group.

    Returns ``(patterns, by_group, group_weights)``: ``patterns`` is (U, B), ``by_group`` is
    (U, G) and sums to one, ``group_weights`` is (G,).
    """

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
    by_group = np.zeros((len(patterns), int(group_index.max()) + 1))
    np.add.at(by_group, (pattern_index.ravel(), group_index), w)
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
    samples: int = 512,
    rng=None,
) -> float:
    """Mutual information (nats) between the interpretation group and the logged outcome.

    ``predictions`` is (R, B) integer categories in ``[0, categories)``. With ``groups=None``
    every realisation is its own group, which measures how much the hole narrows the whole set
    of plausible models. With ``error=0`` the value is exact; otherwise the expectation over
    misread logs is estimated from ``samples`` draws.
    """

    if categories < 2:
        raise ValueError("an outcome needs at least two categories")
    if not 0.0 <= error < (categories - 1) / categories:
        raise ValueError("the logging error must be below the rate of a random guess")
    patterns, by_group, group_weights = unique_patterns(predictions, weights, groups)
    if patterns.size and ((patterns < 0) | (patterns >= categories)).any():
        raise ValueError("predicted categories must lie in [0, categories)")
    pattern_weights = by_group.sum(axis=1)
    if error <= 0:
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = by_group / (pattern_weights[:, None] * group_weights[None, :])
            terms = np.where(by_group > 0, by_group * np.log(ratio), 0.0)
        return float(max(terms.sum(), 0.0))
    generator = np.random.default_rng() if rng is None else rng
    drawn = generator.choice(len(patterns), size=samples, p=pattern_weights)
    observed = patterns[drawn].copy()
    flip = generator.random(observed.shape) < error
    shift = generator.integers(1, categories, size=observed.shape)
    observed = np.where(flip, (observed + shift) % categories, observed)
    # Each sampled outcome needs the group it came from: drawn in proportion to that pattern's
    # weight within each group.
    group_of = np.array(
        [generator.choice(by_group.shape[1], p=by_group[u] / pattern_weights[u]) for u in drawn]
    )
    log_like = _log_likelihood(observed, patterns, error, categories)
    peak = log_like.max(axis=1, keepdims=True)
    scaled = np.exp(log_like - peak)
    marginal = np.log(scaled @ pattern_weights) + peak[:, 0]
    conditional_weights = by_group / group_weights[None, :]
    conditional = np.log(np.sum(scaled * conditional_weights[:, group_of].T, axis=1)) + peak[:, 0]
    return float(max(np.mean(conditional - marginal), 0.0))


def joint_predictions(*holes):
    """Predicted logs of several holes side by side, so their joint information can be scored."""

    if not holes:
        raise ValueError("at least one hole's predictions are needed")
    rows = {np.asarray(h).shape[0] for h in holes}
    if len(rows) != 1:
        raise ValueError("every hole must be predicted by the same realisations")
    return np.concatenate([np.asarray(h) for h in holes], axis=1)
