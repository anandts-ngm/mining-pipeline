"""Physical depth coverage stays distinct from repeated analytical acquisitions."""

from __future__ import annotations

import hashlib
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import orientation_geochem
from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem


def _journal():
    return pd.DataFrame(
        {
            "sample_id": ["A", "B"],
            "depth_from": [10.0, 10.0],
            "depth_to": [20.0, 20.0],
            "control_kind": ["field", "field"],
            "source_record": [2, 3],
        }
    )


def _readings():
    return pd.DataFrame(
        {
            "sample_id": ["A", "A", "B"],
            "reading_key": ["r1", "r2", "r3"],
            "Cu_ppm": [10.0, 30.0, 100.0],
            "control_kind": ["field"] * 3,
            "Cu_censored": [False] * 3,
            "Cu_missing": [False] * 3,
            "source_record": [7, 8, 9],
        }
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_two_samples_three_readings_have_equal_physical_sample_weight(reverse):
    journal = _journal()
    readings = _readings().iloc[::-1].reset_index(drop=True) if reverse else _readings()
    original_journal, original_readings = journal.copy(deep=True), readings.copy(deep=True)
    result = orientation_geochem.depth_response(journal, readings, elements=("Cu", "Au"))
    assert result.samples.tolist() == [2]
    assert result.Cu_median_ppm.tolist() == [60.0]
    assert result.Au_median_ppm.isna().all()
    assert result.readings.tolist() == [3]
    samples = result.attrs["sample_responses"].set_index("sample_id")
    assert samples.Cu_median_ppm.to_dict() == {"A": 20.0, "B": 100.0}
    assert samples.Cu_detected_readings.to_dict() == {"A": 2, "B": 1}
    assert samples.loc["A", "Cu_min_ppm"] == 10 and samples.loc["A", "Cu_max_ppm"] == 30
    assert set(result.attrs["reading_records"].reading_key) == {"r1", "r2", "r3"}
    assert "descriptive" in result.attrs["response_policy"]
    assert "calibration" in result.attrs["response_policy"]
    pd.testing.assert_frame_equal(journal, original_journal)
    pd.testing.assert_frame_equal(readings, original_readings)


def test_repeat_policy_keeps_censor_overlimit_missing_and_qc_rejections_inspectable():
    readings = pd.DataFrame(
        {
            "sample_id": ["A"] * 6 + ["B"],
            "reading_key": [f"r{i}" for i in range(7)],
            "control_kind": ["field", "field", "field", "field", "blank", "field", "field"],
            "Cu_ppm": [10, 5, 1000, None, 999, 500, 100],
            "Cu_censored": [False, True, False, False, False, False, False],
            "Cu_over_limit": [False, False, True, False, False, False, False],
            "Cu_missing": [False, False, False, True, False, False, False],
            "Cu_result_flags": [None, None, None, None, None, "instrument_error", None],
            "Cu_detection_limit_ppm": [1, 5, None, None, 1, 1, 1],
            "Mo_ppm": [None] * 6 + [2.0],
        }
    )
    result = orientation_geochem.depth_response(_journal(), readings, elements=("Cu", "Mo", "Au"))
    assert result.samples.tolist() == [2]
    assert result.Cu_median_ppm.tolist() == [55.0]
    assert result.Mo_median_ppm.tolist() == [2.0]
    assert result.Mo_responding_samples.tolist() == [1]
    assert result.Au_median_ppm.isna().all()
    sample = result.attrs["sample_responses"].set_index("sample_id").loc["A"]
    assert sample.Cu_detected_readings == 1
    assert sample.Cu_censored_readings == sample.Cu_over_limit_readings == 1
    assert sample.Cu_missing_readings == 1 and sample.Cu_qc_excluded_readings == 2
    pd.testing.assert_frame_equal(result.attrs["reading_records"], readings)


def test_depth_coverage_deduplicates_physical_support_and_rejects_conflicting_depths():
    journal = pd.concat([_journal(), _journal().iloc[:1]], ignore_index=True)
    result = orientation_geochem.depth_response(journal, _readings(), elements=("Cu",))
    assert result.samples.tolist() == [2] and result.Cu_median_ppm.tolist() == [60.0]
    journal.loc[2, "depth_to"] = 30
    with pytest.raises(orientation_geochem.OrientationGeochemError, match="conflicting.*depth"):
        orientation_geochem.depth_response(journal, _readings(), elements=("Cu",))


def test_absent_optional_analytes_leave_physical_depth_support_and_null_responses():
    result = orientation_geochem.depth_response(_journal(), None, elements=("Cu", "Au"))
    assert result.samples.tolist() == [2]
    assert result.readings.tolist() == [0]
    assert result.filter(like="_median_ppm").isna().all(axis=None)
    assert result.attrs["sample_responses"].Cu_detected_readings.tolist() == [0, 0]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("qc_eligible", False),
        ("Cu_qc_eligible", False),
        ("status", "FAIL"),
        ("Cu_status", "invalid"),
    ],
)
def test_declared_ineligible_or_failed_readings_do_not_contribute(field, value):
    readings = _readings()
    readings[field] = pd.Series([None, value, None], dtype="object")
    result = orientation_geochem.depth_response(_journal(), readings, elements=("Cu",))
    assert result.Cu_median_ppm.tolist() == [55.0]
    assert result.attrs["sample_responses"].Cu_qc_excluded_readings.tolist() == [1, 0]


