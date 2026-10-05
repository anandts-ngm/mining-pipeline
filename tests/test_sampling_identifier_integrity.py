from __future__ import annotations

import hashlib

import pandas as pd
import pytest
from openpyxl import Workbook

from mining_pipeline.core.geochemistry.normalization import normalize_sampling


@pytest.mark.parametrize("header", ["sample_id", "SAMPLE_ID", " Sample_ID "])
def test_csv_journal_preserves_lexical_identifiers_and_record_locations(tmp_path, header):
    source = tmp_path / "sampling.csv"
    source.write_text(
        f"{header},easting,northing,length_m,description\n"
        '"001",501001,5201001,1.25,NA\n'
        "\n"
        "1,501002,5201002,NULL,ordinary\n"
        "NA,501003,5201003,0.75,ordinary\n"
        "NULL,501004,5201004,NA,ordinary\n"
        ",501005,5201005,1.5,unidentified\n"
        "001,501006,5201006,2.5,repeat\n",
        encoding="utf8",
    )
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    data = normalize_sampling(source, cache_root=tmp_path / "cache")
    frame = data.frame("samples")
    assert frame.sample_id_raw.tolist() == ["001", "1", "NA", "NULL", "001"]
    assert frame.sample_id.tolist() == ["001", "1", "NA", "NULL", "001"]
    assert frame.source_record.tolist() == [2, 4, 5, 6, 8]
    assert frame.source_sheet.tolist() == ["csv"] * 5
    assert frame.easting.tolist() == [501001, 501002, 501003, 501004, 501006]
    assert frame.length_m.take([0, 2, 4]).tolist() == [1.25, 0.75, 2.5]
    assert frame.length_m.take([1, 3]).isna().all()
    assert pd.isna(frame.remarks.iloc[0])
    assert not frame.sample_id.isna().any() and not frame.sample_id.eq("").any()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    reused = normalize_sampling(source, cache_root=tmp_path / "cache")
    assert reused.cache_reused
    assert reused.frame("samples").sample_id.tolist() == frame.sample_id.tolist()
    assert reused.frame("samples").source_record.tolist() == [2, 4, 5, 6, 8]


@pytest.mark.parametrize("header", ["Master Sample ID", " master SAMPLE id "])
def test_excel_journal_preserves_text_and_numeric_identifier_identity(tmp_path, header):
    source = tmp_path / "sampling.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "01_rock_chip"
    sheet.append(["field register"])
    sheet.append([header, "Easting", "Northing", "Length m", "Remarks"])
    for row in (
        ("001", 501001, 5201001, 1.25, "NA"),
        ("1", 501002, 5201002, "NULL", "ordinary"),
        ("NA", 501003, 5201003, 0.75, "ordinary"),
        ("NULL", 501004, 5201004, "NA", "ordinary"),
        (None, 501005, 5201005, 1.5, "unidentified"),
        (1, 501006, 5201006, 2.5, "numeric integer identifier"),
        ("001", 501007, 5201007, 1.75, "repeat"),
    ):
        sheet.append(row)
    workbook.save(source)
    workbook.close()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    data = normalize_sampling(source, cache_root=tmp_path / "cache")
    frame = data.frame("samples")
    assert frame.sample_id_raw.tolist() == ["001", "1", "NA", "NULL", "1", "001"]
    assert frame.sample_id.tolist() == ["001", "1", "NA", "NULL", "1", "001"]
    assert frame.source_record.tolist() == [3, 4, 5, 6, 8, 9]
    assert frame.source_sheet.tolist() == ["01_rock_chip"] * 6
    assert frame.easting.tolist() == [501001, 501002, 501003, 501004, 501006, 501007]
    assert frame.length_m.take([0, 2, 4, 5]).tolist() == [1.25, 0.75, 2.5, 1.75]
    assert frame.length_m.take([1, 3]).isna().all()
    assert pd.isna(frame.remarks.iloc[0])
    assert not frame.sample_id.isna().any() and not frame.sample_id.eq("").any()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    reused = normalize_sampling(source, cache_root=tmp_path / "cache")
    assert reused.cache_reused
    assert reused.frame("samples").sample_id.tolist() == frame.sample_id.tolist()
    assert reused.frame("samples").source_record.tolist() == [3, 4, 5, 6, 8, 9]


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_blank_identifiers_do_not_become_empty_join_keys(tmp_path, suffix):
    source = tmp_path / ("sampling" + suffix)
    if suffix == ".csv":
        source.write_text(
            'sample_id,easting,northing\n"   ",501001,5201001\n001,501002,5201002\n,501003,5201003\n',
            encoding="utf8",
        )
    else:
        pd.DataFrame(
            {
                "Master Sample ID": ["   ", "001", None],
                "Easting": [501001, 501002, 501003],
                "Northing": [5201001, 5201002, 5201003],
            }
        ).to_excel(source, sheet_name="01_rock_chip", index=False)
    frame = normalize_sampling(source, cache_root=tmp_path / "cache").frame("samples")
    assert frame.sample_id_raw.tolist() == ["001"]
    assert frame.sample_id.tolist() == ["001"]
    assert frame.easting.tolist() == [501002]
    assert frame.source_record.tolist() == [3]
