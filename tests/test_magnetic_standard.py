"""One standard of magnetic processing and inversion for every licence, and the departures from it
a licence or a run must explain."""

import json
from typing import Any

import numpy as np
import pytest

from mining_pipeline.config import MagneticSurveyConfig, processing_standard, standard_settings
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

STANDARD = processing_standard()["area"]["magnetic_survey"]


def test_the_standard_sets_the_inversions_and_differs_by_kind_of_survey_only_where_it_must():
    survey = MagneticSurveyConfig(**STANDARD)
    settings = CampaignSettings(
        target_epsg=32647,
        **survey.inversion_settings,
        **{k: v for k, v in survey.campaign_settings().items() if k.endswith("_settings")},
    )
    walked, flown = settings.for_kind("ground"), settings.for_kind("airborne")
    assert walked.survey_kind == "ground" and flown.survey_kind == "airborne"
    # Fits that settle: the smooth fit to its target (no sparse stage: on every Nudengiin Khar
    # area the sparse cycles were still growing the model norm 10-20 % a cycle after 25 of them,
    # 12 November 2026), the vector fit given the scalar's CG budget,
    # a robust misfit and a band of normalised misfit a settled fit must end in.
    assert (settings.inversion_irls_iterations, settings.inversion_max_iterations) == (0, 80)
    assert (
        settings.inversion_vector_cg_max_iterations == settings.inversion_scalar_cg_max_iterations
    )
    assert settings.inversion_data_loss == "huber" and settings.inversion_minimum_nrms == 0.9
    assert settings.doi_basis == "sensitivity"
    assert settings.inversion_data_reference == "scope_median"
    # A fit's numbers follow its BLAS pool, so the standard holds every fit's pool to one
    # thread; how many fits run at once and on how many Numba threads it leaves to each run.
    assert settings.inversion_blas_threads == 2
    assert {"inversion_ensemble_workers", "inversion_numba_threads"}.isdisjoint(
        survey.inversion_settings
    )
    assert settings.inversion_area_margin_m >= 500.0
    # A walker's handheld GPS and a drone's receiver place their readings differently.
    assert walked.inversion_position_error_m != flown.inversion_position_error_m
    assert walked.ground_sensor_height_m == 2.0
    # A walked survey is smoothed across its lines over one line spacing; a flown one is not.
    assert walked.inversion_regularization_horizontal_line_spacings == 1.0
    assert flown.inversion_regularization_horizontal_line_spacings is None


@pytest.mark.parametrize(
    ("survey", "reason"),
    [
        ({"inversion_settings": {"base_station_fixed": True}}, "licence facts"),
        (
            {
                "inversion_settings": {"inversion_noise_floor_nt": 2.0},
                "ground_settings": {"inversion_noise_floor_nt": 3.0},
            },
            "both inversion_settings and ground_settings",
        ),
        ({"inversion_settings": {"inversion_data_loss": "cauchy"}}, "inversion_data_loss"),
        ({"inversion_settings": {"inversion_minimum_nrms": 1.3}}, "inversion_minimum_nrms"),
        ({"inversion_settings": {"doi_basis": "pair"}}, "doi_basis"),
        ({"ground_settings": {"target_epsg": 4326}}, "ground_settings cannot set target_epsg"),
        ({"inversion_settings": {"inversion_susceptibility_bounds_si": [1.0, 0.0]}}, "lower first"),
        ({"base_station": {"fixed": True, "basis": " "}}, "needs its basis"),
        ({"base_station": {"fixed": False, "datum_nt": 58750.0, "basis": "x"}}, "fixed station"),
    ],
)
def test_a_magnetic_standard_that_cannot_run_fails_when_the_configuration_loads(survey, reason):
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=reason):
        MagneticSurveyConfig(**survey)


def test_a_run_departs_from_its_licence_standard_only_with_a_reason_it_records():
    declared = {"target_depth_m": 400.0, "inversion_max_iterations": 80}
    path = "magnetic_survey.inversion_settings"
    with pytest.raises(ValueError, match="standard_exceptions"):
        standard_settings(declared, {"target_depth_m": 250.0}, {}, path=path)
    # Values the standard does not hold, and values restated as they stand, need no reason.
    same, used = standard_settings(
        declared, {"target_depth_m": 400.0, "inversion_numba_threads": 8}, {}, path=path
    )
    assert same["inversion_numba_threads"] == 8 and used == {}
    reason = {f"{path}.target_depth_m": "the deep body under Area 9 reaches 600 m"}
    settings, used = standard_settings(declared, {"target_depth_m": 600.0}, reason, path=path)
    assert settings == {"target_depth_m": 600.0, "inversion_max_iterations": 80}
    assert used == reason
    with pytest.raises(ValueError, match="does not change"):
        standard_settings(declared, {}, reason, path=path)


