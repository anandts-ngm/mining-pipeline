"""The blind back-test of a drill calculation (``holdout.backtest``).

The holes the run tests blind together, predicted by one model built without any of them, are
put in the order the calculation would have drilled them, once from the model alone and once
re-weighting it after each hole's log, and set against the order they were drilled in and
against random orders (``core.drilling.backtest``). It runs within the blind tests
(``drill_holdout.blind_tests``), on their model and their frozen paths, and writes
``Backtest_Order.csv``, ``Backtest_Curves.csv`` and ``Backtest_Summary.json`` beside them.
With ``holdout.backtest.plan`` the same model also designs the calculation's own plan, hidden
from the holes (``06_designs_blind``), and the back-test counts how many of its holes, in its
order, would have found the mineralised intersections the drilling found
(``core.drilling.backtest_plan``; ``Backtest_Plan.csv``, ``Backtest_Plan_Intersections.csv`` and
``plan`` in the summary).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.backtest import (
    BacktestSettings,
    DrilledHoles,
    HolePath,
    drilled_order,
    hole_outcomes,
    path_reading,
    realisation_paths,
    run_backtest,
)
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.strict_json import write_json

__all__ = ["backtest", "check_backtest", "drilling_dates", "plans_from_blind_model"]

ORDER_FILE = "Backtest_Order.csv"
CURVES_FILE = "Backtest_Curves.csv"
SUMMARY_FILE = "Backtest_Summary.json"
PLAN_FILE = "Backtest_Plan.csv"
PLAN_INTERSECTIONS_FILE = "Backtest_Plan_Intersections.csv"
#: The back-test's streams of the run's seed (``backtest.run_backtest`` takes 0 to 2): the plan's
#: design draws, its holes' deviated paths and the drilled intersections' positions.
STREAM = 24


def check_backtest(spec: dict[str, Any]) -> None:
    """Refuse, before the run calculates anything, a back-test block that could not run.

    The back-test orders the holes one model predicted as if none had been drilled, so it reads
    the blind holes predicted together (``holdout.blind_together``).
    """

    holdout = spec.get("holdout") or {}
    block = holdout.get("backtest")
    if block is None:
        return
    try:
        BacktestSettings.model_validate(block)
    except ValueError as error:
        raise ValueError(f"holdout.backtest cannot be read: {error}") from error
    if holdout.get("blind_holes") and not holdout.get("blind_together", False):
        raise ValueError(
            "holdout.backtest orders the blind holes as one model predicted them, as if none "
            "had been drilled; declare holdout.blind_together"
        )


def plans_from_blind_model(spec: dict[str, Any]) -> bool:
    """Whether the back-test designs a plan from the blind model, which is then built with the
    run's own count of realisations so that its target volumes are decided as the run's are."""

    block = (spec.get("holdout") or {}).get("backtest")
    return (
        block is not None
        and BacktestSettings.model_validate(block).plan
        and spec.get("designs") is not None
    )


def drilling_dates(
    holes: HoleEvidence, resolve: Callable[[Any], Path]
) -> dict[str, tuple[pd.Timestamp | None, str]]:
    """Each hole's drilling date from its collar sheet, with the column it came from.

    The date a hole was started stands for when it was drilled, since that is when it was
    committed to; the finish date stands in where no start is recorded. The historical
    register records no date, so its holes have none.
    """

    from mining_pipeline.core.drilling.register_readers import read_collar_sheet

    sheets: dict[tuple[str, str], pd.DataFrame] = {}
    dates: dict[str, tuple[pd.Timestamp | None, str]] = {}
    for record in holes.records:
        declared = record.get("spec") or {}
        hole = record["position"].hole_id
        if "collar_workbook" not in declared:
            dates[hole] = (None, "")
            continue
        key = (str(declared["collar_workbook"]), str(declared["collar_sheet"]))
        if key not in sheets:
            sheets[key] = read_collar_sheet(resolve(key[0]), key[1])
        rows = sheets[key][sheets[key].hole_id == hole]
        found: tuple[pd.Timestamp | None, str] = (None, "")
        for column in ("started", "finished"):
            value = pd.to_datetime(rows[column], errors="coerce") if len(rows) else None
            if value is not None and value.notna().any():
                found = (pd.Timestamp(value.dropna().iloc[0]), column)
                break
        dates[hole] = found
    return dates


def backtest(
    ctx,
    holes: HoleEvidence,
    blind: dict[str, Any] | None,
    paths: Sequence[HolePath],
    bins: pd.DataFrame | None,
    *,
    out: Path,
) -> dict[str, Any] | None:
    """The back-test of the blind holes in ``paths``, predicted by the model built without all
    of them (``blind``, ``target_model``'s result; ``None`` where each was predicted on its
    own); ``None`` and a run note where there is nothing to back-test.

    ``bins`` are the blind tests' bins (``Blind_Test_Bins.csv``), whose ``observed_target`` is
    what each bin's analyses read at the outcome level, the mineralised flag of the hole's log.
    A hole's result is the metres its analyses put at the outcome level
    (``backtest.hole_outcomes``); a hole none of whose analyses decides the outcome has no known
    result and is left out, named in the summary. The log is read through the channel the
    designs declare for ground no hole has tested (``designs.search``), because the back-test
    asks what was known before any of these holes; the channel fitted on the hold-out is
    measured on the very holes it orders.
    """

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.interpretation.evidence_sources import outcome_level

    spec = ctx.spec["holdout"]
    settings = BacktestSettings.model_validate(spec["backtest"])
    if not paths:
        ctx.notes.append(
            "Back-test: no drilled hole is tested blind, so there is nothing to back-test and "
            "no back-test table is written."
        )
        return None
    if blind is None:
        ctx.notes.append(
            "Back-test: the blind holes were each predicted from a model of their own, not "
            "together, so they are not back-tested (holdout.blind_together)."
        )
        return None
    search = TrajectorySearch.declared(ctx.spec.get("designs", {}).get("search"))
    channel = search.declared_channel()
    level = outcome_level(ctx.spec["targets"])
    names = [path.hole_id for path in paths]
    composites = holes.composites[holes.composites.hole_id.isin(names)]
    outcomes = hole_outcomes(
        composites,
        ctx.spec["targets"]["sources"]["downhole"]["elements"],
        level,
        minimum_intersection_m=settings.minimum_intersection_m,
        lengths={path.hole_id: float(path.length_m) for path in paths},
    )
    outcome = outcomes.outcome.to_dict()
    entering = ("mineralised", "supported negative")
    inconclusive = [path.hole_id for path in paths if outcome.get(path.hole_id) == "inconclusive"]
    if settings.negatives == "supported":
        known = [path for path in paths if outcome.get(path.hole_id) in entering]
        left_out = [path.hole_id for path in paths if outcome.get(path.hole_id) not in entering]
    else:
        known = [path for path in paths if outcomes.measured_m.get(path.hole_id, 0.0) > 0]
        left_out = [
            path.hole_id for path in paths if outcomes.measured_m.get(path.hole_id, 0.0) <= 0
        ]
    if not known:
        ctx.notes.append(
            f"Back-test: none of the {len(paths)} blind holes has an analysis that decides the "
            "outcome level, so no hole has a known result and no back-test table is written."
        )
        return None

    model = blind["model"]
    classes = len(model.class_names) + 1
    observed = bins if bins is not None else pd.DataFrame(columns=["hole_id", "observed_target"])
    readings = []
    beliefs = []
    for path in known:
        flags, categories, belief = realisation_paths(model, path)
        logged = observed[observed.hole_id == path.hole_id].observed_target.to_numpy(float)
        readings.append(
            path_reading(
                flags,
                categories,
                path.bin_lengths,
                logged_class=path.logged_class,
                logged_mineralised=logged,
                channel=channel,
                classes=classes,
                minimum_target_m=search.minimum_target_m,
            )
        )
        beliefs.append(belief)
    hits, target_m, log_likelihood = (np.stack(part) for part in zip(*readings, strict=True))
    ids = [path.hole_id for path in known]
    drilled = DrilledHoles(
        hole_ids=tuple(ids),
        length_m=np.array([path.length_m for path in known], dtype=float),
        mineralised_m=np.array([outcomes.mineralised_m[hole] for hole in ids], dtype=float),
        hits=hits,
        target_m=target_m,
        log_likelihood=log_likelihood,
        belief=np.asarray(beliefs, dtype=float),
        weights=np.asarray(model.weights, dtype=float),
    )
    roles = {record["position"].hole_id: record.get("role", "") for record in holes.records}
    dates = drilling_dates(holes, ctx.path)
    order, basis = drilled_order(
        ids, [roles.get(hole, "") for hole in ids], [dates.get(hole, (None, ""))[0] for hole in ids]
    )
    rank = np.empty(len(ids), dtype=int)
    rank[order] = np.arange(len(ids))
    result = run_backtest(
        drilled,
        rank,
        drilled_basis=basis,
        shuffles=settings.shuffles,
        bootstrap_draws=int(spec.get("bootstrap_draws", 2000)),
        seed=ctx.seed,
        open_results=[outcome.get(hole) == "inconclusive" for hole in ids],
    )
    table = result.order.assign(
        role=lambda frame: frame.hole_id.map(roles),
        drilled_date=lambda frame: [
            _date(dates.get(hole, (None, ""))[0]) for hole in frame.hole_id
        ],
        date_source=lambda frame: [dates.get(hole, (None, ""))[1] for hole in frame.hole_id],
        longest_intersection_m=lambda frame: frame.hole_id.map(outcomes.longest_intersection_m),
        measured_m=lambda frame: frame.hole_id.map(outcomes.measured_m),
        longest_measured_m=lambda frame: frame.hole_id.map(outcomes.longest_measured_m),
        longest_possible_m=lambda frame: frame.hole_id.map(outcomes.longest_possible_m),
        outcome=lambda frame: frame.hole_id.map(outcomes.outcome),
        outcome_sources=lambda frame: frame.hole_id.map(outcomes.outcome_sources),
    )
    table.to_csv(out / ORDER_FILE, index=False)
    result.curves.to_csv(out / CURVES_FILE, index=False)
    summary = {
        **result.summary,
        "back_tested": ids,
        "without_known_result": left_out,
        "negatives": _negatives_words(settings),
        "inconclusive": inconclusive,
        "coverage": {
            "measured_m": float(sum(outcomes.measured_m.get(hole, 0.0) for hole in ids)),
            "drilled_m": float(drilled.length_m.sum()),
            "basis": "the metres of the back-tested holes whose outcome an analysis decides, "
            "against the metres drilled",
        },
        "outcome_sources": {
            hole: outcomes.outcome_sources.get(hole, "") for hole in names if hole in outcomes.index
        },
        "settings": settings.model_dump(),
        "minimum_target_m": float(search.minimum_target_m),
        "outcome_level": level,
        "mineralised_definition": _mineralised_words(level, settings.minimum_intersection_m),
        "logging_channel": {
            "class_error": channel.class_error,
            "on_target": channel.on_target,
            "off_target": channel.off_target,
            "basis": "Declared in designs.search for ground no hole has tested, because the "
            "back-test asks what was known before any of these holes.",
        },
        "basis": _basis(search.minimum_target_m),
    }
    if settings.plan and not plans_from_blind_model(ctx.spec):
        summary["plan"] = {
            "why": "the specification declares no designs block, so no plan is designed"
        }
    elif settings.plan:
        summary["plan"] = plan_backtest(
            ctx, holes, blind, [ids[i] for i in order], outcomes, settings, out=out
        )
        summary["sentences"] = [*summary["sentences"], *summary["plan"]["sentences"]]
    write_json(out / SUMMARY_FILE, summary)
    note = "Back-test: " + " ".join(summary["sentences"])
    if left_out:
        why = (
            "for want of a supported result"
            if settings.negatives == "supported"
            else "for want of a decided analysis"
        )
        note += f" Left out {why}: {', '.join(left_out)}."
    if inconclusive and settings.negatives == "measured":
        note += (
            f" Counted barren without enough judged core to exclude the intersection: "
            f"{', '.join(inconclusive)}."
        )
    ctx.notes.append(note)
    return {"file": SUMMARY_FILE, "sentences": summary["sentences"]}


def plan_backtest(
    ctx,
    holes: HoleEvidence,
    blind: dict[str, Any],
    drilled: Sequence[str],
    outcomes: pd.DataFrame,
    settings: BacktestSettings,
    *,
    out: Path,
) -> dict[str, Any]:
    """The calculation's own plan, designed from the blind model as if none of the blind holes
    had been drilled, against the holes ``drilled`` (in the order drilled, each with a known
    result in ``outcomes``): how many of its holes, in its order, find what they found.

    The plan is the designs stage run on the blind model (``06_designs_blind``), its programme
    chosen greedily to as many holes as were drilled, so both orders have as many holes to find
    it with. The blind holes leave the holes it keeps clear of, and the context holes of the
    same names leave the specification's; declared holes are not designed. Its log reading is
    the declared one, as the back-test's orders read logs, and its draws come from streams of
    their own, so the plan changes no other result of the run.
    """

    import copy
    import dataclasses

    from mining_pipeline.core.drilling.backtest import mineralised_intersections
    from mining_pipeline.core.drilling.backtest_plan import (
        drilled_needs,
        found_by_plan,
        plan_measures,
    )
    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.planning import deviated_paths
    from mining_pipeline.core.interpretation.evidence_sources import outcome_level
    from mining_pipeline.core.interpretation.target_model import grid_cell_index
    from mining_pipeline.engine.workflows.drill_targeting import design_programme

    hidden = {str(hole) for hole in ctx.spec["holdout"].get("blind_holes", ())}
    spec = copy.deepcopy(ctx.spec)
    designs = spec["designs"]
    designs.pop("declared", None)
    designs["context_holes"] = [
        hole for hole in designs.get("context_holes", []) if str(hole["hole_id"]) not in hidden
    ]
    designs["search"] = {
        **designs.get("search", {}),
        "initial_holes": len(drilled),
        "reserve_holes": 0,
    }
    own = dataclasses.replace(
        ctx, spec=spec, rng=np.random.default_rng((ctx.seed, STREAM, 3)), notes=[], target_test=None
    )
    kept = dataclasses.replace(
        holes, records=[r for r in holes.records if r["position"].hole_id not in hidden]
    )
    plan = design_programme(own, kept, blind, label="_blind")["programme"]
    search = TrajectorySearch.declared(designs["search"])
    draws = int(search.deviation_draws)
    grid = ctx.grid
    rng = np.random.default_rng((ctx.seed, STREAM, 4))
    plan_cells = []
    for row in plan.to_dict("records"):
        depths, paths = deviated_paths(row, search, rng=rng)
        plan_cells.append(grid_cell_index(grid, paths.reshape(-1, 3)).reshape(draws, len(depths)))
    composites = holes.composites[holes.composites.hole_id.isin(list(drilled))]
    lengths = {
        record["position"].hole_id: float(record["position"].length_m) for record in holes.records
    }
    intersections = mineralised_intersections(
        composites,
        ctx.spec["targets"]["sources"]["downhole"]["elements"],
        outcome_level(ctx.spec["targets"]),
        minimum_intersection_m=settings.minimum_intersection_m,
        lengths=lengths,
    )
    intersection_cells = _intersection_cells(ctx, holes, intersections, draws)
    found = found_by_plan(plan_cells, intersection_cells, grid.shape, settings.plan_reach_cells)
    result = plan_measures(
        found,
        intersections,
        plan,
        drilled_needs(
            np.array([outcomes.mineralised_m[hole] for hole in drilled], dtype=float),
            np.array([lengths[hole] for hole in drilled], dtype=float),
        ),
        drilled_holes=len(drilled),
    )
    result.holes.to_csv(out / PLAN_FILE, index=False)
    result.intersections.to_csv(out / PLAN_INTERSECTIONS_FILE, index=False)
    summary = {
        **result.summary,
        "hidden": sorted(hidden),
        "reach_cells": settings.plan_reach_cells,
        "designs": "06_designs_blind",
        "files": [PLAN_FILE, PLAN_INTERSECTIONS_FILE],
        "basis": PLAN_BASIS,
    }
    summary["sentences"] = plan_sentences(summary)
    return summary


def _intersection_cells(ctx, holes: HoleEvidence, intersections: pd.DataFrame, draws: int):
    """Each intersection's (draws, samples) grid cells, sampled at least every half cell along
    it and placed by its hole's position draws; a hole's intersections move together, and every
    hole is drawn in one call so that holes placed from one map keep their layout."""

    from mining_pipeline.core.drilling.positions import position_draws
    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    positions = holes.positions()
    step = float(ctx.grid.cell) / 2.0
    samples = [
        np.linspace(start, stop, max(2, int(np.ceil((stop - start) / step)) + 1))
        for start, stop in intersections[["from_m", "to_m"]].to_numpy(float)
    ]
    by_hole: dict[str, list[int]] = {}
    for index, hole in enumerate(intersections.hole_id):
        by_hole.setdefault(str(hole), []).append(index)
    placed = position_draws(
        [
            (positions[hole], np.concatenate([samples[i] for i in members]))
            for hole, members in by_hole.items()
        ],
        terrain=ctx.terrain,
        draws=draws,
        rng=np.random.default_rng((ctx.seed, STREAM, 5)),
    )
    cells: list[np.ndarray] = [np.empty((draws, 0), dtype=np.int64)] * len(intersections)
    for members, points in zip(by_hole.values(), placed, strict=True):
        flat = grid_cell_index(ctx.grid, points.reshape(-1, 3)).reshape(draws, -1)
        start = 0
        for i in members:
            cells[i] = flat[:, start : start + len(samples[i])]
            start += len(samples[i])
    return cells


#: How the plan is measured, as its record states it.
PLAN_BASIS = (
    "Hidden from the blind holes, the blind model designs the calculation's own plan as the "
    "designs stage would (06_designs_blind), its programme chosen greedily to as many holes as "
    "were drilled, its log reading the declared one. A plan hole finds a drilled intersection "
    "(a run of intervals at the outcome level, at least the back-test's minimum intersection "
    "long) where, in one draw, its deviated and set-out path passes through a grid cell the "
    "intersection passes through, or one within the reach in cells of it, the intersection lying "
    "where its hole's position draw puts it. Found metres are each found intersection's length. "
    "The holes needed to reach the first intersection and half, four fifths and all of the "
    "mineralised metres are given over the draws (median and 5-95 %), against the holes drilled "
    "to the same marks in the order drilled; a draw in which the plan does not reach a mark "
    "within its holes needs more than it has."
)


def _holes(count: float) -> str:
    return f"{count:g} hole" + ("" if count == 1 else "s")


def _holes_words(band: dict[str, Any], plan_holes: int) -> str:
    """The holes a plan needs to a mark, its median and 5-95 % over the draws, a draw that does
    not reach the mark within the plan counting as more than its holes."""

    median, low, high = band["median"], band["p05"], band["p95"]
    if median is None:
        return f"more than its {_holes(plan_holes)}"
    spread = "-" if low is None else f"{low:g}"
    spread += f" to more than {plan_holes}" if high is None else f"-{high:g}"
    return f"{_holes(median)} (5-95 % {spread})"


def plan_sentences(summary: dict[str, Any]) -> list[str]:
    """The plan's measure in plain sentences, for the run note and the package page."""

    if not summary["intersections"]:
        return [
            "No back-tested hole holds a mineralised intersection by the declared cut, so the "
            "calculation's own plan has nothing to find."
        ]
    count, holes = summary["intersections"], summary["plan_holes"]
    if not holes:
        return [
            "Hidden from the drilled holes, the calculation designs no hole (06_designs_blind), "
            f"so its plan finds none of the {count} mineralised intersections the drilling found."
        ]
    first, every = summary["marks"]["first"], summary["marks"]["all"]
    share = summary["share_found_by_whole_plan"]
    sentences = [
        f"Hidden from the drilled holes, the calculation's own plan of {_holes(holes)}, drilled "
        f"in its order, would have found the first of the {count} mineralised intersections the "
        f"drilling found after {_holes_words(first['plan_holes'], holes)} against "
        f"{_count(first['drilled_holes'])} as drilled, and everything the drilling found after "
        f"{_holes_words(every['plan_holes'], holes)} against {_count(every['drilled_holes'])} "
        f"(within its holes in {every['share_of_draws_reached']:.0%} of the "
        f"{summary['draws']} draws of where its holes and the intersections lie).",
        f"The whole plan finds a median {share['median']:.0%} of the mineralised metres "
        f"(5-95 % {share['p05']:.0%}-{share['p95']:.0%}).",
    ]
    if holes < summary["drilled_holes"]:
        sentences.append(
            f"Its search offers no more than {_holes(holes)} kept apart from each other against "
            f"the {summary['drilled_holes']} drilled, so a mark it does not reach is one the "
            "calculation would not have drilled to."
        )
    return sentences


