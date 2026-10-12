"""The rock-chip and orientation journals are read through one sheet and CSV adapter."""

from __future__ import annotations

import pandas as pd

from mining_pipeline.core.geochemistry import orientation_geochem, rock_sampling


def _workbook(path, soil_rows, rock_rows):
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame(soil_rows).to_excel(writer, sheet_name="05_Soil_Хөрс", index=False, startrow=2)
        pd.DataFrame(rock_rows).to_excel(writer, sheet_name="06_Цэглэн", index=False)
    return path


def test_centimetre_depth_headers_keep_their_values_header_and_unit(tmp_path):
    path = _workbook(
        tmp_path / "journal.xlsx",
        [
            {
                "Master Sample ID": "BK26-001S",
                "QA_QC": "Primary",
                "Depth from cm": 10.0,
                "Depth to cm": 30.0,
            },
            {
                "Master Sample ID": "BK26-002S",
                "QA_QC": "Primary",
                "Depth from cm": 20.0,
                "Depth to cm": 40.0,
            },
        ],
        [{"Master Sample ID": "BK26-100RC"}],
    )

    soil = orientation_geochem.read_soil_journal(path)

    # Values stay in the unit the header declares; nothing is rescaled from their magnitude.
    assert soil.depth_from.tolist() == [10.0, 20.0]
    assert soil.depth_to.tolist() == [30.0, 40.0]
    assert soil.source_depth_from_header.tolist() == ["Depth from cm"] * 2
    assert soil.source_depth_from_unit.tolist() == ["cm"] * 2
    assert soil.source_depth_to_unit.tolist() == ["cm"] * 2
    assert soil.depth_unit_status.tolist() == ["source_declared_unvalidated"] * 2
    # Excel rows: the header sits on row 3, so the samples are rows 4 and 5.
    assert soil.source_record.tolist() == [4, 5]
    columns = soil.columns.tolist()
    assert columns.index("source_depth_to_unit") + 1 == columns.index("source_record")


def test_both_journals_keep_a_literal_na_sample_name(tmp_path):
    path = _workbook(
        tmp_path / "journal.xlsx",
        [
            {"Master Sample ID": "NA", "QA_QC": "Primary", "Easting": 1, "Northing": 2},
            {"Master Sample ID": None, "QA_QC": None, "Easting": None, "Northing": None},
        ],
        [{"Master Sample ID": "NA", "QA_QC": "Routine", "Easting": 1, "Northing": 2}],
    )

    soil = orientation_geochem.read_soil_journal(path)
    rock = rock_sampling.read_sampling_journal(path)

    assert soil.sample_id.tolist() == ["NA"]
    assert rock.sample_id.tolist() == ["NA"]


def test_csv_journals_keep_a_literal_na_sample_name(tmp_path):
    path = tmp_path / "journal.csv"
    path.write_text(
        "sample_id,easting,northing,sample_type\nNA,1,2,soil\n,3,4,soil\n", encoding="utf-8"
    )

    soil = orientation_geochem.read_soil_journal(path)

    assert soil.sample_id.tolist() == ["NA"]
    assert soil.source_record.tolist() == [2]
