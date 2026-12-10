"""Each evidence source's skill on its own, at the drilled intervals the hold-outs score.

The hold-outs score the combined belief, and a combination can put mineralised intervals ahead
of barren ones only as far as its sources can. At every interval a hold-out scores, each
source's own evidence is therefore read from the realisations the test already drew
(:func:`source_evidence`): the target mass the combination took from the source there, as its
median and mean over the realisations, and the value the source turned into belief there where
it has one (``target_model.SourceReading``: chargeability, the magnetic model, the soil anomaly
carried down, the distance to a crush zone's plane). Each source is then ranked alone
(:func:`source_skill`) by the measure the hold-outs rank the combined score by: the pooled and
within-hole ROC-AUC with a bootstrap over holes (``validation.holdout_metrics``). Nothing here
changes how targets are made or ranked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.target_model import (
    ActiveCells,
    SourceModel,
    SourceReading,
)

__all__ = [
    "MASS_MEAN",
    "MASS_MEDIAN",
    "READING",
    "SKILL_BASIS",
    "SKILL_COLUMNS",
    "SourceSkill",
    "source_evidence",
    "source_readings",
    "source_skill",
]

#: The suffixes of a source's columns in a hold-out's table, after the source's name.
MASS_MEDIAN = "_target_mass_median"
MASS_MEAN = "_target_mass_mean"
READING = "_reading"

#: Why each value of a skill table means what it says, as its summary records it.
SKILL_BASIS = {
    "target_mass": (
        "The target mass the combination took from the source at the interval: the source's "
        "layer discounted to the reliability fitted by that fold or model, at the cells the "
        "interval's position draws land in, averaged over the draws as the combined score is, "
        "one value per realisation; the table gives its median and mean over the realisations "
        "and the AUC ranks by the mean. Each fold fits its own reliability, so pooled across "
        "holes the mass also carries the folds' differences; the within-hole AUC and the "
        "reading do not."
    ),
    "reading": (
        "The value the source turned into belief at the interval, before any threshold or "
        "reliability, averaged over the draws the realisation's option reads and over the "
        "realisations; an interval no option reads has none and is left out. It is ranked with "
        "the end the source takes as favourable first (ranks_first), and higher first for a "
        "source whose options favour either end, as the magnetics' readings of a high and of a "
        "low beside a high do, "
        "where an AUC below 0.5 says low readings come first."
    ),
    "roc_auc_pooled": (
        "The chance a mineralised interval ranks ahead of a barren one over every such pair, "
        "ties counting half (Hanley and McNeil 1982); 0.5 is no skill. Its interval is a "
        "bootstrap over holes, since a hole's intervals are correlated (Efron and Tibshirani "
        "1993), drawn by the scheme and seed the combined score's interval is "
        "(validation.holdout_metrics)."
    ),
    "roc_auc_within_hole": (
        "The same over pairs of intervals of one hole only: whether the source finds the "
        "mineralised part of a hole, not which holes are mineralised."
    ),
    "intervals_with_evidence": (
        "The scored intervals where any realisation took target mass from the source, and the "
        "mineralised among them; the rest tie at no mass, so a source that reaches few "
        "intervals can separate few, whatever its AUC."
    ),
}

#: The skill table's columns, one row per source.
SKILL_COLUMNS = (
    "source",
    "intervals",
    "mineralised",
    "holes",
    "intervals_with_evidence",
    "mineralised_with_evidence",
    "target_mass_roc_auc_pooled",
    "target_mass_roc_auc_pooled_low",
    "target_mass_roc_auc_pooled_high",
    "target_mass_roc_auc_within_hole",
    "target_mass_holes_with_both_classes",
    "reading",
    "reading_favours",
    "reading_ranks_first",
    "intervals_with_reading",
    "mineralised_with_reading",
    "reading_roc_auc_pooled",
    "reading_roc_auc_pooled_low",
    "reading_roc_auc_pooled_high",
    "reading_roc_auc_within_hole",
    "reading_holes_with_both_classes",
)


def source_evidence(
    model, sources: Sequence[SourceModel], cells, *, outside_commits_nothing: bool
) -> pd.DataFrame:
    """Per interval, each source's target mass over the realisations and its reading.

    ``model`` is the realisations (``target_model.RealisationSet``) the ``sources`` were combined
    in, the geology among them, and ``cells`` (draws, intervals) the flat cells of each
    interval's position draws, -1 outside the grid. Each source gives ``<name>_target_mass_
    median`` and ``<name>_target_mass_mean`` and, where it has a reading, ``<name>_reading``.

    A realisation's mass at an interval is the target mass it took from the source at the
    cells the interval's draws land in, averaged over the draws inside the grid, an interval
    with none having no mass (NaN), as the historical hold-out scores belief; with
    ``outside_commits_nothing`` over every draw, one outside the grid committing nothing, as a
    blind bin's target fraction counts it. A cell the realisations did not combine (above
    ground, outside the analysis extent) commits nothing. The masses come from the store the
    realisations were combined from (``SourceModel.compact``), discounted by the source's scale
    as the combination discounted them, so no layer is built again.

    A reading is the drawn option's mean over the draws it reads, averaged over the
    realisations whose option reads the interval. One source is read at a time, holding its
    realisations' values at these intervals only.
    """

    cells = np.asarray(cells)
    draws, count = cells.shape
    columns: dict[str, np.ndarray] = {}
    if not sources:
        return pd.DataFrame(index=range(count))
    inside = cells >= 0
    safe = np.where(inside, cells, 0)
    active = ActiveCells.where(model.below_ground)
    if active.index.size:
        position = np.minimum(np.searchsorted(active.index, safe), active.index.size - 1)
        combined = inside & (active.index[position] == safe)
    else:
        position, combined = np.zeros_like(safe), np.zeros_like(inside)
    divisor = np.full(count, float(draws)) if outside_commits_nothing else inside.sum(axis=0)
    unscored = divisor == 0
    weights = np.asarray(model.weights, dtype=float)
    weights = weights / weights.sum()
    for source in sources:
        options, drawn = np.unique(np.asarray(model.draws[source.name]), return_inverse=True)
        mass = np.empty((len(options), count))
        for k, option in enumerate(options):
            target = source.compact(int(option), active)[0]
            mass[k] = np.where(combined, target[position], 0.0).sum(axis=0)
        mass = mass * float(source.scale) / np.where(unscored, 1.0, divisor)
        mass[:, unscored] = np.nan
        each = mass[drawn]
        columns[f"{source.name}{MASS_MEDIAN}"] = np.median(each, axis=0)
        columns[f"{source.name}{MASS_MEAN}"] = weights @ each
        if source.reading is not None:
            columns[f"{source.name}{READING}"] = _reading(
                source.reading, options, drawn, safe, inside, weights
            )
    return pd.DataFrame(columns)


def _reading(reading: SourceReading, options, drawn, safe, inside, weights) -> np.ndarray:
    """The realisation-weighted mean of the drawn options' readings at each interval, each the
    mean over the interval's draws inside the grid that the option reads."""

    per_option = np.full((len(options), safe.shape[1]), np.nan)
    for k, option in enumerate(options):
        values = np.where(inside, reading.at(int(option), safe), np.nan)
        seen = np.isfinite(values)
        total = np.where(seen, values, 0.0).sum(axis=0)
        per_option[k] = np.where(seen.any(axis=0), total / np.maximum(seen.sum(axis=0), 1), np.nan)
    each = per_option[drawn]
    seen = np.isfinite(each)
    share = weights @ seen
    total = weights @ np.where(seen, each, 0.0)
    return np.where(share > 0, total / np.where(share > 0, share, 1.0), np.nan)