def _count(value) -> str:
    return "-" if value is None else f"{value:g}"


def _mineralised_words(level: float, minimum_m: float) -> str:
    where = (
        "any of its analysed intervals"
        if minimum_m <= 0
        else f"an intersection of at least {minimum_m:g} m"
    )
    return (
        f"A hole counts as mineralised where {where} reaches the specification's follow-up "
        f"level (favour {level:g} of its strongest target metal)."
    )


def _negatives_words(settings: BacktestSettings) -> str:
    if settings.negatives == "supported":
        return (
            "A hole without an intersection counts as barren only where no stretch of its "
            "unmeasured, open and mineralised metres together, to its drilled length, is as long "
            "as the required intersection; the others are inconclusive and left out."
        )
    return (
        "A hole without an intersection counts as barren wherever any of it was measured, "
        "whatever its unmeasured stretches could hold; the holes for which that is not "
        "supported are listed as inconclusive."
    )


def _date(value: pd.Timestamp | None) -> str:
    return "" if value is None else value.date().isoformat()


def _basis(minimum_target_m: float) -> str:
    return (
        "Every back-tested hole is predicted by one target model built without any of them "
        "(holdout.blind_together), as if none had been drilled. The calculation's order ranks "
        "them by hit probability (the weighted share of realisations whose target the hole "
        f"meets along at least {minimum_target_m:g} m, designs.search.minimum_target_m), then "
        "expected target metres, then mean combined belief along the hole; the re-weighted "
        "order re-weights the realisations by each chosen hole's log through the logging "
        "channel before choosing the next. A hole's result is the metres its analyses put at "
        "the specification's outcome level. Random orders give the reference band and the "
        "p-values (Phipson and Smyth 2010); the ROC-AUC of an order is the chance it drills a "
        "mineralised hole before a barren one (Hanley and McNeil 1982); the holes saved "
        "against the drilled order carry a bootstrap over holes (Efron and Tibshirani 1993)."
    )
