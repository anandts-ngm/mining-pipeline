"""Crossover comparisons must preserve physical spatial gradients."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from shapely import affinity
from shapely.geometry import LineString, Point, box

from mining_pipeline.core import survey_lines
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


def test_a_tie_flown_within_a_flight_takes_its_heights_between_the_receivers_fixes():
    """The receiver gives a height once a second and the magnetometer reads ten times a second.

    A tie found within a flight compares its readings at the crossing, and those readings
    carry no height of their own; taken from the fixes either side, as the production lines'
    are, the crossover is levelling evidence instead of a QA-only comparison.
    """

    observations, lines, tie = _profiles(tie_height=1000.0)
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
    raw.loc[[1, 2, 3], "Altitude"] = np.nan

    _, crossovers = qaqc._tie_crossovers(
        {"source": raw},
        {"source": raw},
        lines,
        observations,
        0,
        LineDetectionSettings(target_epsg=32649),
    )

    assert len(crossovers) == 2
    np.testing.assert_allclose(crossovers.tie_altitude_m, 1000.0)
    assert set(crossovers.support_status) == {"common_position_and_height"}
    assert not crossovers.qa_only.any()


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
    result, solved = corrections.level_lines(observations, crossovers)
    offsets = result.groupby("line_id").line_level_offset_nt.first()
    assert float(offsets.loc["L0"] - offsets.loc["L1"]) == pytest.approx(
        biases[1] - biases[0], abs=1e-7
    )
    assert len(survey_lines.network_parts(crossovers)) == 1
    np.testing.assert_allclose(
        survey_lines.crossover_residuals_after(crossovers, solved, residual_column="residual_nt"),
        0,
        atol=1e-7,
    )
    if not any(biases):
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
    levelled, offsets, metrics, reason = _level_survey(readings, crossovers)

    assert metrics["level_applied"] and reason == ""
    assert metrics["crossover_rmse_after_nt"] < metrics["crossover_rmse_before_nt"]
    by_line = levelled.groupby("line_id").line_level_offset_nt.first()
    assert float(by_line["L0"] - by_line["L1"]) == pytest.approx(-7.0, abs=1e-6)
    assert by_line.to_dict() == pytest.approx(offsets)
    # A line no tie crosses keeps its own level; the rest are still levelled.
    stray = readings.loc[readings.line_id.eq("L1")].assign(line_id="L9", tmi_anomaly_nt=50.0)
    stray.geometry = stray.geometry.translate(xoff=5_000.0)
    with_stray = gpd.GeoDataFrame(pd.concat([readings, stray], ignore_index=True), crs=32649)  # ty: ignore[no-matching-overload]
    partly, _offsets, reach, note = _level_survey(with_stray, crossovers)
    assert reach["level_applied"] and note == ""
    assert (partly.loc[partly.line_id.eq("L9"), "line_level_offset_nt"] == 0).all()


def _network(pairs, residual_after, *, noise=0.1, separation=3.0, gradient=0.0):
    """Crossovers of production line and tie ``pairs`` with the misfit left after levelling."""

    count = len(pairs)
    crossovers = pd.DataFrame(
        {
            "line_a": [line for line, _tie in pairs],
            "line_b": [tie for _line, tie in pairs],
            "residual_nt": np.full(count, 10.0),
            "residual_after_nt": np.resize(np.asarray(residual_after, dtype=float), count),
            "uncertainty_nt": np.full(count, noise),
            "noise_uncertainty_nt": np.full(count, noise),
            "height_separation_m": np.full(count, separation),
        }
    )
    return corrections.add_height_uncertainty(crossovers, np.full(count, gradient))


def _block(*line_ids, block_id="MAG-B01"):
    return pd.DataFrame({"line_id": list(line_ids), "block_id": block_id})


def test_a_crossover_uncertainty_adds_the_field_change_between_its_two_heights():
    crossovers = _network([("L1", "T1"), ("L2", "T1")], [0.0], noise=0.1, gradient=-0.5)

    np.testing.assert_allclose(crossovers.vertical_gradient_nt_per_m, 0.5)
    np.testing.assert_allclose(crossovers.height_uncertainty_nt, 1.5)
    np.testing.assert_allclose(crossovers.uncertainty_nt, np.hypot(0.1, 1.5))
    assert crossovers.uncertainty_basis.str.contains("height separation").all()
    unknown = corrections.add_height_uncertainty(
        crossovers.assign(height_separation_m=[2.0, np.nan]), [np.nan, 0.5]
    )
    np.testing.assert_allclose(unknown.uncertainty_nt, 0.1)
    assert unknown.uncertainty_basis.str.contains("noise only").all()


def test_the_height_term_decides_whether_a_drape_flown_network_is_accepted():
    pairs = [("L1", "T1"), ("L2", "T1"), ("L1", "T2"), ("L2", "T2")]
    lines = _block("L1", "L2", "T1", "T2")
    noise_only = _network(pairs, [0.9, -0.9], gradient=0.0)
    with_height = _network(pairs, [0.9, -0.9], gradient=0.5)

    _status, [rejected] = survey_lines.levelling_verdicts(
        noise_only, lines, unit="nt", uncertainty_factor=3
    )
    status, [accepted] = survey_lines.levelling_verdicts(
        with_height, lines, unit="nt", uncertainty_factor=3
    )

    # 0.9 nT left at the crossovers is thirty times the 0.1 nT sensor noise, but well within
    # what 3 m of height at 0.5 nT/m does to the field.
    assert rejected["verdict"] == survey_lines.LEVEL_REJECTED
    assert rejected["tolerance_nt"] == pytest.approx(0.3)
    assert accepted["verdict"] == survey_lines.LEVEL_ACCEPTED
    assert accepted["tolerance_nt"] == pytest.approx(3 * np.hypot(0.1, 1.5))
    assert accepted["rms_after_nt"] == pytest.approx(0.9)
    assert set(status.level_status) == {survey_lines.LEVEL_ACCEPTED}
    assert set(_status.level_status) == {survey_lines.LEVEL_REJECTED}


def test_untied_lines_and_unjoined_network_parts_make_a_block_partly_accepted():
    pairs = [("L1", "T1"), ("L2", "T1"), ("L3", "T2"), ("L4", "T2")]
    lines = pd.concat(
        [_block("L1", "L2", "L3", "L4", "L5", "T1", "T2"), _block("L6", block_id="MAG-B02")]
    )

    status, blocks = survey_lines.levelling_verdicts(
        _network(pairs, [0.05]), lines, unit="nt", uncertainty_factor=3
    )

    first, second = blocks
    assert first["verdict"] == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert first["untied_lines"] == ["L5"] and first["tied_lines"] == 6
    assert first["network_parts"] == 2 and first["part_ties"] == [["T1"], ["T2"]]
    assert second["verdict"] == survey_lines.LEVEL_NOT_LEVELLED and second["crossovers"] == 0
    assert status.loc["L5", "level_status"] == "untied"
    assert status.loc["L5", "level_network_part"] == 0
    assert status.loc[["L1", "L3"], "level_status"].tolist() == ["accepted", "accepted"]
    assert status.loc[["L1", "L3"], "level_network_part"].tolist() == [1, 2]
    assert status.loc["T1", "level_crossovers"] == 2
    assert survey_lines.campaign_level_verdict(blocks) == survey_lines.LEVEL_PARTLY_ACCEPTED
    joined, [whole] = survey_lines.levelling_verdicts(
        _network([*pairs, ("L2", "T2"), ("L5", "T2")], [0.05]),
        _block("L1", "L2", "L3", "L4", "L5", "T1", "T2"),
        unit="nt",
        uncertainty_factor=3,
    )
    assert whole["verdict"] == survey_lines.LEVEL_ACCEPTED and whole["network_parts"] == 1
    assert joined.level_network_part.eq(1).all()


def test_survey_level_verdict_from_block_verdicts():
    verdict = survey_lines.campaign_level_verdict
    accepted, partly, rejected, none = (
        {"verdict": value}
        for value in (
            survey_lines.LEVEL_ACCEPTED,
            survey_lines.LEVEL_PARTLY_ACCEPTED,
            survey_lines.LEVEL_REJECTED,
            survey_lines.LEVEL_NOT_LEVELLED,
        )
    )
    assert verdict([accepted, accepted]) == survey_lines.LEVEL_ACCEPTED
    assert verdict([accepted, none]) == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert verdict([accepted, partly]) == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert verdict([partly, rejected]) == survey_lines.LEVEL_REJECTED
    assert verdict([none]) == verdict([]) == survey_lines.LEVEL_NOT_LEVELLED


def test_levelling_acceptance_flags_untied_lines_on_lines_coverage_metrics_and_sheets():
    from affine import Affine

    from mining_pipeline.core.magnetics.contracts import ProcessingState
    from mining_pipeline.engine.workflows.magnetics import _accept_levelling, _level_survey

    readings, lines = _with_tie_line(tie_height=1003.0)
    stray = lines.iloc[[0]].assign(line_id="L9")
    stray.geometry = stray.geometry.translate(xoff=5_000.0)
    lines = gpd.GeoDataFrame(pd.concat([lines, stray], ignore_index=True), crs=32649)  # ty: ignore[no-matching-overload]
    _, crossovers = qaqc._line_tie_crossovers(
        lines, readings, height_tolerance_m=5.0, start_index=0
    )
    beyond = crossovers.iloc[[0]].assign(
        crossover_id="MAG-X099", qa_only=True, support_status="different_height_comparison"
    )
    crossovers = gpd.GeoDataFrame(pd.concat([crossovers, beyond], ignore_index=True), crs=32649)  # ty: ignore[no-matching-overload]
    _, offsets, _, reason = _level_survey(readings, crossovers.loc[~crossovers.qa_only])
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01"]}, geometry=[box(499_700, 5_499_800, 500_300, 5_500_200)], crs=32649
    )
    # The south-first grid's dT/dz is 0.2 nT/m, the synthetic field's own gradient.
    transform = Affine(10.0, 0.0, 499_700.0, 0.0, -10.0, 5_500_200.0)
    state = ProcessingState()

    crossovers, lines, coverage, notes = _accept_levelling(
        state,
        crossovers,
        offsets,
        lines,
        coverage,
        vertical_gradient=np.full((40, 60), -0.2),
        transform=transform,
        settings=CampaignSettings(target_epsg=32649),
        reason=reason,
    )

    np.testing.assert_allclose(crossovers.vertical_gradient_nt_per_m, 0.2)
    np.testing.assert_allclose(crossovers.height_uncertainty_nt, 0.6)
    np.testing.assert_allclose(crossovers.residual_after_nt.iloc[:2], 0.0, atol=1e-6)
    by_line = lines.set_index("line_id")
    assert by_line.level_status.to_dict() == {
        "L0": "accepted",
        "L1": "accepted",
        "T": "accepted",
        "L9": "untied",
    }
    assert by_line.loc["L9", "line_level_offset_nt"] == 0.0
    assert coverage.level_verdict.tolist() == [survey_lines.LEVEL_PARTLY_ACCEPTED]
    assert coverage.level_untied_lines.tolist() == ["L9"]
    assert state.metrics["level_verdict"] == survey_lines.LEVEL_PARTLY_ACCEPTED
    assert state.metrics["level_untied_lines"] == "L9"
    assert state.metrics["crossovers_beyond_height_tolerance"] == 1
    assert state.checks["tie_line_leveling_passed"]
    assert not state.checks["tie_line_network_complete"]
    assert state.stage.value == "LEVELLED"
    [gap] = state.gaps
    assert gap.startswith("Tie-line levelling partly accepted: MAG-B01: 2 crossovers")
    assert "1 line(s) no tie crosses keep their own level (L9)" in gap
    assert "1 crossover(s) beyond the 5 m height tolerance are QA only" in gap
    assert "L9" in notes["MAG-B01"] and "L9" in notes[""]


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


def test_a_crossover_side_outside_the_base_record_keeps_its_measured_field():
    """A partial base record corrects each crossover side as it corrects a reading then.

    The production sides were flown 100-111 s into the day and the tie 0-48 s. A base record
    covering only 60-140 s corrects the production sides and leaves the tie sides measured, as
    it leaves the tie's readings, so levelling can still compare them like for like.
    """

    readings, lines = _with_tie_line(tie_height=1003.0)
    _, crossovers = qaqc._line_tie_crossovers(
        lines, readings, height_tolerance_m=5.0, start_index=0
    )
    settings = CampaignSettings(target_epsg=32649)
    seconds = np.arange(0.0, 141.0, 5.0)

    def base(start_s):
        kept = seconds >= start_s
        return pd.DataFrame(
            {
                "timestamp_utc": pd.Timestamp("2026-08-01T00:00:00Z")
                + pd.to_timedelta(seconds[kept], unit="s"),
                "mag_nt": 59_000.0 + 0.5 * seconds[kept],
            }
        )

    measured = corrections.correct_crossover_residuals(crossovers, None, (), settings)
    partial = corrections.correct_crossover_residuals(crossovers, base(60.0), (), settings)
    complete = corrections.correct_crossover_residuals(crossovers, base(0.0), (), settings)

    assert partial.production_corrections_applied.all()
    line_time = (
        pd.to_datetime(crossovers.line_timestamp_utc, utc=True, format="mixed")
        - pd.Timestamp("2026-08-01T00:00:00Z")
    ).dt.total_seconds()
    tie_time = (
        pd.to_datetime(crossovers.tie_timestamp_utc, utc=True, format="mixed")
        - pd.Timestamp("2026-08-01T00:00:00Z")
    ).dt.total_seconds()
    reference = 59_000.0 + 0.5 * float(np.median(seconds[seconds >= 60.0]))
    np.testing.assert_allclose(
        partial.residual_nt,
        measured.residual_nt - (59_000.0 + 0.5 * line_time - reference),
        atol=1e-6,
    )
    np.testing.assert_allclose(
        complete.residual_nt,
        measured.residual_nt - 0.5 * (line_time - tie_time),
        atol=1e-6,
    )


def test_a_blocks_perpendicular_lines_become_its_ties_and_leave_its_spacing():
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
    classified = survey_lines.classify_line_roles(lines, 25.0)

    assert list(classified.loc[classified.line_role.eq("tie"), "line_id"]) == ["T0", "T1"]
    assert classified.loc[classified.line_role.eq("tie"), "spacing_from_previous_m"].isna().all()
    # Repeats 10 m apart are not the spacing; the 90-100 m steps are.
    spacing = survey_lines.measured_line_spacing(classified)
    assert spacing["MAG-B01"] == pytest.approx(100.0)
    distances = survey_lines.blanking_distances(
        classified.block_id, spacing, configured_m=None, floor_m=35.0
    )
    assert distances["MAG-B01"]["blanking_distance_m"] == pytest.approx(70.0)
    assert "measured production-line spacing" in distances["MAG-B01"]["blanking_basis"]
    configured = survey_lines.blanking_distances(
        classified.block_id, spacing, configured_m=45.0, floor_m=35.0
    )
    assert configured["MAG-B01"]["blanking_distance_m"] == 45.0
    unmeasured = survey_lines.blanking_distances(["MAG-B02"], {}, configured_m=None, floor_m=35.0)
    assert unmeasured["MAG-B02"]["blanking_distance_m"] == 35.0
