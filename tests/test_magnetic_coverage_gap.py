"""A flight block flown wholly outside the licence must become a recorded gap, not an IndexError.

Regression for the 2026-08-27 finding at Khetsuu Khutul: MAG-B02 (0928 flight) lay entirely outside
XV-022905. ``_coverage_layers`` emitted no coverage row for it while ``_grid_products`` still indexed
``coverage.loc[...].iloc[0]`` for every block and died on a bare positional indexer.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
from pyproj import Transformer
from shapely.geometry import box

from mining_pipeline.core.magnetics.processing import (
    MagneticTrialSettings,
    _coverage_layers,
    _detect_production_lines,
    _grid_products,
    _survey_axis,
)


def _two_block_survey(epsg: int = 32649):
    """Six N-S lines in two 3-line blocks 200 m apart: B01 at E 500000-500100, B02 at E 500300-500400."""
    import geopandas as gpd

    inverse = Transformer.from_crs(epsg, 4326, always_xy=True)
    gps: dict[str, pd.DataFrame] = {}
    points = []
    for index, easting in enumerate(
        (500_000, 500_050, 500_100, 500_300, 500_350, 500_400), start=1
    ):
        northings = np.linspace(5_500_000, 5_501_200, 401)
        if index % 2 == 0:
            northings = northings[::-1]
        x = np.full(northings.size, float(easting))
        longitude, latitude = inverse.transform(x, northings)
        gps[f"ACQU{index:02d}"] = pd.DataFrame(
            {
                "timestamp": pd.date_range(
                    f"2026-08-24T0{index}:00:00Z", periods=x.size, freq="1s"
                ),
                "Latitude": latitude,
                "Longitude": longitude,
                "Track": 0.0 if index % 2 else 180.0,
                "SpeedOverGround": 6.0,
            }
        )
        points.append(pd.DataFrame({"easting_m": x, "northing_m": northings}))
    observations = pd.concat(points, ignore_index=True)
    observations["gps_altitude_m"] = 60.0
    observations["tmi_residual_nt"] = 40.0 * np.sin(
        observations["northing_m"] / 250.0
    ) + 5.0 * np.cos(observations["easting_m"] / 40.0)
    return gps, gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        observations,
        geometry=gpd.points_from_xy(observations.easting_m, observations.northing_m),
        crs=epsg,
    )


def test_block_outside_licence_is_a_gap_and_gridding_skips_it():
    epsg = 32649
    gps, observations = _two_block_survey(epsg)
    settings = MagneticTrialSettings(target_epsg=epsg, block_reduce_m=25.0, grid_spacing_m=25.0)
    axis = _survey_axis(gps, epsg, settings)
    lines = _detect_production_lines(gps, axis, epsg, settings)
    assert lines["block_id"].nunique() == 2

    # licence covers the western block only; the eastern block sits 200 m east of it
    licence = box(499_900, 5_499_900, 500_200, 5_501_300)
    west = lines.geometry.centroid.x < 500_200
    (inside_block,) = set(lines.loc[west, "block_id"])
    (outside_block,) = set(lines.loc[~west, "block_id"])
    assert inside_block != outside_block
    observations["block_id"] = np.where(
        observations["easting_m"] < 500_200, inside_block, outside_block
    )

    coverage, gaps = _coverage_layers(lines, licence, settings)

    assert list(coverage["block_id"]) == [inside_block]
    outside = gaps[gaps["gap_type"].eq("flight_block_outside_licence")]
    assert len(outside) == 1
    assert outside["status"].iloc[0] == "DATA_GAP"
    assert outside["area_m2"].iloc[0] > 0
    assert outside["block_id"].iloc[0] == outside_block
    # gap ids stay unique across both gap kinds
    assert gaps["gap_id"].is_unique

    wmm = SimpleNamespace(inclination_deg=64.0, declination_deg=1.5)
    grids, transform = _grid_products(observations, lines, coverage, wmm, settings)

    tmi = grids["tmi_residual"]
    assert np.isfinite(tmi).any(), "block 1 must still be gridded"
    # nothing was written where block 2 lives (east of the licence)
    cols = np.arange(tmi.shape[1])
    east_of_licence = transform.c + (cols + 0.5) * transform.a > 500_200
    assert not np.isfinite(tmi[:, east_of_licence]).any()
