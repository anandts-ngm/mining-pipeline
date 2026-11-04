"""The fractionation screen reads one value per sample by the canonical assay-selection rule.

Given the laboratory's own replicate or a second method, a screen that chose between a sample's
assay rows on its own would publish a different concentration than the selection rule gives.
"""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab
from mining_pipeline.core.interpretation import fractionation


def _results(rows):
    return pd.DataFrame(
        [
            {
                "sample_id": sample,
                "analyte": analyte,
                "element": element,
                "method": method,
                "value_ppm": value,
                "censored": censored,
                "over_limit": False,
                "not_analysed": value is None,
            }
            for sample, analyte, element, method, value, censored in rows
        ]
    )


def _element_value(frame, sample, element):
    chosen = assay_lab.selected_assays(frame).set_index(["sample_id", "element"])
    return chosen["value_ppm"].get((sample, element))


def test_a_laboratory_replicate_never_becomes_the_value_in_the_screen():
    frame = _results(
        [
            ("S1", "Li", "Li", "IC40A", 40.0, False),
            ("S1", "Li(R)", "Li", "IC40A", 45.0, False),
        ]
    )

    table = fractionation.fractionation_table(frame)

    assert _element_value(frame, "S1", "Li") == pytest.approx(40.0)
    assert table.loc["S1", "Li_ppm"] == pytest.approx(40.0)


def test_two_methods_without_a_declared_preference_are_unresolved_in_the_screen():
    frame = _results(
        [
            ("S1", "Sn", "Sn", "IC40A", 5.0, False),
            ("S1", "Sn", "Sn", "XRF75", 8.0, False),
            ("S1", "Li", "Li", "IC40A", 12.0, False),
            ("S2", "Sn", "Sn", "IC40A", 3.0, False),
        ]
    )

    table = fractionation.fractionation_table(frame)

    assert _element_value(frame, "S1", "Sn") is None
    assert pd.isna(table.loc["S1", "Sn_ppm"])
    assert _element_value(frame, "S1", "Li") == pytest.approx(12.0)
    assert table.loc["S1", "Li_ppm"] == pytest.approx(12.0)


def test_the_selected_row_keeps_its_own_censoring():
    frame = _results(
        [
            ("S1", "Ta", "Ta", "IC40A", 0.05, True),
            ("S1", "Ta(R)", "Ta", "IC40A", 0.40, False),
        ]
    )

    resolved = assay_lab.selected_assays(frame)
    chosen = resolved[resolved["element"].eq("Ta")].iloc[0]
    table = fractionation.fractionation_table(frame)

    assert chosen["value_ppm"] == pytest.approx(0.05)
    assert bool(chosen["censored"])
    assert bool(table.loc["S1", "Ta_censored"])
    assert table.loc["S1", "Ta_ppm"] == pytest.approx(0.05)


def _ranged(rows):
    """Results with their ranges: (sample, method, value_ppm, upper_ppm, over_limit, censored)."""

    return pd.DataFrame(
        [
            {
                "sample_id": sample,
                "analyte": "Cu",
                "element": "Cu",
                "method": method,
                "value_ppm": value,
                "upper_detection_ppm": upper,
                "censored": censored,
                "over_limit": over,
                "not_analysed": False,
            }
            for sample, method, value, upper, over, censored in rows
        ]
    )


def test_an_ore_grade_reassay_replaces_a_result_over_range_and_says_so():
    # RC0655: IC40A reports >10000 ppm, its ceiling; AAS43B re-assays it at 4.61 %.
    frame = _ranged(
        [
            ("RC0655", "IC40A", 10_000.0, 10_000.0, True, False),
            ("RC0655", "AAS43B", 46_100.0, 400_000.0, False, False),
        ]
    )

    resolved = assay_lab.assay_selection(frame).set_index("method")

    assert resolved.selection_status.to_dict() == {
        "IC40A": "over_range_reassayed",
        "AAS43B": "selected",
    }
    assert "IC40A >10,000 ppm" in resolved.selection_basis["AAS43B"]
    assert "AAS43B re-assay is taken" in resolved.selection_basis["IC40A"]
    assert assay_lab.selected_assays(frame).value_ppm.tolist() == [46_100.0]


def test_only_a_result_over_range_gives_way_to_a_reassay():
    in_range = _ranged(
        [
            ("S1", "IC40A", 9_800.0, 10_000.0, False, False),
            ("S1", "AAS43B", 12_000.0, 400_000.0, False, False),
        ]
    )
    # A re-assay reading below the bound the routine method set contradicts it.
    contradicted = _ranged(
        [
            ("S2", "IC40A", 10_000.0, 10_000.0, True, False),
            ("S2", "AAS43B", 9_000.0, 400_000.0, False, False),
        ]
    )
    # A second method whose range reaches no further is not an ore-grade re-assay.
    no_further = _ranged(
        [
            ("S3", "IC40A", 10_000.0, 10_000.0, True, False),
            ("S3", "IC40M", 12_000.0, 10_000.0, False, False),
        ]
    )
    below_detection = _ranged(
        [
            ("S4", "IC40A", 10_000.0, 10_000.0, True, False),
            ("S4", "AAS43B", 100.0, 400_000.0, False, True),
        ]
    )

    for frame in (in_range, contradicted, no_further, below_detection):
        resolved = assay_lab.assay_selection(frame)
        assert set(resolved.selection_status) == {"ambiguous_method"}, frame.sample_id[0]
        assert assay_lab.selected_assays(frame).empty


def test_a_reassay_itself_over_its_range_is_still_the_stronger_bound():
    frame = _ranged(
        [
            ("S1", "IC40A", 10_000.0, 10_000.0, True, False),
            ("S1", "AAS43B", 400_000.0, 400_000.0, True, False),
        ]
    )

    chosen = assay_lab.selected_assays(frame).iloc[0]

    assert chosen.method == "AAS43B" and bool(chosen.over_limit)


def test_selected_assays_follow_the_canonical_selection_rule():
    frame = _results(
        [
            ("S1", "Cu", "Cu", "IC40A", 10_000.0, False),
            ("S1", "Cu", "Cu", "AAS43B", 10_100.0, False),
        ]
    )

    assert assay_lab.selected_assays(frame).empty
    preferred = assay_lab.selected_assays(frame, method_by_element={"Cu": "AAS43B"})
    assert preferred["value_ppm"].tolist() == [10_100.0]
