"""Observation selection and iteration controls for the magnetic inversions."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.engine.workflows import magnetic_inversion as inversion

EPSG = 32649


@pytest.fixture
def survey_frame():
    """Three parallel 1 km lines, 40 m apart, sampled every 1.5 m with a known anomaly."""

    import geopandas as gpd

    rows = []
    for line_number, easting in enumerate((683_000.0, 683_040.0, 683_080.0), start=1):
        northings = np.arange(5_450_000.0, 5_451_000.0, 1.5)
        for northing in northings:
            rows.append(
                {
                    "line_id": f"MAG-L{line_number:03d}",
                    "block_id": "MAG-B01",
                    "levelled_nt": 40.0
                    * np.exp(
                        -((easting - 683_040.0) ** 2 + (northing - 5_450_500.0) ** 2) / 20_000.0
                    )
                    + 0.3 * np.sin(northing / 7.0),
                    "gps_altitude_m": 1_240.0,
                    "terrain_m": 1_200.0,
                    "agl_m": 40.0,
                    "uncertainty_nt": 2.0,
                    "igrf_total_nt": 58_900.0,
                    "igrf_inclination_deg": 66.0,
                    "igrf_declination_deg": 1.5,
                    "x": easting,
                    "y": northing,
                }
            )
    frame = pd.DataFrame(rows)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame.drop(columns=["x", "y"]),
        geometry=gpd.points_from_xy(frame["x"], frame["y"]),
        crs=f"EPSG:{EPSG}",
    )


def test_index_selection_is_the_historical_default(survey_frame):
    settings = CampaignSettings(target_epsg=EPSG, max_inversion_observations=500)
    prepared = inversion._prepare(survey_frame, settings)

    assert len(prepared["observed"]) == 500
    assert prepared["selection"].startswith("evenly indexed")
    assert np.isclose(np.median(prepared["observed"]), 0.0)


def test_block_selection_averages_every_line_into_cell_sized_bins(survey_frame):
    settings = CampaignSettings(
        target_epsg=EPSG,
        max_inversion_observations=400,
        inversion_observation_selection="block",
        inversion_noise_floor_nt=1.0,
    )
    prepared = inversion._prepare(survey_frame, settings)

    count = len(prepared["observed"])
    assert 40 < count <= 400
    assert prepared["selection"].startswith("block averages on")
    assert prepared["bin_size_m"] >= inversion._base_cell(survey_frame, regional=True)
    assert prepared["readings_per_bin_median"] > 1
    # Every line is represented: the bin eastings span all three traverses.
    eastings = prepared["locations"][:, 0]
    assert eastings.min() < 683_020.0 and eastings.max() > 683_060.0
    # The aggregate includes systematic errors; their uncertainty does not shrink with n.
    assert np.allclose(prepared["uncertainty"], 2.0)
    assert np.isclose(np.median(prepared["observed"]), 0.0)
    assert prepared["topography"][:, 2].min() == pytest.approx(1_200.0)
    assert len(prepared["indices"]) == count and prepared["indices"].max() < len(survey_frame)


def test_iteration_controls_follow_the_settings():
    default = CampaignSettings(target_epsg=EPSG)
    tuned = CampaignSettings(
        target_epsg=EPSG, inversion_max_iterations=30, inversion_irls_iterations=10
    )
    assert inversion._iterations(default, 8) == 40 and inversion._irls_iterations(default, 2) == 10
    assert inversion._iterations(tuned, 8) == 30 and inversion._irls_iterations(tuned, 2) == 10
    assert inversion._iterations(None, 7) == 7 and inversion._irls_iterations(None, 1) == 1


@pytest.mark.parametrize("selection", ["index", "block"])
def test_noise_floor_applies_even_when_uncertainties_are_missing(survey_frame, selection):
    settings = CampaignSettings(
        target_epsg=EPSG,
        max_inversion_observations=100,
        inversion_observation_selection=selection,
        inversion_noise_floor_nt=10.0,
    )
    prepared = inversion._prepare(survey_frame.drop(columns=["uncertainty_nt"]), settings)
    assert np.all(prepared["uncertainty"] >= 10.0)


def test_exported_residuals_use_the_actual_averaged_receiver_positions(survey_frame, tmp_path):
    import geopandas as gpd

    prepared = inversion._prepare(
        survey_frame,
        CampaignSettings(
            target_epsg=EPSG,
            max_inversion_observations=100,
            inversion_observation_selection="block",
        ),
    )
    path = inversion._write_residuals(
        survey_frame,
        prepared["indices"],
        prepared["observed"],
        prepared["observed"] - 1.0,
        tmp_path / "residuals.parquet",
        prepared=prepared,
    )
    residuals = gpd.read_parquet(path)
    assert np.allclose(residuals.geometry.x, prepared["locations"][:, 0])
    assert np.allclose(residuals.geometry.y, prepared["locations"][:, 1])
    assert np.allclose(residuals["gps_altitude_m"], prepared["locations"][:, 2])
    assert np.allclose(residuals["uncertainty_nt"], prepared["uncertainty"])
    assert np.allclose(residuals["residual_nt"], 1.0)
    assert not np.allclose(residuals.geometry.y, residuals["source_northing_m"], rtol=0, atol=0.01)


def test_leave_one_line_out_caps_the_number_of_held_out_lines():
    import geopandas as gpd

    from mining_pipeline.core.magnetics import interpretation

    rows = []
    for line_number in range(20):
        easting = 683_000.0 + 40.0 * line_number
        for northing in np.arange(5_450_000.0, 5_450_400.0, 10.0):
            rows.append(
                {
                    "line_id": f"L{line_number:03d}",
                    "easting_m": easting,
                    "northing_m": northing,
                    "gps_altitude_m": 1_240.0,
                    "levelled_nt": np.sin(northing / 50.0) + 0.01 * line_number,
                }
            )
    frame = pd.DataFrame(rows)
    block = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=gpd.points_from_xy(frame["easting_m"], frame["northing_m"]),
        crs="EPSG:32649",
    )
    capped = interpretation._leave_one_line_out(
        block, "levelled_nt", CampaignSettings(target_epsg=EPSG, lolo_max_lines=5)
    )
    assert len(capped) == 5
    assert [row["line_id"] for row in capped] == ["L000", "L005", "L010", "L014", "L019"]
    everything = interpretation._leave_one_line_out(
        block, "levelled_nt", CampaignSettings(target_epsg=EPSG, lolo_max_lines=0)
    )
    assert len(everything) == 20


@pytest.mark.parametrize("cap", [2, 7, 30])
def test_block_selection_never_exceeds_the_observation_cap(cap):
    """Stations far apart need bins much wider than the mesh cell; the cap still holds."""

    import geopandas as gpd

    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

    stations = np.arange(100)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": [f"MAG-L{number // 10:03d}" for number in stations],
            "block_id": "MAG-B01",
            "levelled_nt": np.sin(stations / 5.0),
            "gps_altitude_m": 1_240.0,
            "terrain_m": 1_200.0,
            "agl_m": 40.0,
            "uncertainty_nt": 2.0,
            "igrf_total_nt": 58_900.0,
            "igrf_inclination_deg": 66.0,
            "igrf_declination_deg": 1.5,
        },
        geometry=gpd.points_from_xy(
            683_000.0 + 1_000.0 * (stations // 10), 5_450_000.0 + 1_000.0 * (stations % 10)
        ),
        crs=f"EPSG:{EPSG}",
    )
    settings = CampaignSettings(
        target_epsg=EPSG, max_inversion_observations=cap, inversion_observation_selection="block"
    )
    try:
        prepared = inversion._prepare(frame, settings)
    except MagneticCampaignError as exc:
        assert cap < 4 and "max_inversion_observations" in str(exc)
        return
    assert len(prepared["observed"]) <= cap
    assert prepared["bin_size_m"] > 10 * prepared["mesh_cell_m"]
    assert "widened" in prepared["selection"]


def test_block_selection_refuses_readings_without_a_position(survey_frame):
    import geopandas as gpd

    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

    frame = survey_frame.copy()
    frame.geometry = gpd.points_from_xy(
        np.r_[np.nan, frame.geometry.x.to_numpy()[1:]], frame.geometry.y, crs=frame.crs
    )
    settings = CampaignSettings(
        target_epsg=EPSG, max_inversion_observations=1, inversion_observation_selection="block"
    )
    with pytest.raises(MagneticCampaignError, match="finite position"):
        inversion._prepare(frame, settings)


@pytest.mark.parametrize("cap", [0, -5])
def test_the_observation_cap_must_allow_at_least_one_observation(cap):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

    with pytest.raises(MagneticCampaignError, match="max_inversion_observations"):
        CampaignSettings(target_epsg=EPSG, max_inversion_observations=cap)
