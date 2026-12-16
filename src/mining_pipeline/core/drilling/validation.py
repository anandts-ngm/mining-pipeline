"""Scoring rules that judge predictions made before the observations were seen."""

from typing import Any

import numpy as np


def _forecast(probabilities, observed) -> tuple[np.ndarray, np.ndarray]:
    """``probabilities`` (N, C) and ``observed`` (N,) checked as a categorical forecast and its
    outcomes: every chance finite and in [0, 1], every row summing to one, every outcome a whole
    class index below C. A class index of -1 (no class) would otherwise select the last column,
    and a chance above one would score better than certainty, so both are refused."""

    p = np.asarray(probabilities, dtype=float)
    y = np.asarray(observed)
    if p.ndim != 2 or y.ndim != 1 or len(p) != len(y) or not len(y):
        raise ValueError("one probability row per observation is required")
    if not np.isfinite(p).all() or (p < 0).any() or (p > 1).any():
        raise ValueError("forecast probabilities must be finite and between 0 and 1")
    if not np.allclose(p.sum(axis=1), 1.0, atol=1e-6):
        raise ValueError("forecast probabilities must sum to one in every row")
    classes = y.astype(float)
    if not np.isfinite(classes).all() or (classes != np.round(classes)).any():
        raise ValueError("every observed class must be a whole class index")
    if (classes < 0).any() or (classes >= p.shape[1]).any():
        raise ValueError(f"every observed class must be one of the {p.shape[1]} forecast classes")
    return p, classes.astype(int)


def brier_score(probabilities, observed) -> float:
    """Mean squared distance between forecast class probabilities and the logged class.

    ``probabilities`` is (N, C) and rows sum to one; ``observed`` is (N,) class indices. Zero
    is a perfect forecast; a forecast that spreads evenly over C classes scores ``1 - 1/C``.
    """

    p, y = _forecast(probabilities, observed)
    truth = np.zeros_like(p)
    truth[np.arange(len(y)), y] = 1.0
    return float(np.mean(np.sum((p - truth) ** 2, axis=1)))


def _floor(floor: float) -> float:
    if not (np.isfinite(floor) and 0.0 < floor < 1.0):
        raise ValueError(f"the probability floor must lie between 0 and 1, not {floor}")
    return float(floor)


def log_score(probabilities, observed, *, floor: float = 1e-6) -> float:
    """Mean negative log probability given to what was logged (nats); lower is better.

    ``floor`` stops one class every model ruled out from making the score infinite; it is a
    numerical guard, not a claimed chance of that class.
    """

    p, y = _forecast(probabilities, observed)
    return float(-np.mean(np.log(np.maximum(p[np.arange(len(y)), y], _floor(floor)))))


def event_log_score(p_observed, *, floor: float = 1e-6) -> float:
    """Mean negative log of the chance each unit's forecast gave what was observed (nats), where
    only that chance is held (a logged level, of a forecast over levels not kept); ``floor`` as
    in :func:`log_score`. A chance outside [0, 1] is refused: it is no forecast."""

    p = np.asarray(p_observed, dtype=float).reshape(-1)
    if not len(p):
        raise ValueError("at least one observed chance is required")
    if not np.isfinite(p).all() or (p < 0).any() or (p > 1).any():
        raise ValueError("every observed chance must be finite and between 0 and 1")
    return float(-np.mean(np.log(np.maximum(p, _floor(floor)))))


