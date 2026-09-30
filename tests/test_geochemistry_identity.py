"""Acquisition identity and reportable assay selection must not depend on values."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import (
    assay_lab,
    orientation_geochem,
    pxrf,
    qc_controls,
    soil_grid,
)


def _export(source, *, number=1, sample="ROCK-001", copper=10.0, time="2026-09-01 10:00"):
    key = f"{source}:1"
    readings = pd.DataFrame(
        [
            {
                "reading_key": key,
                "reading_index": 1,
                "source": source,
                "source_path": source,
                "instrument_serial": "S1",
                "reading_number": number,
                "measured_at": time,
                "sample_code": sample,
                "control_kind": "field",
                "coordinate_source": "none",
            }
        ]
    )
    results = pd.DataFrame(
        [
            {
                "reading_key": key,
                "element": element,
                "concentration_ppm": value,
                "error_1s_ppm": 1.0,
                "detection_limit_ppm": 3.0,
                "censored": False,
                "missing": False,
            }
            for element, value in (("Cu", copper), ("Zn", 20), ("Fe", 30), ("Mn", 40), ("As", 50))
        ]
    )
    return pxrf.VantaExport(Path(source), readings, results)


def _certificate(tmp_path):
    path = tmp_path / "UB999991.csv"
    path.write_text(
        '"UB999991 2 8"\nReceived 01-Sep-26,\nReported 02-Sep-26,\n'
        '"BATCH","Cu","Cu","Zn"\n"METHOD","ICP","AAS","ICP"\n'
        '"LDETECTION","0.5","0.001","0.5"\n'
        '"UDETECTION","10000","10","10000"\n"UNITS","PPM","%","PPM"\n'
        '"ROCK-001",100,0.02,10\n"ROCK-002",>10000,<0.001,20\n',
        encoding="utf-8",
    )
    return assay_lab.read_sgs_certificate(path, cache_root=tmp_path / "cache")


def test_equal_spectra_do_not_identify_independent_acquisitions():
    first = _export("day1.xlsx", number=1)
    second = _export("day2.xlsx", number=2, sample="ROCK-002")
    combined = pxrf.combine_exports([first, second])
    assert set(combined.readings.sample_code) == {"ROCK-001", "ROCK-002"}
    assert len(combined.results) == 10


@pytest.mark.parametrize("time", ["10:00", "2026-09-01", "invalid time"])
def test_incomplete_acquisition_timestamps_cannot_merge_source_rows(time):
    combined = pxrf.combine_exports(
        [_export("day1.xlsx", time=time), _export("day2.xlsx", time=time)]
    )
    assert len(combined.readings) == 2


def test_dated_timestamps_normalize_spelling_without_assuming_timezone():
    first = _export("one.xlsx", time="2026-09-01T10:00:00")
    second = _export("two.xlsx", time="2026-09-01 10:00")
    assert len(pxrf.combine_exports([first, second]).readings) == 1
    second.readings["measured_at"] = "2026-09-01T10:00:00Z"
    assert len(pxrf.combine_exports([first, second]).readings) == 2


def test_acquisition_identity_with_conflicting_measurement_is_rejected():
    with pytest.raises(pxrf.PXRFError, match="conflicting.*re-export"):
        pxrf.combine_exports([_export("first.xlsx"), _export("second.xlsx", copper=11)])


def test_proven_reexport_keeps_all_source_references():
    combined = pxrf.combine_exports([_export("first.xlsx"), _export("second.xlsx")])
    assert len(combined.readings) == 1
    sources = json.loads(combined.readings.iloc[0].source_records)
    assert {item["source_path"] for item in sources} == {"first.xlsx", "second.xlsx"}


def test_certificate_combination_preserves_method_contracts_and_row_provenance(tmp_path):
    certificate = _certificate(tmp_path)
    combined = assay_lab.combine_certificates([certificate])
    assert {(a.name, a.method, a.unit) for a in combined.analytes} == {
        ("Cu", "ICP", "PPM"),
        ("Cu", "AAS", "%"),
        ("Zn", "ICP", "PPM"),
    }
    assert len(combined.results) == 6
    copper = combined.results.query("sample_id == 'ROCK-002' and element == 'Cu'")
    assert copper.set_index("method").value_ppm.to_dict() == {"ICP": 10000, "AAS": 10}
    assert copper.set_index("method").over_limit.to_dict() == {"ICP": True, "AAS": False}
    assert copper.set_index("method").censored.to_dict() == {"ICP": False, "AAS": True}
    assert combined.results.source_path.eq(str(certificate.source)).all()
    assert combined.results.source_record.notna().all()


def test_soil_ambiguous_methods_are_exposed_without_averaging_independent_elements(tmp_path):
    wide, tidy = soil_grid.validate_assays(_certificate(tmp_path), {"ROCK-001", "ROCK-002"})
    assert "Cu_ppm" not in wide or wide.Cu_ppm.isna().all()
    assert wide.set_index("sample_id").Zn_ppm.to_dict() == {"ROCK-001": 10, "ROCK-002": 20}
    copper = tidy[tidy.element.eq("Cu")]
    assert set(copper.selection_status) == {"ambiguous_method"}
    assert not copper.routine.any()
    assert len(tidy) == 6


def test_explicit_method_uses_its_own_reported_detection_bound(tmp_path):
    wide, tidy = soil_grid.validate_assays(
        _certificate(tmp_path), {"ROCK-001", "ROCK-002"}, method_by_element={"Cu": "AAS"}
    )
    assert wide.set_index("sample_id").Cu_ppm.to_dict() == {"ROCK-001": 200, "ROCK-002": 5}
    assert set(tidy.loc[tidy.routine & tidy.element.eq("Cu"), "method"]) == {"AAS"}


def test_stream_does_not_select_first_method_and_reports_gap(tmp_path):
    stream = pd.DataFrame({"sample_id": ["ROCK-001", "ROCK-002"], "control_kind": "field"})
    merged, _ = orientation_geochem.merge_stream_assays(stream, _certificate(tmp_path).results)
    assert "Cu_ppm" not in merged or merged.Cu_ppm.isna().all()
    assert merged.Zn_ppm.tolist() == [10, 20]
    assert merged.assay_selection_issues.str.contains("Cu:ambiguous_method").all()


def test_comparison_withholds_ambiguous_pairs_and_reports_them(tmp_path):
    readings = pd.DataFrame({"sample_id": ["ROCK-001", "ROCK-002"], "Cu_ppm": [100, 200]})
    comparison = orientation_geochem.pxrf_lab_comparison(
        readings, _certificate(tmp_path).results, elements=("Cu",)
    )
    assert comparison.iloc[0].pairs == 0
    assert comparison.iloc[0].ambiguous_samples == 2
    assert comparison.iloc[0].verdict == "not-assessable"


def test_comparison_without_requested_elements_returns_empty_numeric_schema(tmp_path):
    comparison = orientation_geochem.pxrf_lab_comparison(
        pd.DataFrame({"sample_id": ["ROCK-001"], "Cu_ppm": [100]}),
        _certificate(tmp_path).results,
        elements=(),
    )
    assert comparison.empty
    assert {"element", "verdict", "criterion"} <= set(comparison.columns)
    for column in ("pairs", "ambiguous_samples"):
        assert pd.api.types.is_integer_dtype(comparison[column])
    for column in ("spearman_rho", "median_bias_pct"):
        assert pd.api.types.is_float_dtype(comparison[column])


def test_right_censored_soil_values_are_not_exact_screening_values(tmp_path):
    wide, tidy = soil_grid.validate_assays(
        _certificate(tmp_path), {"ROCK-001", "ROCK-002"}, method_by_element={"Cu": "ICP"}
    )
    assert pd.isna(wide.set_index("sample_id").loc["ROCK-002", "Cu_ppm"])
    thresholds = soil_grid.percentile_thresholds(
        tidy[tidy.routine], elements=("Cu",), minimum_values=1
    )
    assert thresholds.iloc[0].n_values == 1


def test_field_duplicates_pair_matching_methods_without_averaging(tmp_path):
    frame = _certificate(tmp_path).results
    first = frame[frame.sample_id.eq("ROCK-001")].copy()
    first["sample_id"] = "BK26-020S"
    duplicate = first.copy()
    duplicate["sample_id"] = "BK26-020-1S"
    duplicate["value_ppm"] *= 1.1
    key = pd.DataFrame({"sample_id": ["BK26-020-1S"], "kind": ["field_duplicate"]})
    pairs = soil_grid.duplicate_pairs(key, pd.concat([first, duplicate], ignore_index=True))
    copper = pairs[pairs.element.eq("Cu")].set_index("method")
    assert copper.original_ppm.to_dict() == {"ICP": 100, "AAS": 200}
    assert copper.duplicate_ppm.to_dict() == pytest.approx({"ICP": 110, "AAS": 220})


def test_repeat_assays_pair_matching_methods_and_retain_method_identity(tmp_path):
    certificate = _certificate(tmp_path)
    pairs = soil_grid.repeat_pairs(certificate.results, [certificate], {"ROCK-001", "ROCK-002"})
    copper = pairs[pairs.element.eq("Cu")].set_index("repeat_method")
    assert copper.original_ppm.to_dict() == {"ICP": 100, "AAS": 200}
    assert copper.primary_method.to_dict() == {"ICP": "ICP", "AAS": "AAS"}


def test_inter_method_repeat_is_descriptive_not_duplicate_precision(tmp_path):
    from dataclasses import replace

    certificate = _certificate(tmp_path)
    primary = certificate.results.query("method == 'ICP'")
    repeat = replace(certificate, results=certificate.results.query("method == 'AAS'"))
    pairs = soil_grid.repeat_pairs(primary, [repeat], {"ROCK-001", "ROCK-002"})
    assessment = qc_controls.duplicate_rpd(pairs)
    assert len(assessment) == 1
    assert assessment.iloc[0].rpd_pct == pytest.approx(200 / 3)
    assert assessment.iloc[0].comparison_kind == "inter_method_comparison"
    assert assessment.iloc[0].verdict == "NOT_COMPARABLE"


def test_unresolved_repeat_retains_diagnostic_and_independent_element(tmp_path):
    from dataclasses import replace

    certificate = _certificate(tmp_path)
    repeated = certificate.results.query("sample_id == 'ROCK-001' and method == 'ICP'").copy()
    repeated.loc[repeated.element.eq("Cu"), "method"] = "OTHER"
    repeat = replace(certificate, results=repeated)
    pairs = soil_grid.repeat_pairs(certificate.results, [repeat], {"ROCK-001"})
    assessment = qc_controls.duplicate_rpd(pairs).set_index("element")
    assert assessment.loc["Cu", "comparison_kind"] == "unresolved_primary"
    assert assessment.loc["Cu", "verdict"] == "UNASSESSABLE"
    assert pd.isna(assessment.loc["Cu", "original_ppm"])
    assert assessment.loc["Zn", "verdict"] == "GOOD"


def test_equal_results_in_separate_jobs_retain_observation_identity(tmp_path):
    from dataclasses import replace

    certificate = _certificate(tmp_path)
    second = replace(certificate, source=tmp_path / "UB999992.csv", job="UB999992")
    combined = assay_lab.combine_certificates([certificate, second])
    assert len(combined.results) == 12
    assert set(combined.results.source_job) == {"UB999991", "UB999992"}
    again = assay_lab.combine_certificates([combined])
    assert set(again.results.source_path) == {str(certificate.source), str(second.source)}
    assert set(again.results.source_job) == {"UB999991", "UB999992"}


def test_unknown_unit_reexport_cannot_hide_conflicting_native_values():
    first, second = _export("one.xlsx"), _export("two.xlsx")
    for export, value in ((first, 0.01), (second, 0.02)):
        export.results["concentration_ppm"] = float("nan")
        export.results["reported_value"] = value
        export.results["reported_unit"] = "unverified native scale"
    with pytest.raises(pxrf.PXRFError, match="conflicting.*re-export"):
        pxrf.combine_exports([first, second])


def test_phase09_repeat_assessment_retains_inter_method_diagnostic(tmp_path):
    from dataclasses import replace

    from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid

    certificate = _certificate(tmp_path)
    phase = Phase09SoilGrid()
    phase._repeat_certificates = (
        replace(certificate, results=certificate.results.query("method == 'AAS'")),
    )
    assessment = phase._repeat_assessment(
        pd.DataFrame({"sample_id": ["ROCK-001", "ROCK-002"]}),
        replace(certificate, results=certificate.results.query("method == 'ICP'")),
    )
    assert assessment.iloc[0].verdict == "NOT_COMPARABLE"
    assert assessment.iloc[0].comparison_kind == "inter_method_comparison"


def test_phase_products_persist_unresolved_method_diagnostics(tmp_path):
    from types import SimpleNamespace
    from typing import Any

    from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem
    from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid

    certificate = assay_lab.combine_certificates([_certificate(tmp_path)])
    ctx: Any = SimpleNamespace(config=SimpleNamespace(register_prefix="TEST"))
    wide, tidy = soil_grid.validate_assays(certificate, {"ROCK-001", "ROCK-002"})
    soil_path = Phase09SoilGrid()._write_assay_package(ctx, tmp_path, wide, tidy, certificate)
    exported = pd.read_excel(soil_path, sheet_name="assay_tidy")
    assert set(exported.loc[exported.element.eq("Cu"), "selection_status"]) == {"ambiguous_method"}
    assert len(exported) == 6 and exported.source_record.notna().all()
    phase = Phase08OrientationGeochem()
    phase._stream_lab_results = certificate.results
    stream = pd.DataFrame(
        {
            "sample_id": ["ROCK-001", "ROCK-002"],
            "control_kind": "field",
            "easting": float("nan"),
            "northing": float("nan"),
        }
    )
    paths, _ = phase._write_stream_products(ctx, tmp_path, stream, None)
    register = pd.read_excel(paths[0], sheet_name="stream_register")
    assert register.assay_selection_issues.str.contains("Cu:ambiguous_method").all()
    assert len(pd.read_excel(paths[0], sheet_name="lab_certificate_tidy")) == 6