def test_journal_declared_control_cannot_contribute_as_unknown_instrument_ground():
    journal = _journal()
    journal.loc[1, "control_kind"] = "blank"
    readings = _readings()
    readings.loc[2, "control_kind"] = "unknown"
    result = orientation_geochem.depth_response(journal, readings, elements=("Cu",))
    assert result.samples.tolist() == [2]
    assert result.Cu_median_ppm.tolist() == [20.0]
    assert result.Cu_responding_samples.tolist() == [1]


def test_censored_nan_is_not_relabelled_missing_and_duplicate_acquisition_is_rejected():
    readings = _readings()
    readings.loc[1, "Cu_ppm"] = None
    readings.loc[1, "Cu_censored"] = True
    result = orientation_geochem.depth_response(_journal(), readings, elements=("Cu",))
    sample = result.attrs["sample_responses"].iloc[0]
    assert sample.Cu_censored_readings == 1 and sample.Cu_missing_readings == 0
    readings.loc[1, "reading_key"] = "r1"
    with pytest.raises(orientation_geochem.OrientationGeochemError, match="acquisition"):
        orientation_geochem.depth_response(_journal(), readings, elements=("Cu",))


def test_explicit_missing_false_is_preserved_when_a_response_is_withheld():
    readings = _readings()
    readings.loc[1, "Cu_ppm"] = None
    readings.loc[1, "Cu_missing"] = False
    readings.loc[1, "Cu_status"] = "instrument_error"
    result = orientation_geochem.depth_response(_journal(), readings, elements=("Cu",))
    sample = result.attrs["sample_responses"].iloc[0]
    assert sample.Cu_missing_readings == 0 and sample.Cu_qc_excluded_readings == 1


