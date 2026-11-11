import pandas as pd

from mining_pipeline.core.drilling.register_readers import (
    _read_register,
    read_collar_sheet,
    read_depth_log,
    sample_depth,
)


def test_collar_columns_are_found_by_header_not_position(tmp_path):
    path = tmp_path / "collars.xlsx"
    rows = [
        ["Collar register", None, None, None, None, None, None],
        ["No", "Hole Id", "N", "E", "Z", "Azimuth °", "Dip °"],
        [1, "DD01", 5452508.1, 685523.9, 892.1, 225, 60],
        [2, None, None, None, None, None, None],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="DH collar", header=False, index=False)
    table = read_collar_sheet(path, "DH collar")
    assert len(table) == 1
    row = table.iloc[0]
    assert (row.easting, row.northing, row.azimuth_deg) == (685523.9, 5452508.1, 225.0)


def test_collar_coordinates_typed_with_grouped_digits_are_read(tmp_path):
    # The collar sheet of 11 November 2026 types new set-outs as "671 289.0".
    path = tmp_path / "collars.xlsx"
    rows = [
        ["No", "Hole Id", "E", "N", "Z", "Azimuth °", "Dip °"],
        [1, "STDH2601", "671 289.0", "5 445 920.0", None, 256, 60],
        [2, "KHDH2601", "677 348.0", "5 442 878.5", None, "270", 60],
        [3, "BAD", "67 1289", "5445920", None, 256, 60],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="NU_DH collar", header=False, index=False)
    table = read_collar_sheet(path, "NU_DH collar").set_index("hole_id")
    assert table.loc["STDH2601", ["easting", "northing"]].tolist() == [671289.0, 5445920.0]
    assert table.loc["KHDH2601", ["easting", "northing", "azimuth_deg"]].tolist() == [
        677348.0,
        5442878.5,
        270.0,
    ]
    # Digits grouped other than by three are not a number, so the row has no collar.
    assert "BAD" not in table.index


def test_depth_logs_find_their_header_below_titles(tmp_path):
    path = tmp_path / "log.xlsx"
    rows = [
        ["Title", None, None],
        ["No", "From\n(m)", "To\n(m)"],
        [1, 0, 2.1],
        [2, 2.1, "bad"],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="Geology Log", header=False, index=False)
    table = read_depth_log(path, "Geology Log")
    assert table[["from_m", "to_m"]].to_numpy().tolist() == [[0.0, 2.1]]


def test_a_depth_logs_closing_total_row_is_not_read_as_an_interval(tmp_path):
    # The 2026 interval logs close with a row checking that the intervals add up to the hole.
    path = tmp_path / "log.xlsx"
    rows = [
        ["From\n(m)", "To\n(m)", "Code", "Lithology"],
        [0.0, 0.7, "SOIL", "Soil cover"],
        [0.7, 221.4, "GR", "Granite"],
        [0.0, 221.4, None, "Total"],
    ]
    pd.DataFrame(rows).to_excel(path, sheet_name="Interval log", header=False, index=False)
    table = read_depth_log(path, "Interval log")
    assert table.Lithology.tolist() == ["Soil cover", "Granite"]
    # A log of one interval is that interval, not a total.
    single = tmp_path / "single.xlsx"
    pd.DataFrame(rows[:2]).to_excel(single, sheet_name="Log", header=False, index=False)
    assert read_depth_log(single, "Log")[["from_m", "to_m"]].to_numpy().tolist() == [[0.0, 0.7]]


def test_core_sample_depth_is_read_from_the_end_of_the_id():
    assert sample_depth("NU26-ZHDH2601-295.5") == 295.5
    assert sample_depth("DTDH-2602-002.4") == 2.4
    assert sample_depth("21F") is None
    # A repeat shot carries its count after the depth.
    assert sample_depth("NU26-DTDH2605-181.4-1") == 181.4
    assert sample_depth("NU26-DTDH2605-3.4") == 3.4


def test_lithology_rows_shifted_into_the_thickness_column_are_realigned(tmp_path):
    path = tmp_path / "register.xlsx"
    lithology = pd.DataFrame(
        [
            ["Цооног", "Дэс", "Аас", "Хүртэл", "Зузаан", "Тодорхойлолт", "QA", "Тулгасан"],
            ["DH-1", 1, 0.0, 4.0, 4.0, "Гранодиорит", "", "ЭХ ЗУРАГТАЙ ТУЛГАСАН"],
            ["DH-1", 2, 4.0, 10.0, "Кварцевые порфиры", "граница приблизительная", "да"],
        ]
    )
    with pd.ExcelWriter(path) as writer:
        lithology.to_excel(writer, sheet_name="Литологи", header=False, index=False)
    _, table, _ = _read_register(path)
    normal, shifted = table.iloc[0], table.iloc[1]
    assert not normal["source_column_shift"] and normal["description"] == "Гранодиорит"
    assert shifted["source_column_shift"]
    assert shifted["description"] == "Кварцевые порфиры"
    assert shifted["qa_note"] == "граница приблизительная"
    assert shifted["checked"] == "да"
    assert shifted["thickness_m"] == 6.0


def test_a_register_with_another_column_order_is_read_through_its_declared_headers(tmp_path):
    path = tmp_path / "other_register.xlsx"
    lithology = pd.DataFrame(
        [
            ["Hole", "To (m)", "From (m)", "Rock description", "Note"],
            ["BH-7", 12.0, 3.0, "Crushed granite", "checked"],
            [None, None, None, None, None],
        ]
    )
    with pd.ExcelWriter(path) as writer:
        lithology.to_excel(writer, sheet_name="Lithology", header=False, index=False)
    layout = {
        "lithology": {
            "sheet_tokens": ["lithology"],
            "header_marker": "hole",
            "headers": {
                "hole_id": ["hole"],
                "from_m": ["from"],
                "to_m": ["to ("],
                "thickness_m": ["thickness"],
                "description": ["description"],
                "qa_note": ["note"],
                "checked": ["checked"],
            },
        }
    }
    _, table, _ = _read_register(path, layout)
    assert len(table) == 1
    row = table.iloc[0]
    assert (row.hole_id, row.from_m, row.to_m) == ("BH-7", 3.0, 12.0)
    assert row.description == "Crushed granite" and row.thickness_m == 9.0
