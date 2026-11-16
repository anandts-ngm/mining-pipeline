"""The deposit maps against drilled holes: the satellite systems' reliability fitted on drilled
intervals, and each model's map tested on the holes it did not see.

A drilled interval is mineralised in an element where a reading of it reaches the declared cut;
a hole is mineralised for a deposit model where an interval within the depth the map's evidence
reads (the catalogue's ``area_depth_m``) is mineralised in one of the model's commodities, and
barren for it where its readings of those commodities are all judged and none reaches its cut.

The satellite systems enter a map only at the reliability their support earns on the drilled
intervals: the lift of the support-weighted share of mineralised intervals over the share of all
intervals, shrunk towards a declared value (``source_calibration.fit_reliability``, the drill
calculation's fit). A system no drilled interval lies under, or one every interval of which is
mineralised, is untested and is not read: the mineral-systems mapping is review context until
the drilling measures it.

Each model's map is tested leave one hole out: the satellite reliabilities are fitted again
without the hole, the map rescored with them and the hole scored by the mean of the map over its
trace, so no hole grades a reliability it chose. The test is the area under the ROC curve over
the holes (how often a mineralised hole scores above a barren one, ties counting half), with a
95 % interval from resampling whole holes (``validation.grouped_auc_interval``), against two
references that know nothing of the map's alignment with the holes: the holes' labels permuted
among them, and the map shifted on a torus the size of its grid (Upton and Fingleton 1985), which
keeps its patches' size and clustering and moves them off the holes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.deposit_maps import MapGrid, Scores

__all__ = [
    "MINIMUM_HOLES",
    "SCORES",
    "drilled_intervals",
    "fit_satellite",
    "hole_labels",
    "system_support",
    "validate",
]

#: Judgement: a model's map is tested only on at least three holes holding both outcomes, as
#: the model check asks of its holes: one or two holes give a hole bootstrap one or three
#: distinct resamples, and no AUC worth reading.
MINIMUM_HOLES = 3
#: The scores a model's map is tested by: its Bayes factor against the other models together,
#: the map's own question, and against barren ground.
SCORES = ("against_others", "against_barren")


def drilled_intervals(
    collars: pd.DataFrame,
    readings: pd.DataFrame,
    cuts: Mapping[str, float],
    *,
    depth_from_m: float,
    depth_to_m: float,
) -> pd.DataFrame:
    """One row per hole and reading depth whose straight-trace position lies between
    ``depth_from_m`` and ``depth_to_m`` below its collar, with its plan position and, per element
    of ``cuts`` (ppm), whether it reaches its cut: true, false, or missing where a reading below
    detection has its limit at or above the cut. ``mineralised`` is any element reaching its
    cut, and missing where none does and an element is not judged there; an element no reading
    of the run judges anywhere is left out of that test, since it would leave every interval
    that does not reach a cut unknown."""

    from mining_pipeline.core.drilling.hole_database import trace_points

    columns = ["hole_id", "depth_m", "easting", "northing", "vertical_m", *cuts, "mineralised"]
    readings = readings[readings["element"].isin(list(cuts))]
    if readings.empty or collars.empty:
        return pd.DataFrame(columns=columns)
    placed = {str(row["hole_id"]): row for row in collars.to_dict("records")}
    cut = readings["element"].map(cuts).to_numpy(float)
    value = readings["value_ppm"].to_numpy(float)
    limit = readings["detection_limit_ppm"].to_numpy(float)
    censored = readings["censored"].to_numpy(bool)
    reached = pd.array([pd.NA] * len(readings), dtype="boolean")
    detected = ~censored & np.isfinite(value)
    reached[detected] = value[detected] >= cut[detected]
    reached[censored & np.isfinite(limit) & (limit < cut)] = False
    judged = (
        readings.assign(hole_id=readings["hole_id"].astype(str), reached=reached)
        .groupby(["hole_id", "depth_m", "element"])["reached"]
        .max()
        .unstack("element")
    )
    frames = []
    for hole, rows in judged.groupby(level="hole_id"):
        collar = placed.get(str(hole))
        if collar is None:
            continue
        depths = rows.index.get_level_values("depth_m").to_numpy(float)
        top = (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"]))
        points = trace_points(top, float(collar["azimuth_deg"]), float(collar["dip_deg"]), depths)
        frames.append(
            pd.DataFrame(
                {
                    "hole_id": hole,
                    "depth_m": depths,
                    "easting": points[:, 0],
                    "northing": points[:, 1],
                    "vertical_m": top[2] - points[:, 2],
                    **{element: rows[element].to_numpy() for element in rows.columns},
                }
            )
        )
    if not frames:
        return pd.DataFrame(columns=columns)
    found = pd.concat(frames, ignore_index=True)
    found = found[(found["vertical_m"] >= depth_from_m) & (found["vertical_m"] <= depth_to_m)]
    for element in cuts:
        found[element] = found.get(element, pd.Series(pd.NA, index=found.index)).astype("boolean")
    flags = found[list(cuts)]
    reached = flags.fillna(False).any(axis=1).to_numpy(bool)
    judged = [element for element in cuts if flags[element].notna().any()]
    known = flags[judged].notna().all(axis=1).to_numpy(bool) if judged else reached
    mineralised = pd.array(reached, dtype="boolean")
    mineralised[~reached & ~known] = pd.NA
    found["mineralised"] = mineralised
    return found[columns].reset_index(drop=True)


def hole_labels(
    intervals: pd.DataFrame, commodities: Mapping[str, Sequence[str]]
) -> dict[str, dict[str, bool]]:
    """Per model, each hole mineralised (true) or barren (false) in the model's commodities that
    have a cut; a hole none of whose readings of them can be judged, and a model with no such
    commodity, are left out."""

    found: dict[str, dict[str, bool]] = {}
    for model, elements in commodities.items():
        read = [element for element in elements if element in intervals.columns]
        if not read:
            continue
        labels: dict[str, bool] = {}
        for hole, rows in intervals.groupby("hole_id"):
            flags = rows[read]
            if flags.fillna(False).to_numpy(bool).any():
                labels[str(hole)] = True
            elif flags.notna().to_numpy().any():
                labels[str(hole)] = False
        found[model] = labels
    return found


def system_support(raster, groups: int, x, y) -> np.ndarray:
    """The drill calculation's support of one mineral system at each point
    (``assemblage_support``): the share of its ``groups`` anomalous in the mineral-systems cell
    holding the point, zero where fewer than the run's minimum are, and unknown (NaN) where no
    group is observed or the point lies off the run's grid."""

    from rasterio.transform import rowcol

    from mining_pipeline.core.interpretation.deposit_evidence import NOT_OBSERVED

    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    found = np.full(x.size, np.nan)
    if not x.size:
        return found
    rows, columns = (np.asarray(v) for v in rowcol(raster.transform, x, y))
    height, width = raster.counts.shape
    on = (rows >= 0) & (rows < height) & (columns >= 0) & (columns < width)
    count = raster.counts[rows[on], columns[on]].astype(float)
    support = np.where(count >= raster.minimum_groups, count / groups, 0.0)
    support[count == NOT_OBSERVED] = np.nan
    found[on] = support
    return found