@pytest.mark.parametrize("repeat_kind", ["none", "censored", "blank", "unattributed", "partial"])
def test_public_phase08_workbook_separates_samples_and_acquisitions_with_source_lineage(
    tmp_path, repeat_kind
):
    journal = tmp_path / "journal.xlsx"
    with pd.ExcelWriter(journal) as workbook:
        pd.DataFrame(
            {
                "Master Sample ID": ["BK26-001S", "BK26-002S"],
                "QA_QC": ["Primary"] * 2,
                "Depth from cm": [10.0] * 2,
                "Depth to cm": [20.0] * 2,
                "Soil horizon": ["B"] * 2,
                "Grid/Line": ["L1"] * 2,
            }
        ).to_excel(workbook, sheet_name="05_Soil_Хөрс", index=False)
        pd.DataFrame(columns=["Master Sample ID"]).to_excel(
            workbook, sheet_name="03_heavy_mineral", index=False
        )
    source = tmp_path / "pxrf.xlsx"
    repeated = repeat_kind in {"censored", "blank"}
    censored_repeat = repeat_kind == "censored"
    count = 4 if repeated else 3
    measurements = pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * count,
            "Reading #": range(1, count + 1),
            "Date": ["2026-09-01"] * count,
            "Time": ["11:00:00"] * count,
            "Units": ["PPM"] * count,
            "Sample ID": ["BK26-001S", "BK26-001S", "BK26-002S"]
            + (["BK26-001S"] if repeated else []),
            "Sampling QA/QC": ["Primary"] * 3
            + (["Blank" if repeat_kind == "blank" else "Primary"] if repeated else []),
            "Cu Concentration": [10.0, 30.0, 100.0]
            + (["<5" if censored_repeat else 999.0] if repeated else []),
            "Cu Error1s": [1.0] * count,
        }
    )
    if repeat_kind in {"unattributed", "partial"}:
        measurements.rename(columns={"Cu Concentration": "Cu_ppm"}, inplace=True)
    if repeat_kind == "partial":
        measurements.rename(columns={"Sample ID": "Sample_ID"}, inplace=True)
        measurements.loc[1, "Sample_ID"] = None
    measurements.to_excel(source, index=False)
    before = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, journal)
    }
    root = tmp_path / "outputs"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="repeated-reading",
        phase_dir=lambda _: root,
        config=SimpleNamespace(
            phase08_journal_root=journal,
            phase08_pxrf_root=source,
            phase08_geochem_root=None,
            register_prefix="Observed",
            data_prefix="Observed",
            target_epsg=32649,
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="Test"),
        ),
    )
    phase = Phase08OrientationGeochem()
    result = phase.run(context)
    assert result.status == "ok"
    assert phase._pxrf_configured and phase._pxrf_parsed
    path = root / "02_Depth_Horizon_Mesh" / "Observed_Depth_Horizon_Mesh_Tests.xlsx"
    bands = pd.read_excel(path, sheet_name="depth_bands")
    assert bands.samples.tolist() == [2]
    assert bands.readings.tolist() == [
        0 if repeat_kind == "unattributed" else 2 if repeat_kind == "partial" else count
    ]
    if repeat_kind == "unattributed":
        assert bands.Cu_median_ppm.isna().all()
    else:
        assert bands.Cu_median_ppm.tolist() == [55.0 if repeat_kind == "partial" else 60.0]
    sample_responses = pd.read_excel(path, sheet_name="sample_responses")
    if repeat_kind == "unattributed":
        assert sample_responses.Cu_median_ppm.isna().all()
    else:
        assert sample_responses.Cu_median_ppm.tolist() == [
            10.0 if repeat_kind == "partial" else 20.0,
            100.0,
        ]
    depth_records = pd.read_excel(path, sheet_name="sample_depth_records")
    assert depth_records.source_record.tolist() == [2, 3]
    assert depth_records.source_sheet.tolist() == ["05_Soil_Хөрс"] * 2
    assert depth_records.source_sha256.tolist() == [before[journal.name]] * 2
    readings = pd.read_excel(path, sheet_name="pxrf_readings")
    tidy = pd.read_excel(path, sheet_name="pxrf_results")
    assert readings.reading_key.nunique() == count and set(tidy.reading_key) == set(
        readings.reading_key
    )
    assert tidy.source_record.tolist() == list(range(2, count + 2))
    assert tidy.censored.sum() == int(censored_repeat)
    assert sample_responses.Cu_missing_readings.sum() == 0
    assert sample_responses.Cu_qc_excluded_readings.sum() == int(repeat_kind == "blank")
    if censored_repeat:
        bounded = tidy[tidy.censored].iloc[0]
        assert bounded.raw_value == "<5" and bounded.detection_limit_ppm == 5
        assert pd.isna(bounded.concentration_ppm) and not bounded.missing
        assert sample_responses.Cu_censored_readings.tolist() == [1, 0]
    policy = pd.read_excel(path, sheet_name="response_policy")
    assert policy.qualification.tolist() == ["diagnostic_only"]
    assert "calibration" in policy.policy.iloc[0]
    if repeat_kind in {"unattributed", "partial"}:
        response = pd.read_excel(path, sheet_name="response_readings")
        unattributed = 3 if repeat_kind == "unattributed" else 1
        assert response.sample_id.isna().sum() == readings.sample_code.isna().sum() == unattributed
        assert not response.sample_id.dropna().isin(["NAN", "NONE"]).any()
        assert set(response.reading_key) == set(readings.reading_key)
        assert tidy.concentration_ppm.tolist() == [10.0, 30.0, 100.0]
        assert any(
            f"{unattributed} parsed pXRF acquisition(s) lack" in note for note in phase._notes
        )
        contracts = pd.read_excel(path, sheet_name="source_contracts")
        assert len(contracts) > 0 and contracts.scientific_contract.notna().all()
    if repeat_kind == "unattributed":
        matrix = pd.read_excel(
            root / "06_Recommended_Method" / "Observed_Method_Decision_Matrix.xlsx",
            sheet_name="decision_matrix",
        ).set_index("parameter")
        assert matrix.loc["pXRF use", "status"] == "UNTESTED"
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, journal)
    } == before


