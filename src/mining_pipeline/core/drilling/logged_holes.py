"""Drilled evidence prepared for the target model: logged classes and composited analyses.

Two things come out of a hole. What rock was logged where becomes a class per interval, used
to weight geological models by how well they predict it. What metal was measured where becomes
composites with a reliability per sample: the method, whether the value was checked against
the original record and any transcription warning all discount it. A sample nobody could read
is withheld, not guessed; an element nobody analysed is absent from the table, never zero.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

__all__ = [
    "ClassRule",
    "class_contacts",
    "classify_map_code",
    "classify_text",
    "favour",
    "sample_reliability",
    "token_intervals",
]


@dataclass(frozen=True)
class ClassRule:
    """A loggable class and the words that identify it, checked in the declared order.

    The first rule whose ``tokens`` appear (and none of its ``exclude`` words) names the
    interval, so a porphyry rule listed before a granodiorite rule claims "granodiorite
    porphyry". ``map_codes`` are the substrings of map unit codes that belong to the class.
    """

    name: str
    tokens: tuple[str, ...]
    exclude: tuple[str, ...] = ()
    map_codes: tuple[str, ...] = ()


def classify_text(text, rules: Sequence[ClassRule]) -> int:
    """Index of the first rule the text matches, or -1 when no rule speaks for it."""

    value = str(text or "").casefold()
    if not value.strip() or value == "nan":
        return -1
    for index, rule in enumerate(rules):
        if any(token.casefold() in value for token in rule.tokens) and not any(
            word.casefold() in value for word in rule.exclude
        ):
            return index
    return -1


def classify_map_code(code, rules: Sequence[ClassRule]) -> int:
    """Index of the first rule whose map codes appear in a unit code, or -1."""

    value = str(code or "")
    for index, rule in enumerate(rules):
        if any(part and part in value for part in rule.map_codes):
            return index
    return -1


def class_contacts(
    intervals, *, minimum_interval_m: float, maximum_gap_m: float, ignore: Sequence[int] = ()
) -> list[tuple[float, int, int]]:
    """Depths where the logged class changes: ``(depth_m, class_above, class_below)``.

    ``intervals`` are ``(from_m, to_m, class_index)``; a negative class is unread. Classes in
    ``ignore`` (the cover) are dropped and neighbours of one class merge across unread core up
    to ``maximum_gap_m``. A run of one class thinner than ``minimum_interval_m`` (a dyke the
    model cannot resolve) is then absorbed by its neighbours, which may bridge its thickness. A
    change across a longer gap is not placed: the contact could be anywhere in it.
    """

    def merge(runs, gap):
        out: list[list[float]] = []
        for a, b, c in runs:
            if out and out[-1][2] == c and a - out[-1][1] <= gap:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b, c])
        return out

    logged = sorted(
        (float(a), float(b), int(c))
        for a, b, c in intervals
        if int(c) >= 0 and int(c) not in ignore and float(b) > float(a)
    )
    bridge = max(maximum_gap_m, minimum_interval_m)
    runs = merge(
        [run for run in merge(logged, maximum_gap_m) if run[1] - run[0] >= minimum_interval_m],
        bridge,
    )
    return [
        (0.5 * (upper_to + lower_from), int(upper), int(lower))
        for (_, upper_to, upper), (lower_from, _, lower) in zip(runs, runs[1:], strict=False)
        if upper != lower and lower_from - upper_to <= bridge
    ]


def token_intervals(intervals, tokens: Sequence[str], *, maximum_gap_m: float) -> list[tuple]:
    """Merged ``(from_m, to_m)`` spans whose logged text names any of ``tokens``.

    ``intervals`` are ``(from_m, to_m, text)``. A token matches anywhere in the text, case
    folded, so a description of a crushed zone inside a longer rock description counts.
    Neighbouring matches closer than ``maximum_gap_m`` are one zone.
    """

    folded = [token.casefold() for token in tokens]
    hits = sorted(
        (float(a), float(b))
        for a, b, text in intervals
        if float(b) > float(a) and any(token in str(text or "").casefold() for token in folded)
    )
    merged: list[list[float]] = []
    for a, b in hits:
        if merged and a - merged[-1][1] <= maximum_gap_m:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def sample_reliability(
    method_weight: float,
    *,
    checked: bool,
    unchecked_factor: float,
    flagged: bool,
) -> float:
    """Method weight, discounted when nobody checked the transcription; zero when flagged."""

    if flagged:
        return 0.0
    return float(method_weight) * (1.0 if checked else float(unchecked_factor))


def favour(values, threshold: float, width_log10: float) -> np.ndarray:
    """How strongly a concentration favours the target: a logistic in log10 around a threshold.

    One ``width_log10`` above the threshold is about 73%; a tenfold excess with a width of
    0.25 decades is essentially certain. Missing values give NaN so the caller can drop them.
    """

    v = np.asarray(values, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        signed = (np.log10(v) - np.log10(threshold)) / width_log10
    out = 1.0 / (1.0 + np.exp(-np.clip(signed, -60.0, 60.0)))
    return np.where(np.isfinite(v) & (v > 0), out, np.where(v == 0, 0.0, np.nan))
