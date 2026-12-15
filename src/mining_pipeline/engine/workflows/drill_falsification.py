"""The drill calculation's target model against the null as holes come in, and the renewal of its
deposit types where the holes falsify the leading ones (``core.drilling.target_test``,
``deposit_type_link.rejuvenation``).

It runs after the hold-out tests, whose folds and blind models predicted every drilled hole
without that hole, and before the designs, whose records say whether the drilling supports the
targets they are aimed at (``Context.target_test``). It writes ``07_holdout/Target_Model_Test.csv``
(per hole, in the order drilled), ``Target_Model_Test_By_Type.csv`` (per hole and deposit type,
where the realisations carry types) and ``Target_Model_Test.json``.
"""

from __future__ import annotations

import dataclasses
import shutil
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.target_test import (
    FALSIFIED,
    MINIMUM_HOLES,
    decision,
    renewed_decision,
    score_against_null,
    summed_verdict,
)
from mining_pipeline.engine.workflows.drill_backtest import drilling_dates
from mining_pipeline.engine.workflows.drill_context import Context
from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
from mining_pipeline.engine.workflows.drill_targeting import target_model
from mining_pipeline.strict_json import write_json

__all__ = ["FILE", "held_out_holes", "rejuvenate", "target_model_test", "variant_test"]

TABLE = "Target_Model_Test.csv"
BY_TYPE = "Target_Model_Test_By_Type.csv"
SUMMARY = "Target_Model_Test.json"
#: Where the decision outputs point for the test.
FILE = f"07_holdout/{SUMMARY}"
#: The stream of the run's seed the renewed realisations are drawn from, which no other draw of
#: the run uses, so renewing them changes no other draw.
STREAM = 27
#: The target model's outputs kept beside the renewed ones, with the suffix they take.
LEADING_FILES = ("Target_Summary.json", "Target_Regions.csv", "Realisations.csv")


def held_out_holes(blind: dict[str, Any] | None, historical: dict[str, Any] | None):
    """The drilled holes as models built without them predicted them: each historical hole from
    its hold-out fold, which knows every other hole as the run's model does, and each blind hole
    the folds did not read from its blind model."""

    left = list((historical or {}).get("held_out", []))
    named = {hole.hole_id for hole in left}
    return left + [hole for hole in (blind or {}).get("held_out", []) if hole.hole_id not in named]


def target_model_test(ctx: Context, holes, blind, historical) -> dict[str, Any]:
    """Test the target model against the null on the held-out holes, write the test, say it in
    the run's notes (first where the holes falsify the model) and set what the decision outputs
    repeat (``ctx.target_test``); returns the summary and that decision."""

    from mining_pipeline.core.drilling.backtest import drilled_order
    from mining_pipeline.core.drilling.contracts import TrajectorySearch

    found = held_out_holes(blind, historical)
    search = TrajectorySearch.declared(ctx.spec.get("designs", {}).get("search"))
    ids = [hole.hole_id for hole in found]
    order, basis = ids, ""
    if len(found) >= MINIMUM_HOLES:
        roles = {record["position"].hole_id: record.get("role", "") for record in holes.records}
        dates = drilling_dates(holes, ctx.path)
        index, basis = drilled_order(
            ids,
            [roles.get(hole, "") for hole in ids],
            [dates.get(hole, (None, ""))[0] for hole in ids],
        )
        order = [ids[i] for i in index]
    result = score_against_null(
        found,
        search,
        order=order,
        order_basis=basis,
        bootstrap_draws=int(ctx.spec.get("holdout", {}).get("bootstrap_draws", 2000)),
        seed=ctx.seed,
        falsification=_falsification(ctx),
    )
    out = ctx.stage("07_holdout")
    result.table.to_csv(out / TABLE, index=False)
    if len(result.by_type):
        result.by_type.to_csv(out / BY_TYPE, index=False)
    summary = {
        **result.summary,
        "files": [TABLE, *([BY_TYPE] if len(result.by_type) else []), SUMMARY],
    }
    summary["decision"] = decision(summary, file=FILE)
    write_json(out / SUMMARY, summary)
    note = f"Target model against the null: {summary['sentence']}"
    if summary["verdict"] == FALSIFIED:
        # Said first, so no one reads the designs' notes before it.
        ctx.notes.insert(0, note)
    else:
        ctx.notes.append(note)
    ctx.target_test = summary["decision"]
    return {"summary": summary, "decision": ctx.target_test, "by_type": result.by_type}


