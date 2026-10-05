"""Canonical geochemistry retains scientific meaning and original cell identities."""

from __future__ import annotations

import hashlib
import json

import pandas as pd
import pytest

from mining_pipeline.core.datasets.normalized_data import load_dataset
from mining_pipeline.core.datasets.scientific_contract import (
    ScientificDatasetContract,
    ScientificPrerequisiteError,
)
from mining_pipeline.core.geochemistry import assay_lab, normalization, pxrf, rock_sampling


def _vanta(path):
    frame = pd.DataFrame(
        {
            "Reading #": [1, 2, 3],
            " Units": ["%", "PPM", "%"],
            "Cu Concentration": [0.01, 120, "<0.0005"],
            "Cu Error1s": [0.0002, 3, 0.0001],
            "Sample ID": ["A", "B", "BLANK"],
            "Easting": [500000, 500010, 500020],
            "Northing": [5100000] * 3,
        }
    )
    with pd.ExcelWriter(path) as writer:
        frame.to_excel(writer, sheet_name="Readings", index=False)
    return path


def _certificate(path):
    path.write_text(
        '"UB991111 2 8"\nReceived 01-Sep-26,\nReported 02-Sep-26,\n'
        '"BATCH","Cu","Cu","Au"\n"METHOD","ICP","AAS","FA"\n'
        '"LDETECTION","0.5","0.001","1"\n'
        '"UDETECTION","10000","10","10000"\n"UNITS","PPM","%","PPB"\n'
        '"A",100,0.02,<1\n"B",>10000,<0.001,-\n',
        encoding="utf-8",
    )
    return path


def _journal(path):
    frame = pd.DataFrame(
        {
            "Master Sample ID": ["A", None, "B"],
            "QA_QC": ["Primary", None, "Dub"],
            "Easting": [500000, None, 500010],
            "Northing": [5100000, None, 5100010],
            "RL": [1200, None, 1205],
            "Channel width cm": [25, None, 50],
            "From m": [1, None, 0],
            "To m": [3.5, None, 2],
            "Length m": [2.5, None, 2],
        }
    )
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame([["field journal banner"]]).to_excel(
            writer, sheet_name="07_Ховилон", header=False, index=False
        )
        frame.to_excel(writer, sheet_name="07_Ховилон", startrow=3, index=False)
    return path


def test_pxrf_contract_reports_vendor_error_and_units_without_analytical_calibration(tmp_path):
    source = _vanta(tmp_path / "vanta.xlsx")
    data = normalization.normalize_pxrf(source, projected_epsg=32647, cache_root=tmp_path / "cache")
    contract = normalization.pxrf_scientific_contract(data)
    quantity = contract.require_quantity("concentration", unit="ppm", uncertainty_kind="reported")
    assert quantity.uncertainty.field == "error_1s_ppm"
    assert quantity.uncertainty.coverage_probability is None
    assert quantity.uncertainty.basis is not None
    assert "Error1s" in quantity.uncertainty.basis
    assert not quantity.calibration_applied
    assert contract.spatial.processing_crs == "EPSG:32647"
    assert contract.spatial.processing_vertical_datum is None
    assert contract.quality.scientific_validation == "unrecorded"
    with pytest.raises(ScientificPrerequisiteError):
        contract.require_quantity("concentration", calibrated=True)
    with pytest.raises(ScientificPrerequisiteError):
        contract.require_quantity("concentration", uncertainty_kind="standard_deviation")
    with pytest.raises(ScientificPrerequisiteError):
        contract.require_decision_support()


def test_pxrf_each_cell_retains_scale_literal_limit_and_original_sheet_row(tmp_path):
    data = normalization.normalize_pxrf(
        _vanta(tmp_path / "vanta.xlsx"), cache_root=tmp_path / "cache"
    )
    results = data.frame_with_provenance("results")
    assert results.concentration_ppm.iloc[:2].tolist() == pytest.approx([100, 120])
    assert pd.isna(results.concentration_ppm.iloc[2])
    assert results.error_1s_ppm.tolist() == pytest.approx([2, 3, 1])
    assert results.detection_limit_ppm.tolist() == pytest.approx([6, 9, 5])
    assert results.unit_to_ppm_scale.tolist() == [10000, 1, 10000]
    assert results.reported_unit.tolist() == ["%", "PPM", "%"]
    assert results.detection_limit_basis.tolist() == [
        "3*reported_Error1s",
        "3*reported_Error1s",
        "literal_left_censor_bound",
    ]
    assert results.source_sheet.tolist() == ["Readings"] * 3
    assert results.source_record.tolist() == [2, 3, 4]
    assert results.source_column.tolist() == ["Cu Concentration"] * 3
    assert results.raw_value.iloc[2] == "<0.0005"
    assert results.censored.tolist() == [False, False, True]
    assert results._source_id.eq(
        hashlib.sha256((tmp_path / "vanta.xlsx").read_bytes()).hexdigest()
    ).all()
    assert "_source_id" not in data.frame("results")