def source_readings(sources: Sequence[SourceModel]) -> dict[str, SourceReading | None]:
    """Each source's reading by name, ``None`` for one with none, in the sources' order."""

    return {source.name: source.reading for source in sources}


@dataclass(frozen=True)
class SourceSkill:
    """A test's skill table (``SKILL_COLUMNS``, one row per source) and its summary block."""

    table: pd.DataFrame
    summary: dict[str, Any]


def source_skill(
    table: pd.DataFrame,
    mineralised,
    holes,
    readings: Mapping[str, SourceReading | None],
    *,
    draws: int,
    seed: int,
) -> SourceSkill:
    """Each source of ``readings`` ranked alone on the intervals of ``table``.

    ``table`` holds the columns :func:`source_evidence` writes, one row per scored interval,
    ``mineralised`` whether each is mineralised and ``holes`` its hole. The target mass and the
    reading are each scored by ``validation.holdout_metrics`` with ``draws`` bootstrap draws
    from ``seed``, as the combined score is, the intervals a source has no value at left out.
    A source missing from ``table`` is skipped.
    """

    from mining_pipeline.core.drilling.validation import holdout_metrics

    labels = np.asarray(mineralised, dtype=bool)
    groups = np.asarray(holes)
    confidence: list[float] = []

    def scored(values) -> dict[str, Any] | None:
        values = np.asarray(values, dtype=float)
        if not np.isfinite(values).any():
            return None
        found = holdout_metrics(values, labels, groups, draws=draws, seed=seed)
        confidence.append(float(found["confidence"]))
        return found

    records, rows = [], []
    for name, reading in readings.items():
        if f"{name}{MASS_MEAN}" not in table:
            continue
        mass = table[f"{name}{MASS_MEAN}"].to_numpy(float)
        found = scored(mass)
        has = np.nan_to_num(mass) > 0
        record: dict[str, Any] = {
            "source": name,
            "intervals": int(np.isfinite(mass).sum()),
            "mineralised": int((np.isfinite(mass) & labels).sum()),
            "holes": int(len(np.unique(groups[np.isfinite(mass)]))),
            "target_mass": {
                "intervals_with_evidence": int(has.sum()),
                "mineralised_with_evidence": int((has & labels).sum()),
                **_auc(found),
            },
            "reading": None,
        }
        if reading is not None and f"{name}{READING}" in table:
            values = table[f"{name}{READING}"].to_numpy(float)
            first = "lower" if reading.favours == "lower" else "higher"
            found = scored(-values if first == "lower" else values)
            read = np.isfinite(values)
            record["reading"] = {
                "description": reading.description,
                "favours": reading.favours,
                "ranks_first": first,
                "intervals_with_reading": int(read.sum()),
                "mineralised_with_reading": int((read & labels).sum()),
                **_auc(found),
            }
        records.append(record)
        rows.append(_row(record))
    summary = {
        "sources": records,
        "confidence": confidence[0] if confidence else None,
        "bootstrap_draws": int(draws),
        "bootstrap_seed": int(seed),
        "basis": SKILL_BASIS,
    }
    return SourceSkill(pd.DataFrame(rows, columns=list(SKILL_COLUMNS)), summary)


