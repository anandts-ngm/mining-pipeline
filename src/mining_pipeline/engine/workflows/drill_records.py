"""What a drill calculation writes for each hole it proposes: its forecast over its plausible
deviated paths, its predicted log and its predicted grades.

The target programme (``drill_targeting.design_programme``), the declared holes and the
near-miss and best exploration holes (``drill_tiers``) are each forecast the same way and
written to the same tables, so a hole's records read the same whatever tier proposed it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context

__all__ = ["design_grades", "log_rows", "programme_grades", "programme_records", "write_programme"]


def _straight_bins(row: dict, bin_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Bin edges along a design and its direction (east, north, up)."""

    from mining_pipeline.core.drilling.planning import directions

    length = float(row["planned_depth_m"])
    edges = np.append(np.arange(0.0, length, bin_m), length)
    return edges, directions(float(row["azimuth_deg"]), -float(row["dip_deg"]))


def design_grades(
    grade, designs: pd.DataFrame, search, *, probability: float
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Predicted grades along every design's planned path: per bin, as metres above each
    cutoff, and as the intervals where a cutoff is exceeded with at least ``probability``.

    Returns the per-bin table; one row per design with, for every element, the metres the
    composites inform (``grade_<element>_informed_m``) and for every cutoff the expected
    metres above it within them (the sum over informed bins of their length times its
    exceedance); and every design's intervals with their along-hole and vertical depths,
    crossing angle and true thickness, so each ranked option can be read without the programme.
    Uninformed metres count towards no cutoff: there the model would only return its prior.
    """

    from mining_pipeline.core.drilling.grade_model import grade_intervals, path_grades

    tables, totals, runs = [], [], []
    for row in designs.to_dict("records"):
        edges, vector = _straight_bins(row, search.bin_m)
        collar = np.array([row["easting"], row["northing"], row["rl_m"]], dtype=float)
        centres = (edges[:-1] + edges[1:]) / 2.0
        table = path_grades(grade.models, (collar + centres[:, None] * vector)[None], edges)
        lengths = np.diff(edges)
        total = {"design_id": row["design_id"]}
        for element, model in grade.models.items():
            informed = table[f"{element}_informed"].to_numpy(bool)
            total[f"grade_{element}_informed_m"] = float(lengths[informed].sum())
            for cutoff in model.cutoffs:
                chance = table[f"{element}_p_above_{cutoff:g}"].to_numpy(float)
                total[f"grade_{element}_m_above_{cutoff:g}"] = float(
                    lengths[informed] @ chance[informed]
                )
        totals.append(total)
        tables.append(table.assign(design_id=row["design_id"]))
        runs.append(
            grade_intervals(table, grade.models, probability=probability, direction=vector).assign(
                design_id=row["design_id"]
            )
        )
    return (
        pd.concat(tables, ignore_index=True),
        pd.DataFrame(totals),
        pd.concat(runs, ignore_index=True),
    )


def programme_grades(ctx: Context, grade, row: dict, search, *, index: int, stream: int = 51):
    """Predicted grades per bin along a programme hole over its plausible deviated paths, and the
    runs where each cutoff is exceeded with the declared probability. ``stream`` keeps the
    deviation draws of declared holes and of near-miss and best exploration holes apart from
    those of programme holes."""

    from mining_pipeline.core.drilling.grade_model import grade_intervals, path_grades
    from mining_pipeline.core.drilling.trajectories import (
        DeviationModel,
        desurvey,
        deviation_draws,
    )

    edges, vector = _straight_bins(row, search.bin_m)
    centres = (edges[:-1] + edges[1:]) / 2.0
    # A generator of its own, so adding grades leaves every other draw of the run unchanged.
    rng = np.random.default_rng((ctx.seed, stream, index))
    draws = search.deviation_draws
    md, azimuth, dip = deviation_draws(
        row["azimuth_deg"],
        -row["dip_deg"],
        row["planned_depth_m"],
        DeviationModel(search.sd_azimuth_deg_per_100m, search.sd_dip_deg_per_100m),
        draws=draws,
        rng=rng,
    )
    collars = np.tile([row["easting"], row["northing"], row["rl_m"]], (draws, 1)).astype(float)
    collars[:, :2] += rng.normal(0.0, search.setout_sd_m, (draws, 2))
    table = path_grades(grade.models, desurvey(collars, md, azimuth, dip, centres), edges)
    runs = grade_intervals(
        table,
        grade.models,
        probability=float(ctx.spec["grade_model"].get("interval_probability", 0.5)),
        direction=vector,
    )
    hole = {"drill_hole_id": row["drill_hole_id"], "design_id": row["design_id"]}
    return table.assign(**hole), runs.assign(**hole)


def log_rows(model, hole_id: str, outcome: np.ndarray, search) -> list[dict[str, Any]]:
    """A hole's predicted log (``Predicted_Logs.csv`` rows) from its predicted outcome in every
    realisation and bin: per bin, the weighted share of realisations in target and in each
    class."""

    classes, flags = outcome // 2, outcome % 2
    rows = []
    for b in range(outcome.shape[1]):
        entry = {
            "drill_hole_id": hole_id,
            "from_m": b * search.bin_m,
            "to_m": (b + 1) * search.bin_m,
            "target_fraction": float(model.weights @ flags[:, b]),
        }
        for c, name in enumerate([*model.class_names, "outside model"]):
            entry[f"class_{name}"] = float(model.weights @ (classes[:, b] == c))
        rows.append(entry)
    return rows


def programme_records(
    ctx: Context,
    model,
    programme: pd.DataFrame,
    regions: dict[str, dict[str, Any]],
    outcomes: dict[str, np.ndarray],
    search,
    grade,
    *,
    deviation_rng: Callable[[int, dict], np.random.Generator],
    grade_stream: int = 51,
) -> tuple[pd.DataFrame, list[dict], list[pd.DataFrame], list[pd.DataFrame]]:
    """Each programme hole forecast over its plausible deviated paths
    (``planning.deviation_intervals``, on the region it is aimed at as the search left it),
    with its predicted log and, with a grade model, its predicted grades. ``deviation_rng``
    gives the generator of the hole at each position in ``programme``; ``grade_stream`` and
    the hole's ``programme_rank`` seed its grades. Returns the programme, its log rows and its
    grade bins and runs."""

    from mining_pipeline.core.drilling.planning import deviation_intervals

    rows, logs, grade_bins, grade_runs = [], [], [], []
    for k, row in enumerate(programme.to_dict("records")):
        row.update(
            deviation_intervals(
                model, row, regions[row["region_id"]], search, rng=deviation_rng(k, row)
            )
        )
        rows.append(row)
        if grade is not None and grade.models:
            bins, runs = programme_grades(
                ctx, grade, row, search, index=int(row["programme_rank"]), stream=grade_stream
            )
            grade_bins.append(bins)
            grade_runs.append(runs)
        logs += log_rows(model, row["drill_hole_id"], outcomes[row["design_id"]], search)
    return pd.DataFrame(rows), logs, grade_bins, grade_runs


def write_programme(
    out: Path,
    programme: pd.DataFrame,
    logs: list[dict],
    grade_bins: list[pd.DataFrame],
    grade_runs: list[pd.DataFrame],
) -> None:
    """The programme and its predicted logs and grades, as ``06_designs`` holds them."""

    programme.to_csv(out / "Drill_Programme.csv", index=False)
    pd.DataFrame(logs).to_csv(out / "Predicted_Logs.csv", index=False)
    if grade_bins:
        pd.concat(grade_bins, ignore_index=True).to_csv(out / "Predicted_Grades.csv", index=False)
        pd.concat(grade_runs, ignore_index=True).to_csv(
            out / "Predicted_Grade_Intervals.csv", index=False
        )
