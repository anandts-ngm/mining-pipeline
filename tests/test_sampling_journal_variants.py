from __future__ import annotations

import pandas as pd

from mining_pipeline.core.geochemistry import orientation_geochem, rock_sampling


def test_compact_artsat_journal_sheets_are_ingested(tmp_path):
    workbook = tmp_path / "Artsat_all sampling.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame(
            [
                {
                    "Master Sample ID": "AR26-001-2RC",
                    "QA_QC": "Routine sample",
                    "Easting": 501000,
                    "Northing": 5201000,
                    "Sample mode (chip/channel)": "chip",
                },
                {
                    "Master Sample ID": "AR26-002-1RC",
                    "QA_QC": "Dub",
                    "Easting": 501010,
                    "Northing": 5201010,
                },
            ]
        ).to_excel(writer, sheet_name="01_rock_chip", index=False)
        pd.DataFrame(
            [
                {
                    "Master Sample ID": "AR26-133-SS",
                    "QA_QC": "Standard",
                    "Easting": 501100,
                    "Northing": 5201100,
                    "Grid/Line": "L1",
                    "Station": "001",
                }
            ]
        ).to_excel(writer, sheet_name="02_soil", index=False)
        pd.DataFrame(
            [
                {
                    "Master Sample ID": "AR-26-000-HM",
                    "Easting": 501200,
                    "Northing": 5201200,
                    "Stream/Drainage ID": "D1",
                }
            ]
        ).to_excel(writer, sheet_name="03_heavy_mineral", index=False)

    rock = rock_sampling.read_sampling_journal(workbook)
    assert rock["sample_id"].tolist() == ["AR26-001-2RC", "AR26-002-1RC"]
    assert rock["source_sheet"].unique().tolist() == ["01_rock_chip"]
    assert rock.loc[1, "mode"] == "Rock chip"

    soil = orientation_geochem.read_soil_journal(workbook)
    assert soil["sample_id"].tolist() == ["AR26-133-SS"]
    assert soil.loc[0, "line_id"] == "L1"
    stream = orientation_geochem.read_stream_journal(workbook)
    assert stream.empty
    assert "control_kind" in stream.columns

    heavy = orientation_geochem.read_heavy_mineral_journal(workbook)
    assert heavy["sample_id"].tolist() == ["AR26-000-HM"]
    assert heavy.loc[0, "drainage_id"] == "D1"


def test_artsat_qaqc_movement_register_is_a_lab_submission(tmp_path):
    workbook = tmp_path / "Artsat_SGS_Rock_Chip_34_Samples_with_QAQC_2026-08-11.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame([["dispatch overview"]]).to_excel(
            writer, sheet_name="Sample_Submission", index=False, header=False
        )
        pd.DataFrame(
            [
                {
                    "Sample ID": "AR26-001-2RC",
                    "QA/QC source code": "OREAS 600c",
                    "QA/QC classification": "CRM",
                    "Bag marker": "BAG-01",
                    "Weight kg": 1.2,
                }
            ]
        ).to_excel(writer, sheet_name="Movement_Register_34", index=False)

    assert rock_sampling.is_lab_submission_workbook(workbook)
    submission = rock_sampling.read_lab_submission(workbook)
    assert submission.loc[0, "sample_id"] == "AR26-001-2RC"
    assert submission.loc[0, "batch"] == "BAG-01"
    assert submission.loc[0, "control_kind"] == "crm"


def test_multisheet_movement_register_consumes_every_sample_list(tmp_path):
    workbook = tmp_path / "Nudengiin_Khar_Sample_Movement_Register.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame(
            [
                {
                    "Дээжийн дугаар": "NK26-001SS",
                    "QA_QC": None,
                    "Жин, кг": 0.8,
                }
            ]
        ).to_excel(writer, sheet_name="Soil_20260707", index=False)
        pd.DataFrame(
            [
                {
                    "Дээжийн дугаар": "NK26-016RC",
                    "QA_QC": "Dub",
                    "Уут №": "Уут 1",
                    "Жин": 4.71,
                }
            ]
        ).to_excel(writer, sheet_name="RC_20260707", index=False)
        pd.DataFrame([["dispatch overview"]]).to_excel(
            writer, sheet_name="ITC Sent", index=False, header=False
        )

    submission = rock_sampling.read_lab_submission(workbook)

    assert submission["sample_id"].tolist() == ["NK26-001SS", "NK26-016RC"]
    assert submission["source_sheet"].tolist() == ["Soil_20260707", "RC_20260707"]
    rock = submission[submission["sample_id"] == "NK26-016RC"].iloc[0]
    assert rock["control_kind"] == "field_duplicate"
    assert rock["batch"] == "Уут 1"
    assert rock["weight_kg"] == 4.71


