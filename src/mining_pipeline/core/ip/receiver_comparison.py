"""How chargeability measured under two definitions compares, on one licence's lines.

A chargeability is a number only under its definition (``contracts.ChargeabilityDefinition``):
the same decay reads differently over another interval after turn-off, and a receiver's
normalisation scales it again. Lines of two definitions are therefore never fitted together or
cut at one threshold, and nothing here changes a model or a threshold. It says how far apart the
two definitions stand, in two ways:

* the definition factor (:func:`definition_factors`): the decay windows each reading of one
  definition stores, re-expressed over the other definition's interval, against the reading's
  own chargeability. It is what the windows and the normalisation alone make of one decay,
  reading by reading, and needs the windows' times declared (a GDP-32 dump stores its window
  values without them);
* the closest pairs (:func:`closest_pairs`): where a line of one definition comes closest to a
  line of the other, the chargeability of their models cell against nearest cell. Their ratio
  over the factor is what the windows do not explain: the ground between the lines, the arrays,
  or the receivers' calibration. The resistivity, one quantity whatever the receiver, is
  compared beside it as the check that the cells matched see the same ground.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "DefinitionFactor",
    "closest_pairs",
    "definition_factors",
    "line_definition",
    "window_mean",
]

#: Two lines of different definitions are compared where they come within this many of the
#: wider of their electrode spacings. Judgement: two spacings is as far beside a line as its
#: model reaches (``chargeability_groups.footprint_width``); farther apart, the two models
#: describe different ground.
PAIR_REACH_SPACINGS = 2.0
#: A cell's depth counts this many times its plan distance when it is matched to the nearest
#: cell of the other line, so a cell is matched to one at its own depth before one beside it.
#: Judgement: twice keeps the matched cells within a cell's height of each other on lines 50 to
#: 120 m apart.
DEPTH_WEIGHT = 2.0


def line_definition(line) -> dict[str, Any] | None:
    """The one chargeability definition a section's run recorded for ``line``
    (``chargeability_definition``), or ``None`` where it recorded none or several."""

    recorded = line.metadata.get("chargeability_definition") or []
    return dict(recorded[0]) if len(recorded) == 1 else None


def window_mean(values: np.ndarray, windows_ms: Sequence[Sequence[float]], interval) -> np.ndarray:
    """Each row of stored decay window ``values`` as its mean over ``interval`` (start, end in
    ms after turn-off), each window's value held over its own time; ``nan`` for a row whose
    windows leave part of the interval uncovered or hold no value where it lies, and for every
    row where windows overlap inside it, since a moment observed twice does not make up for
    one never observed."""

    starts, ends = (np.asarray(side, dtype=float) for side in zip(*windows_ms, strict=True))
    low, high = (float(value) for value in interval)
    first, last = np.maximum(starts, low), np.minimum(ends, high)
    overlap = np.clip(last - first, 0.0, None)
    values = np.asarray(values, dtype=float)
    used = overlap > 0
    order = np.argsort(first[used], kind="stable")
    edges = np.r_[low, last[used][order]], np.r_[first[used][order], high]
    if not used.any() or not np.allclose(*edges, rtol=0.0, atol=1e-9 * (high - low)):
        return np.full(len(values), np.nan)
    good = np.isfinite(values[:, used]).all(axis=1)
    mean = (np.nan_to_num(values) * overlap).sum(axis=1) / (high - low)
    return np.where(good, mean, np.nan)


@dataclass(frozen=True)
class DefinitionFactor:
    """How many times its chargeability under ``target`` one decay of ``source`` reads: the
    median over the readings of the ``source`` lines' IP fits, with its 10th and 90th
    percentiles and each line's median."""

    source: str
    target: str
    readings: int
    median: float
    p10: float
    p90: float
    by_line: dict[str, float] = field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "readings": self.readings,
            "median": self.median,
            "p10": self.p10,
            "p90": self.p90,
            "by_line": dict(self.by_line),
        }


def definition_factors(lines: Sequence[Any]) -> list[DefinitionFactor]:
    """For each definition among ``lines`` (``core.ip.package.PackageLine``) whose decay windows
    are declared, its factor over every other definition among them whose interval the windows
    cover: each reading the line's IP fit used, its own chargeability (``m_mv_v``) over the mean
    of its stored windows across the other's interval. A definition whose windows are not
    declared gives none."""

    definitions: dict[str, dict[str, Any]] = {}
    members: dict[str, list[Any]] = {}
    for line in lines:
        definition = line_definition(line)
        if definition is not None:
            definitions.setdefault(definition["label"], definition)
            members.setdefault(definition["label"], []).append(line)
    found = []
    for source, definition in definitions.items():
        windows = definition.get("decay_windows_ms") or ()
        unit = definition.get("decay_window_mv_v")
        if not windows or unit is None:
            continue
        for target, other in definitions.items():
            if target == source:
                continue
            ratios, by_line = [], {}
            for line in members[source]:
                own = _line_ratios(line.readings, windows, float(unit), other["window_ms"])
                if own.size:
                    ratios.append(own)
                    by_line[line.line_id] = float(np.median(own))
            if not ratios:
                continue
            pooled = np.concatenate(ratios)
            found.append(
                DefinitionFactor(
                    source=source,
                    target=target,
                    readings=int(pooled.size),
                    median=float(np.median(pooled)),
                    p10=float(np.percentile(pooled, 10)),
                    p90=float(np.percentile(pooled, 90)),
                    by_line=by_line,
                )
            )
    return found


