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
