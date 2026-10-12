"""The diagnostic mode's inversion-readiness rows are read from the survey, not written in."""

from __future__ import annotations

import json

import geopandas as gpd
import pyogrio

from mining_pipeline.core.magnetics import processing
from mining_pipeline.engine.workflows.magnetics import run_magnetic_trial
from tests.helpers.magnetic_diagnostic import diagnostic_trial as diagnostic_trial


def _readiness(result) -> dict[str, dict]:
    manifest = json.loads(result.manifest.read_text(encoding="utf8"))
    return {row["requirement"]: row for row in manifest["readiness"]}


def test_readiness_rows_describe_this_survey_and_nothing_else(diagnostic_trial):  # noqa: F811
    result, _sources, _boundary = diagnostic_trial
    rows = _readiness(result)
    text = " ".join(f"{row['status']} {row['required_action']}" for row in rows.values())
    assert "199 m" not in text and "three missing 50 m lines" not in text
    assert rows["same_day_base_station"]["status"] == "NOT_SUPPLIED"
    assert rows["heading_compensation_calibration"]["status"] == "NOT_SUPPLIED"
    assert rows["sensor_position_and_lag"]["status"] == "NOT_ASSESSED"
    assert rows["terrain_surface"]["status"] == "NOT_SUPPLIED"
    assert rows["orthogonal_tie_lines"]["status"] == "NOT_DETECTED"
    assert "0 crossover" in rows["orthogonal_tie_lines"]["required_action"]
    layers = set(pyogrio.list_layers(result.geopackage)[:, 0])
    coverage = rows["continuous_lateral_coverage"]
    if "coverage_gaps" in layers:
        gaps = gpd.read_file(result.geopackage, layer="coverage_gaps")
        assert coverage["status"] == "GAPS_RECORDED"
        for gap_type, area in gaps.groupby("gap_type")["area_m2"].sum().items():
            assert gap_type in coverage["required_action"]
            assert f"{area:,.0f} m2" in coverage["required_action"]
    else:
        assert coverage["status"] == "NO_GAP_RECORDED"
    for requirement in (
        "petrophysical_susceptibility",
        "remanence_constraints",
        "geological_voxel_model",
    ):
        assert rows[requirement]["status"] == "NOT_ASSESSED"


def test_a_base_record_beside_the_survey_is_reported_as_supplied_but_not_applied(
    diagnostic_trial,  # noqa: F811
):
    baseline, sources, boundary = diagnostic_trial
    base = sources[0].parents[1] / "base" / "base_station.txt"
    base.parent.mkdir()
    base.write_text("/time nT sq\n120000.0 59000.10 99\n120001.0 59000.20 99\n", encoding="utf8")
    parameters = json.loads(baseline.manifest.read_text(encoding="utf8"))["parameters"]
    result = run_magnetic_trial(
        source_root=sources[0].parents[1],
        output_dir=baseline.output_dir.parent / "with-base",
        project_name="Diagnostic synthetic survey",
        data_prefix="Diagnostic",
        target_epsg=32649,
        boundary=boundary,
        dem_path=None,
        run_id="synthetic-with-base",
        converter_path=baseline.output_dir.parent / "converter.exe",
        export_cache=baseline.output_dir.parent / "exports",
        settings=processing.MagneticTrialSettings(**parameters),
    )
    row = _readiness(result)["same_day_base_station"]
    assert row["status"] == "SUPPLIED_NOT_APPLIED"
    assert "base_station.txt" in row["required_action"]
    assert result.production_observation_count == baseline.production_observation_count
