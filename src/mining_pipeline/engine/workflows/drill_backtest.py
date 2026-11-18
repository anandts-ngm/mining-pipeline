"""The blind back-test of a drill calculation (``holdout.backtest``).

The holes the run tests blind together, predicted by one model built without any of them, are
put in the order the calculation would have drilled them, once from the model alone and once
re-weighting it after each hole's log, and set against the order they were drilled in and
against random orders (``core.drilling.backtest``). It runs within the blind tests
(``drill_holdout.blind_tests``), on their model and their frozen paths, and writes
``Backtest_Order.csv``, ``Backtest_Curves.csv`` and ``Backtest_Summary.json`` beside them.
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
from mining_pipeline.engine.workflows.drill_targeting import _json

__all__ = ["backtest", "check_backtest", "drilling_dates"]

ORDER_FILE = "Backtest_Order.csv"
CURVES_FILE = "Backtest_Curves.csv"
SUMMARY_FILE = "Backtest_Summary.json"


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
    model,
    paths: Sequence[HolePath],
    bins: pd.DataFrame | None,
    *,
    out: Path,
) -> dict[str, Any] | None:
    """The back-test of the blind holes in ``paths``, predicted by ``model``; ``None`` and a run
    note where there is nothing to back-test.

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
    if model is None:
        ctx.notes.append(
            "Back-test: the blind holes were each predicted from a model of their own, not "
            "together, so they are not back-tested (holdout.blind_together)."
        )
        return None
    search = TrajectorySearch(
        **{k: v for k, v in ctx.spec.get("designs", {}).get("search", {}).items() if k != "basis"}
    )
    channel = search.declared_channel()
    level = outcome_level(ctx.spec["targets"])
    names = [path.hole_id for path in paths]
    composites = holes.composites[holes.composites.hole_id.isin(names)]
    outcomes = hole_outcomes(
        composites,
        ctx.spec["targets"]["sources"]["downhole"]["elements"],
        level,
        minimum_intersection_m=settings.minimum_intersection_m,
    )
    known = [path for path in paths if outcomes.measured_m.get(path.hole_id, 0.0) > 0]
    left_out = [path.hole_id for path in paths if outcomes.measured_m.get(path.hole_id, 0.0) <= 0]
    if not known:
        ctx.notes.append(
            f"Back-test: none of the {len(paths)} blind holes has an analysis that decides the "
            "outcome level, so no hole has a known result and no back-test table is written."
        )
        return None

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
    )
    table = result.order.assign(
        role=lambda frame: frame.hole_id.map(roles),
        drilled_date=lambda frame: [
            _date(dates.get(hole, (None, ""))[0]) for hole in frame.hole_id
        ],
        date_source=lambda frame: [dates.get(hole, (None, ""))[1] for hole in frame.hole_id],
        longest_intersection_m=lambda frame: frame.hole_id.map(outcomes.longest_intersection_m),
        measured_m=lambda frame: frame.hole_id.map(outcomes.measured_m),
    )
    table.to_csv(out / ORDER_FILE, index=False)
    result.curves.to_csv(out / CURVES_FILE, index=False)
    summary = {
        **result.summary,
        "back_tested": ids,
        "without_known_result": left_out,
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
    _json(out / SUMMARY_FILE, summary)
    note = "Back-test: " + " ".join(result.summary["sentences"])
    if left_out:
        note += f" Left out for want of a decided analysis: {', '.join(left_out)}."
    ctx.notes.append(note)
    return {"file": SUMMARY_FILE, "sentences": result.summary["sentences"]}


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
