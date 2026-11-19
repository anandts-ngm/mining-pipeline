"""Where the drilled holes falsify every leading deposit type against the null, the realisations
are drawn again from the next types of the deposit-hypotheses run's weights."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation.deposit_type_link import (
    DepositTypeLink,
    LinkedTypes,
    rejuvenation,
)
from mining_pipeline.core.interpretation.target_model import DepositTypes

BARREN = "barren_lithology"
TWO = {"leading": 2, "reserve": 2}
PRIOR = {"skarn": 0.4, "porphyry": 0.25, "greisen": 0.15, "vein": 0.12, "gold": 0.08}


def _linked(*, include_barren=False, settings: dict | None = None) -> LinkedTypes:
    names = (*PRIOR, *([BARREN] if include_barren else ()))
    weights = [*PRIOR.values(), *([0.3] if include_barren else ())]
    block = DepositTypeLink.model_validate(
        {
            "hypotheses": "licence.json",
            "hypotheses_run": "hypotheses",
            "value_run": "value",
            "target": {"kind": "area", "name": "Zuun"},
            "include_barren": include_barren,
            "sources": {
                "magnetics": {"kind": "magnetic", "groups": {"core": ["direct"]}, "basis": "t"}
            },
            "economics": "off",
            "basis": "test",
            "rejuvenation": settings,
        }
    )
    rows = {"magnetics": {"core": np.ones(len(names))}}
    return LinkedTypes(
        block, "hypotheses", None, BARREN, DepositTypes(names, np.asarray(weights), rows), {}
    )


def test_only_holes_that_falsify_every_leading_type_renew_the_types():
    link = _linked(settings=TWO)
    assert link.ranked()[:2] == ["skarn", "porphyry"]
    kept = rejuvenation(link, {"skarn": "falsified", "porphyry": "not distinguished from the null"})
    assert kept["triggered"] is False and "every leading" in kept["why"]
    # A leading type the holes could not test is not falsified either.
    assert rejuvenation(link, {"skarn": "falsified"})["triggered"] is False
    # A link without the block never renews its types.
    none = rejuvenation(_linked(settings=None), dict.fromkeys(PRIOR, "falsified"))
    assert none == {"triggered": False, "why": "the link declares no rejuvenation"}


def test_the_next_types_by_weight_are_taken_up_passing_over_those_the_holes_falsify():
    link = _linked(settings=TWO)
    record = rejuvenation(
        link, {"skarn": "falsified", "porphyry": "falsified", "greisen": "falsified"}
    )
    assert record["triggered"] is True
    assert record["leading"] == ["skarn", "porphyry"]
    assert record["passed_over_as_falsified"] == ["greisen"]
    assert record["brought_in"] == ["vein", "gold"]
    assert record["brought_in_verdicts"] == {"vein": "untested", "gold": "untested"}
    assert record["left_out_beyond_reserve"] == []
    assert record["prior"] == pytest.approx({"vein": 0.6, "gold": 0.4})
    # Drawn again, the realisations take only the types taken up, by their weights among them.
    renewed = link.restricted(record["brought_in"])
    assert renewed.types.names == ("vein", "gold")
    assert renewed.types.prior == pytest.approx([0.6, 0.4])
    assert renewed.types.linked["magnetics"]["core"].tolist() == [1.0, 1.0]
    assert renewed.record()["prior"] == pytest.approx({"vein": 0.6, "gold": 0.4})


def test_the_reserve_caps_what_is_taken_up_and_the_rest_is_named():
    link = _linked(settings={"leading": 1, "reserve": 1})
    record = rejuvenation(link, {"skarn": "falsified"})
    assert record["brought_in"] == ["porphyry"]
    assert record["left_out_beyond_reserve"] == ["greisen", "vein", "gold"]


def test_with_every_type_falsified_the_realisations_keep_the_leading_types_and_say_why():
    record = rejuvenation(_linked(settings=TWO), dict.fromkeys(PRIOR, "falsified"))
    assert record["triggered"] is False
    assert record["brought_in"] == []
    assert "no other type" in record["why"]


def test_barren_ground_stays_a_type_where_it_is_one():
    link = _linked(include_barren=True, settings=TWO)
    assert BARREN not in link.ranked()
    record = rejuvenation(link, {"skarn": "falsified", "porphyry": "falsified"})
    assert record["drawn"] == ["greisen", "vein", BARREN]
    assert link.restricted(record["brought_in"]).types.names == ("greisen", "vein", BARREN)


def test_the_processing_standard_renews_the_types_wherever_a_link_is_declared():
    from mining_pipeline.core.processing_standard import standard_specification

    laid = standard_specification("drilling.calculate", {"targets": {"deposit_types": {}}})
    assert laid["targets"]["deposit_types"]["rejuvenation"] == {"leading": 2, "reserve": 2}
    assert (
        "rejuvenation"
        not in standard_specification("drilling.calculate", {"targets": {}})["targets"]
    )


def test_the_run_draws_its_realisations_again_from_the_types_taken_up(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import no_hole_evidence
    from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
    from mining_pipeline.engine.workflows.drill_falsification import rejuvenate
    from tests.test_deposit_type_link import _context, _link, _runs, _shared, _targets

    runs = _runs(tmp_path)
    ctx = _context(tmp_path, runs, link=_link(runs, rejuvenation={"leading": 2, "reserve": 2}))
    targets = _targets(ctx)
    order = deposit_type_link(ctx).ranked()
    leading, rest = order[:2], order[2:]
    assert rest, "the test licence holds a third deposit type"
    by_type = pd.DataFrame(
        {
            "order": [1, 2],
            "hole_id": ["A", "B"],
            "deposit_type": [rest[0], rest[0]],
            "realisations": [3, 3],
            "log_likelihood_type": [-1.0, -2.0],
            "log_likelihood_null": [-1.5, -1.5],
            "log_bayes_factor": [0.5, -0.5],
            "cumulative_log_bayes_factor": [0.5, 0.0],
        }
    )
    tested = {
        "summary": {"by_type": {name: {"verdict": "falsified"} for name in leading}},
        "by_type": by_type,
    }
    renewed = rejuvenate(ctx, no_hole_evidence(()), _shared(ctx), targets, tested)
    assert renewed is not targets
    assert renewed["model"].deposit_types == tuple(rest[:2])
    out = ctx.output / "05_targets"
    assert (out / "Target_Summary_Leading.json").is_file()
    assert (out / "Realisations_Leading.csv").is_file()
    summary = json.loads((out / "Target_Summary.json").read_text(encoding="utf-8"))
    record = summary["deposit_types"]["rejuvenation"]
    assert record["brought_in"] == rest[:2] and record["leading"] == leading
    assert set(summary["deposit_types"]["prior"]) == set(rest[:2])
    assert record["drawn_types_against_null"]["holes"] == 2
    assert ctx.notes[0].startswith("Deposit types renewed:")
    written = json.loads(
        (ctx.output / "07_holdout" / "Target_Model_Test.json").read_text(encoding="utf-8")
    )
    assert written["rejuvenation"]["brought_in"] == rest[:2]
    # The designs are now aimed at the renewed types, so what the decision outputs repeat is
    # the verdict on those types' realisations in the hold-out, not on the leading model.
    assert ctx.target_test is not None and ctx.target_test["renewed"] is True
    assert ctx.target_test["verdict"] == record["drawn_types_against_null"]["verdict"]
    assert ctx.target_test["verdict"] == "not distinguished from the null"
    assert ctx.target_test["targets_supported"] is None
    assert written["decision"] == ctx.target_test
    assert "drawn again from" in ctx.target_test["sentence"]
    # The same choice draws the same realisations again.
    again = rejuvenate(ctx, no_hole_evidence(()), _shared(ctx), targets, tested)
    assert np.array_equal(again["model"].deposit_type, renewed["model"].deposit_type)


def test_a_package_repeats_the_verdict_on_the_renewed_types():
    from mining_pipeline.core.drilling.target_test import renewed_decision
    from mining_pipeline.products.drill_model_test import facts, falsified, summary_lines

    leading = {
        "verdict": "falsified",
        "sentence": "TARGETS NOT SUPPORTED: the leading model.",
        "null": "n",
        "rule": "r",
    }
    record = {"leading": ["skarn", "porphyry"], "brought_in": ["vein"]}
    renewed = renewed_decision(
        {"verdict": "beats the null", "log_bayes_factor": 3.0, "holes": 4},
        record,
        file="07_holdout/Target_Model_Test.json",
    )
    test = {**leading, "decision": renewed, "rejuvenation": {**record, "triggered": False}}
    assert not falsified(test)
    filed = facts(test)
    assert filed is not None and filed["targets_supported"] is True
    lines = summary_lines(test, lambda text: [text])
    assert lines[1] == "TARGET MODEL AGAINST THE DRILLED HOLES"
    assert lines[2] == renewed["sentence"]
    assert lines[3] == "Before the renewal: TARGETS NOT SUPPORTED: the leading model."
    worse = renewed_decision(
        {"verdict": "falsified", "log_bayes_factor": -2.0, "holes": 4}, record, file="f"
    )
    assert worse["sentence"].startswith("TARGETS NOT SUPPORTED")
    assert falsified({**leading, "decision": worse})