def fit_satellite(
    supports: Mapping[str, np.ndarray],
    mineralised: np.ndarray,
    *,
    declared: float,
    prior_count: float,
    keep: np.ndarray | None = None,
) -> dict[str, dict[str, Any]]:
    """Each system's reliability fitted on the drilled intervals ``keep`` marks (all where
    omitted), with whether it was tested and the weight the map raises its likelihood to:
    the fitted reliability, or zero where the drilling does not measure it."""

    from mining_pipeline.core.interpretation.source_calibration import fit_reliability

    outcome = pd.array(mineralised, dtype="boolean")
    known = ~np.asarray(outcome.isna(), dtype=bool)
    keep = np.ones(len(outcome), dtype=bool) if keep is None else np.asarray(keep, dtype=bool)
    found: dict[str, dict[str, Any]] = {}
    for system, support in supports.items():
        support = np.asarray(support, dtype=float)
        use = keep & known & np.isfinite(support)
        fit = fit_reliability(
            f"satellite:{system}",
            support[use],
            np.asarray(outcome[use].astype(bool), dtype=bool),
            declared=declared,
            prior_count=prior_count,
        )
        tested = fit.lift is not None
        if not use.any():
            why = "no drilled interval lies where the system is observed"
        elif fit.support <= 0:
            why = "no drilled interval lies under its support"
        elif not tested:
            why = "every drilled interval under it is mineralised, so nothing tells it from chance"
        elif fit.fitted <= 0:
            why = (
                "the drilled intervals under its support are mineralised no more often than "
                "the intervals overall"
            )
        else:
            why = "fitted on the drilled intervals"
        found[system] = {
            **fit.as_record(),
            "tested": tested,
            "weight": float(fit.fitted) if tested else 0.0,
            "reason": why,
        }
    return found


def _auc_test(scores: np.ndarray, labels: np.ndarray, nulls: Mapping[str, np.ndarray], holes):
    from mining_pipeline.core.drilling.validation import grouped_auc_interval, roc_auc

    auc = roc_auc(scores, labels)
    record: dict[str, Any] = {"auc": auc}
    if auc is None:
        return record
    record["interval"] = grouped_auc_interval(scores, labels, np.zeros(len(scores)), holes)[
        "interval"
    ]
    for name, values in nulls.items():
        values = values[np.isfinite(values)]
        record[f"{name}_median"] = float(np.median(values)) if values.size else None
        record[f"{name}_p95"] = float(np.percentile(values, 95)) if values.size else None
        record[f"{name}_p_value"] = (
            float((1 + np.sum(values >= auc)) / (1 + values.size)) if values.size else None
        )
    return record