def _auc(found: dict[str, Any] | None) -> dict[str, Any]:
    keys = ("roc_auc_pooled", "roc_auc_pooled_interval", "roc_auc_within_hole")
    if found is None:
        return {**dict.fromkeys(keys), "holes_with_both_classes": 0}
    return {key: found[key] for key in (*keys, "holes_with_both_classes")}


def _row(record: dict[str, Any]) -> dict[str, Any]:
    row = {key: record[key] for key in ("source", "intervals", "mineralised", "holes")}
    mass = record["target_mass"]
    row["intervals_with_evidence"] = mass["intervals_with_evidence"]
    row["mineralised_with_evidence"] = mass["mineralised_with_evidence"]
    row.update(_auc_columns("target_mass", mass))
    reading = record["reading"]
    if reading is not None:
        row["reading"] = reading["description"]
        row["reading_favours"] = reading["favours"]
        row["reading_ranks_first"] = reading["ranks_first"]
        row["intervals_with_reading"] = reading["intervals_with_reading"]
        row["mineralised_with_reading"] = reading["mineralised_with_reading"]
        row.update(_auc_columns("reading", reading))
    return row


def _auc_columns(prefix: str, found: dict[str, Any]) -> dict[str, Any]:
    low, high = found["roc_auc_pooled_interval"] or (None, None)
    return {
        f"{prefix}_roc_auc_pooled": found["roc_auc_pooled"],
        f"{prefix}_roc_auc_pooled_low": low,
        f"{prefix}_roc_auc_pooled_high": high,
        f"{prefix}_roc_auc_within_hole": found["roc_auc_within_hole"],
        f"{prefix}_holes_with_both_classes": found["holes_with_both_classes"],
    }
