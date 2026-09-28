"""IP traverses cross mapped geological strike when enough traces agree on one."""

from __future__ import annotations

import json
import math

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.ip.consolidation import consolidated_lines
from mining_pipeline.core.ip.planning import (
    PlanSettings,
    axial_difference,
    design_lines,
    line_bearing,
    structural_trend,
)
from mining_pipeline.engine.workflows.ip_plan import execute

CENTRE = (450000.0, 5100000.0)


def frame(rows):
    return gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=32646)  # ty: ignore[no-matching-overload]


def traces(azimuths, centre=CENTRE, length=200.0, spacing=60.0):
    rows = []
    for i, azimuth in enumerate(azimuths):
        x = centre[0] + (i - len(azimuths) / 2) * spacing
        dx = math.sin(math.radians(azimuth)) * length / 2
        dy = math.cos(math.radians(azimuth)) * length / 2
        rows.append({"geometry": LineString([(x - dx, centre[1] - dy), (x + dx, centre[1] + dy)])})
    return frame(rows)


def trend_of(azimuths, **overrides):
    parameters = {"search_radius_m": 750.0, "minimum_consistency": 0.4}
    parameters.update(overrides)
    return structural_trend(Point(CENTRE).buffer(150), traces(azimuths), **parameters)


def test_axial_mean_of_near_north_traces_is_north_not_east():
    result = trend_of([10, 170] * 3)
    assert result.trend_deg is not None
    assert axial_difference(result.trend_deg, 0.0) < 1e-6
    assert result.consistency == pytest.approx(math.cos(math.radians(20)))
    assert (result.traces, result.segments) == (6, 6)
    assert result.support_m == pytest.approx(1200.0)
    assert result.basis.startswith("perpendicular to mapped geological strike")
    assert "1.2 km of traces within 750 m" in result.basis


def test_vertex_density_does_not_change_the_strike():
    dense = traces([30] * 6)
    dense.geometry = [
        LineString(line.interpolate(np.linspace(0, 1, 40), normalized=True))
        for line in dense.geometry
    ]
    sparse_result = trend_of([30] * 6)
    dense_result = structural_trend(
        Point(CENTRE).buffer(150), dense, search_radius_m=750.0, minimum_consistency=0.4
    )
    assert dense_result.segments > sparse_result.segments
    assert dense_result.support_m == pytest.approx(sparse_result.support_m)
    assert dense_result.trend_deg == pytest.approx(sparse_result.trend_deg)
    assert dense_result.consistency == pytest.approx(sparse_result.consistency)


@pytest.mark.parametrize(
    ("azimuths", "reason"),
    [([0, 90] * 3, "disagree"), ([45, 45], "0.4 km of traces within 750 m, below the 1.0 km")],
)
def test_disagreeing_or_sparse_traces_leave_strike_unassigned(azimuths, reason):
    result = trend_of(azimuths)
    assert result.trend_deg is None
    assert result.basis.startswith("mapped strike not used")
    assert reason in result.basis


def test_one_long_consistent_fault_is_enough_support_and_the_trace_floor_still_applies():
    offset = 300.0
    fault = frame(
        [
            {
                "geometry": LineString(
                    [
                        (CENTRE[0] - 985.0, CENTRE[1] + offset + 174.0),
                        (CENTRE[0] + 985.0, CENTRE[1] + offset - 174.0),
                    ]
                )
            }
        ]
    )
    result = structural_trend(
        Point(CENTRE).buffer(150), fault, search_radius_m=750.0, minimum_consistency=0.4
    )
    bearing = line_bearing(fault.geometry.iloc[0])
    assert result.trend_deg == pytest.approx(bearing)
    assert (result.traces, result.segments) == (1, 1)
    assert 1000 < result.support_m < 2000
    floored = structural_trend(
        Point(CENTRE).buffer(150),
        fault,
        search_radius_m=750.0,
        minimum_consistency=0.4,
        minimum_traces=2,
    )
    assert floored.trend_deg is None
    assert "fewer than the 2 required" in floored.basis


def test_traces_beyond_the_search_radius_do_not_count():
    far = traces([45] * 6, centre=(CENTRE[0] + 5000, CENTRE[1]))
    result = structural_trend(
        Point(CENTRE).buffer(150),
        far,
        search_radius_m=750.0,
        minimum_traces=1,
        minimum_consistency=0.0,
    )
    assert result.trend_deg is None and result.traces == 0


def test_design_lines_cross_mapped_strike_and_state_why():
    basis = "perpendicular to mapped geological strike 60 deg (6 traces)"
    targets = frame(
        [
            {
                "target_id": "T1",
                "priority": 1,
                "trend_deg": 60.0,
                "trend_basis": basis,
                "geometry": box(449800, 5099950, 450200, 5100050),
            }
        ]
    )
    lines, _ = design_lines(targets, box(448000, 5098000, 452000, 5102000))
    traverses = lines[lines.role == "TRAVERSE"]
    assert len(traverses) and np.allclose(traverses.grid_azimuth_deg, 150.0)
    assert set(traverses.orientation_basis) == {basis}
    assert np.allclose(lines.loc[lines.role == "CROSS_LINE", "grid_azimuth_deg"] % 180, 60.0)


