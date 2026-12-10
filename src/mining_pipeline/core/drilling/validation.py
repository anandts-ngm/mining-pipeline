"""Scoring rules that judge predictions made before the observations were seen."""

import numpy as np


def brier_score(probabilities, observed) -> float:
    """Mean squared distance between forecast class probabilities and the logged class.

    ``probabilities`` is (N, C) and rows sum to one; ``observed`` is (N,) class indices. Zero
    is a perfect forecast; a forecast that spreads evenly over C classes scores ``1 - 1/C``.
    """

    p = np.asarray(probabilities, dtype=float)
    y = np.asarray(observed, dtype=int)
    if p.ndim != 2 or len(p) != len(y) or not len(y):
        raise ValueError("one probability row per observation is required")
    if not np.allclose(p.sum(axis=1), 1.0, atol=1e-6):
        raise ValueError("forecast probabilities must sum to one in every row")
    truth = np.zeros_like(p)
    truth[np.arange(len(y)), y] = 1.0
    return float(np.mean(np.sum((p - truth) ** 2, axis=1)))


def log_score(probabilities, observed, *, floor: float = 1e-6) -> float:
    """Mean negative log probability given to what was logged (nats); lower is better.

    ``floor`` stops one class every model ruled out from making the score infinite; it is a
    numerical guard, not a claimed chance of that class.
    """

    p = np.asarray(probabilities, dtype=float)
    y = np.asarray(observed, dtype=int)
    if p.ndim != 2 or len(p) != len(y) or not len(y):
        raise ValueError("one probability row per observation is required")
    return float(-np.mean(np.log(np.maximum(p[np.arange(len(y)), y], floor))))


def binned_outcomes(intervals, outcomes, centres, *, step: float):
    """The observed outcome in each bin of a hole, and which bins any analysis reached.

    ``intervals`` are (N, 2) depths, ``outcomes`` (N,) 1 at the outcome level, 0 known below it
    and NaN where readings below detection leave it open; ``centres`` are the bin centres
    ``step`` apart. A bin takes the highest known outcome of the intervals reaching it and stays
    NaN where only open intervals do: an open interval is analysed but not an observation.
    """

    centres = np.asarray(centres, dtype=float)
    observed = np.full(len(centres), np.nan)
    analysed = np.zeros(len(centres), dtype=bool)
    for (start, end), value in zip(np.reshape(intervals, (-1, 2)), outcomes, strict=True):
        hit = (centres >= start - step / 2) & (centres < end + step / 2)
        analysed |= hit
        if not np.isnan(value):
            observed[hit] = np.fmax(observed[hit], value)
    return observed, analysed


def interval_iou(predicted, observed) -> float:
    """Intersection over union of two sets of downhole intervals, by length.

    Each argument is a sequence of ``(from_m, to_m)``. Both empty scores one: the prediction of
    no target was right. One empty and the other not scores zero.
    """

    def merged(spans):
        ordered = sorted((float(a), float(b)) for a, b in spans if float(b) > float(a))
        out: list[list[float]] = []
        for a, b in ordered:
            if out and a <= out[-1][1]:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
        return out

    first, second = merged(predicted), merged(observed)
    union_length = sum(b - a for a, b in merged([*first, *second]))
    if union_length == 0:
        return 1.0
    overlap = 0.0
    for a, b in first:
        for c, d in second:
            overlap += max(0.0, min(b, d) - max(a, c))
    return overlap / union_length


def roc_auc(scores, labels) -> float | None:
    """Chance a randomly chosen positive outranks a randomly chosen negative (ties count half).

    ``None`` when either class is missing: the rank statistic is undefined.
    """

    s = np.asarray(scores, dtype=float)
    y = np.asarray(labels, dtype=bool)
    positives, negatives = s[y], s[~y]
    if not len(positives) or not len(negatives):
        return None
    greater = (positives[:, None] > negatives[None, :]).sum()
    ties = (positives[:, None] == negatives[None, :]).sum()
    return float((greater + 0.5 * ties) / (len(positives) * len(negatives)))


