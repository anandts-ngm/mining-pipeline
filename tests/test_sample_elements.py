"""Located samples labelled with their anomalous elements."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.interpretation import sample_elements as se


def _results(rows):
    """Tidy assay rows shaped like :mod:`core.assay_lab` output."""

    return pd.DataFrame(
        [
            {
                "sample_id": sample,
                "analyte": element,
                "element": element,
                "method": method,
                "value_ppm": value,
                "censored": censored,
                "over_limit": over,
                "not_analysed": missing,
            }
            for sample, element, method, value, censored, over, missing in rows
        ]
    )


def test_a_saturated_screen_and_its_reassay_need_a_declared_method():
    """Two methods are two measurands; which one a map shows is a declared choice, not a guess."""

    frame = _results(
        [
            # The screen saturates at 10,000 ppm; the re-assay reads 1.01 per cent.
            ("A", "Cu", "IC40A", 10_000.0, False, True, False),
            ("A", "Cu", "AAS43B", 10_100.0, False, False, False),
            # In range on the screen, not sent for re-assay at all.
            ("B", "Cu", "IC40A", 37.4, False, False, False),
            ("B", "Cu", "AAS43B", None, False, False, True),
        ]
    )
    chosen = se.resolve_methods(frame).set_index(["sample_id", "element"])
    assert ("A", "Cu") not in chosen.index
    assert chosen.loc[("B", "Cu"), "value_ppm"] == pytest.approx(37.4)
    assert chosen.loc[("B", "Cu"), "method"] == "IC40A"

    declared = se.resolve_methods(frame, method_by_element={"Cu": "AAS43B"})
    declared = declared.set_index(["sample_id", "element"])
    assert declared.loc[("A", "Cu"), "value_ppm"] == pytest.approx(10_100.0)
    assert ("B", "Cu") not in declared.index


def test_a_censored_reading_and_a_measured_one_by_another_method_are_unresolved():
    frame = _results(
        [
            ("A", "Au", "FAE303", 0.005, True, False, False),
            ("A", "Au", "FAA303", 12.5, False, False, False),
        ]
    )
    assert se.resolve_methods(frame).empty


def _population(element: str, background: float, spike: float, spiked: str):
    """A tight background of twenty samples with one sample carrying a spike."""

    rows = []
    for index in range(20):
        sample = f"S{index:02d}"
        value = spike if sample == spiked else background * (1.0 + 0.01 * index)
        rows.append((sample, element, "IC40A", value, False, False, False))
    return rows


def _located(ids):
    return pd.DataFrame(
        {
            "sample_id": list(ids),
            "easting": [450_000.0 + 10 * i for i in range(len(ids))],
            "northing": [5_100_000.0 for _ in ids],
            "elevation_m": [1900.0 for _ in ids],
            "sample_type": ["RockChip" for _ in ids],
            "lithology": ["QUARTZ VEIN" for _ in ids],
            "location_source": ["test" for _ in ids],
        }
    )


def test_only_suite_elements_are_named_and_rock_forming_majors_are_not():
    """Aluminium trips a fence as readily as copper; a target map must not be labelled with it."""

    rows = _population("Cu", 50.0, 5_000.0, "S03") + _population("Al", 20_000.0, 90_000.0, "S03")
    ids = [f"S{i:02d}" for i in range(20)]
    points = se.element_points(_results(rows), _located(ids))
    labelled = points.table.set_index("sample_id")

    elements_found = labelled.loc["S03", "elements_found"]
    assert isinstance(elements_found, str)
    assert "Cu" in elements_found
    assert "Al" not in elements_found
    # The aluminium screen is still carried, so nothing is hidden - only the label is selective.
    assert "Al_ppm" in points.table.columns
    assert bool(labelled.loc["S03", "Al_anomalous"])


def test_breadth_outranks_a_single_element_of_the_same_intensity():
    """A gold-copper-bismuth sample is a better target than one odd element on its own."""

    ids = [f"S{i:02d}" for i in range(20)]
    rows = (
        _population("Cu", 50.0, 500.0, "S01")
        + _population("Au", 0.01, 0.1, "S01")
        + _population("Bi", 1.0, 10.0, "S01")
        # One element, the same tenfold enrichment, on a different sample.
        + _population("Mo", 2.0, 20.0, "S02")
    )
    points = se.element_points(_results(rows), _located(ids))
    table = points.table.set_index("sample_id")
    assert table.loc["S01", "anomalous_count"] == 3
    assert table.loc["S02", "anomalous_count"] == 1
    first_strength = table.loc["S01", "anomaly_strength"]
    second_strength = table.loc["S02", "anomaly_strength"]
    assert isinstance(first_strength, float)
    assert isinstance(second_strength, float)
    assert first_strength > second_strength


def test_a_sample_the_lab_assayed_but_nothing_could_place_is_reported_not_dropped():
    ids = [f"S{i:02d}" for i in range(20)]
    points = se.element_points(
        _results(_population("Cu", 50.0, 5_000.0, "S03")), _located(ids[:19])
    )
    assert points.unlocated == ("S19",)
    assert len(points.table) == 19


def test_a_workbook_in_the_wrong_utm_zone_is_refused_rather_than_assumed(tmp_path):
    """A silent zone mismatch puts samples hundreds of kilometres from where they were taken."""

    book = tmp_path / "compiled.xlsx"
    pd.DataFrame(
        {
            "SAMPLE_ID": ["13101"],
            "COORDSYS": ["UTM_47N"],
            "EASTING": [447_953.0],
            "NORTHING": [5_094_531.0],
        }
    ).to_excel(book, index=False)

    with pytest.raises(ValueError, match="UTM_47N"):
        se.read_sample_locations([book], target_epsg=32646)

    located = se.read_sample_locations([book], target_epsg=32647)
    assert located.loc[0, "sample_id"] == "13101"
    assert located.loc[0, "easting"] == pytest.approx(447_953.0)
