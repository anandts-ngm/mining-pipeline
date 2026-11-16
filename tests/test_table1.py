"""Table 1 of a package: every criterion of the JORC Code's Table 1, in order, with what the
package holds for it or that it holds nothing."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from shapely.geometry import LineString, MultiLineString

from mining_pipeline.products import table1


def test_every_criterion_is_listed_once_in_the_codes_order_with_its_section():
    names = [name for _, name in table1.CRITERIA]
    assert len(names) == len(set(names)) == 22
    assert names[0] == "Sampling techniques" and names[11] == "Audits or reviews"
    assert names[12] == "Mineral tenement and land tenure status" and names[-1] == "Further work"
    assert {section for section, _ in table1.CRITERIA[:12]} == {table1.SECTION_1}
    assert {section for section, _ in table1.CRITERIA[12:]} == {table1.SECTION_2}


def test_rows_are_ordered_by_criterion_and_a_criterion_without_one_is_not_held():
    rows = table1.complete(
        [
            table1.fact(table1.SPACING, "second spacing", "run b"),
            table1.fact(table1.SAMPLING, "sampling", "run a"),
            table1.fact(table1.SPACING, "first spacing", "run a"),
        ]
    )
    assert [row.criterion for row in rows][:2] == [table1.SAMPLING, table1.DRILLING]
    # Each criterion keeps its own rows in the order they were given.
    spacing = [row.statement for row in rows if row.criterion == table1.SPACING]
    assert spacing == ["second spacing", "first spacing"]
    unheld = [row for row in rows if row.statement == table1.NOT_HELD]
    assert len(unheld) == 20 and all(row.source == "" for row in unheld)
    assert list(dict.fromkeys(row.criterion for row in rows)) == [n for _, n in table1.CRITERIA]
    with pytest.raises(ValueError, match="not a criterion"):
        table1.fact("Sampling technique", "typo", "run")


def test_every_package_states_its_coordinates_its_sources_and_its_geological_maps():
    files = [SimpleNamespace()]
    maps = [SimpleNamespace(title="1:50,000 map", area=None, colours={"U1": "#fff", "U2": "#000"})]
    rows = table1.common(32649, files=files, sources_name="P_Sources.csv", geology=maps)
    by = {row.criterion: row for row in rows}
    assert "WGS 84 / UTM zone 49N (EPSG:32649)" in by[table1.LOCATION].statement
    assert "1 file in P_Sources.csv" in by[table1.VERIFICATION].statement
    assert by[table1.VERIFICATION].source == "P_Sources.csv"
    assert by[table1.GEOLOGY].statement == (
        "Geological map drawn under the data: 1:50,000 map (2 units)."
    )
    # Without files or maps, nothing is said of them.
    assert [row.criterion for row in table1.common(32649, sources_name="P.csv")] == [
        table1.LOCATION
    ]


def test_the_table_is_a_file_of_its_own_beside_the_package(tmp_path):
    """Table 1 is written as ``<stem>_JORC_Table1.csv`` beside the package's PDF, one line per
    row, with a byte-order mark so a spreadsheet reads its non-Latin text."""

    import pandas as pd

    rows = table1.complete([table1.fact(table1.GEOLOGY, "Карт, 45° dip.", "spec")])
    path = table1.write(tmp_path, "P_Package", rows)
    assert path == tmp_path / "P_Package_JORC_Table1.csv"
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    written = pd.read_csv(path, encoding="utf-8-sig").fillna("")
    assert list(written.columns) == ["section", "criterion", "statement", "source"]
    assert len(written) == 22
    geology = written[written.criterion == table1.GEOLOGY].iloc[0]
    assert (geology.section, geology.statement, geology.source) == (
        table1.SECTION_2, "Карт, 45° dip.", "spec"
    )  # fmt: skip
    # The PDF sheets are gone: nothing lays the table out as pages.
    assert not hasattr(table1, "sheets")


def test_a_lines_bearing_is_an_axis_and_axes_average_across_north():
    assert table1._bearing(LineString([(0, 0), (100, 0)])) == pytest.approx(90.0)
    assert table1._bearing(LineString([(100, 0), (0, 0)])) == pytest.approx(90.0)
    assert table1._bearing(LineString([(0, 0), (0, 0)])) is None
    # A line delivered in parts runs from the first part's start to the last part's end.
    parts = MultiLineString([[(0, 0), (0, 50)], [(0, 60), (10, 110)]])
    assert table1._bearing(parts) == pytest.approx(np.degrees(np.arctan2(10, 110)))
    # Lines at 179 and 1 degrees both run nearly north-south: their mean axis is north (0 or
    # 180, the same axis), not east.
    axis = table1._mean_axis([179.0, 1.0])
    assert min(axis, 180.0 - axis) == pytest.approx(0.0, abs=1e-6)
    assert table1._mean_axis([80.0, 100.0]) == pytest.approx(90.0)
    assert table1._axis_words(90.0) == "090-270 degrees (grid)"
    assert table1._axis_words(179.9999) == "000-180 degrees (grid)"


def test_sample_spacing_is_the_median_distance_to_the_nearest_other_position():
    # A 50 m grid of nine positions, one sampled twice: the repeat adds no position.
    east = [0, 50, 100, 0, 50, 100, 0, 50, 100, 100]
    north = [0, 0, 0, 50, 50, 50, 100, 100, 100, 100]
    assert table1._nearest_spacing(east, north) == (9, pytest.approx(50.0))
    assert table1._nearest_spacing([0.0], [0.0]) == (1, None)


def test_counts_are_worded_singular_and_plural():
    assert table1._of(1, "sample") == "1 sample"
    assert table1._of(2_000, "elongate silica anomaly", "elongate silica anomalies") == (
        "2,000 elongate silica anomalies"
    )
    assert table1._counts({"PASS": 6, "FAIL": 0, "NO_CERTIFICATE": 1}) == "6 pass, 1 no certificate"
    assert [table1._plain(value) for value in (0.001, 0.5, 10.0, 10_000.0, 1e6)] == [
        "0.001", "0.5", "10", "10,000", "1,000,000"
    ]  # fmt: skip