def binned_outcomes(intervals, outcomes, edges, *, end_m: float | None = None):
    """The observed outcome in each bin of a hole, and which bins any analysis reached.

    ``intervals`` are (N, 2) depths, ``outcomes`` (N,) 1 at the outcome level, 0 known below it
    and NaN where readings below detection leave it open; ``edges`` are the bins' measured edges
    down the hole (``drillholes.hole_bins``, the last bin ending where the hole does). A bin
    takes the highest known outcome of the intervals sharing a positive length with it and stays
    NaN where only open intervals do: an open interval is analysed but not an observation. An
    interval that only touches a bin's edge shares no length with it and tells it nothing.
    ``end_m``, the depth the hole was drilled to, cuts every interval there: a composite's
    nominal span can reach past the end of its hole, but no observation can.
    """

    from mining_pipeline.core.drilling.drillholes import OVERLAP_TOLERANCE_M

    bounds = np.asarray(edges, dtype=float)
    low, high = bounds[:-1], bounds[1:]
    observed = np.full(len(low), np.nan)
    analysed = np.zeros(len(low), dtype=bool)
    for (start, end), value in zip(np.reshape(intervals, (-1, 2)), outcomes, strict=True):
        if end_m is not None:
            end = min(end, float(end_m))
        hit = np.minimum(end, high) - np.maximum(start, low) > OVERLAP_TOLERANCE_M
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


def binary_labels(labels) -> np.ndarray:
    """``labels`` as yes-or-no outcomes, every one true or false (or 1 or 0); anything else is
    refused rather than read as a yes.

    Converting to ``bool`` would read a class 2, a -1, a NaN or a fraction as a positive, so a
    malformed label would score as an observed event. An outcome that is open, or a unit a
    method abstained on, is not a label of either class: the caller leaves it out before scoring
    and counts it apart, as the hold-out leaves out the bins its analyses leave open and the
    scorecard keeps its abstentions in their own column."""

    y = np.asarray(labels)
    if y.dtype == bool:
        return y
    try:
        values = y.astype(float)
    except TypeError, ValueError:
        raise ValueError("every label must be true or false (1 or 0)") from None
    if not np.isin(values, (0.0, 1.0)).all():
        raise ValueError(
            "every label must be true or false (1 or 0); an open outcome or an abstention is "
            "left out before scoring, not given a label"
        )
    return values == 1.0


def roc_auc(scores, labels) -> float | None:
    """Chance a randomly chosen positive outranks a randomly chosen negative (ties count half).

    ``None`` when either class is missing: the rank statistic is undefined.
    """

    s = np.asarray(scores, dtype=float)
    y = binary_labels(labels)
    if s.shape != y.shape:
        raise ValueError("one score per label is required")
    positives, negatives = s[y], s[~y]
    if not len(positives) or not len(negatives):
        return None
    greater = (positives[:, None] > negatives[None, :]).sum()
    ties = (positives[:, None] == negatives[None, :]).sum()
    return float((greater + 0.5 * ties) / (len(positives) * len(negatives)))


def _levels(scores, labels, cost=None):
    """The distinct scores from the highest down, each with its count, its positives and the
    summed cost of its negatives and of its positives. Units of one score are tied: no ranking
    puts one before another, so the rank measures below take every order of them as equally
    likely and give the expected value."""

    s = np.asarray(scores, dtype=float)
    y = binary_labels(labels)
    c = np.ones(len(s)) if cost is None else np.asarray(cost, dtype=float)
    if not (len(s) == len(y) == len(c)) or np.isnan(s).any():
        raise ValueError("one finite or infinite score, label and cost per unit is required")
    found = []
    for value in np.unique(s)[::-1]:
        tied = s == value
        found.append(
            (
                int(tied.sum()),
                int((tied & y).sum()),
                float(c[tied & ~y].sum()),
                float(c[tied & y].sum()),
            )
        )
    return found


def average_precision(scores, labels) -> float | None:
    """The area under the precision-recall curve as average precision: the precision at each
    distinct score, from the highest down, weighted by the share of the positives it adds (tied
    units enter together). ``None`` without a positive; without a negative it is one."""

    levels = _levels(scores, labels)
    positives = sum(level[1] for level in levels)
    if not positives:
        return None
    taken = found = 0
    area = 0.0
    for count, hits, _, _ in levels:
        taken += count
        found += hits
        area += hits / positives * found / taken
    return float(area)