def _line_ratios(readings, windows, unit: float, interval) -> np.ndarray:
    if "window_values" not in readings or "m_mv_v" not in readings:
        return np.zeros(0)
    used = (
        readings["use_ip"].to_numpy(bool) if "use_ip" in readings else np.ones(len(readings), bool)
    )
    stored = [_values(item, len(windows)) for item in readings["window_values"]]
    values = np.vstack(stored) * unit if stored else np.zeros((0, len(windows)))
    other = window_mean(values, windows, interval)
    own = readings["m_mv_v"].to_numpy(float)
    good = used & np.isfinite(own) & (own > 0) & np.isfinite(other) & (other > 0)
    return own[good] / other[good]


def _values(item, count: int) -> np.ndarray:
    """One reading's stored window values; ``nan`` where it stores none or a different count."""

    if isinstance(item, str):
        item = json.loads(item) if item.strip() else []
    values = np.asarray(item if item is not None else [], dtype=float).reshape(-1)
    return values if values.size == count else np.full(count, np.nan)


def closest_pairs(lines: Sequence[Any], factors: Sequence[DefinitionFactor]) -> list[dict]:
    """Where a line of one definition comes closest to a line of another, within
    ``PAIR_REACH_SPACINGS`` of the wider of their electrode spacings: their models compared
    cell against nearest cell, closest pairs first.

    Each cell of the pair's finer line (its shorter electrode spacing) inside its IP depth of
    investigation and its electrode span is matched to the nearest such cell of the other,
    depth counted ``DEPTH_WEIGHT`` times, and kept within the lines' closest approach plus the
    wider electrode spacing. Each pair gives the median chargeability and resistivity of the
    matched cells on either side, their rank correlations and, where a factor between the two
    definitions is known, the ratio of the medians over it: what the windows do not explain."""

    from scipy.spatial import KDTree
    from scipy.stats import spearmanr

    labelled = [(line, line_definition(line)) for line in lines]
    labelled = [(line, definition["label"]) for line, definition in labelled if definition]
    pairs: dict[tuple[str, str], tuple[tuple[Any, str], tuple[Any, str], float, float]] = {}
    for line, label in labelled:
        others = [(other, other_label) for other, other_label in labelled if other_label != label]
        if not others:
            continue
        other, other_label = min(others, key=lambda item: line.trace.distance(item[0].trace))
        apart = float(line.trace.distance(other.trace))
        wider = max(_spacing(line), _spacing(other))
        key = tuple(sorted((line.line_id, other.line_id)))
        if apart <= PAIR_REACH_SPACINGS * wider and key not in pairs:
            # The finer line's cells are matched to the coarser's: each of its cells finds one
            # of the other's, which holds the ground of several, where the other way round
            # would pick a few of the finer line's cells and leave the rest unread.
            first, second = sorted(
                ((line, label), (other, other_label)),
                key=lambda item: (_spacing(item[0]), item[0].line_id),
            )
            pairs[key] = (first, second, apart, wider)
    ratios = {(f.source, f.target): f.median for f in factors}
    found = []
    for (first, a_label), (second, b_label), apart, wider in sorted(
        pairs.values(), key=lambda item: item[2]
    ):
        a_points, a_cells = _cells(first)
        b_points, b_cells = _cells(second)
        if not len(a_points) or not len(b_points):
            continue
        distance, index = KDTree(b_points).query(a_points, distance_upper_bound=apart + wider)
        kept = np.isfinite(distance)
        if kept.sum() < 3:
            continue
        a, b = a_cells[kept], b_cells[index[kept]]
        charge = (float(np.median(a[:, 0])), float(np.median(b[:, 0])))
        record = {
            "lines": [first.line_id, second.line_id],
            "definitions": [a_label, b_label],
            "closest_m": round(apart, 1),
            "matched_cells": int(kept.sum()),
            "chargeability_median_mv_v": list(charge),
            "resistivity_median_ohm_m": [float(np.median(a[:, 1])), float(np.median(b[:, 1]))],
            "chargeability_rank_correlation": float(spearmanr(a[:, 0], b[:, 0])[0]),
            "resistivity_rank_correlation": float(spearmanr(a[:, 1], b[:, 1])[0]),
        }
        for source, target, ratio in (
            (b_label, a_label, charge[1] / charge[0]),
            (a_label, b_label, charge[0] / charge[1]),
        ):
            if (source, target) in ratios and math.isfinite(ratio) and ratio > 0:
                record.update(
                    source=source,
                    target=target,
                    chargeability_ratio=ratio,
                    definition_factor=ratios[(source, target)],
                    unexplained_ratio=ratio / ratios[(source, target)],
                )
        found.append(record)
    return found


def _spacing(line) -> float:
    return float(line.metadata.get("electrode_spacing_m") or 0.0)


def _cells(line) -> tuple[np.ndarray, np.ndarray]:
    """The cells of ``line`` inside its IP depth of investigation and its electrode span: their
    places (easting, northing, weighted depth) and values (chargeability, resistivity)."""

    cells = line.cells
    along = cells["along_m"].to_numpy(float)
    keep = (
        np.asarray(line.admitted("ip"), bool)
        & (along >= line.electrode_from)
        & (along <= line.electrode_to)
    )
    places = np.column_stack(
        (
            cells["easting"].to_numpy(float),
            cells["northing"].to_numpy(float),
            DEPTH_WEIGHT * cells["depth_m"].to_numpy(float),
        )
    )[keep]
    values = np.column_stack(
        (cells["chargeability_mv_v"].to_numpy(float), cells["resistivity_ohm_m"].to_numpy(float))
    )[keep]
    good = np.isfinite(places).all(axis=1) & np.isfinite(values).all(axis=1)
    return places[good], values[good]
