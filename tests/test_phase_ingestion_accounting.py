"""Configured field and assay candidates cannot disappear behind a successful phase."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab, orientation_geochem, rock_sampling
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases.phase06_recon_pxrf import Phase06DataError, Phase06ReconPXRF
from mining_pipeline.phases.phase07_rock_chip_sampling import (
    Phase07DataError,
    Phase07RockChipSampling,
)
from mining_pipeline.phases.phase08_orientation_geochem import (
    Phase08DataError,
    Phase08OrientationGeochem,
)


class _PXRFContext:
    config = SimpleNamespace(target_epsg=32647, paths=SimpleNamespace(phase06_pxrf_campaign=None))

    @staticmethod
    def data_name(description, *, ext, **_kwargs):
        return f"{description}.{ext}"


def _write_pxrf(path):
    pd.DataFrame(
        {
            "Instrument Serial Num": [840502],
            "Reading #": [1],
            "Method Name": ["Geochem(3-Beam)"],
            "Test Label": [1],
            " Units": ["PPM"],
            "Cu Concentration": [120.0],
            "Cu Error1s": [5.0],
        }
    ).to_excel(path, index=False)
    return path


def _write_certificate(path, sample_ids):
    rows = [
        f'"{path.stem}      {len(sample_ids)}              42"',
        "Received 17-Jun-26,",
        "Reported 05-Jul-26,",
        '"260617-9","Au"',
        '"METHOD","FAA505"',
        '"LDETECTION","0.01"',
        '"UDETECTION","1000"',
        '"UNITS","PPM"',
        *(f'"{sample_id}",1.25' for sample_id in sample_ids),
    ]
    path.write_bytes(("\n".join(rows) + "\n").encode("cp1252"))
    return path


def _write_submission(path, sample_ids):
    pd.DataFrame(
        {
            "Дээжийн дугаар": sample_ids,
            "Багц": [path.stem] * len(sample_ids),
        }
    ).to_excel(path, index=False)
    return path


def _item(report, name):
    return next(item for item in report.items if item.item == name)


def test_phase06_refuses_an_existing_set_when_no_pxrf_candidate_parses(tmp_path):
    invalid = tmp_path / "broken.xlsx"
    invalid.write_bytes(b"not an Excel workbook")
    phase = Phase06ReconPXRF()

    with pytest.raises(Phase06DataError, match="none of 1 configured pXRF"):
        phase._write_pxrf_products(cast(Any, _PXRFContext()), tmp_path, [invalid])

    assert len(phase._ingest_failures) == 1
    assert phase._ingest_failures[0].source == invalid


def test_phase06_retains_corrupt_capture_failure_before_data_error(tmp_path):
    archive = tmp_path / "20260611_XX.zip"
    archive.write_bytes(b"not a zip at all")
    phase = Phase06ReconPXRF()

    with pytest.raises(Phase06DataError, match="recon capture set unreadable"):
        phase._read_campaign(cast(Any, _PXRFContext()), tmp_path)

    assert phase._ingest_failures[0].source == archive
    assert phase._ingest_failures[0].stage == "open_archive"


def test_phase06_keeps_good_pxrf_output_but_fails_qaqc_for_bad_peer(tmp_path):
    valid = _write_pxrf(tmp_path / "valid.xlsx")
    invalid = tmp_path / "broken.xlsx"
    invalid.write_bytes(b"not an Excel workbook")
    phase = Phase06ReconPXRF()
    ctx = cast(Any, _PXRFContext())

    outputs = phase._write_pxrf_products(ctx, tmp_path, [invalid, valid])
    report = phase.qaqc(ctx)

    assert outputs
    assert phase._readings == 1
    item = _item(report, "Configured input failures accounted")
    assert item.decision is Decision.PENDING
    assert item.note.startswith("DATA GAP:")
    assert "broken.xlsx" in item.note
    assert _item(report, "pXRF control samples identifiable").decision is Decision.PENDING


def test_phase06_distinguishes_support_workbooks_from_parsed_readings(tmp_path):
    valid = _write_pxrf(tmp_path / "readings.xlsx")
    support = tmp_path / "sampling_plan.xlsx"
    pd.DataFrame({"Sample No": [1], "Sample Type": ["Soil"], "QA/QC Type": ["CRM"]}).to_excel(
        support, index=False
    )
    phase = Phase06ReconPXRF()
    ctx = cast(Any, _PXRFContext())
    phase._write_pxrf_products(ctx, tmp_path, [valid, support])
    item = _item(phase.qaqc(ctx), "Configured input failures accounted")
    assert item.decision is Decision.PASS
    assert "1 of 2 pXRF candidates parsed as readings" in item.note
    assert "1 retained as supporting" in item.note


def test_phase07_refuses_geochemistry_set_when_no_certificate_parses(tmp_path):
    (tmp_path / "UB000001.CSV").write_text("not a certificate", encoding="utf-8")
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(
            phase07_geochem_root=tmp_path, phase07_lab_roots=(), register_prefix="TEST"
        )
    )
    journal = pd.DataFrame({"sample_id": ["BK26-001"]})
    phase = Phase07RockChipSampling()

    with pytest.raises(Phase07DataError, match="none of 1 configured SGS"):
        phase._read_certificates(ctx, journal)

    assert len(phase._certificate_failures) == 1


def test_phase07_mixed_certificates_produce_results_and_failed_qaqc(tmp_path):
    samples = ["BK26-001", "BK26-002"]
    _write_certificate(tmp_path / "UB999999.CSV", samples)
    (tmp_path / "UB000001.CSV").write_text("not a certificate", encoding="utf-8")
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(
            phase07_geochem_root=tmp_path, phase07_lab_roots=(), register_prefix="TEST"
        )
    )
    journal = pd.DataFrame({"sample_id": samples})
    phase = Phase07RockChipSampling()

    certificates = phase._read_certificates(ctx, journal)
    report = phase.qaqc(ctx)

    assert [certificate.job for certificate in certificates] == ["UB999999"]
    item = _item(report, "Configured SGS certificate failures accounted")
    assert item.decision is Decision.PENDING
    assert item.note.startswith("DATA GAP:")
    assert "UB000001.CSV" in item.note
    workbook = phase._write_assay_import(
        ctx,
        tmp_path,
        certificates,
        pd.DataFrame(),
        pd.DataFrame(),
    )
    failures = pd.read_excel(workbook, sheet_name="ingest_failures")
    assert failures["source"].str.endswith("UB000001.CSV").tolist() == [True]


def test_phase07_consumes_every_selected_submission_workbook(tmp_path):
    _write_submission(tmp_path / "Lab_submission_first.xlsx", ["BK26-001"])
    _write_submission(tmp_path / "LAB_SUBMISSION_second.XLSX", ["BK26-002"])
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(phase07_geochem_root=tmp_path, phase07_lab_roots=())
    )
    phase = Phase07RockChipSampling()

    submission = phase._read_submission(ctx)

    assert set(submission["sample_id"]) == {"BK26-001", "BK26-002"}
    assert set(submission["source_workbook"]) == {
        "Lab_submission_first.xlsx",
        "LAB_SUBMISSION_second.XLSX",
    }
    assert phase._submission_candidates == 2
    assert phase._submissions_parsed == 2


def test_phase07_missing_submission_is_an_acquisition_gap():
    phase = Phase07RockChipSampling()
    phase._journal_rows = 2
    phase._summary = {"submitted": 0, "extra_in_submission": 0}

    report = phase.qaqc(cast(Any, SimpleNamespace()))

    assert _item(report, "Submission reconciles with the register").decision is Decision.PENDING


def test_phase07_partial_submission_retains_the_remaining_acquisition_gap():
    phase = Phase07RockChipSampling()
    phase._journal_rows = 2
    phase._submission_candidates = 1
    phase._submissions_parsed = 1
    phase._summary = {"submitted": 1, "extra_in_submission": 0}

    report = phase.qaqc(cast(Any, SimpleNamespace()))

    assert _item(report, "Submission reconciles with the register").decision is Decision.PENDING


@pytest.mark.parametrize("submitted,extra", [(1, 1), (0, 0)])
def test_phase07_unmatched_submission_still_fails_reconciliation(submitted, extra):
    phase = Phase07RockChipSampling()
    phase._journal_rows = 2
    phase._submission_candidates = phase._submissions_parsed = 1
    phase._summary = {"submitted": submitted, "extra_in_submission": extra}
    phase._certificates = ["UB123381 (39 sample(s))"]
    report = phase.qaqc(cast(Any, SimpleNamespace()))
    assert _item(report, "Submission reconciles with the register").decision is Decision.FAIL
    assert "not delivered" not in _item(report, "Delivered certificates imported").note


def test_phase07_csv_journal_is_not_misread_as_a_crm_certificate(tmp_path):
    journal = tmp_path / "compiled.csv"
    journal.write_text("SAMPLE_ID,AU_PPM\nKH-001,0.1\n", encoding="utf-8")
    phase = Phase07RockChipSampling()
    ctx = cast(Any, SimpleNamespace(config=SimpleNamespace(phase07_journal_root=journal)))

    assert phase._certified_values(ctx) == ()
    assert "compiled CSV journal" in phase.pending_notes()[0]


def test_phase07_scopes_multistream_movement_register_without_rewriting_ids(tmp_path):
    workbook = tmp_path / "Sample_Movement_Register.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame({"Дээжийн дугаар": ["NK26-001SS"]}).to_excel(
            writer, sheet_name="Soil", index=False
        )
        pd.DataFrame({"Дээжийн дугаар": ["NK26-016RC", "NK26-347-1RC"]}).to_excel(
            writer, sheet_name="Rock", index=False
        )
        pd.DataFrame({"Дээжийн дугаар": ["NK26-016RC"]}).to_excel(
            writer, sheet_name="Archive copy", index=False
        )
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(phase07_geochem_root=tmp_path, phase07_lab_roots=())
    )
    phase = Phase07RockChipSampling()

    submission = phase._read_submission(ctx, {"NK26-016RC", "NK26-347-1"})

    assert submission["sample_id"].tolist() == ["NK26-016RC", "NK26-347-1RC"]
    assert any("non-Phase-07" in note for note in phase._notes)
    assert any("retained as unmatched" in note for note in phase._notes)


def test_phase07_keeps_declared_controls_outside_the_location_journal(tmp_path):
    workbook = tmp_path / "WM_DSH_RockChip_2025.xlsx"
    pd.DataFrame(
        [
            {"Sample_ID": "DS30501", "Sample_Type": "RC", "Comments": None},
            {"Sample_ID": "DS30520", "Sample_Type": "Standard", "Comments": "OREAS 607"},
            {"Sample_ID": "DS30540", "Sample_Type": "Blank", "Comments": "OREAS 24d"},
        ]
    ).to_excel(workbook, index=False)
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(phase07_geochem_root=tmp_path, phase07_lab_roots=())
    )
    phase = Phase07RockChipSampling()

    submission = phase._read_submission(ctx, {"DS30501"})
    journal = pd.DataFrame(
        [
            {
                "sample_id": "DS30501",
                "sample_id_raw": "DS30501",
                "mode": "Rock chip",
                "control_kind": "unknown",
                "batch": None,
            }
        ]
    )
    _per_sample, extra, summary = rock_sampling.reconcile(journal, submission, set())

    assert submission["sample_id"].tolist() == ["DS30501", "DS30520", "DS30540"]
    assert extra.empty
    assert summary["submitted"] == 1
    assert phase._submission_controls == {"crm": 1, "blank": 1}


def test_phase07_collapses_byte_identical_submission_copies(tmp_path):
    geochemistry = tmp_path / "geochemistry"
    laboratory = tmp_path / "laboratory"
    geochemistry.mkdir()
    laboratory.mkdir()
    first = _write_submission(geochemistry / "Lab_submission_batch.xlsx", ["BK26-001"])
    (laboratory / first.name).write_bytes(first.read_bytes())
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(
            phase07_geochem_root=geochemistry,
            phase07_lab_roots=(laboratory,),
        )
    )
    phase = Phase07RockChipSampling()

    submission = phase._read_submission(ctx)

    assert submission["sample_id"].tolist() == ["BK26-001"]
    assert phase._submission_candidates == 1
    assert phase._submissions_parsed == 1
    assert any("byte-identical" in note for note in phase._notes)


def test_phase07_photo_index_reads_jpg_and_jpeg_case_insensitively(tmp_path):
    (tmp_path / "BK26-001.jpg").write_bytes(b"jpg")
    (tmp_path / "BK26-002.JPEG").write_bytes(b"jpeg")

    photos = rock_sampling.photo_index(tmp_path, {"BK26-001", "BK26-002"})

    assert set(photos["photo"]) == {"BK26-001.jpg", "BK26-002.JPEG"}
    assert set(photos["sample_id"]) == {"BK26-001", "BK26-002"}


def test_phase07_photo_index_matches_received_descriptive_suffixes(tmp_path):
    (tmp_path / "NK26-016-RC_chip_bag_20260621_001.jpg").write_bytes(b"photo")
    (tmp_path / "NK26-CH003-03-1_channel_20260705.jpg").write_bytes(b"photo")

    photos = rock_sampling.photo_index(tmp_path, {"NK26-016RC", "NK26-CH003-03-1"})

    assert set(photos["sample_id"].dropna()) == {"NK26-016RC", "NK26-CH003-03-1"}


def test_phase07_photo_index_uses_journal_references_and_qfield_archives(tmp_path):
    import zipfile

    (tmp_path / "JPEG_20260801010101001.jpg").write_bytes(b"direct")
    with zipfile.ZipFile(tmp_path / "return.zip", "w") as archive:
        archive.writestr("project/DCIM/JPEG_20260801020202002.jpg", b"archived")

    photos = rock_sampling.photo_index(
        tmp_path,
        {"AR26-001RC", "AR26-002RC"},
        declared_photo_ids={
            "AR26-001RC": "DCIM/JPEG_20260801010101001.jpg",
            "AR26-002RC": "DCIM/JPEG_20260801020202002.jpg",
        },
    )

    assert set(photos["sample_id"].dropna()) == {"AR26-001RC", "AR26-002RC"}
    archived = photos.loc[photos["photo"] == "JPEG_20260801020202002.jpg"].iloc[0]
    assert "::project/DCIM/" in archived["photo_path"]
    assert archived["match_basis"] == "journal_photo_id"


def test_phase08_invalid_configured_pxrf_is_a_phase_data_error(tmp_path):
    source = tmp_path / "orientation.xlsx"
    source.write_bytes(b"not an Excel workbook")
    ctx: Any = SimpleNamespace(config=SimpleNamespace(phase08_pxrf_root=source, target_epsg=32647))
    phase = Phase08OrientationGeochem()

    with pytest.raises(Phase08DataError, match="configured pXRF workbook could not be parsed"):
        phase._pxrf_wide(ctx)

    assert len(phase._ingest_failures) == 1
    assert phase._ingest_failures[0].input_kind == "pxrf_workbook"


def test_phase08_mixed_certificates_selects_soil_result_and_fails_qaqc(tmp_path):
    samples = [f"BK26-{index:03d}SS" for index in range(1, 11)]
    _write_certificate(tmp_path / "UB999999.CSV", samples)
    (tmp_path / "UB000001.CSV").write_text("not a certificate", encoding="utf-8")
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(phase08_geochem_root=tmp_path, register_prefix="TEST")
    )
    soil = pd.DataFrame({"sample_id": samples})
    phase = Phase08OrientationGeochem()

    certificate = phase._read_lab(ctx, soil)
    report = phase.qaqc(ctx)

    assert certificate is not None and certificate.job == "UB999999"
    item = _item(report, "Configured analytical input failures accounted")
    assert item.decision is Decision.PENDING
    assert item.note.startswith("DATA GAP:")
    assert "UB000001.CSV" in item.note
    workbook = phase._write_comparison_workbook(ctx, tmp_path, None, certificate)
    verdicts = pd.read_excel(workbook, sheet_name="element_verdicts")
    failures = pd.read_excel(workbook, sheet_name="ingest_failures")
    assert verdicts.empty
    assert list(verdicts.columns) == [
        "element",
        "pairs",
        "spearman_rho",
        "median_bias_pct",
        "verdict",
        "criterion",
    ]
    assert failures["source"].str.endswith("UB000001.CSV").tolist() == [True]


def test_phase08_combines_every_soil_related_certificate(tmp_path):
    first = [f"BK26-{index:03d}SS" for index in range(1, 11)]
    second = [f"BK26-{index:03d}SS" for index in range(11, 21)]
    _write_certificate(tmp_path / "UB100001.CSV", first)
    _write_certificate(tmp_path / "UB100002.CSV", second)
    ctx: Any = SimpleNamespace(config=SimpleNamespace(phase08_geochem_root=tmp_path))
    soil = pd.DataFrame({"sample_id": [*first, *second]})

    certificate = Phase08OrientationGeochem()._read_lab(ctx, soil)

    assert certificate is not None
    assert certificate.job == "UB100001 + UB100002"
    assert set(certificate.sample_ids) == set(first + second)
    assert set(certificate.results["source_job"]) == {"UB100001", "UB100002"}


def test_phase08_refuses_conflicting_duplicate_lab_results(tmp_path):
    samples = [f"BK26-{index:03d}SS" for index in range(1, 11)]
    _write_certificate(tmp_path / "UB100001.CSV", samples)
    second = _write_certificate(tmp_path / "UB100002.CSV", samples)
    second.write_bytes(second.read_bytes().replace(b",1.25", b",2.50"))
    ctx: Any = SimpleNamespace(config=SimpleNamespace(phase08_geochem_root=tmp_path))
    soil = pd.DataFrame({"sample_id": samples})

    with pytest.raises(Phase08DataError, match="conflicting results"):
        Phase08OrientationGeochem()._read_lab(ctx, soil)


def test_phase08_retains_incidental_reassays_as_qaqc_instead_of_primary_values(tmp_path):
    samples = [f"BK26-{index:03d}SS" for index in range(1, 11)]
    _write_certificate(tmp_path / "UB100001.CSV", samples)
    repeat = _write_certificate(tmp_path / "UB100002.CSV", [samples[0], "RC-001", "RC-002"])
    repeat.write_bytes(
        repeat.read_bytes().replace(b"FAA505", b"FAA506").replace(b",1.25", b",2.50")
    )
    ctx: Any = SimpleNamespace(config=SimpleNamespace(phase08_geochem_root=tmp_path))
    phase = Phase08OrientationGeochem()
    certificate = phase._read_lab(ctx, pd.DataFrame({"sample_id": samples}))
    assert certificate.job == "UB100001"
    assert certificate.results.value_ppm.eq(1.25).all()
    assert phase._lab_repeats is not None and len(phase._lab_repeats) == 1
    assert phase._lab_repeats.iloc[0].duplicate_ppm == 2.50
    assert phase._lab_repeats.iloc[0].verdict == "NOT_COMPARABLE"
    assert phase._lab_repeats.iloc[0].comparison_kind == "inter_method_comparison"


def test_lab_repeats_use_primary_analytes_without_pandas_series_in_numeric_cells(tmp_path):
    from dataclasses import replace

    from mining_pipeline.core.geochemistry import assay_lab, qc_controls, soil_grid

    source = _write_certificate(tmp_path / "UB100001.CSV", ["SOIL-001", "SOIL-002"])
    primary = assay_lab.read_sgs_certificate(source).results
    analytical_repeat = primary.iloc[[0]].copy()
    analytical_repeat["analyte"] = "Au(R)"
    analytical_repeat["value_ppm"] = 999.0
    primary = pd.concat([primary, analytical_repeat], ignore_index=True)
    repeat = assay_lab.read_sgs_certificate(source)
    pairs = soil_grid.repeat_pairs(primary, [repeat], {"SOIL-001", "SOIL-002"})
    assert len(pairs) == 2
    assert pairs.original_ppm.eq(1.25).all()
    assert qc_controls.duplicate_rpd(pairs).verdict.eq("GOOD").all()
    with_repeat = assay_lab.combine_certificates(
        [
            replace(
                repeat,
                results=primary,
                analytes=(*repeat.analytes, replace(repeat.analytes[0], name="Au(R)", variant="R")),
            )
        ]
    )
    wide, tidy = soil_grid.validate_assays(with_repeat, {"SOIL-001", "SOIL-002"})
    assert wide.Au_ppm.eq(1.25).all()
    assert not tidy.loc[tidy.analyte.eq("Au(R)"), "routine"].any()


def test_phase08_stream_keeps_job_level_results_when_method_names_change(tmp_path):
    first_path = _write_certificate(tmp_path / "UB100001.CSV", ["KH-001"])
    second_path = _write_certificate(tmp_path / "UB100002.CSV", ["KH-002"])
    second_path.write_bytes(second_path.read_bytes().replace(b"FAA505", b"FAA506"))
    journal_path = tmp_path / "KH_SS.csv"
    pd.DataFrame(
        {
            "SAMPLE_ID": ["KH-001", "KH-002"],
            "EASTING": [500000, 500100],
            "NORTHING": [5200000, 5200100],
            "SAMPLE_TYPE": ["SS", "SS"],
            "AU_PPM": [1.25, 1.25],
        }
    ).to_csv(journal_path, index=False)
    phase = Phase08OrientationGeochem()
    phase._parsed_certificates = [
        assay_lab.read_sgs_certificate(path) for path in (first_path, second_path)
    ]
    stream = orientation_geochem.read_stream_journal(journal_path)
    ctx = cast(
        Any,
        SimpleNamespace(
            config=SimpleNamespace(
                phase08_geochem_root=tmp_path,
                phase08_journal_root=journal_path,
            )
        ),
    )

    resolved, assay = phase._read_stream_support(ctx, stream)

    assert len(resolved) == 2
    assert assay is not None
    assert phase._stream_lab is not None
    assert {a.method for a in phase._stream_lab.analytes} == {"FAA505", "FAA506"}
    assert phase._stream_lab_results is not None
    assert set(phase._stream_lab_results["source_job"]) == {"UB100001", "UB100002"}


def test_phase08_anomaly_thresholds_are_explicitly_pxrf_derived():
    from mining_pipeline.phases.phase08_orientation_geochem import _pxrf_thresholds

    wide = pd.DataFrame(
        {
            "Cu_ppm": [1.0, 1.1, 1.2, 1.3, 1.5, 1.8, 2.0, 50.0],
            "Au_ppm": [0.01, 0.02, None, 0.01, 0.03, 0.02, 0.01, 0.02],
        }
    )

    thresholds = _pxrf_thresholds(wide).set_index("element")

    assert set(thresholds["measurement_method"]) == {"pXRF"}
    assert thresholds.loc["Cu", "readings"] == 8
    assert thresholds.loc["Cu", "max_ppm"] == pytest.approx(50.0)
    assert thresholds.loc["Au", "readings"] == 7


def test_phase08_qaqc_reports_pxrf_as_untested_without_a_comparison():
    phase = Phase08OrientationGeochem()

    report = phase.qaqc(cast(Any, SimpleNamespace()))

    item = _item(report, "Method parameters resolved or declared untested")
    assert item.decision is Decision.PASS
    assert "pXRF UNTESTED" in item.note
    assert "pXRF TESTED" not in item.note


def test_phase08_stream_only_acquisition_satisfies_the_nonempty_gate():
    phase = Phase08OrientationGeochem()
    phase._stream_rows = 12

    report = phase.qaqc(cast(Any, SimpleNamespace()))

    assert _item(report, "Resolved orientation acquisition registered").decision is Decision.PASS
    assert _item(report, "Orientation soil register ingested").decision is Decision.PENDING