def _top(scores, labels, k: int, cost=None) -> tuple[float, float] | None:
    """The expected positives and the expected cost among the ``k`` highest-scored units, ties
    at the cut shared in proportion; ``None`` where there are fewer than ``k`` units."""

    if isinstance(k, bool) or int(k) != k or k < 1:
        raise ValueError(f"a programme holds a whole number of units, at least one, not {k}")
    levels = _levels(scores, labels, cost)
    if k > sum(level[0] for level in levels):
        return None
    room, hits, spent = float(k), 0.0, 0.0
    for count, positives, negative_cost, positive_cost in levels:
        share = min(1.0, room / count)
        hits += share * positives
        spent += share * (negative_cost + positive_cost)
        room -= share * count
        if room <= 0:
            break
    return hits, spent


def precision_at(scores, labels, k: int) -> float | None:
    """The share of positives among the ``k`` highest-scored units (the hit rate of a programme
    of ``k``); ``None`` where there are fewer than ``k`` units."""

    found = _top(scores, labels, k)
    return None if found is None else found[0] / k


def lift_at(scores, labels, k: int) -> float | None:
    """:func:`precision_at` over the share of positives among all the units: one for a ranking
    no better than chance. ``None`` without a positive."""

    y = binary_labels(labels)
    precision = precision_at(scores, labels, k)
    if precision is None or not y.any():
        return None
    return precision / float(y.mean())


def cost_per_success_at(scores, labels, cost, k: int) -> float | None:
    """The expected cost of the ``k`` highest-scored units (metres drilled, or money) over the
    expected positives among them: the cost of a success in a programme of ``k``. ``None``
    where there are fewer than ``k`` units or the programme is expected to find none."""

    found = _top(scores, labels, k, cost)
    if found is None or found[0] <= 0:
        return None
    return found[1] / found[0]


def to_first_success(scores, labels, cost=None) -> float | None:
    """The expected cost of drilling the units from the highest score down until the first
    positive, that positive's own cost included; with no ``cost`` each unit costs one, which is
    the rank of the first success. Within the first tied level holding p positives, each of its
    negatives comes before every positive with chance 1/(p + 1), and the first positive is any
    of its positives alike. ``None`` without a positive."""

    before = 0.0
    for _, positives, negative_cost, positive_cost in _levels(scores, labels, cost):
        if positives:
            return before + negative_cost / (positives + 1) + positive_cost / positives
        before += negative_cost
    return None


def precision_recall_f1(predicted, labels) -> dict:
    """Precision, recall and F1 of a yes-or-no prediction. Precision is ``None`` where no unit
    was predicted and recall where no unit is positive. F1 is counted, ``2 TP / (2 TP + FP +
    FN)``, as :func:`macro_f1` counts each class's: zero where predictions and positives exist
    and share no unit, and ``None`` only where there is neither, so a total miss is never left
    out of a comparison."""

    p = binary_labels(predicted)
    y = binary_labels(labels)
    if p.shape != y.shape:
        raise ValueError("one prediction per label is required")
    hits = int((p & y).sum())
    precision = hits / int(p.sum()) if p.any() else None
    recall = hits / int(y.sum()) if y.any() else None
    counted = int(p.sum()) + int(y.sum())
    f1 = 2 * hits / counted if counted else None
    return {"precision": precision, "recall": recall, "f1": f1}


def top_k_accuracy(probabilities, observed, k: int) -> float:
    """The share of units whose observed class is among the ``k`` classes given the highest
    probability; a class tied at the cut counts by its chance of being kept."""

    p, y = _forecast(probabilities, observed)
    if not 1 <= int(k) <= p.shape[1] or int(k) != k:
        raise ValueError(f"k must be a whole number of classes from 1 to {p.shape[1]}, not {k}")
    own = p[np.arange(len(y)), y][:, None]
    above = (p > own).sum(axis=1)
    tied = (p == own).sum(axis=1)
    return float(np.mean(np.clip((k - above) / tied, 0.0, 1.0)))


