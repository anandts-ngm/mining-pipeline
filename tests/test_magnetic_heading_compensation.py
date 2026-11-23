"""A heading correction measured from a flown survey's own readings: declared with its basis and
limits, applied by each reading's track, recorded as measured and checked against the run's own
adjacent lines; and the owner's other declarations behind a flown campaign's production checks."""

import json

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.config import MagneticSurveyConfig, processing_standard
from mining_pipeline.core.magnetics import corrections, heading_compensation, qaqc
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.decision_acceptance import (
    checked_measured_heading_compensation,
)

STANDARD = processing_standard()["area"]["magnetic_survey"]


def _declaration(**changes):
    declared = {
        "accepted_on": "2026-11-23",
        "east_west_nt": 4.4,
        "east_west_standard_error_nt": 0.6,
        "north_south_nt": None,
        "north_south_uncertainty_nt": 6.2,
        "tolerance_nt": 1.0,
        "tolerance_basis": "GA Record 2023/04, section 10.7",
        "valid_from": "2026-08-01",
        "valid_until": "2026-10-31",
        "basis": "crossovers flown east and west before levelling",
        "limits": "no manoeuvre test; north-south not established",
    }
    declared.update(changes)
    return declared


def _block(heading_error_nt=4.4, lines=11, spacing_m=50.0, block_id="MAG-B05", day="2026-09-20"):
    """East-west lines flown alternately east and west over a magnetic body and a regional slope;
    each reading flown east reads ``heading_error_nt``/2 high and each flown west as much low."""

    rng = np.random.default_rng(3)
    frames, records = [], []
    easting = np.arange(500_000.0, 501_200.0, 2.0)
    for index in range(lines):
        line_id = f"{block_id}-L{index:02d}"
        northing = 5_500_000.0 + index * spacing_m
        east = index % 2 == 0
        track = 90.0 if east else 270.0
        geology = 60.0 * np.exp(
            -((easting - 500_600.0) ** 2 + (northing - 5_500_250.0) ** 2) / 40_000.0
        ) + 0.01 * (easting - 500_000.0)
        frames.append(
            pd.DataFrame(
                {
                    "line_id": line_id,
                    "block_id": block_id,
                    "easting_m": easting,
                    "northing_m": northing + rng.normal(0.0, 1.0, easting.size),
                    "track_deg": track,
                    "timestamp_utc": pd.Timestamp(f"{day}T03:00:00Z")
                    + pd.to_timedelta(index * 600 + np.arange(easting.size) * 0.2, unit="s"),
                    "tmi_anomaly_nt": geology
                    + 0.5 * heading_error_nt * np.sin(np.radians(track))
                    + rng.normal(0.0, 0.1, easting.size),
                }
            )
        )
        records.append(
            {
                "line_id": line_id,
                "block_id": block_id,
                "azimuth_deg": track,
                "length_m": 1_200.0,
                "line_role": "production",
                "line_spacing_m": spacing_m,
            }
        )
    return pd.concat(frames, ignore_index=True), pd.DataFrame(records)


def _corrected(observations, declaration):
    """The readings as the campaign holds them once the declared correction has joined them."""

    frame = observations.assign(
        platform_correction_nt=0.0, platform_corrected_nt=observations["tmi_anomaly_nt"]
    )
    frame, applied = heading_compensation.apply(frame, declaration)
    frame["tmi_anomaly_nt"] = frame["platform_corrected_nt"]
    return frame, applied


def test_a_heading_difference_between_opposite_lines_is_measured_and_the_correction_removes_it():
    observations, lines = _block(heading_error_nt=4.4)

    (before,) = heading_compensation.adjacent_line_difference(observations, lines, "tmi_anomaly_nt")
    # Forward along the block's axis is east, so the difference is east less west.
    assert before["axis_deg"] == pytest.approx(90.0)
    assert before["difference_nt"] == pytest.approx(4.4, abs=0.15)
    assert before["forward_lines"] >= 3 and before["reverse_lines"] >= 3

    corrected, applied = _corrected(observations, _declaration(east_west_nt=4.4))
    assert applied == {
        "readings": len(observations),
        "corrected": len(observations),
        "outside_validity": 0,
        "without_track": 0,
    }
    # Split evenly between the headings: east readings lose 2.2 nT, west readings gain it.
    by_track = corrected.groupby("track_deg")["heading_correction_nt"].unique()
    assert by_track[90.0] == pytest.approx([-2.2]) and by_track[270.0] == pytest.approx([2.2])
    (after,) = heading_compensation.adjacent_line_difference(corrected, lines, "tmi_anomaly_nt")
    assert after["difference_nt"] == pytest.approx(0.0, abs=0.15)


