"""A hole declared in a drill calculation's specification (``designs.declared``), one sketched in
the 3-D view among them, is scored on the ground it names, a target volume, a near miss or a
deposit-hypothesis body, as the run's own designs there were, and listed beside the best of them;
declaring holes changes nothing else the run writes (``drill_declared``)."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import pytest

from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, NEAR_MISS, TARGET
from mining_pipeline.engine.workflows.drill_declared import BEST, EVALUATED, UNKNOWN_REGION
from tests.test_body_holes import _hypotheses, _run, _spec
from tests.test_hole_tiers import _model
from tests.test_realisation_planning import _planned, _typed_model, _valued

#: What a declared hole repeating a searched design's path must repeat of it: the realisations'
#: forecast, its information gain, the aim along it and how far it runs through its body.
SCORES = (
    "hit_fraction",
    "expected_target_m",
    "expected_true_width_m",
    "entry_m_p50",
    "information_gain_nats",
    "information_gain_se_nats",
)
NEAR_MISS_SCORES = ("aim_m", "path_aim_peak", "ground_from_m", "ground_to_m")
BODY_SCORES = ("body_m", "body_from_m", "body_to_m", "body_core_distance_m", "body_id")


def _on(row: pd.Series, hole_id: str, region_id: str) -> dict[str, Any]:
    """A declared hole on the planned path of a design's ``row``, aimed at ``region_id``."""

    return {
        "hole_id": hole_id,
        "easting": float(row["easting"]),
        "northing": float(row["northing"]),
        "azimuth_deg": float(row["azimuth_deg"]),
        "dip_deg": float(row["dip_deg"]),
        "length_m": float(row["planned_depth_m"]),
        "region_id": region_id,
        "basis": "a searched design's path, declared",
    }


def _summary(folder) -> dict[str, Any]:
    summary = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))
    summary.pop("notes")
    return summary


@pytest.fixture(scope="module")
def declared(tmp_path_factory):
    """A run with a near miss and the deposit-hypothesis bodies that glow and no target volume,
    without declared holes and with three: on the paths of its near-miss hole and its first
    deposit-body hole, each declared at that hole's ground, and one at a ground the run does not
    make."""

    tmp_path = tmp_path_factory.mktemp("declared")
    licence, run = _hypotheses(tmp_path)
    model = _model((0.3, 0.3, 0.3, 0.3, 1.0))
    _, _, plain = _run(tmp_path, model, _spec(licence, run), "plain")
    programme = pd.read_csv(plain / "Drill_Programme.csv").set_index("drill_hole_id")
    near, body = (programme.loc[hole] for hole in ("TT-NM01", "TT-DB01"))
    assert isinstance(near, pd.Series) and isinstance(body, pd.Series)
    spec = _spec(licence, run)
    spec["designs"]["declared"] = [
        _on(near, "SK-01", "NM01"),
        _on(body, "SK-02", "DB01"),
        _on(body, "SK-03", "DB09"),
    ]
    _, _, folder = _run(tmp_path, model, spec, "declared")
    return plain, folder, programme


@pytest.mark.parametrize(
    ("hole", "proposed", "region", "tier", "measures", "ranked"),
    [
        ("SK-01", "TT-NM01", "NM01", NEAR_MISS, NEAR_MISS_SCORES, ("utility_median",)),
        ("SK-02", "TT-DB01", "DB01", DEPOSIT_BODY, BODY_SCORES, ()),
    ],
    ids=["near miss", "deposit body"],
)
def test_a_hole_declared_at_a_near_miss_or_a_body_is_scored_as_that_grounds_designs_are(
    declared, hole, proposed, region, tier, measures, ranked
):
    plain, folder, programme = declared
    table = pd.read_csv(folder / "Declared_Designs.csv", dtype={"design_id": str})
    options = pd.read_csv(plain / "Design_Options.csv", dtype={"design_id": str})
    assert hole in set(table.design_id), table.design_id.tolist()
    at = int(table.index[table.design_id == hole][0])
    row = table.iloc[at]
    # Scored, and listed with the best searched design of its ground right after it.
    assert (row["region_id"], row["status"]) == (region, EVALUATED)
    best = table.iloc[at + 1]
    assert (row["tier"], best["status"], best["compared_with"], best["tier"]) == (
        tier,
        BEST,
        hole,
        tier,
    )
    design = str(programme.loc[proposed, "design_id"])
    mine = options[options.region_id == region].reset_index(drop=True)
    searched = mine.set_index("design_id").loc[design]
    # Scored by the code that scored the searched design on its path, with the measures of the
    # ground's tier, and ranked among the ground's designs where that design is listed.
    for column in (*SCORES, *measures):
        both = (row[column], searched[column])
        assert both[0] == both[1] or pd.isna(list(both)).all(), (column, both)
    for column in ranked:
        assert row[column] == pytest.approx(searched[column]), column
    rank = 1 + int(mine.index[mine.design_id == design][0])
    assert (row["rank_in_region"], row["designs_in_region"]) == (rank, len(mine))
    assert row["best_design_id"] == best["design_id"] == mine.design_id.iloc[0]
    named = dict(zip(programme.design_id.astype(str), programme.index, strict=True))
    assert str(best["drill_hole_id"]) == named.get(best["design_id"], "nan")
    assert row["deviated_hit_fraction"] >= 0.0
    logs = pd.read_csv(folder / "Declared_Predicted_Logs.csv")
    assert hole in set(logs.drill_hole_id)
    notes = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))["notes"]
    note = next(n for n in notes if n.startswith("Declared holes (designs.declared)"))
    assert f"{hole} on {region} ({tier}) ranks {rank} of {len(mine) + 1}" in note