def test_only_nonfinite_or_negative_vendor_errors_do_not_establish_reported_uncertainty(tmp_path):
    source = tmp_path / "invalid-errors.xlsx"
    pd.DataFrame(
        {
            "Reading #": [1, 2, 3],
            "Units": ["PPM"] * 3,
            "Cu Concentration": [10, 20, 30],
            "Cu Error1s": [float("inf"), -1, None],
        }
    ).to_excel(source, index=False)
    data = normalization.normalize_pxrf(source, cache_root=tmp_path / "cache")
    contract = normalization.pxrf_scientific_contract(data)
    assert contract.require_quantity("concentration", unit="ppm").uncertainty.kind == "unrecorded"
    assert data.frame("results").reported_error.iloc[:2].tolist() == [float("inf"), -1]


def test_processed_richest_sheet_preserves_header_offset_and_blank_source_row(tmp_path):
    source = tmp_path / "screening.xlsx"
    with pd.ExcelWriter(source) as writer:
        pd.DataFrame({"Notes": ["summary"]}).to_excel(writer, sheet_name="Summary", index=False)
        pd.DataFrame(
            {
                "Sample_ID": ["A", None, "B"],
                "Cu_ppm": [5, None, 10],
                "QA_Type": ["Primary", None, "Dub"],
            }
        ).to_excel(writer, sheet_name="All_classified", startrow=3, index=False)
    data = normalization.normalize_pxrf(source, cache_root=tmp_path / "cache")
    readings = data.frame("readings")
    assert readings.source_sheet.tolist() == ["All_classified"] * 3
    assert readings.source_record.tolist() == [5, 6, 7]
    assert readings.loc[readings.sample_code.notna(), "source_record"].tolist() == [5, 7]
    assert data.frame("results").source_record.tolist() == [5, 6, 7]
    contract = normalization.pxrf_scientific_contract(data)
    assert contract.quantities[0].uncertainty.kind == "unrecorded"


def test_native_undocumented_scale_remains_unknown_and_keeps_original_filtered_rows(tmp_path):
    source = tmp_path / "native.xlsx"
    with pd.ExcelWriter(source) as writer:
        pd.DataFrame({"File #": [1, None, 2], "Cu": [0.0014, None, 0.003]}).to_excel(
            writer, sheet_name="Native", startrow=2, index=False
        )
    data = normalization.normalize_pxrf(
        source, native_table=True, sheet_name="Native", cache_root=tmp_path / "cache"
    )
    readings, results = data.frame("readings"), data.frame("results")
    assert readings.source_record.tolist() == [4, 6]
    assert readings.source_sheet.tolist() == ["Native", "Native"]
    assert results.source_record.tolist() == [4, 6]
    assert results.reported_value.tolist() == [0.0014, 0.003]
    assert results.concentration_ppm.isna().all()
    assert results.unit_to_ppm_scale.isna().all()
    contract = normalization.pxrf_scientific_contract(data)
    assert contract.require_quantity("concentration", unit="ppm").calibration_applied is False
    assert next(q for q in contract.quantities if q.name == "reported_native_value").unit is None
    assert contract.spatial.processing_crs is None


def test_csv_backup_keeps_repeated_header_record_positions_and_unknown_error_unit(tmp_path):
    source = tmp_path / "backup.csv"
    source.write_text(
        "session backup\nFile #,Cu,Zn,Fe,Mn,As,Cu Err\n1,1,2,3,4,5,0.2\n\nFile #,Cu,Zn,Fe,Mn,As,Cu Err\n2,6,7,8,9,10,0.3\n",
        encoding="utf-8",
    )
    data = normalization.normalize_pxrf(source, cache_root=tmp_path / "cache")
    assert data.frame("readings").source_record.tolist() == [3, 6]
    copper = data.frame("results").query("element == 'Cu'")
    assert copper.source_record.tolist() == [3, 6]
    assert copper.reported_error.tolist() == pytest.approx([0.2, 0.3])
    assert copper.error_1s_ppm.isna().all()
    contract = normalization.pxrf_scientific_contract(data)
    assert next(q for q in contract.quantities if q.name == "reported_native_error").unit is None


def test_pxrf_csv_locators_include_preamble_blank_records_and_quoted_multiline_cells(tmp_path):
    source = tmp_path / "vanta.csv"
    source.write_bytes(
        b"sep=,\r\n\r\nReading #,Units,Cu Concentration,Cu Error1s,Notes\r\n"
        b'1,PPM,10,1,first\r\n\r\n2,PPM,20,2,"two\r\nlines"\r\n'
    )
    data = normalization.normalize_pxrf(source, cache_root=tmp_path / "cache")
    assert data.frame("readings").source_record.tolist() == [4, 6]
    results = data.frame("results")
    assert results.source_record.tolist() == [4, 6]
    assert results.concentration_ppm.tolist() == [10, 20]