def test_a_correction_that_leaves_less_than_the_tolerance_in_each_heading_passes_out_of_sample():
    observations, lines = _block(heading_error_nt=4.4)
    declared = _declaration(east_west_nt=4.4)
    corrected, applied = _corrected(observations, declared)

    result = heading_compensation.check(corrected, lines, None, declared, applied)

    assert result.passed and result.checks == {"measured_heading_compensation": True}
    (block,) = result.blocks
    # No crossover reached the block, so none of its readings entered the measurement.
    assert block["out_of_sample"] is True
    assert block["difference_before_nt"] == pytest.approx(4.4, abs=0.15)
    assert block["correction_difference_nt"] == pytest.approx(-4.4)
    assert abs(block["residual_heading_error_nt"]) < 0.1
    assert block["within_tolerance"] is True
    manifest = result.manifest()
    assert manifest["kind"] == "measured" and manifest["vendor_validated"] is False
    assert manifest["declaration"]["east_west_nt"] == 4.4
    assert "out of sample" in result.finding
    assert result.metrics["platform_compensation"] == "measured"


def test_a_correction_that_leaves_more_than_the_tolerance_fails_with_its_numbers():
    observations, lines = _block(heading_error_nt=4.4)
    # Declared at a tenth of the error the lines show: 1.98 nT is left in each heading.
    declared = _declaration(east_west_nt=0.44)
    corrected, applied = _corrected(observations, declared)

    result = heading_compensation.check(corrected, lines, None, declared, applied)

    assert not result.passed
    (block,) = result.blocks
    assert block["residual_heading_error_nt"] == pytest.approx(1.98, abs=0.1)
    assert block["within_tolerance"] is False
    assert "MAG-B05 keeps +1.9" in result.finding and "beyond ±1 nT" in result.finding


def test_readings_outside_the_days_the_correction_holds_for_are_left_and_fail_the_check():
    observations, lines = _block(heading_error_nt=4.4, day="2026-11-02")
    declared = _declaration()
    corrected, applied = _corrected(observations, declared)

    assert applied["corrected"] == 0 and applied["outside_validity"] == len(observations)
    assert (corrected["heading_correction_nt"] == 0.0).all()
    result = heading_compensation.check(corrected, lines, None, declared, applied)
    assert not result.passed
    assert "outside 2026-08-01 to 2026-10-31" in result.finding


def test_a_block_a_crossover_reached_is_not_out_of_sample_and_one_too_small_is_not_measured():
    tied, tied_lines = _block(block_id="MAG-B01")
    small, small_lines = _block(block_id="MAG-B04", lines=3)
    observations = pd.concat([tied, small], ignore_index=True)
    lines = pd.concat([tied_lines, small_lines], ignore_index=True)
    crossovers = pd.DataFrame(
        {"line_a": ["MAG-B01-L03"], "line_b": ["MAG-B01-T1"], "qa_only": [False]}
    )
    declared = _declaration()
    corrected, applied = _corrected(observations, declared)

    result = heading_compensation.check(corrected, lines, crossovers, declared, applied)

    blocks = {block["block_id"]: block for block in result.blocks}
    assert blocks["MAG-B01"]["out_of_sample"] is False and blocks["MAG-B01"]["measured"]
    assert not blocks["MAG-B04"]["measured"] and blocks["MAG-B04"]["within_tolerance"] is None
    assert "fewer than 3 lines" in blocks["MAG-B04"]["reason"]
    assert result.passed


def test_a_north_south_term_not_established_is_not_applied():
    declared = _declaration(east_west_nt=4.0)
    np.testing.assert_allclose(
        heading_compensation.correction_nt([0.0, 90.0, 180.0, 270.0], declared),
        [0.0, -2.0, 0.0, 2.0],
        atol=1e-12,
    )
    established = _declaration(east_west_nt=4.0, north_south_nt=2.0)
    np.testing.assert_allclose(
        heading_compensation.correction_nt([0.0, 90.0, 180.0, 270.0], established),
        [-1.0, -2.0, 1.0, 2.0],
        atol=1e-12,
    )


