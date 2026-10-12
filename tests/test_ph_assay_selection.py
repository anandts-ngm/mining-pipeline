"""The element screen and the fractionation screen read one value per sample by one rule.

Both used to choose between a sample's assay rows on their own: the element screen took the
larger of two in-range readings, replicates included, while the fractionation screen took the
first row it met. Given the laboratory's own replicate or a second method, the two products
published different concentrations for the same sample and element.
"""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab
from mining_pipeline.core.interpretation import fractionation
from mining_pipeline.core.interpretation import sample_elements as se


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
    chosen = se.resolve_methods(frame).set_index(["sample_id", "element"])
    return chosen["value_ppm"].get((sample, element))


def test_a_laboratory_replicate_never_becomes_the_value_in_either_screen():
    frame = _results(
        [
            ("S1", "Li", "Li", "IC40A", 40.0, False),
            ("S1", "Li(R)", "Li", "IC40A", 45.0, False),
        ]
    )

    table = fractionation.fractionation_table(frame)

    assert _element_value(frame, "S1", "Li") == pytest.approx(40.0)
    assert table.loc["S1", "Li_ppm"] == pytest.approx(40.0)


def test_two_methods_without_a_declared_preference_are_unresolved_in_both_screens():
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

    resolved = se.resolve_methods(frame)
    chosen = resolved[resolved["element"].eq("Ta")].iloc[0]
    table = fractionation.fractionation_table(frame)

    assert chosen["value_ppm"] == pytest.approx(0.05)
    assert bool(chosen["censored"])
    assert bool(table.loc["S1", "Ta_censored"])
    assert table.loc["S1", "Ta_ppm"] == pytest.approx(0.05)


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
