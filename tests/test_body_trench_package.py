"""The packages and the 3-D view name a deposit-body trench's body, and its value and class where a
hole-value run valued it; a run whose only trench ground is a body no longer says it has no
ground to trench (``drill_package_trenches``, ``package_trenches``, ``proposed_trenches``)."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

ROW = {
    "trench_id": "TR-DB01",
    "design_id": "DB01-TR01",
    "region_id": "DB01",
    "ground_kind": "deposit body",
    "body_target": "run1 IP3D-04",
    "body_id": "IP3D-04",
    "body_model_label": "Greisen Sn-W",
    "body_support_ratio": 22.5,
    "body_band": "strong",
    "body_area_rank": 1,
    "body_area_ranked": 20,
    "body_m": 25.0,
    "body_hole": float("nan"),
}
VALUED = pd.DataFrame(
    [
        {
            "trench_id": "TR-DB01",
            "value_of_information_usd": 1_250_000.0,
            "trench_cost_usd": float("nan"),
            "net_value_of_information_usd": float("nan"),
            "trench_class": "not costed",
        }
    ]
)


def _trench(**row):
    return {"name": "TR-DB01", "shown": "TR-DB01", "kind": "deposit body", "programme": True,
            "row": ROW | row}  # fmt: skip


def test_the_drill_package_names_each_body_trench_with_its_body_value_and_class():
    from mining_pipeline.products.drill_package_trenches import body_words, trench_package_line

    scene = SimpleNamespace(trench_designs=[_trench()], stem="BT1", trench_values=VALUED)
    words = body_words(scene, scene.trench_designs[0])  # ty: ignore[invalid-argument-type]
    assert words.startswith("deposit-hypothesis body IP3D-04 (Greisen Sn-W, support ratio 22.5")
    assert "1 of 20 in its area), NOT A TARGET; it exposes 25 m across the body" in words
    assert "no hole tests it" in words
    # With no trench price declared, its value is set against no cost, and the words say so
    # rather than reading as a judgement of the ground (the review of 9 December 2026).
    assert words.endswith(
        "worth USD 1,250,000, set against no cost as no trench price is declared: not costed"
    )
    # Given the base rate its class is taken at, the value names it and gives the other rate's.
    rated = VALUED.assign(
        trench_class_low="not worth digging",
        value_of_information_usd_low=0.0,
        trench_class_high="not costed",
        value_of_information_usd_high=1_250_000.0,
        trench_class="not worth digging",
        value_of_information_usd=0.0,
        trench_cost_usd=2_000.0,
    )
    both = SimpleNamespace(
        trench_designs=[_trench()], trench_values=rated, hole_value_facts={"base_rate": "low"}
    )
    words = body_words(both, both.trench_designs[0])  # ty: ignore[invalid-argument-type]
    assert (
        "at the low base rate of record (USD 1,250,000 at the high base rate) against a " in words
    )
    assert words.endswith("cost of USD 2,000: not worth digging")

    def wrap(text, indent="  "):
        return [text]

    # The summary says once what the trenches share, then gives each trench one line: its body
    # in short, the metres of it the trench exposes, the hole that also drills it and its value;
    # the body's evidence is the trench package's.
    assert trench_package_line(scene, wrap) == [  # ty: ignore[invalid-argument-type]
        "",
        "TRENCHES (in the area's trench package, BT1_Trench_Package; NOT TARGETS)",
        "TR-DB01: body IP3D-04 (Greisen Sn-W), 25 m of it exposed; no hole drills it; value of "
        "information USD 1,250,000, set against no cost as no trench price is declared: not "
        "costed.",
    ]
    near = {
        "name": "TR-NM01",
        "shown": "TR-NM01",
        "kind": "near miss",
        "programme": True,
        "row": {},
        "region_id": "NM01",
    }
    drilled = _trench(body_hole="BT1DH-DB01")
    unvalued = SimpleNamespace(trench_designs=[drilled, near], stem="BT1", trench_values=None)
    assert trench_package_line(unvalued, wrap)[1:] == [  # ty: ignore[invalid-argument-type]
        "TRENCHES (in the area's trench package, BT1_Trench_Package; deposit-body trenches NOT "
        "TARGETS; not valued: the package was given no hole-value run)",
        "TR-DB01: body IP3D-04 (Greisen Sn-W), 25 m of it exposed; also drilled by BT1DH-DB01.",
        "TR-NM01: near-miss ground NM01.",
    ]
    # Without the hole-value run its value is not known, and the package says so.
    bare = SimpleNamespace(trench_designs=[_trench(body_hole="BT1DH-DB01")], trench_values=None)
    words = body_words(bare, bare.trench_designs[0])  # ty: ignore[invalid-argument-type]
    assert "also drilled by BT1DH-DB01" in words
    assert words.endswith("not valued: the package was given no hole-value run that valued it")
    # Other kinds carry no body.
    other = {"name": "TR-NM01", "shown": "TR-NM01", "kind": "near miss", "programme": True,
             "row": {}}  # fmt: skip
    assert body_words(bare, other) == ""  # ty: ignore[invalid-argument-type]


def test_a_run_whose_only_trench_ground_is_a_body_does_not_say_it_has_none(tmp_path):
    from mining_pipeline.core.drilling.package_trenches import why_no_trench

    (tmp_path / "06_designs").mkdir()
    (tmp_path / "06_designs" / "Trench_Designs.csv").write_text("design_id\n", encoding="utf-8")
    no_hole = {
        "persistence_threshold": 0.5, "minimum_cells": 8, "realisations": 2100,
        "confidence": 0.95, "persistence_max": 0.31, "persistence_lower_max": 0.27,
        "decided_cells": 0, "regions": [], "undecided": [],
    }  # fmt: skip
    # A body trench in the programme: there is a trench, so nothing says why there is none.
    scene = SimpleNamespace(
        trench_designs=[_trench()], design_root=tmp_path, no_hole=no_hole,
        trench_record={"regions": [{"region_id": "DB01", "status": "trenched"}]},
    )  # fmt: skip
    assert why_no_trench(scene) is None  # ty: ignore[invalid-argument-type]
    # Glowing bodies, none within reach: the statement names them among the grounds it lacks.
    scene = SimpleNamespace(
        trench_designs=[], design_root=tmp_path, no_hole=no_hole,
        trench_record={"regions": [], "deposit_bodies": {"aimed_at": ["a", "b"]}},
    )  # fmt: skip
    why = why_no_trench(scene)  # ty: ignore[invalid-argument-type]
    assert why is not None
    assert why["statement"] == (
        "No trench was designed because the evidence outlines no ground to trench: no group of "
        "8 or more cells reached the persistence bar of 0.5, no near miss reaches the ground, "
        "none of the 2 glowing deposit-hypothesis bodies a hole aims at comes within the "
        "trench's reach and no shared surface anomaly was found."
    )
    # A body ground with no feasible trench is a ground, not "no ground to trench".
    scene.trench_record = {
        "regions": [{"region_id": "DB01", "status": "no feasible trench", "reason": "steep"}],
        "deposit_bodies": {"aimed_at": ["a"]},
    }
    why = why_no_trench(scene)  # ty: ignore[invalid-argument-type]
    assert why is not None and "no ground to trench" not in why["statement"]
    assert "no ground (DB01) has a trench that can be dug" in why["statement"]


def test_the_view_record_carries_the_body_and_its_value_and_class():
    from mining_pipeline.products.proposed_trenches import _body, _record

    values = SimpleNamespace(run_id="bkh-hole-value", facts={"base_rate": "low"})
    found = _body(ROW, VALUED.iloc[0].to_dict(), values)
    assert found["body_id"] == "IP3D-04" and found["body_hole"] is None
    assert found["trench_class"] == "not costed"
    assert found["value_of_information_usd"] == 1_250_000.0
    assert found["net_value_of_information_usd"] is None
    assert (found["value_run"], found["base_rate"]) == ("bkh-hole-value", "low")
    unvalued = _body(ROW, None, None)
    assert unvalued["trench_class"] is None and unvalued["value_run"] is None
    assert _body({"ground_kind": "near miss"}, None, None) == {}
    record = _record(ROW, {}, "drill", 1, {}, found)
    assert record["ground_kind"] == "deposit body" and record["body_model_label"] == "Greisen Sn-W"
    # A trench of another kind carries exactly what it did before.
    plain = _record({**ROW, "ground_kind": "near miss"}, {}, "drill", 1, {})
    assert "body_id" not in plain and "trench_class" not in plain
