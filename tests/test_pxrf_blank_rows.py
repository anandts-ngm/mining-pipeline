import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import normalization, pxrf, pxrf_readers


@pytest.mark.parametrize("dialect", ["csv", "csv_preamble", "xlsx"])
def test_blank_source_rows_are_not_acquisitions_and_partial_records_survive(tmp_path, dialect):
    frame = pd.DataFrame(
        {
            "Sample ID": ["H-1", None, "H-PARTIAL", " ", "H-1", None],
            "Units": ["PPM", None, None, "\t", "PPM", None],
            "Cu Concentration": [120, None, None, " ", 340, 80],
            "Cu Error1s": [5, None, None, " ", 8, 4],
        }
    )
    if dialect == "xlsx":
        source = tmp_path / "readings.xlsx"
        frame.to_excel(source, index=False)
        source_rows = [2, 4, 6, 7]
    else:
        source = tmp_path / "readings.csv"
        prefix = "sep=,\n" if dialect == "csv_preamble" else ""
        source.write_text(
            prefix + frame.to_csv(index=False, lineterminator="\n"), encoding="utf-8-sig"
        )
        source_rows = [3, 5, 7, 8] if prefix else [2, 4, 6, 7]

    export = pxrf_readers.read_vanta_export(source)
    assert export.readings.source_record.tolist() == source_rows
    assert export.results.source_record.tolist() == source_rows
    assert export.readings.reading_index.tolist() == [1, 2, 3, 4]
    assert export.readings.reading_key.is_unique
    assert export.readings.sample_code.iloc[0] == export.readings.sample_code.iloc[2] == "H-1"
    assert export.readings.sample_code.iloc[1] == "H-PARTIAL"
    np.testing.assert_allclose(
        export.results.concentration_ppm, [120, np.nan, 340, 80], equal_nan=True
    )
    assert export.results.missing.tolist() == [False, True, False, False]
    assert export.results.error_1s_ppm.tolist()[::2] == [5, 8]


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_all_blank_acquisition_table_is_rejected(tmp_path, suffix):
    frame = pd.DataFrame({"Cu Concentration": [None, " "], "Cu Error1s": [None, "\t"]})
    source = tmp_path / f"blank.{suffix}"
    if suffix == "csv":
        source.write_text(frame.to_csv(index=False, lineterminator="\n"), encoding="utf-8-sig")
    else:
        frame.to_excel(source, index=False)
    with pytest.raises(pxrf.PXRFError, match="holds no readings"):
        pxrf_readers.read_vanta_export(source)


@pytest.mark.parametrize("cover", ["empty", "null", "whitespace", "schema_only"])
def test_screening_workbook_searches_past_empty_cover_and_preserves_partial_readings(
    tmp_path, cover
):
    source = tmp_path / "screening.xlsx"
    covers = {
        "empty": pd.DataFrame(),
        "null": pd.DataFrame({"Notes": [None]}),
        "whitespace": pd.DataFrame({"Notes": [" \t"]}),
        "schema_only": pd.DataFrame(columns=["Sample_ID", "Cu_ppm"]),
    }
    with pd.ExcelWriter(source) as writer:
        covers[cover].to_excel(writer, sheet_name="Cover", index=False)
        pd.DataFrame(
            {
                "Sample_ID": ["A", None, "PARTIAL", "B"],
                "Cu_ppm": [5, None, None, 10],
                "QA_Type": ["Primary", None, None, "Dub"],
            }
        ).to_excel(writer, sheet_name="All_classified", startrow=3, index=False)

    export = pxrf_readers.read_screening_workbook(source)
    assert export.readings.sample_code.tolist() == ["A", "PARTIAL", "B"]
    assert export.readings.source_record.tolist() == [5, 7, 8]
    assert export.results.source_record.tolist() == [5, 7, 8]
    assert export.results.source_sheet.tolist() == ["All_classified"] * 3
    np.testing.assert_allclose(export.results.concentration_ppm, [5, np.nan, 10], equal_nan=True)
    assert export.results.missing.tolist() == [False, True, False]
    assert export.results.detection_limit_ppm.isna().all()

    data = normalization.normalize_pxrf(source, cache_root=tmp_path / "cache")
    assert data.frame("readings").source_record.tolist() == [5, 7, 8]
    assert normalization.normalize_pxrf(source, cache_root=tmp_path / "cache").cache_reused


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_empty_screening_source_is_rejected_after_candidate_search(tmp_path, suffix):
    source = tmp_path / f"blank.{suffix}"
    frame = pd.DataFrame({"Sample_ID": [None, " "], "Cu_ppm": [None, "\t"]})
    if suffix == "csv":
        frame.to_csv(source, index=False)
    else:
        with pd.ExcelWriter(source) as writer:
            pd.DataFrame({"Notes": [None]}).to_excel(writer, sheet_name="Cover", index=False)
            frame.to_excel(writer, sheet_name="Readings", index=False)
    with pytest.raises(pxrf.PXRFError, match="holds no readings"):
        pxrf_readers.read_screening_workbook(source)
