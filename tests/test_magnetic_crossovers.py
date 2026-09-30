"""Crossover comparisons must preserve physical spatial gradients."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from shapely import affinity
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.magnetics import corrections, qaqc
from mining_pipeline.core.magnetics.contracts import CampaignInputs, CampaignSettings
from mining_pipeline.core.magnetics.processing import MagneticTrialSettings


def _profiles(*, biases=(0.0, 0.0), tie_height=1000.0, missing_height=False):
    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    origin = pd.Timestamp("2026-08-01T00:00:00Z")

    def point(x, y, z, moment, line, bias=0):
        longitude, latitude = inverse.transform(500_000 + x, 5_500_000 + y)
        return {
            "line_id": line,
            "source_file": "observations",
            "timestamp_utc": origin + pd.Timedelta(seconds=moment),
            "longitude": longitude,
            "latitude": latitude,
            "gps_altitude_m": z,
            "mag_nt": 59000 + 2 * x + 3 * y + 0.2 * (z - 1000) + bias,
            "track_deg": 0,
            "geometry": Point(500_000 + x, 5_500_000 + y),
        }

    records = []
    for i, (x, ys) in enumerate(((0, (-13, 27)), (100, (-21, 9)))):
        records.extend(
            point(x, y, 1000, 100 + i * 10 + j, f"L{i}", biases[i]) for j, y in enumerate(ys)
        )
    observations = gpd.GeoDataFrame(records, crs=32649)  # ty: ignore[no-matching-overload]
    observations["tmi_anomaly_nt"] = observations.mag_nt - 59000
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {"line_id": line, "noise_100hz_nt": 1.0, "geometry": LineString(part.geometry)}
            for line, part in observations.groupby("line_id")
        ],
        crs=32649,
    )
    tie = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [point(x, 0, tie_height, i * 12, "T") for i, x in enumerate((-200, -10, 80, 130, 400))],
        crs=32649,
    )
    if missing_height:
        tie["gps_altitude_m"] = np.nan
    return observations, lines, tie


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("biases", [(0.0, 0.0), (3.0, -4.0)])
def test_geometric_crossovers_preserve_affine_field_and_recover_relative_bias(native, biases):
    observations, lines, tie = _profiles(biases=biases)
    if native:
        raw = pd.DataFrame(tie.drop(columns="geometry")).rename(
            columns={
                "timestamp_utc": "timestamp",
                "latitude": "Latitude",
                "longitude": "Longitude",
                "gps_altitude_m": "Altitude",
                "mag_nt": "Mag",
                "track_deg": "Track",
            }
        )
        raw["Track"] = 90.0
        raw["SpeedOverGround"] = 6.0
        raw["MagValid"] = 1
        _, crossovers = qaqc._tie_crossovers(
            {"source": raw},
            {"source": raw},
            lines,
            observations,
            0,
            MagneticTrialSettings(target_epsg=32649),
        )
    else:
        _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    assert len(crossovers) == 2
    np.testing.assert_allclose(crossovers.residual_nt, biases, atol=1e-7)
    np.testing.assert_allclose(crossovers.geometry.y, 5_500_000, atol=1e-8)
    assert not crossovers.qa_only.any()
    result, metrics = corrections.level_lines(
        observations, crossovers, CampaignSettings(target_epsg=32649)
    )
    offsets = result.groupby("line_id").line_level_offset_nt.first()
    assert float(offsets.loc["L0"] - offsets.loc["L1"]) == pytest.approx(
        biases[1] - biases[0], abs=1e-7
    )
    assert metrics["level_network_complete"]
    if any(biases):
        assert metrics["levelled"]
    else:
        np.testing.assert_allclose(offsets, 0, atol=1e-7)


def test_nearby_profiles_without_an_intersection_are_not_crossovers():
    observations, lines, tie = _profiles()
    tie.geometry = [Point(p.x, p.y + 40) for p in tie.geometry]
    _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    assert crossovers.empty


@pytest.mark.parametrize("missing_height", [False, True])
def test_different_or_unknown_heights_remain_qa_only(missing_height):
    observations, lines, tie = _profiles(tie_height=1020, missing_height=missing_height)
    _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    assert len(crossovers) == 2
    assert crossovers.qa_only.all()
    assert crossovers.support_status.str.contains("height").all()
    if not missing_height:
        np.testing.assert_allclose(crossovers.height_separation_m, 20)
        np.testing.assert_allclose(crossovers.residual_nt, -4, atol=1e-7)


def test_unsupported_crossovers_do_not_trigger_production_corrections():
    observations, lines, tie = _profiles(missing_height=True)
    _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    result = corrections.correct_crossover_residuals(
        crossovers, None, (), CampaignSettings(target_epsg=32649)
    )
    assert not result.production_corrections_applied.any()
    np.testing.assert_array_equal(result.residual_nt, crossovers.residual_nt)


def test_prepare_survey_does_not_retain_crossovers_outside_final_boundary(tmp_path):
    observations, _, tie = _profiles()
    frame = pd.concat(
        [observations.assign(line_kind="production"), tie.assign(line_kind="tie")],
        ignore_index=True,
    ).drop(columns=["geometry", "tmi_anomaly_nt"])
    source = tmp_path / "supplied.csv"
    frame.to_csv(source, index=False)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(499950, 5500010, 500150, 5500040)], crs=32649
    )
    result = qaqc.prepare_survey(
        CampaignInputs(root=tmp_path, survey=(source,)),
        (),
        boundary=boundary,
        dem_path=None,
        settings=CampaignSettings(target_epsg=32649),
    )
    assert len(result[0]) == 1
    assert result[5].empty


def test_clipped_line_gaps_cannot_supply_crossovers():
    observations, lines, tie = _profiles()
    lines.geometry = lines.geometry.difference(box(499950, 5499999, 500150, 5500001))
    _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    assert crossovers.empty


def test_exact_observed_vertex_does_not_inherit_adjacent_missing_altitude():
    observations, lines, tie = _profiles()
    tie = tie.iloc[:3].copy()
    tie.geometry = [Point(499800, 5500000), Point(500000, 5500000), Point(500080, 5500000)]
    tie["mag_nt"] = [58600.0, 59000.0, 59160.0]
    tie.loc[tie.index[-1], "gps_altitude_m"] = np.nan
    _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    assert len(crossovers) == 1
    assert not crossovers.qa_only.any()
    assert crossovers.tie_altitude_m.iloc[0] == 1000


@pytest.mark.parametrize("angle", [1, 7, 17.7, 31, 45, 63, 89])
def test_rotated_affine_crossovers_survive_projected_coordinate_roundoff(angle):
    observations, lines, tie = _profiles()
    for frame in (observations, tie):
        frame.geometry = frame.geometry.apply(
            lambda point: affinity.rotate(point, angle, origin=(500000, 5500000))
        )
        frame["mag_nt"] = 59000 + 2 * (frame.geometry.x - 500000) + 3 * (frame.geometry.y - 5500000)
    lines.geometry = [LineString(part.geometry) for _, part in observations.groupby("line_id")]
    _, crossovers = qaqc._normalized_tie_crossovers(tie, lines, observations)
    assert len(crossovers) == 2
    np.testing.assert_allclose(crossovers.residual_nt, 0, atol=1e-7)