def validate(
    scores: Scores,
    grid: MapGrid,
    intervals: pd.DataFrame,
    labels: Mapping[str, Mapping[str, bool]],
    *,
    satellite: Callable[[np.ndarray], Mapping[str, float]] | None = None,
    draws: int = 999,
    seed: int = 0,
) -> dict[str, Any]:
    """Each model's map tested on the held-out holes (see the module's docstring).

    ``satellite`` gives the systems' weights fitted on the intervals a boolean mask keeps; each
    hole's fold refits them without it. Returns per hole its intervals, those on the scored
    grid, its fold's satellite weights and its score per model, and per model and score
    (``SCORES``) the holes, the AUC with its interval, and each reference's median, 95th
    percentile and the p-value of the AUC against it."""

    from mining_pipeline.core.drilling.validation import roc_auc

    positions = grid.positions()
    rows, columns = grid.cell_of(intervals["easting"], intervals["northing"])
    on = rows >= 0
    place = np.where(on, positions[np.maximum(rows, 0), np.maximum(columns, 0)], -1)
    holes = sorted({str(h) for h, p in zip(intervals["hole_id"], place, strict=True) if p >= 0})
    rng = np.random.default_rng(seed)
    height, width = grid.shape
    shifts = []
    while len(shifts) < draws:
        shift = (int(rng.integers(0, height)), int(rng.integers(0, width)))
        if shift != (0, 0):
            shifts.append(shift)
    maps: dict[tuple, dict[str, np.ndarray]] = {}
    hole_rows: list[dict[str, Any]] = []
    observed = {name: np.full((len(holes), len(scores.models)), np.nan) for name in SCORES}
    shifted = {name: np.zeros((draws, len(holes), len(scores.models))) for name in SCORES}
    hole_ids = intervals["hole_id"].astype(str).to_numpy()
    for k, hole in enumerate(holes):
        weights = dict(satellite(hole_ids != hole)) if satellite is not None else {}
        key = tuple(sorted(weights.items()))
        if key not in maps:
            total = scores.log_likelihood(weights)
            maps[key] = {
                "against_others": scores.against_others(total),
                "against_barren": scores.against_barren(total),
            }
        own = (hole_ids == hole) & (place >= 0)
        cells = place[own]
        for name in SCORES:
            values = np.nan_to_num(maps[key][name], nan=0.0, posinf=0.0, neginf=0.0)
            observed[name][k] = values[:, cells].mean(axis=1)
            for draw, (down, across) in enumerate(shifts):
                moved = positions[(rows[own] + down) % height, (columns[own] + across) % width]
                # Ground off the licence holds no evidence: its score is a Bayes factor of one.
                taken = np.where(moved >= 0, values[:, np.maximum(moved, 0)], 0.0)
                shifted[name][draw, k] = taken.mean(axis=1)
        hole_rows.append(
            {
                "hole_id": hole,
                "intervals": int((hole_ids == hole).sum()),
                "intervals_scored": int(own.sum()),
                "satellite_weights": weights,
                **{
                    f"{name}:{model}": float(observed[name][k, index])
                    for name in SCORES
                    for index, model in enumerate(scores.models)
                },
            }
        )
    results = []
    for model, held in labels.items():
        if model not in scores.models:
            continue
        index = scores.models.index(model)
        tested = [k for k, hole in enumerate(holes) if hole in held]
        label = np.array([held[holes[k]] for k in tested], dtype=bool)
        positives, negatives = int(label.sum()), int((~label).sum())
        for name in SCORES:
            row: dict[str, Any] = {
                "model": model,
                "score": name,
                "holes": len(tested),
                "mineralised_holes": positives,
                "barren_holes": negatives,
            }
            if positives == 0 or negatives == 0 or len(tested) < MINIMUM_HOLES:
                row["auc"] = None
                row["reason"] = (
                    f"{positives} mineralised and {negatives} barren holes: an AUC needs both, "
                    f"over at least {MINIMUM_HOLES} holes"
                )
                results.append(row)
                continue
            values = observed[name][tested, index]
            permuted = np.array(
                [roc_auc(values, rng.permutation(label)) for _ in range(draws)], dtype=float
            )
            moved = np.array(
                [roc_auc(shifted[name][draw, tested, index], label) for draw in range(draws)],
                dtype=float,
            )
            ids = np.array([holes[k] for k in tested])
            row.update(_auc_test(values, label, {"permutation": permuted, "shift": moved}, ids))
            results.append(row)
    return {
        "holes": hole_rows,
        "results": results,
        "intervals": int(len(intervals)),
        "intervals_off_grid": int((place < 0).sum()),
        "draws": int(draws),
        "seed": int(seed),
        "minimum_holes": MINIMUM_HOLES,
    }