def test_unused_mapped_strike_is_reported_with_the_long_axis_fallback():
    note = "mapped strike not used: 2 traces within 750 m, fewer than the 5 required"
    targets = frame(
        [
            {
                "target_id": "T1",
                "priority": 1,
                "trend_deg": np.nan,
                "trend_basis": note,
                "geometry": box(449800, 5099950, 450200, 5100050),
            }
        ]
    )
    lines, _ = design_lines(targets, box(448000, 5098000, 452000, 5102000))
    traverses = lines[lines.role == "TRAVERSE"]
    assert set(traverses.orientation_basis) == {f"perpendicular to target long axis; {note}"}
    assert np.allclose(traverses.grid_azimuth_deg, 0.0)


def test_consolidation_prefers_the_strike_normal_line_and_is_unchanged_without_trends():
    licence = box(497000, 5097000, 503000, 5103000)
    base = frame(
        [{"target_id": "A", "priority": 1, "geometry": Point(500000, 5100000).buffer(150)}]
    )
    before, before_coverage = consolidated_lines(base, licence, PlanSettings())
    unmapped, unmapped_coverage = consolidated_lines(
        base.assign(trend_deg=np.nan), licence, PlanSettings()
    )
    pd.testing.assert_frame_equal(
        before.drop(columns="geometry"), unmapped.drop(columns="geometry")
    )
    assert before.geometry.geom_equals(unmapped.geometry).all()
    pd.testing.assert_frame_equal(before_coverage, unmapped_coverage)
    assert "strike_compatible_fraction" not in unmapped

    mapped, _ = consolidated_lines(base.assign(trend_deg=45.0), licence, PlanSettings())
    assert axial_difference(line_bearing(before.geometry.iloc[0]), 135.0) > 30
    assert axial_difference(line_bearing(mapped.geometry.iloc[0]), 135.0) < 1e-6
    assert mapped.orientation_basis.iloc[0].startswith("perpendicular to mapped geological strike")
    assert mapped.strike_compatible_fraction.iloc[0] == 1
    assert mapped.mapped_strike_components.iloc[0] == 1


def _delivery_inputs(tmp_path):
    package = tmp_path / "evidence.gpkg"
    frame([{"geometry": box(448000, 5098000, 454000, 5104000)}]).to_file(package, layer="boundary")
    frame([{"target_id": "old", "geometry": box(449000, 5099000, 451000, 5101000)}]).to_file(
        package, layer="targets"
    )
    frame(
        [
            {
                "sample_id": f"S{i}",
                "sample_type": "RockChip",
                "anomalous_count": 1,
                "Cu_anomalous": True,
                "Cu_ppm": 1000,
                "Au_ppm": 0.1,
                "geometry": Point(x, y),
            }
            for i, (x, y) in enumerate([(450000, 5100000), (453000, 5102000)])
        ]
    ).to_file(package, layer="samples")
    mapped = pd.concat(
        [traces([60] * 6, centre=(450000, 5100000)), traces([60] * 6, centre=(453000, 5102000))],
        ignore_index=True,
    )
    frame(mapped.to_dict("records")).to_file(package, layer="traces")
    return {
        "project": "Synthetic",
        "epsg": 32646,
        "boundary": {"path": "{input}/evidence.gpkg"},
        "targets": [{"path": "{input}/evidence.gpkg", "layer": "targets", "id_prefix": "OLD"}],
        "samples": {"path": "{input}/evidence.gpkg", "layer": "samples"},
        "metal_elements": ["Cu"],
        "rock_sample_types": ["RockChip"],
        "focus_to_support_distance_m": 150,
    }


def _run(tmp_path, spec, name):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(spec))
    output = tmp_path / name
    result = execute(path, output, input_root=tmp_path, work_root=tmp_path, render=False)
    return result, output


def test_plan_rejects_anomaly_picks_from_a_different_campaign(tmp_path):
    spec = _delivery_inputs(tmp_path)
    frame([{"geometry": Point(CENTRE)}]).to_file(tmp_path / "old.gpkg", layer="picks")
    spec["magnetic"] = {
        "path": "{input}/old.gpkg",
        "layer": "picks",
        "campaign_manifest": "{input}/campaign.json",
    }
    (tmp_path / "campaign.json").write_text(json.dumps({"outputs": ["current.gpkg"]}))
    with pytest.raises(ValueError, match="magnetic.*campaign"):
        _run(tmp_path, spec, "stale")