def test_an_invocation_cannot_set_a_licence_fact_or_a_per_kind_value(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows.adapters.magnetics_process import _settings

    config = SimpleNamespace(
        magnetic_survey=MagneticSurveyConfig(**STANDARD),
        standard_exceptions={"magnetic_survey.inversion_settings.target_depth_m": "deep"},
    )
    for key in ("base_station_fixed", "inversion_position_error_m", "ground_settings"):
        with pytest.raises(ValueError, match=key):
            _settings(config, {"settings": {key: 1.0}})
    settings, used = _settings(
        config,
        {
            "settings": {"inversion_max_iterations": 120},
            "standard_exceptions": {
                "magnetic_survey.inversion_settings.inversion_max_iterations": "a slow block"
            },
        },
    )
    assert settings["inversion_max_iterations"] == 120 and used
    # The run records the licence's departures beside its own.
    assert set(settings["standard_exceptions"]) == {
        "magnetic_survey.inversion_settings.target_depth_m",
        "magnetic_survey.inversion_settings.inversion_max_iterations",
    }
    CampaignSettings(target_epsg=32647, **settings)


def test_each_kind_of_survey_takes_its_own_overlay_and_never_the_other_s():
    settings = CampaignSettings(
        target_epsg=32647,
        inversion_noise_floor_nt=1.0,
        ground_settings={"inversion_position_error_m": 3.0, "ground_sensor_height_m": 1.5},
        airborne_settings={"inversion_position_error_m": 2.0},
    )
    walked = settings.for_kind("ground")
    flown = settings.for_kind("airborne")
    assert (walked.inversion_position_error_m, walked.ground_sensor_height_m) == (3.0, 1.5)
    assert (flown.inversion_position_error_m, flown.ground_sensor_height_m) == (2.0, 2.0)
    assert walked.inversion_noise_floor_nt == flown.inversion_noise_floor_nt == 1.0
    assert (
        walked.ground_settings == {} and walked.for_kind("airborne").ground_sensor_height_m == 1.5
    )
    with pytest.raises(MagneticCampaignError, match="survey kind"):
        settings.for_kind("marine")


def test_the_standard_reaches_a_licence_that_declares_none(project):
    cfg, _register, _work = project
    assert cfg.magnetic_survey.inversion_settings == STANDARD["inversion_settings"]
    assert cfg.magnetic_survey.ground_settings == STANDARD["ground_settings"]


def test_a_licence_value_off_the_standard_needs_its_exception(project):
    from mining_pipeline.config import load_config

    _cfg, _register, work = project
    config = work / "config/areas/buduunkhad.json"
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {"ground_settings": {"inversion_position_error_m": 5.0}}
    config.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValueError, match="standard_exceptions"):
        load_config(config)
    document["standard_exceptions"] = {
        "magnetic_survey.ground_settings.inversion_position_error_m": "a GPS without SBAS"
    }
    config.write_text(json.dumps(document), encoding="utf8")
    loaded = load_config(config)
    assert loaded.magnetic_survey.ground_settings["inversion_position_error_m"] == 5.0
    assert loaded.magnetic_survey.inversion_settings == STANDARD["inversion_settings"]


def test_a_fixed_base_station_is_declared_with_its_datum_and_reaches_the_campaign():
    survey = MagneticSurveyConfig(
        base_station={"fixed": True, "datum_nt": 58750.0, "basis": "one station all season"}
    )
    settings: dict[str, Any] = survey.campaign_settings()
    assert settings["base_station_fixed"] is True
    assert settings["base_station_datum_nt"] == 58750.0
    assert CampaignSettings(target_epsg=32647, **settings).base_station_basis


def test_held_cells_are_those_at_a_ceiling_or_at_a_floor_above_zero():
    from mining_pipeline.core.magnetics.model_quality import held_at_bounds

    values = np.array([0.0, 5e-7, 2e-6, 0.3, 0.96, 1.0])
    # A cell at the zero floor is ground the readings found no more magnetic than their
    # background, not a cell the limit set.
    assert held_at_bounds(values, 0.0, 1.0).tolist() == [False, False, False, False, True, True]
    # Petrophysical constraints bound each cell on its own: a floor above zero does hold a cell,
    lower = np.array([0.0, 0.0, 0.0, 0.3, 0.0, 0.0])
    assert held_at_bounds(values, lower, 2.0).tolist() == [False, False, False, True, False, False]
    # and a cell whose two bounds coincide is pinned by a measurement, which is no limit.
    pinned = np.array([0.0, 0.0, 0.0, 0.3, 0.0, 0.0])
    assert not held_at_bounds(values, pinned, np.where(pinned > 0, pinned, 2.0)).any()
    assert not held_at_bounds(np.zeros(3), 0.0, 0.0).any()


def test_a_record_gives_the_share_of_susceptibility_beside_the_core():
    from mining_pipeline.core.magnetics.numerical_inversion import _outside_core

    model = np.array([0.02, 0.02, 0.04, 0.5])
    volumes = np.array([1.0, 1.0, 1.0, 8.0])
    depths = np.array([10.0, 10.0, 10.0, 900.0])
    core = np.array([True, False, False, False])
    # The cell below the core's depth is neither core nor padding beside it.
    assert _outside_core(model, volumes, depths, core, 400.0)["share"] == pytest.approx(0.75)
    assert _outside_core(np.zeros(4), volumes, depths, core, 400.0)["share"] == 0.0