def test_sampling_csv_locators_keep_blank_and_multiline_record_positions(tmp_path):
    source = tmp_path / "journal.csv"
    source.write_bytes(
        b"sample_id,easting,northing,length_m,description\r\n"
        b"A,500000,5100000,2,first\r\n\r\n"
        b'B,500010,5100010,3,"two\r\nlines"\r\n'
        b"C,500020,5100020,4,last\r\n"
    )
    data = normalization.normalize_sampling(source, cache_root=tmp_path / "cache")
    samples = data.frame("samples")
    assert samples.source_record.tolist() == [2, 4, 5]
    assert samples.length_m.tolist() == [2, 3, 4]
    assert samples.sample_id.tolist() == ["A", "B", "C"]


def test_assay_contract_preserves_method_unit_censoring_limits_and_cell_locator(tmp_path):
    source = _certificate(tmp_path / "UB991111.csv")
    data = normalization.normalize_assays(source, cache_root=tmp_path / "cache")
    results = data.frame_with_provenance("results")
    first = results[results.sample_id.eq("A")]
    assert first.value_ppm.tolist() == pytest.approx([100, 200, 0.001])
    assert first.reported_unit.tolist() == ["PPM", "%", "PPB"]
    assert first.unit_to_ppm_scale.tolist() == [1, 10000, 0.001]
    assert first.source_record.tolist() == [9, 9, 9]
    assert first.analyte_column.tolist() == [1, 2, 3]
    assert first.source_sheet.tolist() == ["csv"] * 3
    assert first.censored.tolist() == [False, False, True]
    assert results.loc[results.sample_id.eq("B"), "over_limit"].tolist() == [True, False, False]
    assert results.raw_value.tolist() == ["100", "0.02", "<1", ">10000", "<0.001", "-"]
    contract = normalization.assay_scientific_contract(data)
    assert contract.require_quantity("concentration", unit="ppm").uncertainty.kind == "unrecorded"
    assert contract.spatial.support_kind == "nonspatial"
    assert any(
        locator.fields == ("source_sheet", "source_record", "analyte_column")
        for locator in contract.original_record_locators
    )


def test_sampling_contract_preserves_source_rows_cm_and_unknown_spatial_datum(tmp_path):
    data = normalization.normalize_sampling(
        _journal(tmp_path / "journal.xlsx"), cache_root=tmp_path / "cache"
    )
    frame = data.frame_with_provenance("samples")
    assert frame.source_record.tolist() == [5, 7]
    assert frame.source_sheet.tolist() == ["07_Ховилон"] * 2
    assert frame._source_record.tolist() == [1, 2]
    assert frame.channel_width_cm.tolist() == [25, 50]
    assert frame.length_m.tolist() == [2.5, 2]
    assert frame.control_kind.tolist() == ["field", "field_duplicate"]
    contract = normalization.sampling_scientific_contract(data)
    assert contract.require_quantity("channel_width", unit="cm").field == "channel_width_cm"
    assert contract.require_quantity("sample_length", unit="m").field == "length_m"
    assert contract.spatial.processing_crs is None
    assert contract.spatial.processing_vertical_datum is None
    with pytest.raises(ScientificPrerequisiteError):
        contract.require_spatial(horizontal=True, vertical=True)


@pytest.mark.parametrize("family", ["pxrf", "assay", "sampling"])
def test_public_domain_readers_add_contract_attrs_without_transport_columns(tmp_path, family):
    cache = tmp_path / "cache"
    if family == "pxrf":
        export = pxrf.read_pxrf(_vanta(tmp_path / "vanta.xlsx"), cache_root=cache)
        frames = [export.readings, export.results]
    elif family == "assay":
        frames = [
            assay_lab.read_sgs_certificate(
                _certificate(tmp_path / "UB991111.csv"), cache_root=cache
            ).results
        ]
    else:
        frames = [
            rock_sampling.read_sampling_journal(
                _journal(tmp_path / "journal.xlsx"), cache_root=cache
            )
        ]
    for frame in frames:
        assert "_source_id" not in frame and "_source_record" not in frame
        contract = ScientificDatasetContract.model_validate_json(
            json.dumps(frame.attrs["scientific_contract"])
        )
        assert contract.provenance.source_id
        assert contract.quality.decision_qualification == "unrecorded"
        assert frame.attrs["normalized_dataset"]


def test_geochemistry_portable_package_keeps_contract_after_original_source_removed(tmp_path):
    source = _vanta(tmp_path / "vanta.xlsx")
    data = normalization.normalize_pxrf(source, cache_root=tmp_path / "cache")
    expected = normalization.pxrf_scientific_contract(data).fingerprint()
    source.unlink()
    portable = load_dataset(data.directory, family="geochemistry_pxrf")
    assert normalization.pxrf_scientific_contract(portable).fingerprint() == expected
    assert portable.frame_with_provenance("results").source_record.tolist() == [2, 3, 4]


def test_mutable_caller_frame_cannot_redeclare_published_pxrf_units(tmp_path):
    source = _vanta(tmp_path / "vanta.xlsx")
    data = normalization.normalize_pxrf(source, projected_epsg=32647, cache_root=tmp_path / "cache")
    expected = normalization.pxrf_scientific_contract(data)
    data.tables["results"]["reported_unit"] = "ppm"
    assert normalization.pxrf_scientific_contract(data) == expected