def within_group_auc(scores, labels, groups) -> tuple[float | None, int]:
    """AUC over positive-negative pairs from the same group only, and how many groups had both."""

    scores, labels, groups = np.asarray(scores, float), np.asarray(labels, bool), np.asarray(groups)
    greater = ties = pairs = 0.0
    counted = 0
    for group in np.unique(groups):
        member = groups == group
        s, y = scores[member], labels[member]
        positives, negatives = s[y], s[~y]
        if not len(positives) or not len(negatives):
            continue
        counted += 1
        greater += (positives[:, None] > negatives[None, :]).sum()
        ties += (positives[:, None] == negatives[None, :]).sum()
        pairs += len(positives) * len(negatives)
    return (float((greater + 0.5 * ties) / pairs) if pairs else None), counted


def grouped_auc_interval(
    scores, labels, groups, holes, *, draws: int = 2000, seed: int = 0, confidence: float = 0.95
) -> dict:
    """The AUC over pairs of the same group (:func:`within_group_auc`) with an interval from a
    bootstrap over ``holes``.

    What one hole contributes is correlated, so whole holes are resampled, never their rows. A
    hole drawn more than once counts as that many holes: in a group that spans holes its
    copies are set against each other as different holes are, and a group that lies within one
    hole is repeated, each copy keeping to itself. ``interval`` is ``None`` where no resample
    holds both classes in one group.
    """

    s, y = np.asarray(scores, dtype=float), np.asarray(labels, dtype=bool)
    _, g = np.unique(np.asarray(groups), return_inverse=True)
    names, h = np.unique(np.asarray(holes), return_inverse=True)
    value, counted = within_group_auc(s, y, g)
    count = int(g.max()) + 1 if len(g) else 0
    # A group all of whose rows lie in one hole belongs to that hole.
    own = np.array([len(np.unique(h[g == k])) == 1 for k in range(count)], dtype=bool)
    index = [np.flatnonzero(h == k) for k in range(len(names))]
    rng = np.random.default_rng(seed)
    resampled = []
    for _ in range(int(draws) if len(names) else 0):
        drawn = rng.integers(0, len(names), len(names))
        rows = np.concatenate([index[k] for k in drawn])
        copy = np.repeat(np.arange(len(drawn)), [len(index[k]) for k in drawn])
        label = np.where(own[g[rows]], g[rows] + count * (copy + 1), g[rows])
        found, _ = within_group_auc(s[rows], y[rows], label)
        if found is not None:
            resampled.append(found)
    tail = (1.0 - confidence) / 2.0 * 100.0
    return {
        "auc": value,
        "groups_with_both_classes": counted,
        "interval": [
            float(np.percentile(resampled, tail)),
            float(np.percentile(resampled, 100.0 - tail)),
        ]
        if resampled
        else None,
        "confidence": confidence,
        "bootstrap_draws": int(draws),
        "bootstrap_seed": int(seed),
    }


def holdout_metrics(
    scores, labels, groups, *, draws: int = 2000, seed: int = 0, confidence: float = 0.9
) -> dict:
    """Pooled and within-hole ROC-AUC of held-out predictions, with a hole-level bootstrap.

    The pooled AUC compares every mineralised interval with every barren one, so it rewards
    ranking whole holes as well as intervals within them. The within-hole AUC compares only
    intervals of the same hole: whether the evidence finds the mineralised part of a hole it
    was not shown. Intervals of one hole are correlated, so the interval is a bootstrap over
    holes, not over intervals; it conditions on the saved predictions and does not capture
    the variability of refitting.
    """

    s = np.asarray(scores, dtype=float)
    y = np.asarray(labels, dtype=bool)
    g = np.asarray(groups)
    keep = np.isfinite(s)
    s, y, g = s[keep], y[keep], g[keep]
    within, counted = within_group_auc(s, y, g)
    holes = np.unique(g)
    rng = np.random.default_rng(seed)
    resampled = []
    index = {hole: np.flatnonzero(g == hole) for hole in holes}
    for _ in range(int(draws)):
        rows = np.concatenate([index[hole] for hole in rng.choice(holes, len(holes))])
        value = roc_auc(s[rows], y[rows])
        if value is not None:
            resampled.append(value)
    tail = (1.0 - confidence) / 2.0 * 100.0
    return {
        "intervals": int(len(s)),
        "mineralised": int(y.sum()),
        "holes": int(len(holes)),
        "roc_auc_pooled": roc_auc(s, y),
        "roc_auc_within_hole": within,
        "holes_with_both_classes": counted,
        "roc_auc_pooled_interval": [
            float(np.percentile(resampled, tail)),
            float(np.percentile(resampled, 100.0 - tail)),
        ]
        if resampled
        else None,
        "confidence": confidence,
        "bootstrap_draws": int(draws),
        "bootstrap_seed": int(seed),
    }


