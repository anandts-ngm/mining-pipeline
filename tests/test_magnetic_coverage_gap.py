"""A flight block flown wholly outside the licence must become a recorded coverage gap.

Regression for the 2026-08-27 finding at Khetsuu Khutul: MAG-B02 (0928 flight) lay entirely outside
XV-022905, and coverage emitted no row for it, so the field QA finding was lost.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pyproj import Transformer
from shapely.geometry import box

from mining_pipeline.core.magnetics.processing import (
    LineDetectionSettings,
    _coverage_layers,
    _detect_production_lines,
    _survey_axis,
)


def _two_block_survey(epsg: int = 32649) -> dict[str, pd.DataFrame]:
    """Six N-S lines in two 3-line blocks 200 m apart: B01 at E 500000-500100, B02 at E 500300-500400."""

    inverse = Transformer.from_crs(epsg, 4326, always_xy=True)
    gps: dict[str, pd.DataFrame] = {}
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
    return gps


def test_block_outside_licence_is_a_recorded_gap():
    epsg = 32649
    gps = _two_block_survey(epsg)
    settings = LineDetectionSettings(target_epsg=epsg)
    axis = _survey_axis(gps, epsg, settings)
    lines = _detect_production_lines(gps, axis, epsg, settings)
    assert lines["block_id"].nunique() == 2

    # licence covers the western block only; the eastern block sits 200 m east of it
    licence = box(499_900, 5_499_900, 500_200, 5_501_300)
    west = lines.geometry.centroid.x < 500_200
    (inside_block,) = set(lines.loc[west, "block_id"])
    (outside_block,) = set(lines.loc[~west, "block_id"])
    assert inside_block != outside_block

    coverage, gaps = _coverage_layers(lines, licence, settings)

    assert list(coverage["block_id"]) == [inside_block]
    outside = gaps[gaps["gap_type"].eq("flight_block_outside_licence")]
    assert len(outside) == 1
    assert outside["status"].iloc[0] == "DATA_GAP"
    assert outside["area_m2"].iloc[0] > 0
    assert outside["block_id"].iloc[0] == outside_block
    # gap ids stay unique across both gap kinds
    assert gaps["gap_id"].is_unique
