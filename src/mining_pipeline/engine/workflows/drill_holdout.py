"""The hold-out tests and the sensitivity variants of a drill calculation (``drilling.calculate``).

Blind holes are predicted from target models built without them and scored against their logs
and analyses, and those predicted together can be back-tested (``drill_backtest``): put in the
order the model would have drilled them, against the order they were drilled in; each
historical hole's analyses are withheld in turn and the rest of the evidence
asked to rank its intervals; each declared variant rebuilds the targets with one setting changed
and repeats both tests on the same withheld intervals, paired with the base run.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.backtest import HolePath
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.positions import HolePosition, position_draws
from mining_pipeline.core.drilling.source_skill import (
    source_evidence,
    source_readings,
    source_skill,
)
from mining_pipeline.core.drilling.target_test import HeldOutHole
from mining_pipeline.core.interpretation.evidence_sources import calibration_support
from mining_pipeline.core.interpretation.target_model import SourceReading
from mining_pipeline.engine.workflows.drill_backtest import backtest, plans_from_blind_model
from mining_pipeline.engine.workflows.drill_declared import declared_holes
from mining_pipeline.engine.workflows.drill_dependence import check_dependent_sources
from mining_pipeline.engine.workflows.drill_deposit_link import (
    check_link_overrides,
    deposit_type_link,
)
from mining_pipeline.engine.workflows.drill_falsification import variant_test
from mining_pipeline.engine.workflows.drill_targeting import (
    Context,
    SharedEvidence,
    _with_overrides,
    design_programme,
    geophysical_members,
    satellite_evidence,
    shared_evidence,
    surface_geochemistry,
    target_model,
    variant_rebuilds,
)
from mining_pipeline.strict_json import write_json

__all__ = [
    "BLIND_SKILL_FILE",
    "HOLDOUT_SKILL_FILE",
    "blind_tests",
    "check_variants",
    "historical_holdout",
    "holdout_predictions",
    "sensitivity_runs",
    "variant_context",
]

#: Each source's skill on its own in the historical hold-out and the blind tests
#: (``core.drilling.source_skill``), beside their summaries in ``07_holdout``.
HOLDOUT_SKILL_FILE = "Historical_Holdout_Source_Skill.csv"
BLIND_SKILL_FILE = "Blind_Test_Source_Skill.csv"


#: How far a hold-out keeps a withheld hole out of what the run learned from the drilling
#: (``holdout.isolation``). ``shared``: every fold refits what is built from drilled analyses
#: and logged structure without its hole, and shares the run's geology, whose scenario weights
#: and the choice to apply them were made with every hole's logs. ``complete``: each fold also
#: weighs the scenarios, and chooses whether to, without its hole
#: (``scenario_weighting.weights_without``), and a hole whose logs shaped the geological models
#: themselves (logged contacts, the cover it pins) is not scored, since only a model built again
#: without it could hold it out. The blind tests are isolated the same way.
ISOLATIONS = ("shared", "complete")
DEFAULT_ISOLATION = "shared"
#: The step along a kept hole at which its path is sampled to measure a withheld interval's
#: distance to it; a numerical resolution, a metre at most off the distance.
TRACE_STEP_M = 2.0


def holdout_isolation(holdout: dict[str, Any]) -> str:
    """The isolation the ``holdout`` block declares (:data:`ISOLATIONS`), the default where it
    declares none."""

    isolation = holdout.get("isolation", DEFAULT_ISOLATION)
    if isolation not in ISOLATIONS:
        raise ValueError(f"holdout.isolation must be one of {ISOLATIONS}, not {isolation!r}")
    return str(isolation)


def _isolated_weights(ctx, shared: SharedEvidence, exclude) -> np.ndarray | None:
    """The scenario weights of a fold without the holes in ``exclude`` under complete isolation
    (``None``, the run's own, under shared isolation or where no log weighs the scenarios)."""

    from mining_pipeline.core.geology.scenario_weighting import weights_without

    if holdout_isolation(ctx.spec.get("holdout", {})) != "complete":
        return None
    evidence = shared.geology.get("log_evidence")
    return None if evidence is None else weights_without(evidence, exclude)[0]


def unseparable_holes(ctx, shared: SharedEvidence, candidates) -> list[str]:
    """The holes of ``candidates`` a complete hold-out cannot score: their logs shaped the
    geological models every fold shares (``conditioning_holes``). None under shared
    isolation."""

    if holdout_isolation(ctx.spec.get("holdout", {})) != "complete":
        return []
    conditioning = {str(hole) for hole in shared.geology.get("conditioning_holes", ())}
    return sorted(str(hole) for hole in candidates if str(hole) in conditioning)


def _hole_traces(ctx, positions: dict[str, HolePosition]) -> dict[str, np.ndarray]:
    from mining_pipeline.core.drilling.positions import nominal_positions

    return {
        str(hole): nominal_positions(
            position,
            np.arange(0.0, float(position.length_m) + TRACE_STEP_M, TRACE_STEP_M),
            terrain=ctx.terrain,
        )
        for hole, position in positions.items()
        if position is not None
    }


def _path_cells(ctx: Context, position: HolePosition, depths, draws: int, rng):
    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    assert ctx.grid is not None
    (paths,) = position_draws([(position, depths)], terrain=ctx.terrain, draws=draws, rng=rng)
    return grid_cell_index(ctx.grid, paths.reshape(-1, 3)).reshape(draws, len(depths))


def _fold_rng(ctx: Context, purpose: int, index: int) -> np.random.Generator:
    # Every fold has a generator of its own, so folds give the same answer in any order and
    # whether they run one after another or side by side.
    return np.random.default_rng((ctx.seed, purpose, index))


def blind_tests(ctx, holes: HoleEvidence, shared: SharedEvidence) -> dict[str, Any]:
    """Every declared blind hole predicted, frozen and scored, and the skill of them pooled.

    Each hole is predicted from everything except itself, unless ``holdout.blind_together``:
    then all of them are predicted from one model built without any of them, as if none had
    been drilled, which asks whether a campaign's results could have been foreseen from what
    was known before it. The pooled skill ranks every measured bin of every blind hole by its
    forecast target fraction (``validation.holdout_metrics``), and each source's own evidence in
    those bins alone (``source_skill``; ``Blind_Test_Source_Skill.csv`` and ``source_skill`` in
    the summary). A declared ``holdout.backtest`` then orders the holes predicted together as
    that model would have drilled them (``drill_backtest``), on the model and the paths their
    forecasts were frozen on.
    """

    from mining_pipeline.core.drilling.validation import holdout_metrics

    spec = ctx.spec["holdout"]
    names = [str(hole) for hole in spec.get("blind_holes", ())]
    together = bool(spec.get("blind_together", False))
    out = ctx.stage("07_holdout")
    scored = []
    readings: dict[str, SourceReading | None] = {}
    together_model = None
    if together and names:
        # A back-test that designs the plan reads the blind model's target volumes, so they are
        # decided over the run's own count of realisations, as the run's are.
        together_model = _blind_model(
            ctx,
            holes,
            shared,
            exclude=tuple(names),
            rng=_fold_rng(ctx, 21, 0),
            label="_blind",
            realisations=None if plans_from_blind_model(ctx.spec) else int(spec["realisations"]),
        )
        _gather_readings(readings, source_readings(together_model["sources"]))
        for index, hole in enumerate(names):
            scored.append(
                _score_blind_hole(
                    ctx, holes, together_model, hole, rng=_fold_rng(ctx, 22, index), out=out
                )
            )
    else:
        for index, hole in enumerate(names):
            # One generator builds the hole's model and then draws its paths, as it always has.
            rng = _fold_rng(ctx, 21, index)
            model = _blind_model(
                ctx,
                holes,
                shared,
                exclude=(hole,),
                rng=rng,
                label=f"_blind_{hole}",
                realisations=int(spec["realisations"]),
            )
            _gather_readings(readings, source_readings(model["sources"]))
            scored.append(_score_blind_hole(ctx, holes, model, hole, rng=rng, out=out))
    bins = pd.concat([table for _, table, _, _ in scored], ignore_index=True) if scored else None
    summary: dict[str, Any] = {
        "blind_holes": names,
        "together": together,
        "measured_bins": 0,
        "roc_auc": None,
        "basis": (
            "Every blind hole predicted from one model built without any of them"
            if together
            else "Each blind hole predicted from a model built without it"
        )
        + "; measured bins of all of them pooled, the interval a bootstrap over holes.",
    }
    if bins is not None:
        bins.to_csv(out / "Blind_Test_Bins.csv", index=False)
        measured = bins[np.isfinite(bins.observed_target)]
        summary["measured_bins"] = int(len(measured))
        if len(measured):
            metrics = holdout_metrics(
                measured.target_fraction,
                measured.observed_target == 1,
                measured.hole_id,
                draws=int(spec.get("bootstrap_draws", 2000)),
                seed=ctx.seed,
            )
            summary.update(metrics)
            summary["roc_auc"] = metrics["roc_auc_pooled"]
            summary["source_skill"] = _source_skill(
                ctx,
                measured,
                measured.observed_target == 1,
                readings,
                out=out / BLIND_SKILL_FILE,
            )
            if together_model is not None:
                # One model predicted every blind hole, so its fits stand beside how well each
                # source then ranked the blind holes' measured bins.
                summary["reliability_fits"] = [
                    {
                        **fit.as_record(),
                        "held_out_discrimination": held_out_discrimination(
                            summary["source_skill"], fit.source
                        ),
                    }
                    for fit in together_model["fits"]
                ]
    if spec.get("backtest") is not None:
        found = backtest(
            ctx,
            holes,
            together_model,
            [path for _, _, path, _ in scored],
            bins,
            out=out,
        )
        # Only a run that back-tests records it, so a run without the block writes the summary
        # it always wrote.
        if found is not None:
            summary["backtest"] = found
    write_json(out / "Blind_Test_Summary.json", summary)
    return {
        "holes": [scores for scores, _, _, _ in scored],
        "summary": summary,
        "bins": bins,
        "held_out": [held for _, _, _, held in scored if held is not None],
    }


def _blind_model(
    ctx,
    holes: HoleEvidence,
    shared: SharedEvidence,
    *,
    exclude,
    rng,
    label: str,
    realisations: int | None,
):
    """The target model built from everything except the holes in ``exclude``, from
    ``realisations`` realisations (the run's own count where ``None``).

    Their logs leave the geology weights, their analyses leave the downhole evidence, the grade
    model and the reliability fits, and their logged structure leaves the structural source.
    Where magnetic readings weigh the geology too, they weigh it again after the logs, as they
    do in the run. Under complete isolation (``holdout.isolation``) the choice to apply the log
    weights is made again without them too.
    """

    from mining_pipeline.core.geology.scenario_weighting import posterior_weights, tempered_update

    geology = shared.geology
    weights = _isolated_weights(ctx, shared, exclude)
    columns = [geology["holes"].index(hole) for hole in exclude if hole in geology.get("holes", ())]
    if (
        weights is None
        and geology.get("weighting_applied", True)
        and geology.get("log_likelihood") is not None
        and columns
    ):
        fraction = float(ctx.spec["geology"]["likelihood"]["minimum_ess_fraction"])
        weights, _, _ = posterior_weights(
            geology["log_likelihood"], exclude=columns, minimum_ess_fraction=fraction
        )
        magnetic = geology.get("magnetic_log_likelihood")
        if magnetic is not None:
            weights, _, _, _ = tempered_update(weights, magnetic, minimum_ess_fraction=fraction)
    return target_model(
        ctx,
        holes,
        shared,
        rng=rng,
        exclude_holes=tuple(exclude),
        label=label,
        realisations=realisations,
        geology_weights=weights,
    )


def _gather_readings(
    readings: dict[str, SourceReading | None], found: dict[str, SourceReading | None]
) -> None:
    """Add the sources of ``found`` not yet in ``readings``, so a source one model lacks
    (structure where its only zones were withheld) still has a row in the skill table."""

    for name, reading in found.items():
        readings.setdefault(name, reading)


def _source_skill(ctx, table: pd.DataFrame, mineralised, readings, *, out: Path):
    """Each source's skill on the scored intervals of ``table``, written to ``out`` and returned
    as the summary's ``source_skill`` block, with the bootstrap the combined score's has."""

    skill = source_skill(
        table,
        mineralised,
        table.hole_id,
        readings,
        draws=int(ctx.spec["holdout"].get("bootstrap_draws", 2000)),
        seed=ctx.seed,
    )
    skill.table.to_csv(out, index=False)
    return {"file": out.name, **skill.summary}


def _score_blind_hole(ctx, holes: HoleEvidence, blind, hole_id: str, *, rng, out: Path):
    """Freeze a blind model's forecast along a hole, then score it against the hole's record.

    The forecast along the hole's recorded collar and nominal path - class and target in each
    bin - is written before the comparison is made, so the comparison cannot shape it. Returns
    the scores, the hole's bins with their forecast and observed target, the path the
    forecast was read along with the class the log gives each bin (``backtest.HolePath``) and
    the realisations' prediction of its measured bins (``target_test.HeldOutHole``). A
    bin's observed target is whether its analyses reach the specification's outcome level
    (``evidence_sources.outcome_level``), as the calibration counts a mineralised interval.
    Each bin also carries every source's own evidence there, read with the forecast
    (``source_skill.source_evidence``; a draw outside the grid commits nothing, as the target
    fraction counts it).
    """

    from mining_pipeline.core.drilling.validation import (
        binned_outcomes,
        brier_score,
        interval_iou,
        log_score,
    )
    from mining_pipeline.core.interpretation.evidence_sources import (
        downhole_favour,
        outcome_known,
        outcome_level,
    )

    spec = ctx.spec["holdout"]
    record = next(r for r in holes.records if r["position"].hole_id == hole_id)
    position = record["position"]
    model = blind["model"]
    step = float(spec["bin_m"])
    edges = np.arange(0.0, position.length_m + step, step)
    centres = (edges[:-1] + edges[1:]) / 2
    cells = _path_cells(ctx, position, centres, int(spec["position_draws"]), rng)
    rules = holes.rules
    forecast_rows = []
    for b in range(len(centres)):
        column = cells[:, b]
        inside = column >= 0
        safe = np.where(inside, column, 0)
        target = model.target[:, safe].mean(axis=1) * inside.mean()
        classes = model.classes[:, safe][model.geology_index]
        entry = {
            "hole_id": hole_id,
            "from_m": edges[b],
            "to_m": edges[b + 1],
            "target_fraction": float(model.weights @ target),
        }
        for c, rule in enumerate(rules):
            entry[f"class_{rule.name}"] = float(model.weights @ (classes == c).mean(axis=1))
        forecast_rows.append(entry)
    forecast = pd.DataFrame(forecast_rows)
    grade = blind.get("grade")
    if grade is not None and grade.models:
        from mining_pipeline.core.drilling.grade_model import path_grades
        from mining_pipeline.core.drilling.positions import nominal_positions

        path = nominal_positions(position, centres, terrain=ctx.terrain)
        grades = path_grades(grade.models, path[None], edges)
        forecast = pd.concat([forecast, grades.drop(columns=["from_m", "to_m"])], axis=1)
    forecast.to_csv(out / f"Model_Prognosis_{hole_id}.csv", index=False)
    evidence = source_evidence(model, blind["sources"], cells, outside_commits_nothing=True)

    # Only now the hole's own record: logged class and screened target per bin.
    logged = holes.classes
    logged = logged[(logged.hole_id == hole_id) & (logged.class_index >= 0)]
    observed_class = np.full(len(centres), -1)
    for start, end, index_ in logged[["from_m", "to_m", "class_index"]].to_numpy(float):
        observed_class[(centres >= start) & (centres < end)] = int(index_)
    composites_table = holes.composites
    analyses = downhole_favour(
        composites_table[composites_table.hole_id == hole_id],
        ctx.spec["targets"]["sources"]["downhole"]["elements"],
    )
    observed_target, analysed = binned_outcomes(
        analyses[["from_m", "to_m"]].to_numpy(float) if len(analyses) else np.zeros((0, 2)),
        outcome_known(analyses, outcome_level(ctx.spec["targets"])),
        centres,
        step=step,
    )
    class_columns = [f"class_{rule.name}" for rule in rules]
    probabilities = forecast[class_columns].to_numpy(float)
    forecast_mass = probabilities.sum(axis=1)
    # A bin outside the geological model (below its base, or beyond its extent) has no class
    # forecast at all, so it can be neither right nor wrong: it is counted, not scored.
    outside = (observed_class >= 0) & (forecast_mass <= 0)
    known = (observed_class >= 0) & ~outside
    probabilities = probabilities / np.maximum(forecast_mass[:, None], 1e-12)
    prior = np.full(len(rules), 1.0 / len(rules))
    scores: dict[str, Any] = {
        "hole_id": hole_id,
        "bins": int(len(centres)),
        "logged_bins_outside_model": int(outside.sum()),
    }
    if known.any():
        scores["class_brier"] = brier_score(probabilities[known], observed_class[known])
        scores["class_brier_uniform"] = brier_score(
            np.tile(prior, (int(known.sum()), 1)), observed_class[known]
        )
        scores["class_log_score"] = log_score(probabilities[known], observed_class[known])
    measured = np.isfinite(observed_target)
    scores["measured_bins"] = int(measured.sum())
    scores["open_bins"] = int((analysed & ~measured).sum())
    if measured.any():
        predicted = forecast.target_fraction.to_numpy(float)
        truth = observed_target[measured]
        scores["target_brier"] = float(np.mean((predicted[measured] - truth) ** 2))
        scores["target_brier_climatology"] = float(np.mean((truth.mean() - truth) ** 2))

        def spans(flags):
            runs, start = [], None
            for b, flag in enumerate(flags):
                if flag and start is None:
                    start = b
                if not flag and start is not None:
                    runs.append((edges[start], edges[b]))
                    start = None
            if start is not None:
                runs.append((edges[start], edges[len(flags)]))
            return runs

        scores["target_interval_iou"] = interval_iou(
            spans((predicted >= 0.5) & measured), spans(observed_target == 1)
        )
        scores["observed_target_bins"] = int(np.nansum(observed_target))
    scores["reliability_fits"] = [fit.as_record() for fit in blind["fits"]]
    write_json(out / f"Blind_Test_{hole_id}.json", scores)
    bins = pd.concat(
        [
            forecast[["hole_id", "from_m", "to_m", "target_fraction"]].assign(
                observed_target=observed_target
            ),
            evidence,
        ],
        axis=1,
    )
    held = HeldOutHole.predicted(
        model, cells, observed_target, hole_id=hole_id, test="blind", outside_is_barren=True
    )
    path = HolePath(hole_id, position.length_m, cells, edges, observed_class)
    return scores, bins, path, held


def holdout_predictions(
    ctx,
    holes: HoleEvidence,
    shared: SharedEvidence,
    held: list[HeldOutHole] | None = None,
    readings: dict[str, SourceReading | None] | None = None,
) -> pd.DataFrame:
    """Each historical hole's withheld intervals, scored by a model built without that hole.

    For every withheld interval the mean combined belief at its cells is the score and whether
    its favour reaches the outcome level is the label. Beside it, ``target_fraction_without_hole``
    is the mean persistence at those cells, the share of the fold's realisations whose target
    covers the interval, from which the designs measure how often a target bin is mineralised
    (``information.logging_channel``). The cells are those of its position draws that land in
    the grid: a draw outside it has no belief, so it is left out of the means rather than
    voiding them, ``draws_inside_grid`` records the share of the draws that were inside, and an
    interval with none inside has no score. Every fold refits the declared
    reliabilities from the holes it keeps. Folds run in ``holdout.workers`` threads; the
    stored layers of fixed sources are shared and each fold has its own generator, so the
    result does not depend on the number of workers. Given ``held``, each fold's realisations'
    prediction of its hole is added to it in hole order (``target_test.HeldOutHole``), for the
    test of the target model against the null.

    Beside the combined score, every source's own evidence at the interval is read from the
    fold's realisations at the same draws (``source_skill.source_evidence``): its target mass's
    median and mean over the realisations (``<source>_target_mass_median`` and ``_mean``) and,
    where it has one, its reading (``<source>_reading``). Given ``readings``, each source's
    reading is added to it by name, for the skill table.

    Under complete isolation (``holdout.isolation``) each fold weighs the geological scenarios
    without its hole, and a hole whose logs shaped the geological models is not scored
    (:func:`unseparable_holes`). Where ``holdout.objectives`` is declared, every interval
    records its distance to the nearest path of a hole the fold kept
    (``distance_to_kept_hole_m``) and its prediction objective (``objective``,
    ``validation.prediction_objectives``) against the drilling's collar spacing.
    """

    from concurrent.futures import ThreadPoolExecutor

    from scipy.spatial import KDTree

    from mining_pipeline.core.drilling.positions import nominal_positions
    from mining_pipeline.core.drilling.validation import collar_spacing, prediction_objectives

    spec = ctx.spec["holdout"]
    intervals = shared.intervals
    historical = sorted(intervals.hole_id.unique()) if len(intervals) else []
    unseparable = set(unseparable_holes(ctx, shared, historical))
    historical = [hole for hole in historical if str(hole) not in unseparable]
    positions = holes.positions()
    objectives = spec.get("objectives")
    traces = _hole_traces(ctx, positions) if objectives is not None else {}
    spacing = (
        collar_spacing([[p.easting, p.northing] for p in positions.values() if p is not None])
        if objectives is not None
        else None
    )

    def fold(index_hole):
        index, hole_id = index_hole
        withheld = intervals[intervals.hole_id == hole_id]
        rng = _fold_rng(ctx, 31, index)
        model = target_model(
            ctx,
            holes,
            shared,
            rng=rng,
            exclude_holes=(hole_id,),
            label=f"_fold_{hole_id}",
            realisations=int(spec["fold_realisations"]),
            write=False,
            geology_weights=_isolated_weights(ctx, shared, (hole_id,)),
        )
        depths = ((withheld.from_m + withheld.to_m) / 2).to_numpy(float)
        objective_columns = {}
        if objectives is not None:
            kept = [trace for hole, trace in traces.items() if hole != str(hole_id)]
            distance = (
                KDTree(np.concatenate(kept)).query(
                    nominal_positions(positions[hole_id], depths, terrain=ctx.terrain)
                )[0]
                if kept
                else np.full(len(depths), np.nan)
            )
            objective_columns = {
                "distance_to_kept_hole_m": distance,
                "objective": prediction_objectives(
                    distance,
                    spacing,
                    infill_spacings=float(objectives["infill_spacings"]),
                    step_out_spacings=float(objectives["step_out_spacings"]),
                ),
            }
        cells = _path_cells(ctx, positions[hole_id], depths, int(spec["position_draws"]), rng)
        inside = cells >= 0
        landed = inside.sum(axis=0)
        safe = np.maximum(cells, 0)
        total = np.where(inside, model["model"].belief_mean[safe], 0.0).sum(axis=0)
        covered = np.where(inside, model["model"].persistence[safe], 0.0).sum(axis=0)
        fits = {fit.source: fit.fitted for fit in model["fits"]}
        absences = {fit.source: fit.fitted for fit in model.get("absence_fits", [])}
        priors = {
            **{f"prior_share_{fit.source}": fit.shares["prior_share"] for fit in model["fits"]},
            **{
                f"absence_prior_share_{fit.source}": fit.shares["prior_share"]
                for fit in model.get("absence_fits", [])
            },
        }
        prediction = HeldOutHole.predicted(
            model["model"],
            cells,
            withheld.mineralised.to_numpy(float),
            hole_id=hole_id,
            test="left out",
            outside_is_barren=False,
        )
        scores = pd.DataFrame(
            {
                "hole_id": hole_id,
                "from_m": withheld.from_m.to_numpy(float),
                "to_m": withheld.to_m.to_numpy(float),
                "favour": withheld.favour.to_numpy(float),
                "mineralised": withheld.mineralised.to_numpy(bool),
                "belief_without_hole": np.where(landed > 0, total / np.maximum(landed, 1), np.nan),
                "target_fraction_without_hole": np.where(
                    landed > 0, covered / np.maximum(landed, 1), np.nan
                ),
                "draws_inside_grid": landed / len(cells),
                **{f"reliability_{name}": value for name, value in fits.items()},
                **{f"absence_reliability_{name}": value for name, value in absences.items()},
                **priors,
                **objective_columns,
            }
        )
        evidence = source_evidence(
            model["model"], model["sources"], cells, outside_commits_nothing=False
        )
        # Only the readings leave the fold: its sources hold their layers, which a fold's
        # model must not keep alive after it is scored.
        return prediction, pd.concat([scores, evidence], axis=1), source_readings(model["sources"])

    workers = max(1, int(spec.get("workers", 1)))
    jobs = list(enumerate(historical))
    if workers == 1:
        found = [fold(job) for job in jobs]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            found = list(pool.map(fold, jobs))
    if held is not None:
        held.extend(prediction for prediction, _, _ in found if prediction is not None)
    if readings is not None:
        for _, _, read in found:
            _gather_readings(readings, read)
    tables = [table for _, table, _ in found]
    return pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()


def historical_holdout(ctx, holes: HoleEvidence, shared: SharedEvidence, *, out: Path):
    """Score the held-out predictions: pooled and within-hole ROC-AUC with hole bootstraps.

    ``composites`` counts every withheld interval and ``intervals`` those scored. The
    difference is ``intervals_dropped_outside_grid``, the intervals none of whose position
    draws landed in the grid; ``intervals_with_draws_outside_grid`` counts those with any draw
    outside it, the dropped ones included. Each source's skill on its own over the same
    intervals is in ``Historical_Holdout_Source_Skill.csv`` and ``source_skill``
    (``core.drilling.source_skill``).
    """

    from mining_pipeline.core.drilling.validation import holdout_metrics

    held: list[HeldOutHole] = []
    readings: dict[str, SourceReading | None] = {}
    table = holdout_predictions(ctx, holes, shared, held, readings)
    table.to_csv(out / "Historical_Holdout.csv", index=False)
    spec = ctx.spec["holdout"]
    candidates = sorted(shared.intervals.hole_id.unique()) if len(shared.intervals) else []
    unseparable = unseparable_holes(ctx, shared, candidates)
    inside = table.draws_inside_grid if len(table) else pd.Series(dtype=float)
    outside, dropped = int((inside < 1).sum()), int((inside == 0).sum())
    summary = {
        "composites": int(len(table)),
        "mineralised": int(table.mineralised.sum()) if len(table) else 0,
        "intervals_with_draws_outside_grid": outside,
        "intervals_dropped_outside_grid": dropped,
        "roc_auc": None,
        "basis": "Pooled over held-out historical holes; within-hole composites are correlated, so the interval is a bootstrap over holes. Reliabilities fitted to drilled outcomes are refitted in every fold from the holes it keeps. An interval is scored on its position draws inside the grid.",
        "isolation": holdout_isolation(spec),
        "calibration_support": calibration_support(ctx.spec["targets"]),
        "not_held_out": unseparable,
    }
    if unseparable:
        ctx.notes.append(
            f"Historical hold-out: {', '.join(unseparable)} not scored: "
            + ("its logs" if len(unseparable) == 1 else "their logs")
            + " shaped the geological models every fold shares, so only models built again "
            "without "
            + ("it" if len(unseparable) == 1 else "them")
            + " could hold "
            + ("it" if len(unseparable) == 1 else "them")
            + " out."
        )
    if outside:
        ctx.notes.append(
            f"Historical hold-out: {outside} of {len(table)} withheld intervals had position "
            f"draws outside the grid and are scored on the draws inside it; {dropped} of them "
            "had none inside and " + ("is" if dropped == 1 else "are") + " not scored."
        )
    if len(table):
        metrics = holdout_metrics(
            table.belief_without_hole,
            table.mineralised,
            table.hole_id,
            draws=int(spec.get("bootstrap_draws", 2000)),
            seed=ctx.seed,
        )
        summary.update(metrics)
        summary["roc_auc"] = metrics["roc_auc_pooled"]
        summary["source_skill"] = _source_skill(
            ctx, table, table.mineralised, readings, out=out / HOLDOUT_SKILL_FILE
        )
        summary["fold_reliabilities"] = fold_reliabilities(
            table, ctx.spec["targets"]["sources"], skill=summary["source_skill"]
        )
        if "objective" in table:
            summary["objectives"] = objective_scores(ctx, table)
    write_json(out / "Historical_Holdout_Summary.json", summary)
    return {"summary": summary, "table": table, "held_out": held}


def objective_scores(ctx, table: pd.DataFrame) -> dict[str, Any]:
    """The held-out skill under each prediction objective (``validation.OBJECTIVES``) on its
    own intervals, with the holes behind it, and the rule that set the objectives."""

    from mining_pipeline.core.drilling.validation import OBJECTIVES, holdout_metrics

    spec = ctx.spec["holdout"]
    rule = spec["objectives"]
    found: dict[str, Any] = {
        "rule": {key: rule[key] for key in ("infill_spacings", "step_out_spacings")},
        "basis": "Each held-out interval's objective is set by its distance to the nearest path "
        "of a hole the fold kept, against the median distance between neighbouring collars: "
        "infill within infill_spacings of it, step-out within step_out_spacings, greenfield "
        "beyond. A near neighbour is not leakage, but a prediction there rests on the "
        "neighbour's own observations, so the objectives are scored apart.",
    }
    for name in (*OBJECTIVES, "unclassified"):
        rows = table[(table.objective == name) & table.belief_without_hole.notna()]
        if not len(rows):
            continue
        found[name] = holdout_metrics(
            rows.belief_without_hole,
            rows.mineralised,
            rows.hole_id,
            draws=int(spec.get("bootstrap_draws", 2000)),
            seed=ctx.seed,
        )
    return found


def held_out_discrimination(skill: dict[str, Any] | None, source: str) -> dict[str, Any] | None:
    """How well ``source``'s target mass ranked the held-out intervals, from a hold-out's
    ``source_skill`` block (``core.drilling.source_skill``): predictive discrimination, kept
    apart from the reliability the fits measure. ``None`` where the hold-out did not score it."""

    for record in (skill or {}).get("sources", []):
        if record["source"] != source:
            continue
        mass = record["target_mass"]
        return {
            "intervals": record["intervals"],
            "mineralised": record["mineralised"],
            "holes": record["holes"],
            **{
                key: mass[key]
                for key in (
                    "roc_auc_pooled",
                    "roc_auc_pooled_interval",
                    "roc_auc_within_hole",
                    "holes_with_both_classes",
                )
            },
            "confidence": skill.get("confidence") if skill else None,
        }
    return None


def fold_reliabilities(
    table: pd.DataFrame, sources_spec: dict[str, Any], *, skill: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Per fitted source, the range of reliabilities the hold-out folds fitted from the holes
    each kept, beside the declared one: a source the drilling does not bear out stays low in
    every fold. A source whose absence is fitted too has a second record, its absence
    reliability's (``side`` ``absence``).

    Where the folds recorded it, the range of the declared prior's share of their fits is
    beside it (a fit that is mostly its prior is largely unvalidated, not lowered); with the
    hold-out's ``skill``, a presence record also carries how well the source's target mass
    ranked the held-out intervals (:func:`held_out_discrimination`)."""

    from mining_pipeline.core.interpretation.evidence_sources import absence_share

    records = []
    for column in table.columns:
        side = "absence" if column.startswith("absence_reliability_") else "presence"
        if side == "presence" and not column.startswith("reliability_"):
            continue
        name = column.removeprefix("absence_reliability_").removeprefix("reliability_")
        per_fold = table.groupby("hole_id")[column].first()
        declared = float(sources_spec[name]["reliability"])
        if side == "absence":
            declared *= absence_share(name, sources_spec[name]) or 1.0
        record: dict[str, Any] = {
            "source": name,
            **({"side": side} if side == "absence" else {}),
            "declared_reliability": declared,
            "folds": int(len(per_fold)),
            "fitted_min": float(per_fold.min()),
            "fitted_median": float(per_fold.median()),
            "fitted_max": float(per_fold.max()),
        }
        shares = f"{'absence_' if side == 'absence' else ''}prior_share_{name}"
        if shares in table:
            per_fold_share = table.groupby("hole_id")[shares].first()
            record["prior_share_min"] = float(per_fold_share.min())
            record["prior_share_max"] = float(per_fold_share.max())
        if side == "presence" and skill is not None:
            record["held_out_discrimination"] = held_out_discrimination(skill, name)
        records.append(record)
    return records


# --------------------------------------------------------------------------- sensitivity


def _paired_blind(ctx, base: dict[str, Any] | None, variant: dict[str, Any]) -> dict[str, Any]:
    """A variant's blind tests beside the base run's: its pooled ROC-AUC on the blind holes'
    measured bins and its gain over the base on those same bins, holes resampled together."""

    from mining_pipeline.core.drilling.validation import paired_holdout_comparison

    found: dict[str, Any] = {
        "blind_roc_auc": variant["summary"].get("roc_auc"),
        "blind_roc_auc_within_hole": variant["summary"].get("roc_auc_within_hole"),
    }
    if base is None or base.get("bins") is None or variant.get("bins") is None:
        return found
    keys = ["hole_id", "from_m", "to_m"]
    joined = base["bins"].merge(variant["bins"], on=keys, suffixes=("_base", "_variant"))
    joined = joined[np.isfinite(joined.observed_target_base)]
    if not len(joined):
        return found
    paired = paired_holdout_comparison(
        joined.target_fraction_base,
        joined.target_fraction_variant,
        joined.observed_target_base == 1,
        joined.hole_id,
        draws=int(ctx.spec["holdout"].get("bootstrap_draws", 2000)),
        seed=ctx.seed,
    )
    found["blind_gain_over_base"] = paired.get("gain")
    found["blind_gain_interval"] = paired.get("gain_interval")
    found["blind_share_of_draws_with_gain"] = paired.get("share_of_draws_with_gain")
    return found


def check_variants(ctx: Context) -> None:
    """Refuse, before the run calculates anything, a sensitivity variant that could not run.

    The variants run last, after every other stage, so a variant found wrong only then costs the
    whole run. What can be known of one from the specification and the records it names is
    checked here: its overrides name declared settings and no block every variant shares, the
    joint 3-D IP models it lists are named as model files, a satellite block it changes names
    an assemblage its mineral-systems run maps, with no more ``minimum_groups`` than that
    assemblage has groups, and a deposit-type link it declares resolves against the runs it
    names and leaves the linked sources' reading shares alone; its dependent sources
    group a magnetic likelihood with the magnetic source that reads the same run
    (``drill_dependence.check_dependent_sources``); and its calibration can be made as declared
    (``evidence_sources.check_calibration``) and its hold-out isolation is one there is
    (:func:`holdout_isolation`).
    """

    from mining_pipeline.core.interpretation.evidence_sources import check_calibration
    from mining_pipeline.core.interpretation.geophysical_members import volume_model_patterns
    from mining_pipeline.core.remote_sensing.assemblage_support import (
        SatelliteSource,
        read_assemblage,
    )

    for variant in ctx.spec.get("sensitivity", {}).get("variants", []):
        overrides = variant["overrides"]
        try:
            changed = _with_overrides(ctx.spec, overrides)
            volume_model_patterns(changed.get("geophysics", {}).get("ip"))
            declared = changed.get("targets", {}).get("sources", {}).get("satellite")
            if "satellite" in variant_rebuilds(overrides) and declared is not None:
                block = SatelliteSource.model_validate(declared)
                read_assemblage(block, ctx.path(block.folder))
            check_link_overrides(ctx.spec, overrides)
            check_dependent_sources(changed, ctx.path)
            check_calibration(changed)
            holdout_isolation(changed.get("holdout", {}))
            deposit_type_link(replace(ctx, spec=changed))
        except (KeyError, ValueError, FileNotFoundError) as error:
            reason = error.args[0] if isinstance(error, KeyError) and error.args else error
            raise ValueError(
                f"sensitivity variant {variant['name']!r} cannot run: {reason}"
            ) from error


def variant_context(ctx: Context, variant: dict[str, Any], *, index: int, root: Path) -> Context:
    """The run's context under one sensitivity variant's overrides.

    The variant keeps everything the run built (terrain, grid, ground, analysis extent, active
    cells), so only the overridden choice differs; collars stay confined to the same extent. It
    has its own output folder, generator and notes.
    """

    return replace(
        ctx,
        spec=_with_overrides(ctx.spec, variant["overrides"]),
        output=root / variant["name"],
        rng=_fold_rng(ctx, 41, index),
        notes=[],
    )


def sensitivity_runs(
    ctx,
    holes: HoleEvidence,
    base: dict[str, Any],
    geophysics,
    surface,
    satellite=None,
    *,
    designs: bool = True,
):
    """Declared variants of the evidence settings, each recalculated and compared with the base.

    Every variant in ``sensitivity.variants`` overrides named settings, rebuilds the target
    model, repeats the historical hold-out and the blind tests on the same withheld intervals,
    tests its target model against the null (``drill_falsification``; its deposit types are not
    renewed) and, where the run designs (``designs``), designs from its own hold-out as the base
    run does (``drill_calculation.execute``). The summary pairs each
    variant's hold-out and blind bins with the base run's and says which target volumes the
    programme drills, so a ranking that depends on one declared choice shows itself.
    """

    from mining_pipeline.core.drilling.validation import paired_holdout_comparison
    from mining_pipeline.core.interpretation.posterior_weight import posterior_brief

    variants = ctx.spec.get("sensitivity", {}).get("variants", [])
    if not variants:
        return []
    # Refuse a variant that cannot take effect before any variant runs.
    rebuilds = [variant_rebuilds(variant["overrides"]) for variant in variants]
    root = ctx.stage("08_sensitivity")
    rows = []
    base_table = base["holdout"]["table"]
    for index, (variant, rebuild) in enumerate(zip(variants, rebuilds, strict=True)):
        name = variant["name"]
        variant_ctx = variant_context(ctx, variant, index=index, root=root)
        variant_ctx.output.mkdir(parents=True, exist_ok=True)
        own_geophysics = geophysical_members(variant_ctx) if "geophysics" in rebuild else geophysics
        own_surface = surface_geochemistry(variant_ctx) if "surface" in rebuild else surface
        own_satellite = satellite_evidence(variant_ctx) if "satellite" in rebuild else satellite
        shared = shared_evidence(
            variant_ctx, holes, base["geology"], own_geophysics, own_surface, own_satellite
        )
        targets = target_model(variant_ctx, holes, shared, rng=variant_ctx.rng)
        holdout = historical_holdout(
            variant_ctx, holes, shared, out=variant_ctx.stage("07_holdout")
        )
        variant_blind = blind_tests(variant_ctx, holes, shared)
        tested = variant_test(variant_ctx, holes, variant_blind, holdout)
        programme = pd.DataFrame({"region_id": []})
        if designs:
            found = design_programme(variant_ctx, holes, targets, holdout=holdout["table"])
            # A variant proposes target holes alone, so its declared holes are scored on its
            # target volumes.
            declared_holes(variant_ctx, targets, found)
            programme = found["programme"]
        paired = {}
        table = holdout["table"]
        if len(table) and len(base_table):
            keys = ["hole_id", "from_m", "to_m"]
            joined = base_table.merge(table, on=keys, suffixes=("_base", "_variant"))
            paired = paired_holdout_comparison(
                joined.belief_without_hole_base,
                joined.belief_without_hole_variant,
                joined.mineralised_base,
                joined.hole_id,
                draws=int(ctx.spec["holdout"].get("bootstrap_draws", 2000)),
                seed=ctx.seed,
            )
        blind = _paired_blind(ctx, base.get("blind"), variant_blind)
        rows.append(
            {
                "variant": name,
                "overrides": json.dumps(variant["overrides"], ensure_ascii=False),
                "basis": variant.get("basis", ""),
                "regions": int(targets["summary"]["regions"]),
                "programme_regions": " ".join(programme.region_id) if len(programme) else "",
                "ip_members_judged_by": "; ".join(
                    sorted(
                        {
                            by
                            for read in (
                                *own_geophysics["ip"]["lines"],
                                *own_geophysics["ip"].get("volumes", []),
                            )
                            for by in read["judged_by"]
                        }
                    )
                ),
                "geophysical_posterior": posterior_brief(own_geophysics.get("posterior", {})),
                "roc_auc_pooled": holdout["summary"].get("roc_auc_pooled"),
                "roc_auc_within_hole": holdout["summary"].get("roc_auc_within_hole"),
                "gain_over_base": paired.get("gain"),
                "gain_interval": paired.get("gain_interval"),
                "share_of_draws_with_gain": paired.get("share_of_draws_with_gain"),
                **tested,
                **blind,
            }
        )
    summary = pd.DataFrame(rows)
    summary.to_csv(root / "Sensitivity_Summary.csv", index=False)
    return rows
