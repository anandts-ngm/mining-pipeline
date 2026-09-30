"""Delivered sampling reports distinguish current evidence from unassessed acquisitions."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases.phase07_rock_chip_sampling import Phase07RockChipSampling
from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem
from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid


def _context() -> Any:
    return SimpleNamespace(
        run_id="report-test",
        dry_run=False,
        config=SimpleNamespace(
            data_prefix="Report",
            register_prefix="Report",
            target_epsg=32649,
            phase09_geochem_root=None,
            project=SimpleNamespace(
                project_code="EX", name="Current Licence", license_code="Current"
            ),
        ),
    )


def _document_text(path):
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    return " ".join(root.itertext())


@pytest.mark.parametrize("job", ["UB123381", "UB777777"])
def test_sampling_report_uses_the_imported_certificate_without_inventing_archive_absences(
    tmp_path, job
):
    phase = Phase07RockChipSampling()
    phase._journal_rows = phase._georeferenced = 3
    phase._channel_executed = True
    phase._certificates = [f"{job} (3 sample(s))"]
    phase._summary = {"submitted": 3, "with_certificate": 3, "extra_in_submission": 0}
    text = _document_text(phase._write_report(_context(), tmp_path))
    assert f"{job} (3 sample(s))" in text
    assert "not in the archive" not in text
    assert "not executed" not in text
    assert "no acquisition exists in the archive" not in text
    assert "no record exists" not in text
    if job != "UB123381":
        assert "UB123381" not in text


def test_master_register_preserves_observed_channel_rows_in_its_channel_sheet(tmp_path):
    journal = pd.DataFrame(
        {
            "sample_id": ["R1", "C1"],
            "mode": ["Rock chip", "Channel"],
            "easting": [500_000, 500_001],
            "northing": [5_000_000, 5_000_001],
            "interval_from_m": [None, 2.0],
            "interval_to_m": [None, 3.5],
        }
    )
    photos = pd.DataFrame(columns=["photo", "photo_path", "sample_id"])
    path = Phase07RockChipSampling()._write_master_register(_context(), tmp_path, journal, photos)
    channels = pd.read_excel(path, sheet_name="channel_intervals")
    assert channels["sample_id"].tolist() == ["C1"]
    assert channels.iloc[0]["interval_from_m"] == 2.0
    assert channels.iloc[0]["interval_to_m"] == 3.5
    assert pd.read_excel(path, sheet_name="sample_register")["sample_id"].tolist() == ["R1", "C1"]


def test_orientation_report_does_not_invent_uniform_horizons_or_absent_profiles(tmp_path):
    phase = Phase08OrientationGeochem()
    text = _document_text(phase._write_method_report(_context(), tmp_path))
    assert "B throughout" not in text
    assert "never within a station" not in text
    assert "no fraction splits exist" not in text
    assert "not evaluated" in text or "not computed" in text


def test_orientation_matrix_preserves_observed_horizons_without_claiming_unobserved_absences(
    tmp_path,
):
    soil = pd.DataFrame({"horizon": ["A", "B"], "sieve": ["-80", "-120"]})
    phase = Phase08OrientationGeochem()
    phase._depth_bands = 2
    path = phase._write_decision_matrix(_context(), tmp_path, soil)
    matrix = pd.read_excel(path, sheet_name="decision_matrix").set_index("parameter")
    assert "A: 1" in str(matrix.loc["horizon", "evidence"])
    assert "B: 1" in str(matrix.loc["horizon", "evidence"])
    text = " ".join(matrix["evidence"].astype(str))
    assert "never within one station" not in text
    assert "was sampled" not in text
    assert "no mesh comparison was run" not in text
    assert matrix.loc["horizon", "status"] == "UNTESTED"


def _soil_phase_with_blanks(count):
    phase = Phase09SoilGrid()
    phase._primaries = 40
    phase._grid_rows = 40 + count
    phase._controls = {"blank": count} if count else {}
    phase._insertion = pd.DataFrame(
        [{"control_kind": "blank", "inserted": count, "required_at_one_in": 2}]
    )
    return phase


@pytest.mark.parametrize("count", [0, 1, 2])
def test_soil_blank_products_report_current_counts_and_count_criterion(tmp_path, count):
    phase = _soil_phase_with_blanks(count)
    ctx = _context()
    path = phase._write_qaqc_workbook(ctx, tmp_path, pd.DataFrame())
    blank = pd.read_excel(path, sheet_name="blank_gap").iloc[0]
    assert blank["blank_count"] == count
    assert blank["primary_count"] == 40
    assert blank["required_count"] == 2
    assert "259" not in blank["finding"]
    report = phase.qaqc(ctx)
    item = next(item for item in report.items if item.item == "Blank coverage")
    assert item.decision is (Decision.PASS if count == 2 else Decision.PENDING)
    text = _document_text(phase._write_qaqc_report(ctx, tmp_path))
    if count:
        assert "No blank was inserted" not in text
    assert "contamination" in text


def test_unassessed_soil_qc_typing_does_not_become_an_observed_zero_blank_count(tmp_path):
    phase = Phase09SoilGrid()
    path = phase._write_qaqc_workbook(_context(), tmp_path, pd.DataFrame())
    blank = pd.read_excel(path, sheet_name="blank_gap").iloc[0]
    assert pd.isna(blank["blank_count"])
    assert "not assessed" in blank["finding"].lower()


def test_soil_reports_preserve_actual_gold_measurements_and_censored_bounds(tmp_path):
    source = tmp_path / "UB777777.CSV"
    source.write_text(
        '"UB777777      2              42"\n'
        "Received 17-Jun-26,\nReported 05-Jul-26,\n"
        '"260617-9","Au","Cu"\n'
        '"METHOD","FAA505","IC40A"\n'
        '"LDETECTION","0.01","0.5"\n'
        '"UDETECTION","1000","10000"\n'
        '"UNITS","PPM","PPM"\n'
        '"T-001S",0.4,10\n"T-002S",<0.01,20\n',
        encoding="utf8",
    )
    lab = assay_lab.read_sgs_certificate(source)
    phase = Phase09SoilGrid()
    grid = pd.DataFrame({"sample_id": ["T-001S", "T-002S"], "control_kind": ["field", "field"]})
    phase._validate(grid, lab)
    for path in [
        phase._write_qaqc_report(_context(), tmp_path),
        phase._write_summary_report(_context(), tmp_path),
    ]:
        text = _document_text(path)
        assert "Gold was not assayed" not in text
        assert "not assayed by laboratory strategy" not in text
        assert "1 uncensored" in text and "1 censored" in text
    gold = next(item for item in phase.qaqc(_context()).items if item.item.startswith("Gold"))
    assert gold.decision is Decision.PASS
    assert "exclude Au" not in gold.note


def test_missing_soil_lab_support_is_not_reported_as_a_known_laboratory_strategy(tmp_path):
    phase = Phase09SoilGrid()
    grid = pd.DataFrame(columns=["sample_id", "control_kind"])
    phase._validate(grid, None)
    text = _document_text(phase._write_qaqc_report(_context(), tmp_path))
    assert "laboratory strategy" not in text
    assert "no results on disk" not in text
    assert "not assessed" in text.lower()


def test_missing_screening_and_dispatch_sources_do_not_invent_drive_only_raw_data(tmp_path):
    path = Phase09SoilGrid()._write_screening(_context(), tmp_path)
    provenance = pd.read_excel(path, sheet_name="provenance")
    text = " ".join(str(value) for value in provenance.to_numpy().ravel())
    assert "Google Drive only" not in text
    assert "BK26_001_226" not in text
    assert "proposed in the dispatch workbook" not in text
    assert "no laboratory job" not in text
    assert "not ingested" in text.lower() or "not assessed" in text.lower()


def test_generated_custody_template_does_not_append_a_false_archive_absence(tmp_path):
    phase = Phase07RockChipSampling()
    phase._write_custody_register(_context(), tmp_path, pd.DataFrame({"batch": ["Current"]}))
    text = _document_text(phase._write_report(_context(), tmp_path))
    assert "No chain-of-custody record exists" not in text


def test_gold_reporting_keeps_an_upper_limit_as_a_bound(tmp_path):
    source = tmp_path / "UB777777.CSV"
    source.write_text(
        '"UB777777      1              42"\n'
        "Received 17-Jun-26,\nReported 05-Jul-26,\n"
        '"260617-9","Au"\n"METHOD","FAA505"\n'
        '"LDETECTION","0.01"\n"UDETECTION","1000"\n"UNITS","PPM"\n'
        '"T-001S",>1000\n',
        encoding="utf8",
    )
    lab = assay_lab.read_sgs_certificate(source)
    phase = Phase09SoilGrid()
    _wide, tidy = phase._validate(
        pd.DataFrame({"sample_id": ["T-001S"], "control_kind": ["field"]}), lab
    )
    text = _document_text(phase._write_qaqc_report(_context(), tmp_path))
    assert "1 right-censored" in text
    assert "0 uncensored" in text
    assert bool(tidy.iloc[0]["over_limit"])
    assert tidy.iloc[0]["value_ppm"] == 1000
    assert pd.isna(tidy.iloc[0]["value_validated_ppm"])


@pytest.mark.parametrize("provided", [False, True])
def test_submission_reconciliation_does_not_claim_unexamined_custody_authority(tmp_path, provided):
    ctx = _context()
    ctx.config.phase09_geochem_root = tmp_path
    if provided:
        pd.DataFrame(
            {"Дээж дугаар": ["T-001S"], "handover signed by": ["Test source signatory"]}
        ).to_excel(tmp_path / "soil_sample_lab_submit.xlsx", index=False)
    phase = Phase09SoilGrid()
    submitted = phase._read_submission_register(ctx, {"T-001S"}, {"T-001S"})
    text = _document_text(phase._write_qaqc_report(ctx, tmp_path))
    assert "remain unsigned" not in text
    assert "No soil submission workbook is held" not in text
    if provided:
        assert submitted["sample_id"].tolist() == ["T-001S"]
        assert submitted["in_register"].all() and submitted["assayed"].all()
    else:
        assert submitted is None
        assert "configured sources" in text


def test_empty_stream_register_does_not_claim_archive_wide_sampling_absence(tmp_path):
    phase = Phase08OrientationGeochem()
    text = _document_text(phase._write_stream_plan(_context(), tmp_path, pd.DataFrame()))
    assert "No stream-sediment sampling has been executed" not in text
    assert "unfilled template" not in text
    assert "1987" not in text
    assert "registered" in text


def test_certificate_presence_gate_does_not_claim_archive_completeness():
    phase = Phase07RockChipSampling()
    phase._certificates = ["UB777777 (1 sample(s))"]
    item = next(
        item
        for item in phase.qaqc(_context()).items
        if item.item == "Delivered certificates imported"
    )
    assert item.decision is Decision.PASS
    assert "Every certificate in the archive" not in item.acceptance
    assert "matched" in item.acceptance.lower()
