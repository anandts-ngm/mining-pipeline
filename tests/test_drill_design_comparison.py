from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.design_comparison import Design, evaluate_designs
from mining_pipeline.core.drilling.evidence import Volume


def slab():
    import pyvista as pv

    mesh = pv.ImageData(
        dimensions=(2, 2, 4), spacing=(100, 100, 100), origin=(0, 0, -300)
    ).cast_to_unstructured_grid()
    mesh["chargeability_mv_v"] = np.array([3.0, 2.0, 1.0])
    return Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.array([True, False, True]),
        10.0,
        True,
        Path("slab.vtu"),
    )


def evaluate(design):
    return evaluate_designs(
        [design],
        [slab()],
        terrain=lambda e, n: np.zeros(np.asarray(e).shape),
        boundary=box(0, 0, 100, 100),
        rigs=[Rig("rig", {"HQ": 800}, 900)],
        settings=Settings(),
    )


def test_low_response_hypothesis_retains_support_gaps_and_unknown_depth():
    row, models, profiles = evaluate(
        Design(
            "C",
            50,
            50,
            0,
            -90,
            400,
            "Low IP geological test",
            "geological interpretation",
            target_from_m=200,
        )
    )
    assert row.iloc[0].geometry_status == "FEASIBLE_DESIGN"
    m = models.iloc[0]
    assert m.supported_m == 200
    assert m.unsupported_m == 200
    assert m.outside_mesh_m == 100
    assert m.supported_high_m == 0
    assert m.target_supported_m == 100
    assert m.target_unsupported_m == 100
    assert m.target_supported_mean == 3
    profile = profiles["C"]
    assert profile.loc[profile.downhole_m > 300, "IP_value"].isna().all()
    assert not profile.loc[profile.downhole_m.between(100, 200), "IP_supported"].any()


def test_partial_step_and_target_edges_conserve_actual_metres():
    _, models, profiles = evaluate(
        Design("short", 50, 50, 0, -90, 102.3, "Contact test", "map", target_from_m=97.7)
    )
    m = models.iloc[0]
    assert m.supported_m == 100
    assert m.unsupported_m == pytest.approx(2.3)
    assert m.target_supported_m == pytest.approx(2.3)
    assert m.target_unsupported_m == pytest.approx(2.3)
    assert (profiles["short"].to_m - profiles["short"].from_m).sum() == pytest.approx(102.3)


def test_azimuth_dip_and_boundary_use_the_actual_straight_trajectory():
    rows, _, _ = evaluate(Design("east", 50, 50, 90, -60, 200, "Cross strike", "map"))
    row = rows.iloc[0]
    assert row.end_easting == pytest.approx(150)
    assert row.end_northing == pytest.approx(50)
    assert row.vertical_drop_m == pytest.approx(100 * np.sqrt(3))
    assert not row.within_boundary
    assert row.geometry_status == "CONSTRAINT_FAILURE"


@pytest.mark.parametrize(
    "changes",
    [
        {"length_m": -1},
        {"dip_deg": 60},
        {"azimuth_deg": 360},
        {"easting": float("nan")},
        {"design_id": "../bad"},
        {"target_from_m": 500},
        {"source": ""},
    ],
)
def test_invalid_designs_are_rejected(changes):
    record = {
        "design_id": "D",
        "easting": 50,
        "northing": 50,
        "azimuth_deg": 0,
        "dip_deg": -90,
        "length_m": 400,
        "hypothesis": "test",
        "source": "map",
    }
    with pytest.raises(ValueError):
        Design(**(record | changes))


def test_duplicate_identifiers_are_rejected():
    d = Design("D", 50, 50, 0, -90, 400, "test", "map")
    with pytest.raises(ValueError, match="unique"):
        evaluate_designs([d, d], [], terrain=None, boundary=None, rigs=[], settings=Settings())


def test_steep_pad_is_not_declared_feasible_even_when_hole_is_underground():
    rows, _, _ = evaluate_designs(
        [Design("steep", 50, 50, 0, -90, 100, "test", "map")],
        [slab()],
        terrain=lambda e, n: np.asarray(e) - 50,
        boundary=box(0, 0, 100, 100),
        rigs=[Rig("rig", {"HQ": 800}, 900)],
        settings=Settings(),
    )
    assert rows.iloc[0].terrain_slope_deg == pytest.approx(45)
    assert rows.iloc[0].below_terrain
    assert rows.iloc[0].geometry_status == "CONSTRAINT_FAILURE"