def test_artsat_stream_catalog_and_compiled_assays_are_ingested(tmp_path):
    catalog = tmp_path / "Artsat_Stream_Sampling_Catalog.xlsx"
    pd.DataFrame(
        [
            {
                "SampleID": "SL1272",
                "QC_Type": "Original",
                "Sampler": "Sampler A",
                "Date": "2025-10-13",
                "Easting": 462143,
                "Northing": 5109934,
                "Elevation": 1812,
                "Matrix": "Sand",
                "Sample \nDepth_m": 0.4,
            }
        ]
    ).to_excel(catalog, sheet_name="Data entry form", index=False)
    assay = tmp_path / "Artsat_Stream_Sampling_Assay_Compiled.xlsx"
    pd.DataFrame(
        [{"SAMPLE_ID": "SL1272", "Au_PPM": 0.003, "Cu_PPM": 42.0, "P_PERCENT": 0.12}]
    ).to_excel(assay, index=False)

    stream = orientation_geochem.read_stream_catalog(catalog)
    results = orientation_geochem.read_stream_assay_workbook(assay)

    assert stream.loc[0, "sample_id"] == "SL1272"
    assert stream.loc[0, "control_kind"] == "field"
    assert stream.loc[0, "easting"] == 462143
    assert results.loc[0, "Au_ppm"] == 0.003
    assert results.loc[0, "Cu_ppm"] == 42.0
    assert results.loc[0, "P_percent"] == 0.12
    assert orientation_geochem.is_stream_support_workbook(catalog)
    assert orientation_geochem.is_stream_support_workbook(assay)


def test_compiled_csv_rock_and_stream_journals_are_ingested(tmp_path):
    rock_path = tmp_path / "KH_RO.csv"
    pd.DataFrame(
        [
            {
                "SAMPLE_ID": "13101",
                "EASTING": 447953,
                "NORTHING": 5094531,
                "HEIGHT": 1952,
                "SAMPLE_TYPE": "RockChip",
                "ROCK_TYPE": "QUARTZ VEIN",
                "MINERALIZATION": "Chp+Py+Mal",
                "Au_PPM": 0.483,
            }
        ]
    ).to_csv(rock_path, index=False)
    rock = rock_sampling.read_sampling_journal(rock_path)
    assert rock.loc[0, "sample_id"] == "13101"
    assert rock.loc[0, "mode"] == "RockChip"
    assert rock.loc[0, "lithology"] == "QUARTZ VEIN"

    stream_path = tmp_path / "KH_SS.csv"
    pd.DataFrame(
        [
            {
                "SAMPLE_ID": "SL0901",
                "EASTING": 446233,
                "NORTHING": 5095186,
                "HEIGHT": 1986,
                "SAMPLE_TYPE": "SS",
                "ROCK_TYPE": "Gabbro-diorite",
                "Au_PPM": 0.004,
                "Cu_PPM": 28.4,
            }
        ]
    ).to_csv(stream_path, index=False)
    assert orientation_geochem.read_soil_journal(stream_path).empty
    assert orientation_geochem.read_heavy_mineral_journal(stream_path).empty
    stream = orientation_geochem.read_stream_journal(stream_path)
    assay = orientation_geochem.read_stream_assay_csv(stream_path)
    assert stream.loc[0, "sample_id"] == "SL0901"
    assert stream.loc[0, "sediment_type"] == "Gabbro-diorite"
    assert assay.loc[0, "Au_ppm"] == 0.004
    assert assay.loc[0, "Cu_ppm"] == 28.4


