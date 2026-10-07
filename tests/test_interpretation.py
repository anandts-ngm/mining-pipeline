"""The `interpret` layer: licence facts from config, and where a body or a pick is filed."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError
from shapely.geometry import box

from mining_pipeline.config import TargetReportsConfig
from mining_pipeline.engine.workflows import target_reports as tr


def _facts(**overrides) -> tr.AreaFacts:
    facts = tr.AreaFacts(
        areas=(("north", "North"), ("south", "South")),
        block_area={"B01": "north", "B02": "south"},
        line_area={"L1": "south"},
        coverage_area={"MAG-B01": "north", "MAG-B02": "south", "GROUND-B01": "south"},
    )
    return replace(facts, **overrides)


def test_the_config_refuses_an_area_it_never_declared():
    """A body filed under a slug with no report would vanish from every report."""

    with pytest.raises(ValidationError, match="block_area names areas not in"):
        TargetReportsConfig(areas=[("north", "North")], block_area={"B01": "east"})
    with pytest.raises(ValidationError, match="own_campaigns names areas not in"):
        TargetReportsConfig(
            areas=[("north", "North")],
            block_area={"B01": "north"},
            own_campaigns={"east": Path("trials/x")},
        )
    with pytest.raises(ValidationError, match="repeats a slug"):
        TargetReportsConfig(areas=[("north", "North"), ("north", "N2")], block_area={})


def test_own_campaigns_are_keyed_by_area_not_by_folder():
    """The folder is the value; a validator that checked values would reject every entry."""

    config = TargetReportsConfig(
        areas=[("north", "North")],
        block_area={"B01": "north"},
        own_campaigns={"north": Path("trials/phase11_magnetics/north/deliverables")},
    )
    assert config.own_campaigns["north"] == Path("trials/phase11_magnetics/north/deliverables")


def test_a_body_is_filed_by_the_block_in_its_target_id():
    facts = _facts()
    assert tr.body_area({"target_id": "B01-MVI-03"}, facts) == "north"
    assert tr.body_area({"target_id": "B02-SCALAR-01"}, facts) == "south"
    assert tr.body_area({"target_id": "B09-MVI-01"}, facts) is None
    assert tr.zone_area({"line_id": "L1"}, facts) == "south"
    assert tr.zone_area({"line_id": "L7"}, facts) is None


def test_a_pick_is_placed_where_it_sits_not_by_its_label():
    """The licence campaign labels every walked pick GROUND, and GROUND spans two areas."""

    facts = _facts()
    polygons = {
        "MAG-B01": box(0, 0, 100, 100),
        "GROUND-B01": box(200, 0, 300, 100),
        "UNKNOWN": box(0, 0, 1000, 1000),  # a block no area claims must not swallow picks
    }
    picks = [
        {"pick": "a", "easting_m": 50, "northing_m": 50, "block_id": "GROUND"},
        {"pick": "b", "easting_m": 250, "northing_m": 50, "block_id": "GROUND"},
        {"pick": "c", "easting_m": 900, "northing_m": 900, "block_id": "GROUND"},
    ]

    placed = tr.place_picks(picks, polygons, facts)

    assert [p["pick"] for p in placed["north"]] == ["a"]
    assert [p["pick"] for p in placed["south"]] == ["b"]
    assert sum(len(rows) for rows in placed.values()) == 2, "c sits in no area's block"


def test_a_pick_covered_by_two_areas_is_filed_once():
    """Counting it twice is the fault the body assignment already had to fix."""

    facts = _facts()
    polygons = {"MAG-B01": box(0, 0, 100, 100), "MAG-B02": box(0, 0, 100, 100)}
    placed = tr.place_picks([{"easting_m": 50, "northing_m": 50}], polygons, facts)

    assert sum(len(rows) for rows in placed.values()) == 1


def test_the_summary_names_the_missing_second_method():
    lines = tr.summary_lines(
        [
            {
                "target_id": "B01-MVI-01",
                "volume_m3": 2.0e6,
                "depth_to_bottom_m": 240.0,
                "fit_status": "MVI FIT_TARGET_REACHED",
                "doi_state": "not_estimated",
                "decision_use": "eligible",
                "decision_basis": "The MVI fit reached its target; vector depth resolution is unassessed.",
            }
        ],
        [],
        [],
        scope="North",
    )
    assert lines[0].startswith("North: 1 interpreted 3-D body(ies), 0 IP chargeable zone(s)")
    assert "Largest body B01-MVI-01 at 2.00 Mm3; deepest interpreted base 240 m" in lines[1]
    assert "coverage is unrecorded" in lines[2]
    assert "do not establish absence of a field survey" in lines[2]


def test_licence_view_resolves_area_paths_against_that_areas_own_raw_root(tmp_path):
    """The section says where a package sits inside the archive, not where the archive is."""

    from mining_pipeline.engine.workflows import licence

    raw = tmp_path / "raw"
    (raw / "05_Geophysics" / "02_IP").mkdir(parents=True)
    geochem = tmp_path / "current"
    geochem.mkdir()
    absolute = tmp_path / "elsewhere"
    absolute.mkdir()
    interpretation = tmp_path / "interpretation"
    (interpretation / "target_reports").mkdir(parents=True)

    plan = licence.plan_licence_view(
        areas={
            "sant": (
                "Sant",
                raw,
                geochem,
                None,
                Path("05_Geophysics/02_IP"),
                {"previous": absolute, "missing": Path("07_Previous_Exploration")},
                ["one gap"],
            ),
            "zuun": ("Zuun", None, None, None, None, {}, []),
        },
        own_campaigns={"sant": tmp_path / "sant_campaign"},
        licence_magnetics=None,
        interpretation_root=interpretation,
        interpretation_products=[("reports", "target_reports"), ("stack", "evidence_stack")],
    )

    sant, zuun = plan.areas
    assert sant.delivered_geophysics == raw / "05_Geophysics" / "02_IP"
    assert dict(sant.supporting) == {
        "previous": absolute,  # absolute paths are taken as they are
        "missing": raw / "07_Previous_Exploration",
    }
    # Declared but absent folders are named, not silently skipped by the writer later.
    assert dict(sant.missing()) == {
        "magnetics": tmp_path / "sant_campaign",
        "missing": raw / "07_Previous_Exploration",
    }
    assert zuun.geochemistry is None and zuun.missing() == ()
    assert plan.interpretation == (("reports", interpretation / "target_reports"),)
    assert plan.skipped_interpretation == (("stack", interpretation / "evidence_stack"),)
    assert sant.contribution().gaps == ("one gap",)


def test_a_walked_block_gets_its_own_target_prefix():
    from mining_pipeline.core.interpretation.target_table import block_prefix

    assert block_prefix("MAG_B02") == "B02"
    assert block_prefix("block_MAG_B01") == "B01"
    assert block_prefix("GROUND_B02") == "G02"
    assert block_prefix("block_GROUND_B01") == "G01"

    facts = _facts(block_area={"B01": "north", "G01": "south"})
    assert tr.body_area({"target_id": "G01-MVI-02"}, facts) == "south"
    assert tr.body_area({"target_id": "B01-MVI-02"}, facts) == "north"