def test_comparison_delivery_preserves_3d_trajectory_and_unknown_response(tmp_path):
    import geopandas as gpd
    import pandas as pd
    from pypdf import PdfReader

    from mining_pipeline.products.drill_comparison import write_comparison
    from mining_pipeline.products.scientific_report import write_run_report

    rows, models, profiles = evaluate(
        Design(
            "C",
            50,
            50,
            0,
            -90,
            400,
            "Low IP core hypothesis",
            "mapped interpretation",
            target_from_m=300,
        )
    )
    metadata = {
        "project": "Synthetic comparison",
        "epsg": 32649,
        "settings": {"core_size": "HQ"},
        "coordinate_convention": "Grid azimuth; negative dip; downhole metres",
        "model_thresholds": [],
    }
    write_comparison(tmp_path, rows, models, profiles, metadata=metadata, budgets_m=[300, 600])
    traces = gpd.read_file(tmp_path / "Drill_Design_Comparison.gpkg", layer="comparison_trace")
    assert traces.crs.to_epsg() == 32649
    np.testing.assert_allclose(
        np.asarray(traces.geometry.iloc[0].coords)[-1], [50, 50, -400], atol=1e-9
    )
    result = pd.read_csv(tmp_path / "Drill_Design_Model_Support.csv")
    assert pd.isna(result.iloc[0].target_supported_mean)
    assert result.iloc[0].target_unsupported_m == 100
    budget = pd.read_csv(tmp_path / "Drill_Programme_Budget_Comparison.csv")
    assert not budget.iloc[0]["within_300m_budget"]
    assert budget.iloc[0]["within_600m_budget"]
    report = write_run_report(
        tmp_path / "report.pdf",
        project_name="Design comparison",
        run_id="comparison",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[{"designs": rows.to_dict("records"), "support": result.to_dict("records")}],
    )
    text = " ".join(p.extract_text() for p in PdfReader(report).pages)
    assert "Low IP core hypothesis" in text
    assert "target_supported_mean" in text and "non-finite; unresolved" in text
    assert not (tmp_path / "Drill_Design_Comparison.pdf").exists()


@pytest.mark.parametrize("committed_ids", [[], ["old"], ["outside_this_scene"]])
def test_comparison_scene_preserves_model_and_history_and_covers_deep_toe(
    monkeypatch, committed_ids
):
    from mining_pipeline.products import drill_comparison

    rows, _, _ = evaluate(Design("east", 50, 50, 90, -60, 200, "Cross strike", "map"))
    original = {
        "bounds": {"emin": 0, "emax": 100, "nmin": 0, "nmax": 100, "zmin": -100, "zmax": 20},
        "bodies": [{"name": "native contour", "vertices": "original"}],
        "drillholes": [
            {"id": "historic", "kind": "historical"},
            {
                "id": "old",
                "kind": "proposed",
                "e": 75,
                "depth_m": 150,
                "logs": [{"photo": "Core/photos/01.jpg"}],
            },
        ],
    }
    monkeypatch.setattr(drill_comparison.scene_browser, "render_scene_html", lambda scene: scene)
    result = drill_comparison.render_comparison_scene(
        original,
        rows,
        {
            "project": "Test",
            "settings": {"core_size": "HQ"},
            "committed_hole_ids": committed_ids,
        },
    )
    assert result["bounds"]["emax"] == pytest.approx(150)
    assert result["bounds"]["zmin"] == pytest.approx(-100 * np.sqrt(3))
    assert result["bodies"] == original["bodies"]
    retained_ids = ["old"] if "old" in committed_ids else []
    assert [h["id"] for h in result["drillholes"]] == ["historic", *retained_ids, "east"]
    if retained_ids:
        assert result["drillholes"][1] == original["drillholes"][1]
        result["drillholes"][1]["logs"][0]["photo"] = "changed"
        assert original["drillholes"][1]["logs"][0]["photo"] == "Core/photos/01.jpg"
    assert original["bounds"]["emax"] == 100
    assert original["drillholes"][-1]["id"] == "old"