def confusion_matrix(predicted, observed, classes) -> np.ndarray:
    """Counts of each observed class (rows) against each predicted class (columns), in the order
    of ``classes``; a unit of a class not listed is refused."""

    order = {name: k for k, name in enumerate(classes)}
    found = np.zeros((len(order), len(order)), dtype=int)
    for guess, truth in zip(predicted, observed, strict=True):
        if guess not in order or truth not in order:
            raise ValueError(f"{guess!r} or {truth!r} is not one of the classes")
        found[order[truth], order[guess]] += 1
    return found


def macro_f1(predicted, observed, classes) -> float | None:
    """The mean over the classes either side names of each class's F1, so a rare class weighs
    as much as a common one; a class predicted or observed with no unit right scores zero."""

    matrix = confusion_matrix(predicted, observed, classes)
    scores = []
    for k in range(len(matrix)):
        hits, guessed, held = matrix[k, k], matrix[:, k].sum(), matrix[k, :].sum()
        if not guessed and not held:
            continue
        scores.append(2 * hits / (guessed + held))
    return float(np.mean(scores)) if scores else None


def calibration_table(probabilities, outcomes, bins: int) -> list[dict]:
    """Stated probabilities of an event against how often it happened, in ``bins`` equal bins
    of probability from 0 to 1 (a probability of one falls in the last): each bin's units, its
    mean stated probability and the share in which the event happened. Empty bins are left
    out."""

    p = np.asarray(probabilities, dtype=float)
    o = binary_labels(outcomes)
    if p.shape != o.shape or not np.isfinite(p).all() or ((p < 0) | (p > 1)).any():
        raise ValueError("one probability between 0 and 1 per outcome is required")
    if int(bins) != bins or int(bins) < 1:
        raise ValueError(f"the calibration needs a whole number of bins, at least one, not {bins}")
    edges = np.linspace(0.0, 1.0, int(bins) + 1)
    index = np.minimum(np.searchsorted(edges, p, side="right") - 1, int(bins) - 1)
    found = []
    for k in range(int(bins)):
        member = index == k
        if member.any():
            found.append(
                {
                    "from": float(edges[k]),
                    "to": float(edges[k + 1]),
                    "units": int(member.sum()),
                    "stated": float(p[member].mean()),
                    "happened": float(o[member].mean()),
                }
            )
    return found


def within_group_auc(scores, labels, groups) -> tuple[float | None, int]:
    """AUC over positive-negative pairs from the same group only, and how many groups had both."""

    scores, labels, groups = np.asarray(scores, float), binary_labels(labels), np.asarray(groups)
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

    s, y = np.asarray(scores, dtype=float), binary_labels(labels)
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


def _tail(confidence: float) -> float:
    return (1.0 - confidence) / 2.0 * 100.0


def _resampled(statistic, groups, draws: int, seed: int) -> tuple[Any, list[float], int]:
    """``statistic`` over every row, its values over ``draws`` resamples of whole groups (those
    where it is defined), and the number of groups."""

    names, index = np.unique(np.asarray(groups), return_inverse=True)
    members = [np.flatnonzero(index == k) for k in range(len(names))]
    value = statistic(np.arange(len(index)))
    rng = np.random.default_rng(seed)
    kept = []
    for _ in range(int(draws) if len(names) else 0):
        drawn = rng.integers(0, len(names), len(names))
        found = statistic(np.concatenate([members[k] for k in drawn]))
        if found is not None:
            kept.append(found)
    return value, kept, len(names)


def _percentiles(values: list[float], confidence: float) -> list[float] | None:
    tail = _tail(confidence)
    if not values:
        return None
    return [float(np.percentile(values, tail)), float(np.percentile(values, 100.0 - tail))]


