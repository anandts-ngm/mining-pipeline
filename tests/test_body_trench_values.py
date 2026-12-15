"""drilling.hole-value values each deposit-body trench of a drill calculation by its body, as it
values a deposit-body hole, against the trench's own cost, and classes it: non-zero where its
body's information is, though its channel samples tell the calculation's own models nothing
(``hole_value_trenches``)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.body_trenches import BODY_GROUND_FIELDS, BODY_TRENCH_FIELDS
from mining_pipeline.core.drilling.trench_design import GROUND_COLUMNS, TRENCH_COLUMNS
from mining_pipeline.engine.workflows.hole_value_trenches import TRENCH_CLASSES
from tests.test_hole_value import _inputs, _no_hole, _with_bodies_run, _with_body_hole


def _with_body_trench(drill: Path, *, cost: float | None = None, body: str = "open body",
                      further: bool = False):  # fmt: skip
    """``drill`` with a programme trench TR-DB01 across ``body``, 60 m long, reading 25 m of its
    own columns, whose channel samples tell the calculation's models nothing (0 nats), costed
    ``cost`` where given; with ``further``, a second, TR-DB01-2, 50 m before it along the body's
    strike, reading 10 m of it."""

    designs = drill / "06_designs"
    trench = dict.fromkeys([*TRENCH_COLUMNS, *BODY_TRENCH_FIELDS]) | {
        "design_id": "DB01-TR01",
        "trench_id": "TR-DB01",
        "programme": True,
        "programme_rank": 1,
        "region_id": "DB01",
        "ground_kind": "deposit body",
        "option_rank": 1,
        "length_m": 60.0,
        "volume_m3": 720.0,
        "samples": 40,
        "cost_usd": cost,
        "cost_basis": "test prices" if cost is not None else "no cost",
        "status": "proposed",
        "information_gain_nats": 0.0,
        "body_target": body,
        "body_id": body,
        "body_model_label": "Porphyry",
        "body_support_ratio": 22.5,
        "body_band": "strong",
        "body_hole": "",
        "body_m": 25.0,
        "body_crossing_share": 1.0,
        "ground_trench": 1,
        "along_strike_m": 0.0,
    }
    rows = [trench]
    if further:
        rows.append(
            trench
            | {
                "design_id": "DB01-TR04",
                "trench_id": "TR-DB01-2",
                "programme_rank": 2,
                "option_rank": None,
                "ground_trench": 2,
                "along_strike_m": -50.0,
                "added_information_nats": 0.2,
                "body_m": 10.0,
            }
        )
    pd.DataFrame(rows).to_csv(designs / "Trench_Designs.csv", index=False)
    ground = dict.fromkeys([*GROUND_COLUMNS, *BODY_GROUND_FIELDS]) | {
        "ground_id": "DB01",
        "ground_kind": "deposit body",
        "status": "trenched",
        "programme_trench": "TR-DB01",
        "programme_trenches": "TR-DB01-2; TR-DB01" if further else "TR-DB01",
        "body_target": body,
        "body_id": body,
        "body_model_label": "Porphyry",
        "body_support_ratio": 22.5,
        "body_band": "strong",
        "body_hole": "",
        "body_hole_status": "too shallow for a hole",
    }
    pd.DataFrame([ground]).to_csv(designs / "Trench_Grounds.csv", index=False)
    _with_bodies_run(drill)


def _valued(tmp_path, *, cost=None, hole=True, no_hole=False):
    from mining_pipeline.engine.workflows.hole_value import execute

    tmp_path.mkdir(parents=True, exist_ok=True)
    spec, inputs = _inputs(tmp_path)
    if hole:
        _with_body_hole(inputs["drill_run"])
    if no_hole:
        _no_hole(inputs["drill_run"])
    _with_body_trench(inputs["drill_run"], cost=cost)
    result = execute(spec, tmp_path / "out", **inputs)
    trenches = pd.read_csv(tmp_path / "out" / "Trench_Values.csv").set_index("trench_id")
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    return result, trenches.loc["TR-DB01"], facts


def test_a_body_trench_is_valued_by_its_body_as_its_deposit_body_hole_is(tmp_path):
    result, trench, facts = _valued(tmp_path)
    holes = pd.read_csv(tmp_path / "out" / "Hole_Values.csv").set_index("hole_id")
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv").set_index("target")
    given = as_float(targets.loc["open body", "value_of_information_given_crossing_usd"])
    # The body's value given a crossing is the one its hole is valued with; the trench reads the
    # body in full where it is dug, so its share is one.
    assert given > 0
    assert holes.loc["TH-DB01", "value_of_information_usd"] == pytest.approx(0.9 * given)
    assert trench["value_of_information_usd"] == pytest.approx(given)
    # It tells the calculation's own models nothing, and is valued all the same.
    assert trench["information_gain_nats"] == 0.0
    # No trench price is declared, so it is not set against a cost.
    assert trench["trench_class"] == TRENCH_CLASSES[2] == "not costed"
    assert np.isnan(trench["net_value_of_information_usd"])
    for rate in ("low", "high"):
        assert trench[f"trench_class_{rate}"] == "not costed"
        assert np.isfinite(trench[f"value_of_information_usd_{rate}"])
    assert facts["body_trenches"]["trenches"] == ["TR-DB01"]
    assert not facts["body_trenches"]["costs_declared"]
    assert result["trenches"][0]["class"] == "not costed"
    summary = (tmp_path / "out" / "Hole_Value_Summary.md").read_text(encoding="utf-8")
    assert "## Deposit-body trenches (NOT TARGETS)" in summary
    assert "| TR-DB01 | open body (Porphyry, 22.5) | none | 25 |" in summary
    # The packages and the view read them back with the holes.
    from mining_pipeline.products.hole_value import read_hole_values

    (tmp_path / "out" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    read = read_hole_values(tmp_path / "out")
    assert read.trenches is not None and read.trenches["trench_id"].tolist() == ["TR-DB01"]


def test_a_costed_body_trench_is_classed_against_its_own_cost(tmp_path):
    _, cheap, _ = _valued(tmp_path / "cheap", cost=5_000.0, hole=False)
    assert cheap["trench_class"] == "exploration trench"
    assert cheap["net_value_of_information_usd"] == pytest.approx(
        cheap["value_of_information_usd"] - 5_000.0
    )
    _, dear, _ = _valued(tmp_path / "dear", cost=1e12, hole=False)
    assert dear["trench_class"] == "not worth digging"


def test_a_run_that_designed_no_hole_still_values_its_body_trench(tmp_path):
    result, trench, facts = _valued(tmp_path, hole=False, no_hole=True)
    assert facts["basis"] == "no hole" and result["holes"] == []
    assert trench["value_of_information_usd"] > 0
    assert facts["body_trenches"]["trenches"] == ["TR-DB01"]


def test_a_run_without_body_trenches_writes_no_trench_values(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute
    from mining_pipeline.products.hole_value import read_hole_values

    spec, inputs = _inputs(tmp_path)
    result = execute(spec, tmp_path / "out", **inputs)
    assert not (tmp_path / "out" / "Trench_Values.csv").exists()
    assert "trenches" not in result
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    assert "body_trenches" not in facts
    (tmp_path / "out" / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    assert read_hole_values(tmp_path / "out").trenches is None


def test_a_body_trench_across_a_body_the_value_run_does_not_value_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _with_body_trench(inputs["drill_run"], body="a body of another run")
    with pytest.raises(ValueError, match="does not value the body a body of another run"):
        execute(spec, tmp_path / "out", **inputs)


def test_a_body_trench_worth_nothing_is_not_worth_digging_at_any_price():
    from mining_pipeline.engine.workflows.hole_value_trenches import trench_class

    nan = float("nan")
    # BT-1's bodies at the low base rate: no result would change the decision on them.
    assert trench_class(0.0, nan) == "not worth digging"
    assert trench_class(22_632.0, nan) == "not costed"
    assert trench_class(22_632.0, 5_000.0) == "exploration trench"
    assert trench_class(22_632.0, 30_000.0) == "not worth digging"


def test_a_body_trench_s_class_carries_why_it_was_given(tmp_path):
    """Audit ECO-06: an unpriced trench worth nothing and a costed trench worth less than its
    cost are both not worth digging, for different reasons."""

    from mining_pipeline.core.economics.information_value import VALUE_STATUSES
    from mining_pipeline.engine.workflows.hole_value_trenches import trench_status

    nan = float("nan")
    assert trench_status(0.0, nan) == "changes no decision"
    assert trench_status(22_632.0, nan) == "no cost"
    assert trench_status(22_632.0, 5_000.0) == "above cost"
    assert trench_status(22_632.0, 30_000.0) == "below cost"
    assert trench_status(22_632.0, 5_000.0, further=True) == "continuity"
    assert "continuity" in VALUE_STATUSES
    _, trench, facts = _valued(tmp_path)
    assert trench["value_status"] == "no cost"
    for rate in ("low", "high"):
        assert trench[f"value_status_{rate}"] == "no cost"
    _, dear, _ = _valued(tmp_path / "dear", cost=1e12, hole=False)
    assert (dear["trench_class"], dear["value_status"]) == ("not worth digging", "below cost")


def test_a_further_trench_along_a_body_s_strike_is_a_continuity_trench(tmp_path):
    """The valuation reads one crossing of a body, its first trench's; a further trench along the
    body's strike adds nothing it values, and is classed a continuity trench at every base rate,
    whatever it costs (the owner's decision of 8 December 2026)."""

    from mining_pipeline.engine.workflows.hole_value import execute

    spec, inputs = _inputs(tmp_path)
    _with_body_trench(inputs["drill_run"], cost=5_000.0, further=True)
    result = execute(spec, tmp_path / "out", **inputs)
    values = pd.read_csv(tmp_path / "out" / "Trench_Values.csv").set_index("trench_id")
    targets = pd.read_csv(tmp_path / "out" / "Target_Information.csv").set_index("target")
    given = as_float(targets.loc["open body", "value_of_information_given_crossing_usd"])
    assert list(values.index) == ["TR-DB01", "TR-DB01-2"]
    first, further = values.loc["TR-DB01"], values.loc["TR-DB01-2"]
    assert first["ground_trench"] == 1 and further["ground_trench"] == 2
    assert first["value_of_information_usd"] == pytest.approx(given)
    assert first["trench_class"] == "exploration trench"
    # The further trench is read with its own line, and credited with nothing.
    assert further["body_m"] == 10.0 and further["added_information_nats"] == 0.2
    assert further["value_of_information_usd"] == 0.0
    assert further["trench_class"] == TRENCH_CLASSES[3] == "continuity trench"
    for rate in ("low", "high"):
        assert further[f"trench_class_{rate}"] == "continuity trench"
    facts = json.loads((tmp_path / "out" / "Hole_Value_Facts.json").read_text(encoding="utf-8"))
    record = facts["body_trenches"]
    assert record["trenches"] == ["TR-DB01", "TR-DB01-2"]
    assert "continuity trench" in record["classes"]
    assert "TR-DB01-2 along the strike of open body, a continuity trench" in record["statement"]
    assert [row["class"] for row in result["trenches"]] == [
        "exploration trench",
        "continuity trench",
    ]