def paired_holdout_comparison(
    baseline,
    candidate,
    labels,
    groups,
    *,
    draws: int = 2000,
    seed: int = 0,
    confidence: float = 0.9,
) -> dict:
    """How much ``candidate`` scores lift the pooled AUC over ``baseline`` on the same intervals.

    Both score arrays must refer to the same held-out intervals in the same order. Holes are
    resampled together for both, so the interval on the gain reflects which holes happened to
    be drilled, not independent noise in each run.
    """

    a = np.asarray(baseline, dtype=float)
    b = np.asarray(candidate, dtype=float)
    y = np.asarray(labels, dtype=bool)
    g = np.asarray(groups)
    if not (a.shape == b.shape == y.shape == g.shape):
        raise ValueError("both runs must score the same held-out intervals")
    keep = np.isfinite(a) & np.isfinite(b)
    a, b, y, g = a[keep], b[keep], y[keep], g[keep]
    holes = np.unique(g)
    index = {hole: np.flatnonzero(g == hole) for hole in holes}
    rng = np.random.default_rng(seed)
    gains = []
    for _ in range(int(draws)):
        rows = np.concatenate([index[hole] for hole in rng.choice(holes, len(holes))])
        first, second = roc_auc(a[rows], y[rows]), roc_auc(b[rows], y[rows])
        if first is not None and second is not None:
            gains.append(second - first)
    base, cand = roc_auc(a, y), roc_auc(b, y)
    tail = (1.0 - confidence) / 2.0 * 100.0
    return {
        "roc_auc_baseline": base,
        "roc_auc_candidate": cand,
        "gain": None if base is None or cand is None else cand - base,
        "gain_interval": [
            float(np.percentile(gains, tail)),
            float(np.percentile(gains, 100.0 - tail)),
        ]
        if gains
        else None,
        "share_of_draws_with_gain": float(np.mean(np.asarray(gains) > 0)) if gains else None,
        "confidence": confidence,
        "bootstrap_draws": int(draws),
        "bootstrap_seed": int(seed),
    }


#: The prediction objectives a held-out interval is scored under, by its distance to the
#: nearest hole whose data the fold kept (:func:`prediction_objectives`): ``infill`` between
#: holes at the drilling's own spacing, ``step-out`` up to a step beyond it, and ``greenfield``
#: farther. A near neighbour is not leakage, but a prediction there rests on the neighbour's own
#: observations, so each objective is reported on its own.
OBJECTIVES = ("infill", "step-out", "greenfield")


def collar_spacing(collars) -> float | None:
    """The median distance from each collar to its nearest other collar, in metres: the
    drilling's typical spacing. ``collars`` is (holes, 2) eastings and northings; ``None`` with
    fewer than two holes. Collar positions are known before a hole's outcome is, so a hold-out
    may use every hole's."""

    from scipy.spatial import KDTree

    xy = np.asarray(collars, dtype=float).reshape(-1, 2)
    if len(xy) < 2:
        return None
    distance, _ = KDTree(xy).query(xy, k=2)
    return float(np.median(distance[:, 1]))


def prediction_objectives(
    distance_m, spacing_m: float | None, *, infill_spacings: float, step_out_spacings: float
) -> np.ndarray:
    """Each held-out interval's prediction objective (:data:`OBJECTIVES`) from its distance to
    the nearest kept hole: ``infill`` within ``infill_spacings`` of the drilling's spacing,
    ``step-out`` within ``step_out_spacings`` of it, ``greenfield`` beyond. Without a spacing
    (fewer than two holes) or a distance, the interval is ``unclassified``."""

    if not 0.0 < infill_spacings <= step_out_spacings:
        raise ValueError("the infill reach must be positive and no farther than the step-out reach")
    d = np.asarray(distance_m, dtype=float)
    found = np.full(d.shape, "unclassified", dtype=object)
    if spacing_m is None or not np.isfinite(spacing_m) or spacing_m <= 0:
        return found
    known = np.isfinite(d)
    found[known] = "greenfield"
    found[known & (d <= step_out_spacings * spacing_m)] = "step-out"
    found[known & (d <= infill_spacings * spacing_m)] = "infill"
    return found