@pytest.mark.parametrize(
    ("reader", "media", "mutation"),
    [
        (orientation_geochem.read_soil_journal, "soil", "replace"),
        (orientation_geochem.read_stream_journal, "stream", "append"),
        (orientation_geochem.read_heavy_mineral_journal, "heavy", "replace"),
    ],
)
def test_csv_journal_snapshot_survives_source_change(
    tmp_path, monkeypatch, reader, media, mutation
):
    source = tmp_path / "journal.csv"
    original = (
        "\ufeffsample_id,easting,northing,sample_type,description\n"
        f'BK26-001S,500000,5500000,{media},"first\nquoted record"\n'
        "\n"
        f"BK26-002S,500100,5500000,{media},second\n"
    ).encode()
    replacement = (
        "sample_id,easting,northing,sample_type,description\n"
        f"BK26-999S,600000,5600000,{media},replacement\n"
    ).encode()
    changed = (
        original + f"BK26-003S,500200,5500000,{media},appended\n".encode()
        if mutation == "append"
        else replacement
    )
    source.write_bytes(original)
    archive = tmp_path / "original.csv"
    archive.write_bytes(original)
    read_csv = pd.read_csv

    def read_and_change(*args, **kwargs):
        frame = read_csv(*args, **kwargs)
        source.write_bytes(changed)
        return frame

    monkeypatch.setattr(pd, "read_csv", read_and_change)
    frame = reader(source)

    assert frame.source_sha256.tolist() == [hashlib.sha256(original).hexdigest()] * 2
    assert frame.sample_id.tolist() == ["BK26-001S", "BK26-002S"]
    assert frame.easting.tolist() == [500000, 500100]
    assert frame.description.tolist() == ["first\nquoted record", "second"]
    assert frame.source_record.tolist() == [2, 4]
    assert frame.source_sheet.tolist() == ["CSV"] * 2
    assert frame.source_path.tolist() == [str(source.resolve())] * 2
    assert archive.read_bytes() == original and source.read_bytes() == changed


def _snapshot_journal_bytes(*, replacement=False):
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as workbook:
        pd.DataFrame(
            {
                "Master Sample ID": ["BK26-999S"]
                if replacement
                else ["BK26-001S", None, "BK26-002S"],
                "QA_QC": ["Primary"] if replacement else ["Primary", None, "Primary"],
                "Depth from cm": [50.0] if replacement else [10.0, None, 10.0],
                "Depth to cm": [60.0] if replacement else [20.0, None, 20.0],
                "Soil horizon": ["C"] if replacement else ["B", None, "B"],
                "Grid/Line": ["new"] if replacement else ["L1", None, "L1"],
            }
        ).to_excel(
            workbook,
            sheet_name="05_Soil_Хөрс",
            index=False,
            startrow=0 if replacement else 2,
        )
        pd.DataFrame(columns=["Master Sample ID"]).to_excel(
            workbook, sheet_name="03_heavy_mineral", index=False
        )
    return buffer.getvalue()


def _change_xlsx_during_read(monkeypatch, source, replacement, boundary):
    changed = False
    read_excel = pd.read_excel
    sheet_names = pd.ExcelFile.sheet_names.fget
    assert sheet_names is not None

    def change_once():
        nonlocal changed
        if not changed:
            source.write_bytes(replacement)
            changed = True

    def read_and_change(*args, **kwargs):
        frame = read_excel(*args, **kwargs)
        if (boundary == "header" and kwargs.get("header") is None) or (
            boundary == "values" and kwargs.get("header") is not None
        ):
            change_once()
        return frame

    def names_and_change(workbook):
        names = sheet_names(workbook)
        if boundary == "catalog":
            change_once()
        return names

    monkeypatch.setattr(pd, "read_excel", read_and_change)
    monkeypatch.setattr(pd.ExcelFile, "sheet_names", property(names_and_change))


