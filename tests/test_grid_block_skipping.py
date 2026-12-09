"""A survey block too thin to grid is reported, not fatal."""

from __future__ import annotations

from typing import cast

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.equivalent_sources import MIN_REDUCED_READINGS_FOR_GRID
from mining_pipeline.core.magnetics.interpretation import build_interpretation_grids

EPSG = 32646
LEFT, BOTTOM = 450_000.0, 5_100_000.0


def _block(block_id, *, x0, lines_count, readings_per_line, spacing=50.0, length=600.0):
    """One block of parallel north-south lines, with observations along each."""

    line_rows = []
    observation_rows = []
    for index in range(lines_count):
        x = x0 + index * spacing
        line_id = f"{block_id}-L{index:02d}"
        line_rows.append(
            {
                "line_id": line_id,
                "block_id": block_id,
                "geometry": LineString([(x, BOTTOM), (x, BOTTOM + length)]),
            }
        )
        northings = np.linspace(BOTTOM, BOTTOM + length, readings_per_line)
        for order, northing in enumerate(northings):
            observation_rows.append(
                {
                    "line_id": line_id,
                    "block_id": block_id,
                    "easting_m": x,
                    "northing_m": float(northing),
                    "gps_altitude_m": 1900.0 + 100.0,
                    "tmi_anomaly_nt": float(20.0 * np.sin(order / 5.0)),
                    "igrf_inclination_deg": 65.0,
                    "igrf_declination_deg": 2.0,
                }
            )
    return line_rows, observation_rows


def _campaign(blocks):
    line_rows: list[dict] = []
    observation_rows: list[dict] = []
    for spec in blocks:
        rows, observations = _block(**spec)
        line_rows += rows
        observation_rows += observations
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        line_rows, geometry="geometry", crs=f"EPSG:{EPSG}"
    )
    frame = pd.DataFrame(observation_rows)
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=gpd.points_from_xy(frame["easting_m"], frame["northing_m"]),
        crs=f"EPSG:{EPSG}",
    )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "block_id": block_id,
                "geometry": cast(gpd.GeoDataFrame, part).union_all().buffer(80.0),
            }
            for block_id, part in lines.groupby("block_id")
        ],
        geometry="geometry",
        crs=f"EPSG:{EPSG}",
    )
    return observations, lines, coverage


def test_a_thin_block_is_skipped_and_the_healthy_blocks_still_grid():
    """One thin block must not discard every block that was fine.

    Separate survey areas, an aborted flight or a tie strip all leave a block with too few
    readings to constrain an equivalent-source fit. Raising on the first one threw the whole
    campaign away; at Khetsuu Khutul that meant no magnetic products at all.
    """

    observations, lines, coverage = _campaign(
        [
            {"block_id": "MAG-B01", "x0": LEFT, "lines_count": 6, "readings_per_line": 40},
            # Far enough away to stay its own block, and far too thin to grid.
            {"block_id": "MAG-B02", "x0": LEFT + 5_000.0, "lines_count": 1, "readings_per_line": 5},
        ]
    )
    settings = CampaignSettings(target_epsg=EPSG)

    grids, _transform, _cv, metrics, _surface, _support = build_interpretation_grids(
        observations, lines, coverage, settings, induced_magnetization_supported=False
    )

    assert metrics["blocks_gridded"] == 1
    assert metrics["blocks_too_thin_to_grid"] == 1
    # The healthy block really did produce a field, not an empty sheet.
    assert any(np.isfinite(values).any() for values in grids.values())


def test_a_campaign_where_no_block_can_be_gridded_still_fails_loudly():
    """Skipping thin blocks must not turn a campaign with nothing to grid into a silent success."""

    observations, lines, coverage = _campaign(
        [
            {"block_id": "MAG-B01", "x0": LEFT, "lines_count": 1, "readings_per_line": 4},
            {"block_id": "MAG-B02", "x0": LEFT + 5_000.0, "lines_count": 1, "readings_per_line": 4},
        ]
    )
    settings = CampaignSettings(target_epsg=EPSG)

    with pytest.raises(MagneticCampaignError, match="no survey block carried enough readings"):
        build_interpretation_grids(
            observations, lines, coverage, settings, induced_magnetization_supported=False
        )


def test_the_gridding_minimum_is_stated_rather_than_hidden():
    assert MIN_REDUCED_READINGS_FOR_GRID >= 10