def test_plan_records_one_campaign_for_picks_and_rejects_an_unrelated_tilt_source(tmp_path):
    spec = _delivery_inputs(tmp_path)
    frame([{"geometry": Point(CENTRE)}]).to_file(tmp_path / "current.gpkg", layer="picks")
    spec["magnetic"] = {
        "path": "{input}/current.gpkg",
        "layer": "picks",
        "campaign_manifest": "{input}/campaign.json",
    }
    (tmp_path / "campaign.json").write_text(
        json.dumps({"run_id": "current", "outputs": ["current.gpkg", "current.tif"]})
    )
    result, _ = _run(tmp_path, spec, "matching")
    assert result["magnetic_campaign"]["run_id"] == "current"
    spec["planning_evidence"] = {"magnetic_grid": "{input}/old.tif"}
    with pytest.raises(ValueError, match="magnetic tilt source.*campaign"):
        _run(tmp_path, spec, "stale_grid")


def test_plan_orients_every_supported_target_across_mapped_strike(tmp_path):
    spec = _delivery_inputs(tmp_path)
    plain, plain_output = _run(tmp_path, spec, "plain")
    assert "structural_trend" not in plain
    assert "trend_basis" not in pd.read_csv(plain_output / "IP_Target_Assessment.csv")

    spec["structural_trend"] = {
        "sources": [
            {"path": "{input}/evidence.gpkg", "layer": "traces", "description": "synthetic"}
        ],
        "search_radius_m": 750.0,
        "minimum_consistency": 0.4,
    }
    result, output = _run(tmp_path, spec, "mapped")
    assessed = pd.read_csv(output / "IP_Target_Assessment.csv").set_index("target_id")
    selected = assessed[assessed.selected]
    assert set(selected.index) == {"OLD-01", "ASSAY-01"}
    assert np.allclose(selected.trend_deg, 60.0)
    assert selected.trend_basis.str.startswith("perpendicular to mapped geological strike").all()
    assert (selected.trend_traces == 6).all() and (selected.trend_segments == 6).all()
    assert np.allclose(selected.trend_support_m, 1200.0)
    lines = pd.read_csv(output / "IP_Lines.csv")
    assert np.allclose(lines.loc[lines.role == "TRAVERSE", "grid_azimuth_deg"], 150.0)
    summary = result["structural_trend"]
    assert summary["targets_with_mapped_trend"] == summary["targets_selected"] == 2
    assert summary["sources"][0]["features"] == 12
    assert summary["parameters"]["strike_tolerance_deg"] == 30.0
    assert summary["parameters"]["minimum_support_length_m"] == 1000.0
    assert summary["parameters"]["minimum_traces"] == 1
    assert any(item["role"] == "structural trace" for item in result["sources"])
    assert json.loads((output / "IP_Plan.json").read_text())["structural_trend"] == summary


def test_targets_carry_the_mapped_unit_they_mostly_sit_in_and_every_unit_they_touch(tmp_path):
    spec = _delivery_inputs(tmp_path)
    frame(
        [
            {
                "code": "D2br",
                "rocks": "trachyandesite",
                "geometry": box(448000, 5098000, 450100, 5104000),
            },
            {
                "code": "gP1b",
                "rocks": "granodiorite",
                "geometry": box(450100, 5098000, 454000, 5104000),
            },
        ]
    ).to_file(tmp_path / "evidence.gpkg", layer="units")
    spec["geological_units"] = {
        "path": "{input}/evidence.gpkg",
        "layer": "units",
        "columns": ["code", "rocks"],
        "description": "synthetic 1:500k",
    }
    result, output = _run(tmp_path, spec, "geology")
    assessed = pd.read_csv(output / "IP_Target_Assessment.csv").set_index("target_id")
    first, second = assessed.loc["OLD-01"], assessed.loc["ASSAY-01"]
    assert (first.geology_code, first.geology_rocks) == ("D2br", "trachyandesite")
    assert first.geology_units_touched == "D2br;gP1b"
    assert 0.5 < first.geology_cover_fraction < 1
    assert second.geology_code == "gP1b" and second.geology_cover_fraction == pytest.approx(1.0)
    summary = result["geological_units"]
    assert summary["targets_with_unit"] == summary["targets_selected"] == 2
    assert any(item["role"] == "geological unit map" for item in result["sources"])
    spec["geological_units"]["columns"] = ["missing"]
    with pytest.raises(ValueError, match="geological_units"):
        _run(tmp_path, spec, "bad_geology")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("search_radius_m", 0),
        ("minimum_traces", 0),
        ("minimum_consistency", 1.5),
        ("strike_tolerance_deg", 120),
        ("minimum_support_length_m", -1),
    ],
)
def test_invalid_structural_trend_settings_fail_before_planning(tmp_path, key, value):
    spec = _delivery_inputs(tmp_path)
    spec["structural_trend"] = {
        "sources": [{"path": "{input}/evidence.gpkg", "layer": "traces"}],
        key: value,
    }
    with pytest.raises(ValueError, match=key):
        _run(tmp_path, spec, "invalid")