def rejuvenate(ctx: Context, holes, shared, targets: dict[str, Any], tested: dict[str, Any]):
    """``targets``, drawn again from the next deposit types of the run's weights where the holes
    falsify every leading type of the specification's link (``deposit_type_link.rejuvenation``);
    as they were otherwise. The record of the choice goes into ``Target_Model_Test.json`` and,
    where the types are renewed, into the renewed ``Target_Summary.json``; the leading model's
    summary, regions and realisations are kept beside them with the suffix ``_Leading``.

    The renewed realisations are drawn with the run's count from a stream of their own. They are
    not held out again: how well the hold-out's realisations of the types taken up predicted
    the holes is recorded (``drawn_types_against_null``), from the same tables, and is what the
    decision outputs then repeat (``target_test.renewed_decision``).
    """

    from mining_pipeline.core.interpretation.deposit_type_link import rejuvenation

    link = deposit_type_link(ctx)
    if link is None or link.block.rejuvenation is None or "model" not in targets:
        return targets
    summary = tested["summary"]
    verdicts = {name: found["verdict"] for name, found in summary.get("by_type", {}).items()}
    record = rejuvenation(link, verdicts)
    if record.get("triggered"):
        record["drawn_types_against_null"] = _drawn_types(tested["by_type"], record["prior"], ctx)
        # The designs are searched in the renewed realisations, so what they repeat is the
        # verdict on those types, not on the model they replace.
        summary["decision"] = renewed_decision(
            record["drawn_types_against_null"], record, file=FILE
        )
        ctx.target_test = summary["decision"]
    summary["rejuvenation"] = record
    write_json(ctx.stage("07_holdout") / SUMMARY, summary)
    if not record.get("triggered"):
        if record.get("brought_in") == []:
            ctx.notes.insert(0, f"Deposit types: {record['why']}.")
        return targets
    out = ctx.stage("05_targets")
    for name in LEADING_FILES:
        if (out / name).exists():
            stem, suffix = name.rsplit(".", 1)
            shutil.copyfile(out / name, out / f"{stem}_Leading.{suffix}")
    own = dataclasses.replace(ctx, notes=[])
    renewed = target_model(
        own,
        holes,
        shared,
        rng=np.random.default_rng((ctx.seed, STREAM)),
        link=link.restricted(record["brought_in"]),
    )
    ctx.notes.extend(note for note in own.notes if note not in ctx.notes)
    renewed["summary"].setdefault("deposit_types", {})["rejuvenation"] = record
    write_json(out / "Target_Summary.json", renewed["summary"])
    ctx.notes.insert(
        0,
        f"Deposit types renewed: {record['why']} ({', '.join(record['brought_in'])}; passed over "
        f"as falsified: {', '.join(record['passed_over_as_falsified']) or 'none'}). The target "
        "volumes and designs are those of the renewed realisations; the leading model's are kept "
        "as 05_targets/*_Leading.*.",
    )
    return renewed


def _drawn_types(by_type: pd.DataFrame, prior: dict[str, float], ctx: Context) -> dict[str, Any]:
    """The renewed prior's mixture of the hold-out's realisations of its types against the null,
    per hole over the types the hole's model drew, their weights renormalised among them."""

    factors = []
    for _, rows in by_type[by_type.deposit_type.isin(list(prior))].groupby("hole_id", sort=False):
        weights = np.array([prior[name] for name in rows.deposit_type])
        terms = np.log(weights / weights.sum()) + rows.log_likelihood_type.to_numpy(float)
        peak = terms.max()
        mixture = peak + np.log(np.exp(terms - peak).sum())
        factors.append(float(mixture - rows.log_likelihood_null.iloc[0]))
    return summed_verdict(
        np.asarray(factors),
        draws=int(ctx.spec.get("holdout", {}).get("bootstrap_draws", 2000)),
        rng=np.random.default_rng((ctx.seed, STREAM, 1)),
        falsification=_falsification(ctx),
    )


def _falsification(ctx: Context) -> str:
    """The rule a sum below the null is judged by: the specification's hold-out names it, laid
    over the processing standard's (``holdout.falsification``)."""

    return str(ctx.spec.get("holdout", {}).get("falsification", "point"))


def variant_test(ctx: Context, holes, blind, historical) -> dict[str, Any]:
    """A sensitivity variant's target model against the null, for its row of the sensitivity
    summary: the verdict and the summed log Bayes factor."""

    found = target_model_test(ctx, holes, blind, historical)["summary"]
    return {
        "target_model_verdict": found["verdict"],
        "target_model_log_bayes_factor": found.get("log_bayes_factor"),
    }