def test_wealthmon_rock_register_columns_are_ingested(tmp_path):
    path = tmp_path / "WM_RC_SampleRegister.csv"
    pd.DataFrame(
        [
            {
                "Sample_ID": "DS30501",
                "Coord_System": "WGS 84 / UTM zone 47N",
                "UTM_Y": 4_939_452,
                "UTM_X": 571_512,
                "RL": 1_698,
                "Lithology": "Limestone",
                "Alteration": "sil",
                "Description": "silicified limestone",
            }
        ]
    ).to_csv(path, index=False)

    journal = rock_sampling.read_sampling_journal(path)

    assert journal.loc[0, "sample_id"] == "DS30501"
    assert journal.loc[0, "easting"] == 571_512
    assert journal.loc[0, "northing"] == 4_939_452
    assert journal.loc[0, "elevation"] == 1_698
    assert journal.loc[0, "lithology"] == "Limestone"
    assert journal.loc[0, "alteration"] == "sil"


def test_wealthmon_dispatch_is_a_submission_with_controls(tmp_path):
    workbook = tmp_path / "WM_DSH_RockChip_2025.xlsx"
    pd.DataFrame(
        [
            {
                "Sample_ID": "DS30501",
                "Sample_Type": "RC",
                "Comments": None,
                "Dispatch": 202501,
            },
            {
                "Sample_ID": "DS30520",
                "Sample_Type": "Standard",
                "Comments": "OREAS 607",
                "Dispatch": None,
            },
            {
                "Sample_ID": "DS30540",
                "Sample_Type": "Blank",
                "Comments": "OREAS 24d",
                "Dispatch": None,
            },
        ]
    ).to_excel(workbook, index=False)

    assert rock_sampling.is_lab_submission_workbook(workbook)
    submission = rock_sampling.read_lab_submission(workbook)

    assert submission["sample_id"].tolist() == ["DS30501", "DS30520", "DS30540"]
    assert submission["control_kind"].tolist() == ["unknown", "crm", "blank"]
    assert submission.loc[0, "batch"] == 202501


def test_depth_response_keeps_missing_element_results_explicit():
    journal = pd.DataFrame([{"sample_id": "AR26-133-SS", "depth_from": 0.1, "depth_to": 0.2}])
    values = pd.DataFrame([{"sample_id": "AR26-133-SS", "Cu_ppm": None}])

    response = orientation_geochem.depth_response(journal, values, elements=("Cu",))

    assert response.loc[0, "samples"] == 1
    assert pd.isna(response.loc[0, "Cu_median_ppm"])


def test_line_spacing_has_a_stable_empty_schema():
    journal = pd.DataFrame(columns=("line_id", "station_id", "easting", "northing"))

    spacing = orientation_geochem.line_spacing(journal)

    assert spacing.empty
    assert spacing.columns.tolist() == [
        "line_id",
        "stations",
        "median_spacing_m",
        "length_m",
    ]


def test_a_date_column_comes_back_typed_so_the_layer_can_be_written(tmp_path):
    """Excel hands back Timestamps under `object` dtype whenever a cell is blank or text.

    GDAL cannot type that column and fails writing the GeoPackage with "Cannot cast
    DatetimeArray to dtype timedelta64" - three phases away from the workbook that caused it.
    The reader owns the dtype, so it settles it rather than leaving each writer to guess.
    """

    workbook = tmp_path / "NU26_all sampling.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        pd.DataFrame(
            [
                {
                    "Master Sample ID": "NU-26-85-RC",
                    "QA_QC": "Routine sample",
                    "Easting": 683000,
                    "Northing": 5452000,
                    "Date": pd.Timestamp("2026-07-20"),
                    "Sample mode (chip/channel)": "chip",
                },
                {
                    "Master Sample ID": "NU-26-87-RC",
                    "QA_QC": "Routine sample",
                    "Easting": 683010,
                    "Northing": 5452010,
                    # Blank and text cells are what push the column to object dtype.
                    "Date": None,
                },
                {
                    "Master Sample ID": "NU-26-88-RC",
                    "QA_QC": "Routine sample",
                    "Easting": 683020,
                    "Northing": 5452020,
                    "Date": "not a date",
                },
            ]
        ).to_excel(writer, sheet_name="01_rock_chip", index=False)

    journal = rock_sampling.read_sampling_journal(workbook)

    assert pd.api.types.is_datetime64_any_dtype(journal["date"])
    assert journal["date"].notna().sum() == 1
    assert journal.loc[journal["sample_id_raw"] == "NU-26-85-RC", "date"].iloc[0] == (
        pd.Timestamp("2026-07-20")
    )
