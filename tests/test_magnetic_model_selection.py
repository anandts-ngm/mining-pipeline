from dataclasses import replace

import numpy as np
import pandas as pd

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.interpretation import select_equivalent_source_parameters


def _lines():
    east, north = np.meshgrid(np.arange(12.0) * 15, np.arange(6.0) * 35)
    z = np.full(east.size, 20.0)
    east, north = east.ravel(), north.ravel()
    distance = np.sqrt((east - 80) ** 2 + (north - 80) ** 2 + (z + 60) ** 2)
    return pd.DataFrame(
        {
            "line_id": np.repeat(np.arange(6), 12),
            "gps_altitude_m": z,
            "easting_m": east,
            "northing_m": north,
            "levelled_nt": 1e4 / distance,
        }
    )


def test_parameter_choice_is_independent_of_assessment_values():
    block = _lines()
    settings = CampaignSettings(target_epsg=32649, equivalent_source_parameter_search=True)
    chosen, report, validation = select_equivalent_source_parameters(block, "levelled_nt", settings)
    assert report["status"] == "SELECTED_ON_SEPARATE_TUNING_LINES"
    assert set(report["tuning_lines"]).isdisjoint(report["assessment_lines"])
    assert {row["line_id"] for row in validation} == set(report["assessment_lines"])
    assessed = block.line_id.astype(str).isin(report["assessment_lines"])
    block.loc[assessed, "levelled_nt"] += 1000.0
    unchanged, altered_report, changed_validation = select_equivalent_source_parameters(
        block, "levelled_nt", settings
    )
    assert unchanged == chosen
    assert altered_report["trials"] == report["trials"]
    assert np.mean([r["rmse_nt"] for r in changed_validation]) > np.mean(
        [r["rmse_nt"] for r in validation]
    )


def test_small_or_over_budget_surveys_keep_an_explicit_untuned_result():
    block = _lines()
    settings = CampaignSettings(target_epsg=32649, equivalent_source_parameter_search=True)
    _, report, _ = select_equivalent_source_parameters(
        block[block.line_id < 3], "levelled_nt", settings
    )
    assert report["status"] == "INSUFFICIENT_LINES"
    _, report, _ = select_equivalent_source_parameters(
        block, "levelled_nt", replace(settings, equivalent_source_tuning_observation_limit=10)
    )
    assert report["status"] == "TUNING_OBSERVATION_LIMIT"
