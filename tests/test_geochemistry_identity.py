"""Acquisition identity and reportable assay selection must not depend on values."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from mining_pipeline.core.geochemistry import (
    assay_lab,
    pxrf,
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