def test_both_sides_of_a_crossover_take_the_correction_of_their_own_track():
    from tests.test_magnetic_crossovers import _with_tie_line

    readings, lines = _with_tie_line(tie_height=1003.0)
    _, crossovers = qaqc._line_tie_crossovers(
        lines, readings, height_tolerance_m=5.0, start_index=0
    )
    # A production line flown east crossing a tie flown north, then one flown west.
    crossovers["line_track_deg"] = np.where(np.arange(len(crossovers)) % 2 == 0, 90.0, 270.0)
    crossovers["tie_track_deg"] = 0.0
    declared = _declaration()
    plain = corrections.correct_crossover_residuals(
        crossovers, None, (), CampaignSettings(target_epsg=32649)
    )
    measured = corrections.correct_crossover_residuals(
        crossovers,
        None,
        (),
        CampaignSettings(target_epsg=32649, measured_heading_compensation=declared),
    )

    expected = heading_compensation.correction_nt(
        crossovers["line_track_deg"], declared
    ) - heading_compensation.correction_nt(crossovers["tie_track_deg"], declared)
    np.testing.assert_allclose(measured.residual_nt - plain.residual_nt, expected, atol=1e-9)
    np.testing.assert_allclose(np.abs(expected), 2.2)


def test_without_a_declaration_nothing_is_added_to_the_readings():
    observations, _lines = _block()
    frame = observations.assign(platform_correction_nt=0.0, platform_corrected_nt=1.0)

    result, applied = heading_compensation.apply(frame, None)

    assert result is frame and applied == {}
    assert "heading_correction_nt" not in result
    settings = CampaignSettings(target_epsg=32649)
    assert settings.measured_heading_compensation is None
    assert not settings.sensor_qaqc_validated and not settings.vertical_reference_validated
    assert settings.short_line_acceptance is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"east_west_standard_error_nt": 0.0}, "east_west_standard_error_nt"),
        ({"tolerance_basis": " "}, "tolerance_basis"),
        ({"valid_until": "2026-07-31"}, "valid until a day before"),
        ({"accepted_on": "23 November"}, "accepted_on as YYYY-MM-DD"),
        ({"vendor": "MagArrow"}, "unknown fields: vendor"),
    ],
)
def test_a_measured_correction_must_state_what_it_rests_on(changes, reason):
    with pytest.raises(ValueError, match=reason):
        checked_measured_heading_compensation(_declaration(**changes))
    declared = _declaration()
    del declared["limits"]
    with pytest.raises(ValueError, match="needs limits"):
        checked_measured_heading_compensation(declared)
    with pytest.raises(MagneticCampaignError, match=reason):
        CampaignSettings(target_epsg=32649, measured_heading_compensation=_declaration(**changes))


def test_the_owner_s_declarations_are_licence_facts_that_reach_the_campaign_settings():
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows.adapters.magnetics_process import _settings

    acceptance = {"accepted_on": "2026-11-23", "basis": "p95 noise 0.145 nT against 0.5 nT"}
    survey = MagneticSurveyConfig(
        **STANDARD,
        sensor_qaqc_acceptance=acceptance,
        vertical_reference_acceptance=acceptance,
        short_line_acceptance=acceptance,
        measured_heading_compensation=_declaration(),
    )
    config = SimpleNamespace(magnetic_survey=survey, standard_exceptions={})

    settings, _used = _settings(config, {})
    campaign = CampaignSettings(target_epsg=32649, **settings)

    assert campaign.sensor_qaqc_validated and campaign.vertical_reference_validated
    assert campaign.sensor_qaqc_acceptance == acceptance
    assert campaign.short_line_acceptance == acceptance
    assert campaign.measured_heading_compensation is not None
    assert campaign.measured_heading_compensation["east_west_nt"] == 4.4
    # The flown blocks and the walked blocks read the same declarations.
    assert campaign.for_kind("airborne").measured_heading_compensation == (
        campaign.measured_heading_compensation
    )
    for key in (
        "sensor_qaqc_validated",
        "vertical_reference_validated",
        "short_line_acceptance",
        "measured_heading_compensation",
    ):
        with pytest.raises(ValueError, match=key):
            _settings(config, {"settings": {key: True}})
    with pytest.raises(ValidationError, match="the basis of the acceptance"):
        MagneticSurveyConfig(sensor_qaqc_acceptance={"accepted_on": "2026-11-23", "basis": ""})
    with pytest.raises(MagneticCampaignError, match="airborne_settings cannot set"):
        CampaignSettings(
            target_epsg=32649, airborne_settings={"measured_heading_compensation": _declaration()}
        )