def test_refresh_uses_updated_numerical_evidence_and_keeps_regional_context(tmp_path):
    import json

    from mining_pipeline.engine.workflows.drill_programme import planning_spec

    base = tmp_path / "delivery"
    base.mkdir()
    prior = {
        "terrain": str(tmp_path / "old" / "01_Terrain" / "dem.tif"),
        "settings": {},
        "geochemistry": [],
        "volumes": [{"path": "stale.vtu"}],
    }
    (base / "previous.json").write_text(json.dumps({"input_spec": prior}))
    (base / "pxrf.json").write_text("[]")
    options = {
        "previous_programme": "previous.json",
        "project": "Updated",
        "integrated_evidence": {},
        "trenching": {},
        "historical": {"collars": "collars.gpkg", "samples": "samples.csv"},
        "pxrf_specs": "pxrf.json",
        "volumes": [{"path": "current.vtu"}, {"path": "unchanged_regional.vtu"}],
        "ip_campaign_manifest": "seven_lines.json",
        "comparison_designs": [{"design_id": "C"}],
        "comparison_sources": ["rationale.docx"],
        "comparison_budgets_m": [600, 1300],
    }
    spec = planning_spec(base, options)
    assert spec["volumes"] == options["volumes"]
    assert spec["ip_campaign_manifest"] == "seven_lines.json"
    assert spec["terrain"] == str(base / "01_Terrain" / "dem.tif")
    assert spec["comparison_sources"] == ["rationale.docx"]
    assert json.loads((base / "previous.json").read_text())["input_spec"] == prior
    options["volumes"] = [{"path": str(tmp_path / "old" / "04_Magnetics" / "model.vtu")}]
    assert planning_spec(base, options)["volumes"][0]["path"] == str(
        base / "04_Magnetics" / "model.vtu"
    )


def test_deep_comparison_respects_core_and_doi_without_shallow_search_limit(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.drilling.evidence import read_volume

    mesh = pv.ImageData(
        dimensions=(2, 2, 6), spacing=(100, 100, 100), origin=(0, 0, -500)
    ).cast_to_unstructured_grid()
    mesh["chargeability_mv_v"] = np.array([5.0, 4.0, 3.0, 2.0, 1.0])
    mesh["in_core"] = np.array([False, True, True, True, True])
    mesh["doi_dc_index"] = np.array([0.0, 0.0, 0.9, 0.0, 0.0])
    mesh["doi_ip_index"] = np.zeros(5)
    path = tmp_path / "ip.vtu"
    mesh.save(path)
    spec = {
        "name": "IP",
        "family": "ip",
        "path": path,
        "quantity": "chargeability_mv_v",
        "doi_columns": ["doi_dc_index", "doi_ip_index"],
    }

    def terrain(e, n):
        return np.zeros(np.asarray(e).shape)

    shallow = read_volume(spec, terrain=terrain, settings=Settings(maximum_target_depth_m=300))
    deep = read_volume(spec, terrain=terrain, settings=Settings(maximum_target_depth_m=600))
    locations = [[50, 50, -350], [50, 50, -450], [50, 50, -250]]
    assert shallow.sample(locations)[1].tolist() == [False, False, False]
    assert deep.sample(locations)[1].tolist() == [True, False, False]


def test_support_failure_reasons_are_separate_and_do_not_turn_values_into_zero():
    v = slab()
    v.support_masks = {
        "near_ip_line": np.array([True, False, True]),
        "within_model_core": np.ones(3, dtype=bool),
    }
    rows, models, profiles = evaluate_designs(
        [Design("D", 50, 50, 0, -90, 400, "test", "map")],
        [v],
        terrain=lambda e, n: np.zeros(np.asarray(e).shape),
        boundary=box(0, 0, 100, 100),
        rigs=[Rig("rig", {"HQ": 800}, 900)],
        settings=Settings(),
    )
    assert models.iloc[0].failed_near_ip_line_m == 100
    assert models.iloc[0].failed_within_model_core_m == 0
    assert models.iloc[0].outside_mesh_m == 100
    rejected = profiles["D"].loc[profiles["D"].downhole_m.between(100, 200)]
    assert (rejected.IP_value == 2).all()
    assert not rejected.IP_near_ip_line.any()
