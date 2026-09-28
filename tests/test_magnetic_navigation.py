from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.magnetics.contracts import CampaignInputs
from mining_pipeline.core.magnetics.model_quality import doi_support_mask
from mining_pipeline.core.magnetics.navigation import interpolate_navigation_speed
from mining_pipeline.core.magnetics.processing import (
    MagneticTrialSettings,
    _production_observations,
)
from mining_pipeline.engine.workflows.magnetics import _provenance


def test_doi_support_requires_a_finite_fraction_at_or_above_the_minimum():
    assert doi_support_mask([0.1, 0.5, 0.9, np.nan, 1.1]).tolist() == [
        False,
        True,
        True,
        False,
        False,
    ]


def test_speed_interpolation_keeps_10hz_readings_without_bridging_navigation_outages():
    import geopandas as gpd

    times = pd.date_range("2026-09-22T00:00:00Z", periods=51, freq="100ms")
    frame = pd.DataFrame(
        {
            "timestamp": times,
            "Latitude": 46.0,
            "Longitude": 92.3,
            "Mag": 58000.0,
            "MagValid": 1,
            "Track": 0.0,
            "SpeedOverGround": np.nan,
            "LocationSource": "I",
            "source_stem": "flight",
        }
    )
    frame.loc[[0, 10, 40, 50], "LocationSource"] = "G"
    frame.loc[[0, 10, 40, 50], "SpeedOverGround"] = 6.0
    interpolated = interpolate_navigation_speed(frame)
    assert interpolated.speed_interpolated.sum() == 18
    assert interpolated.loc[11:39, "SpeedOverGround"].isna().all()
    gps = frame.loc[frame.LocationSource.eq("G")].assign(Altitude=2100.0)
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "source_stem": ["flight"],
            "start_utc": [times[0]],
            "end_utc": [times[-1]],
            "line_id": ["L1"],
            "block_id": ["B1"],
            "azimuth_deg": [0.0],
        },
        geometry=[None],
        crs="EPSG:32646",
    )
    observations = _production_observations(
        {"flight": frame},
        {"flight": gps},
        lines,
        32646,
        settings=MagneticTrialSettings(target_epsg=32646),
    )
    assert len(observations) == 22
    assert observations.speed_interpolated.sum() == 18
    assert observations.speed_knots.eq(6.0).all()


def test_repeated_flight_names_have_separate_provenance_counts(tmp_path: Path):
    sources = []
    for day in ("0921", "0922"):
        path = tmp_path / day / "survey.magdata"
        path.parent.mkdir()
        path.write_bytes(day.encode())
        sources.append(path)
    inputs = CampaignInputs(root=tmp_path, survey=tuple(sources))
    lines = pd.DataFrame({"source_stem": ["0921/survey", "0921/survey", "0922/survey"]})
    observations = pd.DataFrame(
        {"source_file": ["0921/survey.magdata"] * 5 + ["0922/survey.magdata"] * 3}
    )
    rows = _provenance(inputs, (), lines, observations, None)
    assert [r["production_lines"] for r in rows] == [2, 1]
    assert [r["retained_observations"] for r in rows] == [5, 3]
    assert {r["processing_disposition"] for r in rows} == {"RETAINED_FOR_INTERPRETATION"}