def test_a_hole_declared_at_a_ground_the_run_does_not_make_is_not_scored(declared):
    _, folder, _ = declared
    table = pd.read_csv(folder / "Declared_Designs.csv", dtype={"design_id": str})
    assert table.design_id.tolist()[0::2] == ["SK-01", "SK-02", "SK-03"]
    assert table.status.tolist() == [EVALUATED, BEST, EVALUATED, BEST, UNKNOWN_REGION]
    logs = pd.read_csv(folder / "Declared_Predicted_Logs.csv")
    assert "SK-03" not in set(logs.drill_hole_id)
    notes = json.loads((folder / "Designs_Summary.json").read_text(encoding="utf-8"))["notes"]
    note = next(n for n in notes if n.startswith("Declared holes (designs.declared)"))
    assert f"SK-03 on DB09: {UNKNOWN_REGION}" in note


def test_declaring_holes_changes_nothing_the_tiers_write(declared):
    plain, folder, _ = declared
    written = {path.name for path in plain.iterdir()}
    assert {path.name for path in folder.iterdir()} - written == {
        "Declared_Designs.csv",
        "Declared_Predicted_Logs.csv",
    }
    for name in sorted(written - {"Designs_Summary.json"}):
        assert (folder / name).read_bytes() == (plain / name).read_bytes(), name
    assert _summary(folder) == _summary(plain)


def test_declaring_holes_changes_no_programme_option_or_value(tmp_path, monkeypatch):
    model = _typed_model()
    link, _ = _valued(monkeypatch)
    _, designs, _, _ = _planned(tmp_path, monkeypatch, model, "plain", link)
    first = designs["programme"].iloc[0]
    holes = [
        _on(first, "SK-01", str(first["region_id"])),
        _on(first, "SK-02", "NM07"),
    ]
    _planned(tmp_path, monkeypatch, model, "declared", link, declared=holes)
    plain, folder = (tmp_path / name / "06_designs" for name in ("plain", "declared"))
    # The programme, the options, their forecasts, the plans and the values are the run's as
    # without the declared holes.
    for name in sorted(path.name for path in plain.iterdir()):
        if name in ("Designs_Summary.json", "Design_Values.csv"):
            continue
        assert (folder / name).read_bytes() == (plain / name).read_bytes(), name
    values = pd.read_csv(folder / "Design_Values.csv", dtype={"design_id": str})
    pd.testing.assert_frame_equal(
        values[values.candidate != "declared"].reset_index(drop=True),
        pd.read_csv(plain / "Design_Values.csv", dtype={"design_id": str}),
    )
    summary, before = _summary(folder), _summary(plain)
    assert summary["economics"]["values"]["designs"] == before["economics"]["values"]["designs"] + 1
    summary["economics"]["values"] = before["economics"]["values"]
    assert summary == before
    # The hole declared on the first programme hole's path is valued as that hole is; the one at
    # a ground the run does not make is not scored.
    declared = values[values.candidate == "declared"].set_index("design_id")
    valued = values.set_index("design_id").loc[str(first["design_id"])]
    assert list(declared.index) == ["SK-01"]
    assert declared.loc["SK-01", "value_of_information_usd"] == valued["value_of_information_usd"]
    table = pd.read_csv(folder / "Declared_Designs.csv", dtype={"design_id": str})
    assert table.status.tolist() == [EVALUATED, BEST, UNKNOWN_REGION]
    assert table.tier.iloc[0] == TARGET and table.rank_in_region.iloc[0] == 1


def test_the_note_says_what_a_declared_hole_breaks_that_every_searched_design_meets():
    """A declared hole is ranked among its ground's designs by the tier's measures alone, so one
    no rig can drill may rank first: the run's note says so beside its rank (Altan Jim's
    sketched AJ-SK01 of 8 December 2026: -50 degrees, flatter than the rigs' -60, on a collar of
    17.2 degrees against a 15 degree limit)."""

    import numpy as np

    from mining_pipeline.engine.workflows.drill_declared import DrillRegion, _note

    ground = DrillRegion(
        {"region_id": "DB03"}, DEPOSIT_BODY, np.ones(1, bool), lambda t: t, (), pd.DataFrame(),
        holes={"DB03-0043": "AJDH-DB03"},
    )  # fmt: skip
    row = {
        "design_id": "AJ-SK01", "region_id": "DB03", "status": EVALUATED, "rig": "",
        "dip_deg": -50.0, "planned_depth_m": 150.0, "inside_boundary": np.True_,
        "terrain_slope_deg": 17.25, "rank_in_region": 1, "designs_in_region": 60,
        "best_design_id": "DB03-0043",
    }  # fmt: skip
    note = _note([row], {"DB03": ground}, 15.0)
    assert note.endswith(
        "AJ-SK01 on DB03 (deposit body) ranks 1 of 61 (unlike the searched designs: no declared "
        "rig drills it at -50 degrees and 150 m; its collar slope of 17.2 degrees is above the 15 "
        "degree limit), beside the best searched design DB03-0043 (AJDH-DB03)."
    )
    drillable = row | {"rig": "C1300", "terrain_slope_deg": 9.0}
    assert "unlike" not in _note([drillable], {"DB03": ground}, 15.0)
