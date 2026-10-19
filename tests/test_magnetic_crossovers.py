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
from mining_pipeline.core.magnetics.processing import LineDetectionSettings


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
            LineDetectionSettings(target_epsg=32649),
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


def _with_tie_line(*, tie_height=1000.0, biases=(3.0, -4.0)):
    """The two production profiles and their tie, all as lines of one block's survey."""

    observations, lines, tie = _profiles(biases=biases, tie_height=tie_height)
    tie = tie.assign(line_id="T", tmi_anomaly_nt=tie.mag_nt - 59000)
    readings = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat([observations, tie], ignore_index=True), crs=32649
    )
    first = readings.groupby("line_id").timestamp_utc.min().to_dict()
    last = readings.groupby("line_id").timestamp_utc.max().to_dict()
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "line_id": line_id,
                "block_id": "MAG-B01",
                "line_role": "tie" if line_id == "T" else "production",
                "source_stem": "flight",
                "start_utc": first[line_id],
                "end_utc": last[line_id],
                "length_m": LineString(part.geometry).length,
                "noise_100hz_nt": 1.0,
                "geometry": LineString(part.geometry),
            }
            for line_id, part in readings.groupby("line_id")
        ],
        crs=32649,
    )
    return readings, lines


def test_tie_lines_found_among_a_blocks_lines_are_crossed_with_its_production_lines():
    readings, lines = _with_tie_line(tie_height=1003.0)
    ties, crossovers = qaqc._line_tie_crossovers(
        lines, readings, height_tolerance_m=5.0, start_index=7
    )

    assert list(ties.tie_id) == ["T"] and ties.production_lines_crossed.iloc[0] == 2
    assert sorted(crossovers.line_a) == ["L0", "L1"] and set(crossovers.line_b) == {"T"}
    assert list(crossovers.crossover_id) == ["MAG-X008", "MAG-X009"]
    # A 3 m height difference is within the tolerance: levelling evidence, not QA only.
    assert not crossovers.qa_only.any()
    assert set(crossovers.support_status) == {"height_within_tolerance"}
    np.testing.assert_allclose(crossovers.height_separation_m, 3.0)
    _, strict = qaqc._line_tie_crossovers(lines, readings, height_tolerance_m=0.0, start_index=0)
    assert strict.qa_only.all()


def test_levelling_runs_without_vendor_compensation_and_recovers_line_offsets():
    from mining_pipeline.engine.workflows.magnetics import _level_survey

    readings, lines = _with_tie_line(tie_height=1003.0)
    _, crossovers = qaqc._line_tie_crossovers(
        lines, readings, height_tolerance_m=5.0, start_index=0
    )
    settings = CampaignSettings(target_epsg=32649)
    levelled, metrics, gap = _level_survey(
        readings, crossovers, settings, base=None, base_complete=False
    )

    assert metrics["level_applied"] and metrics["levelled"] and gap == ""
    assert metrics["crossover_rmse_after_nt"] < metrics["crossover_rmse_before_nt"]
    offsets = levelled.groupby("line_id").line_level_offset_nt.first()
    assert float(offsets["L0"] - offsets["L1"]) == pytest.approx(-7.0, abs=1e-6)
    # A line no tie crosses keeps its own level; the rest are still levelled.
    stray = readings.loc[readings.line_id.eq("L1")].assign(line_id="L9", tmi_anomaly_nt=50.0)
    stray.geometry = stray.geometry.translate(xoff=5_000.0)
    with_stray = gpd.GeoDataFrame(pd.concat([readings, stray], ignore_index=True), crs=32649)  # ty: ignore[no-matching-overload]
    partly, reach, note = _level_survey(
        with_stray, crossovers, settings, base=None, base_complete=False
    )
    assert reach["level_applied"] and not reach["levelled"]
    assert reach["level_unreached_lines"] == "L9" and "L9" in note
    assert (partly.loc[partly.line_id.eq("L9"), "line_level_offset_nt"] == 0).all()
    # A base record covering only part of the survey stops it: the two sides of a crossover
    # would not be corrected alike.
    unlevelled, partial, reason = _level_survey(
        readings, crossovers, settings, base=pd.DataFrame({"mag_nt": [1.0]}), base_complete=False
    )
    assert not partial["level_applied"] and "base record" in reason
    np.testing.assert_array_equal(unlevelled.levelled_nt, unlevelled.tmi_anomaly_nt)


def test_crossover_residuals_are_corrected_alike_without_vendor_compensation():
    readings, lines = _with_tie_line(tie_height=1003.0)
    _, crossovers = qaqc._line_tie_crossovers(
        lines, readings, height_tolerance_m=5.0, start_index=0
    )
    base = pd.DataFrame(
        {
            "timestamp_utc": pd.date_range("2026-08-01T00:00:00Z", periods=60, freq="5s"),
            "mag_nt": 59_000.0 + np.arange(60) * 0.1,
        }
    )
    corrected = corrections.correct_crossover_residuals(
        crossovers, base, (), CampaignSettings(target_epsg=32649)
    )
    assert corrected.production_corrections_applied.all()
    assert np.isfinite(corrected.residual_nt).all()


def test_a_blocks_perpendicular_lines_become_its_ties_and_leave_its_spacing():
    from mining_pipeline.core.magnetics import processing

    rows = []
    for index, offset in enumerate((0.0, 10.0, 100.0, 200.0, 300.0, 310.0)):
        rows.append(
            {
                "line_id": f"P{index}",
                "azimuth_deg": 98.0 if index % 2 else 278.0,
                "length_m": 1_500.0,
                "cross_coordinate_m": offset,
                "geometry": LineString([(0, offset), (1_500, offset)]),
            }
        )
    for index, x in enumerate((300.0, 900.0)):
        rows.append(
            {
                "line_id": f"T{index}",
                "azimuth_deg": 8.0,
                "length_m": 400.0,
                "cross_coordinate_m": 150.0,
                "geometry": LineString([(x, -20), (x, 320)]),
            }
        )
    lines = gpd.GeoDataFrame(rows, crs=32649).assign(block_id="MAG-B01")  # ty: ignore[no-matching-overload]
    classified = qaqc._classify_line_roles(lines, 25.0)

    assert list(classified.loc[classified.line_role.eq("tie"), "line_id"]) == ["T0", "T1"]
    assert classified.loc[classified.line_role.eq("tie"), "spacing_from_previous_m"].isna().all()
    # Repeats 10 m apart are not the spacing; the 90-100 m steps are.
    spacing = processing.measured_line_spacing(classified)
    assert spacing["MAG-B01"] == pytest.approx(100.0)
    distances = processing.blanking_distances(
        classified.block_id, spacing, configured_m=None, floor_m=35.0
    )
    assert distances["MAG-B01"]["blanking_distance_m"] == pytest.approx(70.0)
    assert "measured production-line spacing" in distances["MAG-B01"]["blanking_basis"]
    configured = processing.blanking_distances(
        classified.block_id, spacing, configured_m=45.0, floor_m=35.0
    )
    assert configured["MAG-B01"]["blanking_distance_m"] == 45.0
    unmeasured = processing.blanking_distances(["MAG-B02"], {}, configured_m=None, floor_m=35.0)
    assert unmeasured["MAG-B02"]["blanking_distance_m"] == 35.0