def cluster_bootstrap(
    statistic, groups, *, draws: int = 2000, seed: int = 0, confidence: float = 0.95
) -> dict:
    """``statistic`` over every row, with an interval from resampling whole ``groups``.

    ``statistic(rows)`` takes an array of row indices and returns a number, or ``None`` where it
    is undefined on those rows (a class missing). Rows of one group are correlated (one hole's
    intervals, one place's holes), so each draw takes as many groups as there are, with
    replacement, and every row of each; a group drawn twice counts twice. A draw where the
    statistic is undefined is left out and counted (``resamples`` is the number kept), so an
    interval resting on few draws shows itself. ``interval`` is ``None`` where none is kept.
    """

    value, kept, count = _resampled(statistic, groups, draws, seed)
    return {
        "value": value,
        "interval": _percentiles(kept, confidence),
        "groups": count,
        "resamples": len(kept),
        "confidence": confidence,
        "bootstrap_draws": int(draws),
        "bootstrap_seed": int(seed),
    }


def paired_cluster_bootstrap(
    first, second, groups, *, draws: int = 2000, seed: int = 0, confidence: float = 0.95
) -> dict:
    """How much ``second`` exceeds ``first`` on the same rows, with an interval from resampling
    whole ``groups`` together for both (:func:`cluster_bootstrap`).

    Both statistics see the same draws, so the interval on the difference reflects which groups
    happened to be drilled, not independent noise in each. A draw where either is undefined is
    left out. ``share_of_draws_with_gain`` is the share of kept draws where ``second`` is larger.
    """

    def difference(rows):
        a, b = first(rows), second(rows)
        return None if a is None or b is None else b - a

    every = np.arange(len(np.asarray(groups)))
    value, kept, count = _resampled(difference, groups, draws, seed)
    return {
        "first": first(every),
        "second": second(every),
        "difference": value,
        "interval": _percentiles(kept, confidence),
        "share_of_draws_with_gain": float(np.mean(np.asarray(kept) > 0)) if kept else None,
        "groups": count,
        "resamples": len(kept),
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
    holes, not over intervals (:func:`cluster_bootstrap`); it conditions on the saved
    predictions and does not capture the variability of refitting.
    """

    s = np.asarray(scores, dtype=float)
    y = binary_labels(labels)
    g = np.asarray(groups)
    keep = np.isfinite(s)
    s, y, g = s[keep], y[keep], g[keep]
    within, counted = within_group_auc(s, y, g)
    pooled = cluster_bootstrap(
        lambda rows: roc_auc(s[rows], y[rows]), g, draws=draws, seed=seed, confidence=confidence
    )
    return {
        "intervals": int(len(s)),
        "mineralised": int(y.sum()),
        "holes": pooled["groups"],
        "roc_auc_pooled": pooled["value"],
        "roc_auc_within_hole": within,
        "holes_with_both_classes": counted,
        "roc_auc_pooled_interval": pooled["interval"],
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
    resampled together for both (:func:`paired_cluster_bootstrap`), so the interval on the gain
    reflects which holes happened to be drilled, not independent noise in each run.
    """

    a = np.asarray(baseline, dtype=float)
    b = np.asarray(candidate, dtype=float)
    y = binary_labels(labels)
    g = np.asarray(groups)
    if not (a.shape == b.shape == y.shape == g.shape):
        raise ValueError("both runs must score the same held-out intervals")
    keep = np.isfinite(a) & np.isfinite(b)
    a, b, y, g = a[keep], b[keep], y[keep], g[keep]
    paired = paired_cluster_bootstrap(
        lambda rows: roc_auc(a[rows], y[rows]),
        lambda rows: roc_auc(b[rows], y[rows]),
        g,
        draws=draws,
        seed=seed,
        confidence=confidence,
    )
    return {
        "roc_auc_baseline": paired["first"],
        "roc_auc_candidate": paired["second"],
        "gain": paired["difference"],
        "gain_interval": paired["interval"],
        "share_of_draws_with_gain": paired["share_of_draws_with_gain"],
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