def test_the_measured_correction_is_recorded_in_the_campaign_manifest_as_measured(tmp_path):
    """A flown campaign corrected by a measured heading correction, its short lines and sensor
    QA/QC declared: the manifest records the correction as measured beside a vendor check that
    stays false, and its check from the run's own lines."""

    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.magnetics import process_campaign

    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    rows = []
    easting = np.arange(500_000.0, 501_000.0, 10.0)
    for index in range(9):
        northing = 5_500_000.0 + 50.0 * index
        track = 90.0 if index % 2 == 0 else 270.0
        ordered = easting if track == 90.0 else easting[::-1]
        longitude, latitude = inverse.transform(ordered, np.full(ordered.size, northing))
        field = (
            59_210.0
            + 80.0
            * np.exp(-((ordered - 500_500.0) ** 2 + (northing - 5_500_200.0) ** 2) / 50_000.0)
            + 2.2 * np.sin(np.radians(track))
        )
        for lon, lat, value in zip(longitude, latitude, field, strict=True):
            rows.append(
                {
                    "line_id": f"MAG-L{index + 1:03d}",
                    "block_id": "MAG-B01",
                    "timestamp_utc": pd.Timestamp("2026-09-20T01:00:00Z")
                    + pd.Timedelta(seconds=len(rows) / 10),
                    "latitude": lat,
                    "longitude": lon,
                    "mag_nt": value,
                    "mag_valid": 1,
                    "track_deg": track,
                    "speed_knots": 6.0,
                    "gps_altitude_m": 1_540.0,
                }
            )
    source = tmp_path / "campaign"
    source.mkdir()
    pd.DataFrame(rows).to_csv(source / "survey.csv", index=False)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(499_900, 5_499_900, 501_100, 5_500_500)],
        crs="EPSG:32649",
    )
    acceptance = {"accepted_on": "2026-11-23", "basis": "the owner's decision"}

    result = process_campaign(
        source_root=source,
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Synthetic",
        data_prefix="SYN",
        target_epsg=32649,
        boundary=boundary,
        dem_path=None,
        run_id="synthetic",
        settings=CampaignSettings(
            target_epsg=32649,
            inversion_mode="off",
            sensor_qaqc_acceptance=acceptance,
            short_line_acceptance=acceptance,
            measured_heading_compensation=_declaration(),
        ),
    )

    manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
    record = manifest["heading_compensation"]
    assert record["kind"] == "measured" and record["vendor_validated"] is False
    assert record["passed"] is True
    (block,) = record["blocks"]
    assert block["difference_before_nt"] == pytest.approx(4.4, abs=0.3)
    assert abs(block["residual_heading_error_nt"]) < 0.3
    assert manifest["checks"]["vendor_platform_compensation"] is False
    assert manifest["checks"]["measured_heading_compensation"] is True
    assert manifest["checks"]["geometry_valid"] is True
    assert manifest["checks"]["sensor_qaqc_valid"] is True
    assert manifest["metrics"]["platform_compensation"] == "measured"
    assert "diagnostic only" in manifest["metrics"]["heading_diagnostic_use"]
    assert manifest["metrics"]["sensor_qaqc_basis"].startswith("declared by the owner on")
    assert any(
        gap.startswith("Heading compensation is measured, not vendor") for gap in result.gaps
    )
    assert not any("No vendor-validated" in gap for gap in result.gaps)
    # No base record: the campaign stays provisional for that, not for its compensation.
    assert manifest["checks"]["base_diurnal_coverage_complete"] is False
    assert manifest["status"] == "PROVISIONAL_NON_SCORING"
    observations = gpd.read_file(
        next(
            path
            for path in result.outputs
            if path.suffix == ".gpkg" and "Campaign_Data" in path.name
        ),
        layer="magnetic_observations_10hz",
        columns=["track_deg", "heading_correction_nt"],
    )
    east = observations["track_deg"].round().eq(90.0)
    assert observations.loc[east, "heading_correction_nt"].to_numpy() == pytest.approx(-2.2)
    assert observations.loc[~east, "heading_correction_nt"].to_numpy() == pytest.approx(2.2)
