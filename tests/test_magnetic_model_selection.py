from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.equivalent_sources import (
    select_equivalent_source_parameters,
)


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


def test_a_survey_with_too_few_lines_keeps_an_explicit_untuned_result():
    block = _lines()
    settings = CampaignSettings(target_epsg=32649, equivalent_source_parameter_search=True)
    _, report, _ = select_equivalent_source_parameters(
        block[block.line_id < 3], "levelled_nt", settings
    )
    assert report["status"] == "INSUFFICIENT_LINES"


def test_a_survey_larger_than_the_tuning_limit_is_tuned_on_windows_of_that_size():
    """A walking block holds tens of thousands of reduced readings; each trial fits a window of
    at most the limit around a tuning line's middle, and the check stays on other lines."""

    block = _lines()
    settings = replace(
        CampaignSettings(target_epsg=32649, equivalent_source_parameter_search=True),
        equivalent_source_tuning_observation_limit=30,
    )
    samples = []
    chosen, report, validation = select_equivalent_source_parameters(
        block, "levelled_nt", settings, samples=samples
    )
    assert report["status"] == "SELECTED_ON_SEPARATE_TUNING_LINES"
    assert 0 < report["tuning_windows"] <= len(report["tuning_lines"])
    assert report["tuning_window_observations"] <= 30 * report["tuning_windows"]
    assert set(report["tuning_lines"]).isdisjoint(report["assessment_lines"])
    assert {row["line_id"] for row in validation} <= set(report["assessment_lines"])
    assert chosen in [{"depth": t["depth"], "damping": t["damping"]} for t in report["trials"]]
    # Every withheld reading of the check gives its distance, error and difference from the mean.
    assert samples and all(sample.shape[0] == 3 for sample in samples)
    assert sum(sample.shape[1] for sample in samples) == sum(r["observations"] for r in validation)


def test_the_fit_weights_each_reading_by_its_uncertainty():
    """Readings taken in a base gap, offset by a diurnal swing the base did not remove and
    carrying that swing as their uncertainty, pull a weighted fit far less than the rest."""

    from mining_pipeline.core.magnetics.equivalent_sources import _fit_sources

    block = _lines()
    truth = block["levelled_nt"].to_numpy(float)
    in_gap = (block["line_id"] == 2).to_numpy()
    reduced = pd.DataFrame(
        {
            "easting_m": block["easting_m"],
            "northing_m": block["northing_m"],
            "altitude_m": block["gps_altitude_m"],
            "field_nt": truth + np.where(in_gap, 30.0, 0.0),
            "uncertainty_nt": np.where(in_gap, 30.0, 1.0),
        }
    )
    settings = CampaignSettings(target_epsg=32649)
    points = (reduced["easting_m"], reduced["northing_m"], reduced["altitude_m"])

    def error(frame):
        model = _fit_sources(frame, settings, depth=30.0, damping=0.1)
        return float(np.sqrt(np.mean((model.predict(points) - truth)[in_gap] ** 2)))

    weighted, unweighted = error(reduced), error(reduced.drop(columns="uncertainty_nt"))
    assert unweighted > 20.0
    assert weighted < unweighted / 3


def test_each_node_takes_the_error_measured_at_its_distance_from_a_reading():
    """The withheld-line errors grow with distance from the readings kept; a node takes the
    error of its own distance, the fit's own error at a reading, and none further from a
    reading than any withheld reading was."""

    from mining_pipeline.core.magnetics.interpretation import grid_support, support_note

    reduced = pd.DataFrame({"easting_m": [0.0, 100.0], "northing_m": [0.0, 0.0]})
    xx, yy = np.meshgrid(np.arange(0.0, 101.0, 5.0), [0.0])
    mask = np.ones(xx.shape, dtype=bool)
    fit = {"training_rmse_nt": 1.0, "training_bins_checked": 500}
    # Withheld readings 0-40 m from the nearest reading kept, their error growing 0.3 nT a metre.
    distances = np.linspace(0.0, 40.0, 800)
    samples = [np.vstack((distances, 1.0 + 0.3 * distances, np.full(distances.size, 10.0)))]

    distance, error, model = grid_support(xx, yy, mask, reduced, samples, fit)

    np.testing.assert_allclose(distance[0], np.minimum(xx[0], 100.0 - xx[0]))
    assert len(model["classes"]) == 8 and model["reach_m"] == pytest.approx(40.0)
    assert [entry["expected_rmse_nt"] for entry in model["classes"]] == pytest.approx(
        [entry["rmse_nt"] for entry in model["classes"]]
    )
    near = distance[0] <= 40.0
    assert np.isfinite(error[0, near]).all() and np.isnan(error[0, ~near]).all()
    assert error[0, 0] == error[0, -1] == 1.0
    order = np.argsort(distance[0, near])
    assert (np.diff(error[0, near][order]) >= 0).all()
    assert error[0, 2] == pytest.approx(1.0 + 0.3 * 10.0, abs=0.2)

    nothing = grid_support(xx, yy, mask, reduced, [], fit)
    assert np.isnan(nothing[1]).all() and nothing[2] == {"classes": [], "reach_m": 0.0}

    note = support_note([{"block_id": "B", **model}], 0.5, 12.0)
    assert "rises from 1 nT at a reading to 12 nT away from one" in note
    assert note.endswith(
        "0.5 ha of 12.0 ha lie further from a reading than any withheld reading "
        "was and are interpolated rather than measured."
    )


def test_a_further_class_predicted_better_than_a_nearer_one_is_pooled_with_it():
    """At Nudengiin Khar the withheld readings 25-35 m from a kept one were predicted worse than
    those 80-100 m away; the expected error is pooled so it never falls with distance."""

    from mining_pipeline.core.magnetics.interpretation import grid_support

    reduced = pd.DataFrame({"easting_m": [0.0], "northing_m": [0.0]})
    xx, yy = np.meshgrid(np.arange(0.0, 101.0, 10.0), [0.0])
    mask = np.ones(xx.shape, dtype=bool)
    distances = np.repeat([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0], 100)
    errors = np.repeat([2.0, 9.0, 3.0, 3.0, 4.0, 4.0, 5.0, 5.0], 100)
    samples = [np.vstack((distances, errors, np.full(distances.size, 10.0)))]

    _distance, error, model = grid_support(
        xx, yy, mask, reduced, samples, {"training_rmse_nt": 1.0, "training_bins_checked": 100}
    )

    expected = [entry["expected_rmse_nt"] for entry in model["classes"]]
    assert [entry["rmse_nt"] for entry in model["classes"]][:3] == pytest.approx([2.0, 9.0, 3.0])
    assert (np.diff(expected) >= 0).all()
    # The 9 nT class pools with every later one: none reaches it on its own.
    assert expected[0] == pytest.approx(2.0)
    assert expected[1:] == pytest.approx([np.sqrt((81 + 9 + 9 + 16 + 16 + 25 + 25) / 7)] * 7)
    assert (np.diff(error[0, :9]) >= 0).all() and np.isnan(error[0, 9:]).all()