@pytest.mark.parametrize("boundary", ["catalog", "header", "values"])
def test_xlsx_journal_snapshot_survives_source_change(tmp_path, monkeypatch, boundary):
    source = tmp_path / "journal.xlsx"
    original = _snapshot_journal_bytes()
    replacement = _snapshot_journal_bytes(replacement=True)
    source.write_bytes(original)
    archive = tmp_path / "original.xlsx"
    archive.write_bytes(original)
    _change_xlsx_during_read(monkeypatch, source, replacement, boundary)

    frame = orientation_geochem.read_soil_journal(source)

    assert frame.sample_id.tolist() == ["BK26-001S", "BK26-002S"]
    assert frame.depth_from.tolist() == [10.0, 10.0]
    assert frame.depth_to.tolist() == [20.0, 20.0]
    assert frame.horizon.tolist() == ["B", "B"]
    assert frame.source_record.tolist() == [4, 6]
    assert frame.source_sheet.tolist() == ["05_Soil_Хөрс"] * 2
    assert frame.source_path.tolist() == [str(source.resolve())] * 2
    assert frame.source_sha256.tolist() == [hashlib.sha256(original).hexdigest()] * 2
    assert archive.read_bytes() == original and source.read_bytes() == replacement


@pytest.mark.parametrize("boundary", ["csv", "header", "values"])
def test_phase08_product_binds_journal_snapshot_during_source_change(
    tmp_path, monkeypatch, boundary
):
    source = tmp_path / ("journal.csv" if boundary == "csv" else "journal.xlsx")
    if boundary == "csv":
        original = (
            b"sample_id,easting,northing,sample_type,description\n"
            b"BK26-001S,,,soil,first\n\nBK26-002S,,,soil,second\n"
        )
        replacement = (
            b"sample_id,easting,northing,sample_type,description\nBK26-999S,,,soil,replacement\n"
        )
        read_csv = pd.read_csv
        changed = False

        def read_and_change(*args, **kwargs):
            nonlocal changed
            frame = read_csv(*args, **kwargs)
            if not changed:
                source.write_bytes(replacement)
                changed = True
            return frame

        monkeypatch.setattr(pd, "read_csv", read_and_change)
    else:
        original = _snapshot_journal_bytes()
        replacement = _snapshot_journal_bytes(replacement=True)
        _change_xlsx_during_read(monkeypatch, source, replacement, boundary)
    source.write_bytes(original)
    archive = tmp_path / f"original{source.suffix}"
    archive.write_bytes(original)
    root = tmp_path / "outputs"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="source-snapshot",
        phase_dir=lambda _: root,
        config=SimpleNamespace(
            phase08_journal_root=source,
            phase08_pxrf_root=None,
            phase08_geochem_root=None,
            register_prefix="Observed",
            data_prefix="Observed",
            target_epsg=32649,
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="Test"),
        ),
    )

    result = Phase08OrientationGeochem().run(context)

    assert result.status == "ok"
    product = root / "01_Orientation_Soil" / "Observed_Orientation_Soil_Register.xlsx"
    delivered = pd.read_excel(product, sheet_name="soil_register")
    assert delivered.sample_id.tolist() == ["BK26-001S", "BK26-002S"]
    assert delivered.source_record.tolist() == ([2, 4] if boundary == "csv" else [4, 6])
    assert delivered.source_sha256.tolist() == [hashlib.sha256(original).hexdigest()] * 2
    assert delivered.source_path.tolist() == [str(source.resolve())] * 2
    if boundary != "csv":
        depths = pd.read_excel(
            root / "02_Depth_Horizon_Mesh" / "Observed_Depth_Horizon_Mesh_Tests.xlsx",
            sheet_name="sample_depth_records",
        )
        assert depths.depth_from.tolist() == [10, 10]
        assert depths.depth_to.tolist() == [20, 20]
        assert depths.source_sha256.tolist() == [hashlib.sha256(original).hexdigest()] * 2
    assert archive.read_bytes() == original and source.read_bytes() == replacement
