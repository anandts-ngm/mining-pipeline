"""Observation selection and iteration controls for the magnetic inversions."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics import inversion
from mining_pipeline.core.magnetics.contracts import CampaignSettings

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
    # The mean of n readings at 2 nT each is quieter than one reading, but never below the floor.
    assert np.all(prepared["uncertainty"] >= 1.0) and np.all(prepared["uncertainty"] <= 2.0)
    assert np.isclose(np.median(prepared["observed"]), 0.0)
    assert prepared["topography"][:, 2].min() == pytest.approx(1_200.0)
    assert len(prepared["indices"]) == count and prepared["indices"].max() < len(survey_frame)


def test_iteration_controls_follow_the_settings():
    default = CampaignSettings(target_epsg=EPSG)
    tuned = CampaignSettings(
        target_epsg=EPSG, inversion_max_iterations=30, inversion_irls_iterations=10
    )
    assert inversion._iterations(default, 8) == 8 and inversion._irls_iterations(default, 2) == 2
    assert inversion._iterations(tuned, 8) == 30 and inversion._irls_iterations(tuned, 2) == 10
    assert inversion._iterations(None, 7) == 7 and inversion._irls_iterations(None, 1) == 1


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
