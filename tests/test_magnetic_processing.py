from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer

from mining_pipeline.core.magnetics.acquisition import build_export_cache, discover_campaign
from mining_pipeline.core.magnetics.contracts import (
    CampaignResult,
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
)
from mining_pipeline.core.magnetics.corrections import (
    _level_network_complete,
    apply_base_correction,
    apply_vendor_compensation,
    igrf14,
    parse_base_files,
)
from mining_pipeline.core.magnetics.ground import (
    _parse_gsm_walking_file,
    estimate_dem_vertical_alignment,
)
from mining_pipeline.core.magnetics.interpretation import _cv_metrics
from mining_pipeline.core.magnetics.processing import (
    LineDetectionSettings,
    MagneticProcessingError,
    _detect_production_lines,
    _fourth_difference_noise,
    _production_observations,
    _run_converter,
    _survey_axis,
    discover_magarrow_converter,
)
from mining_pipeline.core.magnetics.qaqc import (
    _apply_precision_navigation,
    _detect_source_lines,
)
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import InputStatus
from mining_pipeline.engine.workflows.magnetics import (
    _inversion_execution_allowed,
    apply_readiness_coverage,
    process_campaign,
)
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase10_integration import Phase10Integration
from mining_pipeline.phases.phase11_followup import Phase11Followup
from tests.helpers.rasters import write_raster as _write_test_raster


@pytest.mark.parametrize("selection", ["user_tools", "environment", "explicit"])
def test_discover_converter_from_user_tools_preserves_overrides(tmp_path, monkeypatch, selection):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("MINING_PIPELINE_WORK_ROOT", raising=False)
    monkeypatch.delenv("MINING_PIPELINE_MAGARROW_CONVERTER", raising=False)
    monkeypatch.setattr("mining_pipeline.core.magnetics.processing.shutil.which", lambda _: None)
    installed = (
        tmp_path
        / "appdata/mining-pipeline/tools/geometrics/MagArrowConverter-2/MagArrowConverter.exe"
    )
    installed.parent.mkdir(parents=True)
    installed.touch()
    expected = installed
    explicit = None
    if selection != "user_tools":
        configured = tmp_path / "configured.exe"
        configured.touch()
        monkeypatch.setenv("MINING_PIPELINE_MAGARROW_CONVERTER", str(configured))
        expected = configured
    if selection == "explicit":
        explicit = tmp_path / "explicit.exe"
        explicit.touch()
        expected = explicit
    assert discover_magarrow_converter(explicit) == expected.resolve()


def _synthetic_gps() -> dict[str, pd.DataFrame]:
    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    frames: dict[str, pd.DataFrame] = {}
    eastings = (500_000, 500_050, 500_100, 500_300, 500_350, 500_400)
    for index, easting in enumerate(eastings, start=1):
        northings = np.linspace(5_500_000, 5_501_200, 401)
        if index % 2 == 0:
            northings = northings[::-1]
        x = np.full(northings.size, easting, dtype=float)
        longitude, latitude = inverse.transform(x, northings)
        frames[f"ACQU{index:02d}"] = pd.DataFrame(
            {
                "timestamp": pd.date_range(
                    f"2026-08-24T0{index}:00:00Z", periods=len(x), freq="1s"
                ),
                "Latitude": latitude,
                "Longitude": longitude,
                "Track": 0.0 if index % 2 else 180.0,
                "SpeedOverGround": 6.0,
            }
        )
    return frames


def test_flight_geometry_drives_line_and_block_detection():
    gps = _synthetic_gps()
    settings = LineDetectionSettings(target_epsg=32649)

    axis = _survey_axis(gps, 32649, settings)
    lines = _detect_production_lines(gps, axis, 32649, settings)

    assert min(abs(axis), abs(180 - axis)) < 0.1
    assert len(lines) == 6
    assert lines["block_id"].value_counts().to_dict() == {"MAG-B01": 3, "MAG-B02": 3}
    assert np.allclose(
        lines["spacing_from_previous_m"].dropna(),
        [50, 50, 200, 50, 50],
        atol=0.2,
    )


@pytest.mark.parametrize("cadence_s", [0.1, 1.0])
def test_survey_axis_accepts_fast_flight_at_either_gps_cadence(cadence_s):
    from mining_pipeline.core.magnetics.points import survey_axis

    seconds = np.arange(0, 121, cadence_s)
    x = 500000 + 12 * seconds
    y = np.full_like(x, 5500000)
    longitude, latitude = Transformer.from_crs(32649, 4326, always_xy=True).transform(x, y)
    frame = pd.DataFrame(
        {
            "timestamp": pd.Timestamp("2026-08-24T00:00:00Z") + pd.to_timedelta(seconds, unit="s"),
            "Latitude": latitude,
            "Longitude": longitude,
            "Track": 90.0,
            "SpeedOverGround": 12 / 0.514444,
        }
    )
    settings = LineDetectionSettings(
        target_epsg=32649,
        production_speed_max_knots=34,
        line_min_length_m=500,
        line_min_duration_s=45,
    )
    axis = _survey_axis({"flight": frame}, 32649, settings)
    assert axis == pytest.approx(90, abs=1e-6)
    assert survey_axis(frame, settings) == pytest.approx(axis, abs=1e-6)
    lines = _detect_production_lines({"flight": frame}, axis, 32649, settings)
    assert len(lines) == 1 and lines.length.iloc[0] > 1400


@pytest.mark.parametrize(
    ("line_duration_s", "line_length_m", "acceptance"),
    [
        (300, 1_000.0, "CONFIGURED"),
        (220, 650.0, "PROVISIONAL_SHORT_LINE"),
    ],
)
def test_source_line_detection_separates_turns_and_retains_short_trials(
    line_duration_s, line_length_m, acceptance
):
    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    line_count = line_duration_s + 1
    turn_count = 10
    easting = np.concatenate(
        (
            np.full(line_count, 500_000.0),
            np.linspace(500_000.0, 500_050.0, turn_count),
            np.full(line_count, 500_050.0),
        )
    )
    northing = np.concatenate(
        (
            np.linspace(5_500_000.0, 5_500_000.0 + line_length_m, line_count),
            np.full(turn_count, 5_500_000.0 + line_length_m),
            np.linspace(5_500_000.0 + line_length_m, 5_500_000.0, line_count),
        )
    )
    longitude, latitude = inverse.transform(easting, northing)
    gps = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-08-24T01:00:00Z", periods=len(easting), freq="1s"),
            "Latitude": latitude,
            "Longitude": longitude,
            "Track": np.concatenate(
                (
                    np.zeros(line_count),
                    np.full(turn_count, 20.0),
                    np.full(line_count, 180.0),
                )
            ),
            "SpeedOverGround": 6.0,
        }
    )

    lines = _detect_source_lines("ACQU01", gps, 0.0, LineDetectionSettings(target_epsg=32649))

    assert len(lines) == 2
    assert set(lines["line_acceptance"]) == {acceptance}


def test_fourth_difference_noise_recovers_white_noise_scale():
    values = np.random.default_rng(42).normal(0, 0.2, 50_000)

    assert abs(_fourth_difference_noise(values) - 0.2) < 0.01


def test_production_observation_fields_are_geopackage_safe(tmp_path):
    import geopandas as gpd

    from mining_pipeline.core.spatial.vector_io import write_layer

    timestamps = pd.date_range("2026-08-24T01:00:00Z", periods=2, freq="1s")
    frames = {
        "ACQU01": pd.DataFrame(
            {
                "timestamp": timestamps,
                "Latitude": [49.2, 49.20001],
                "Longitude": [113.5, 113.50001],
                "Mag": [59200.0, 59201.0],
                "MagValid": [1, 1],
                "source_stem": ["ACQU01", "ACQU01"],
            }
        )
    }
    gps = {"ACQU01": pd.DataFrame({"timestamp": timestamps, "Altitude": [1200.0, 1200.5]})}
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "source_stem": ["ACQU01"],
            "start_utc": [timestamps[0]],
            "end_utc": [timestamps[-1]],
            "line_id": ["MAG-L001"],
            "block_id": ["MAG-B01"],
        },
        geometry=[None],
        crs="EPSG:32649",
    )

    observations = _production_observations(frames, gps, lines, 32649)
    folded = [column.casefold() for column in observations.columns]
    assert len(folded) == len(set(folded))
    assert {"latitude", "longitude", "mag_valid"}.issubset(observations.columns)
    destination = tmp_path / "observations.gpkg"
    write_layer(observations, destination, "production_observations")
    assert len(gpd.read_file(destination, layer="production_observations")) == 2


def test_production_observations_exclude_samples_failing_line_motion_mask():
    import geopandas as gpd

    timestamps = pd.date_range("2026-08-24T01:00:00Z", periods=5, freq="1s")
    frames = {
        "ACQU01": pd.DataFrame(
            {
                "timestamp": timestamps,
                "Latitude": np.linspace(49.2, 49.20004, 5),
                "Longitude": np.linspace(113.5, 113.50004, 5),
                "Mag": np.arange(5, dtype=float) + 59_200.0,
                "MagValid": 1,
                "Track": [0.0, 0.0, 90.0, 0.0, 0.0],
                "SpeedOverGround": [6.0, 6.0, 6.0, 12.0, 6.0],
                "source_stem": "ACQU01",
            }
        )
    }
    gps = {"ACQU01": pd.DataFrame({"timestamp": timestamps, "Altitude": np.full(5, 1_200.0)})}
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "source_stem": ["ACQU01"],
            "start_utc": [timestamps[0]],
            "end_utc": [timestamps[-1]],
            "line_id": ["MAG-L001"],
            "block_id": ["MAG-B01"],
            "azimuth_deg": [0.0],
            "survey_axis_deg": [0.0],
            "heading_tolerance_deg": [25.0],
        },
        geometry=[None],
        crs="EPSG:32649",
    )

    observations = _production_observations(
        frames,
        gps,
        lines,
        32649,
        settings=LineDetectionSettings(target_epsg=32649),
    )

    assert observations["mag_nt"].tolist() == [59_200.0, 59_201.0, 59_204.0]


def test_phase10_lists_native_magnetic_files_without_consuming_them(project):
    config, register, tmp_path = project
    source = tmp_path / "magnetic"
    source.mkdir()
    first = source / "ACQU01.magdata"
    second = source / "ACQU02.magdata"
    delivered = source / "Area_Magnetic_TMI.csv"
    ignored = source / "notes.pdf"
    for path in (first, second, delivered, ignored):
        path.write_bytes(path.name.encode())
    configured = config.model_copy(
        update={"paths": config.paths.model_copy(update={"phase10_magnetic_source": source})}
    )

    candidates = phase_input_candidates(
        configured,
        register,
        Phase10Integration(),
        raw_index={},
        dry_run=False,
    )

    statuses = {candidate.path.name: candidate.status for candidate in candidates if candidate.path}
    assert statuses == {
        first.name: InputStatus.EXCLUDED,
        second.name: InputStatus.EXCLUDED,
        delivered.name: InputStatus.CONSUMED,
    }
    native = next(candidate for candidate in candidates if candidate.path == first)
    assert "magnetics.process" in native.reason


def test_converter_refresh_replaces_cache_only_after_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.processing.subprocess.CREATE_NO_WINDOW",
        0x08000000,
        raising=False,
    )
    converter = tmp_path / "MagArrowConverter.exe"
    converter.write_bytes(b"executable")
    source = tmp_path / "ACQU01.magdata"
    source.write_bytes(b"native")
    output = tmp_path / "ACQU01_10Hz.csv"
    output.write_text("previous valid export\n", encoding="utf-8")

    def converted(command, **_kwargs):
        assert _kwargs.get("creationflags", 0) == 0x08000000
        staged = Path(
            next(value.split("=", 1)[1] for value in command if value.startswith("output="))
        )
        staged.write_text("Counter,Latitude,Mag\n1,49.0,59000\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr("mining_pipeline.core.magnetics.processing.subprocess.run", converted)

    _run_converter(converter, source, output, 10)

    assert output.read_text(encoding="utf-8").startswith("Counter,Latitude,Mag")


def test_converter_refresh_preserves_cache_on_failure(tmp_path, monkeypatch):
    converter = tmp_path / "MagArrowConverter.exe"
    converter.write_bytes(b"executable")
    source = tmp_path / "ACQU01.magdata"
    source.write_bytes(b"native")
    output = tmp_path / "ACQU01_10Hz.csv"
    output.write_text("previous valid export\n", encoding="utf-8")
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.processing.subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stderr="failed", stdout=""),
    )

    with pytest.raises(MagneticProcessingError, match="failed"):
        _run_converter(converter, source, output, 10)

    assert output.read_text(encoding="utf-8") == "previous valid export\n"


def test_full_rate_cache_handles_event_commas_and_rebuilds_corruption(tmp_path, monkeypatch):
    converter = tmp_path / "MagArrowConverter.exe"
    converter.write_bytes(b"converter")
    source_root = tmp_path / "campaign"
    source_root.mkdir()
    source = source_root / "ACQU01.magdata"
    source.write_bytes(b"native")
    calls = []

    def converted(_converter, _source, output, rate):
        calls.append(rate)
        output.write_text(
            "Counter,Date,Time,Latitude,Longitude,Mag,EventData\n"
            "1,2026/08/24,01:00:00.000,49.2,113.5,59200,\n"
            "2,2026/08/24,01:00:00.001,49.2,113.5,59201,event,payload\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.acquisition.discover_magarrow_converter",
        lambda _path: converter,
    )
    monkeypatch.setattr("mining_pipeline.core.magnetics.acquisition._run_converter", converted)
    inputs = discover_campaign(source_root)

    first = build_export_cache(inputs, tmp_path / "cache")
    frame = pd.read_parquet(first[0].parquet_1000hz)
    second = build_export_cache(inputs, tmp_path / "cache")
    first[0].parquet_1000hz.write_bytes(b"corrupt")
    third = build_export_cache(inputs, tmp_path / "cache")

    assert frame["EventData"].tolist() == ["", "event,payload"]
    assert first == second == third
    assert calls == [10, 100, 1000, 10, 100, 1000]


def test_phase11_discovers_native_base_compensation_and_navigation(project):
    config, register, tmp_path = project
    source = tmp_path / "magnetic"
    paths = (
        source / "survey" / "ACQU01.magdata",
        source / "base" / "base.csv",
        source / "base" / "backup.BAS",
        source / "compensation" / "heading.csv",
        source / "navigation" / "trajectory.parquet",
        source / "survey" / "ACQU01_100Hz.csv",
        source / "survey" / "notes.txt",
    )
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.name.encode())
    configured = config.model_copy(
        update={"paths": config.paths.model_copy(update={"phase11_magnetic_source": source})}
    )

    candidates = phase_input_candidates(
        configured,
        register,
        Phase11Followup(),
        raw_index={},
        dry_run=False,
    )

    consumed = {
        candidate.path.name
        for candidate in candidates
        if candidate.path
        and candidate.status is InputStatus.CONSUMED
        and candidate.source_key == "phase11_magnetics"
    }
    assert consumed == {
        "ACQU01.magdata",
        "backup.BAS",
        "base.csv",
        "heading.csv",
        "trajectory.parquet",
    }
    assert any(
        candidate.path == config.register_path
        and candidate.source_key == "phase11_historical_register"
        and candidate.status is InputStatus.CONSUMED
        for candidate in candidates
    )


def test_precision_navigation_requires_explicit_sensor_positions(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString

    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    longitude, latitude = inverse.transform([500_000.0, 500_010.0], [5_500_000.0, 5_500_010.0])
    timestamps = pd.to_datetime(["2026-08-24T01:00:00Z", "2026-08-24T01:00:01Z"], utc=True)
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": ["MAG-L001", "MAG-L001"],
            "timestamp_utc": timestamps,
            "latitude": latitude,
            "longitude": longitude,
            "gps_altitude_m": [1500.0, 1500.0],
            "easting_m": [500_000.0, 500_010.0],
            "northing_m": [5_500_000.0, 5_500_010.0],
        },
        geometry=gpd.points_from_xy(longitude, latitude),
        crs="EPSG:4326",
    ).to_crs(32649)
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["MAG-L001"], "length_m": [14.14]},
        geometry=[LineString([(500_000, 5_500_000), (500_010, 5_500_010)])],
        crs="EPSG:32649",
    )
    sensor_path = tmp_path / "sensor_trajectory.csv"
    pd.DataFrame(
        {
            "timestamp_utc": timestamps,
            "sensor_latitude": np.asarray(latitude) + 0.00001,
            "sensor_longitude": np.asarray(longitude) + 0.00001,
            "sensor_altitude_m": [1498.0, 1498.0],
        }
    ).to_csv(sensor_path, index=False)

    corrected, corrected_lines, metrics = _apply_precision_navigation(
        observations,
        lines,
        (sensor_path,),
        CampaignSettings(target_epsg=32649),
    )

    assert metrics["navigation_match_fraction"] == 1.0
    assert metrics["navigation_sensor_position_applied"] is True
    assert corrected["onboard_altitude_m"].tolist() == [1500.0, 1500.0]
    assert corrected["gps_altitude_m"].tolist() == [1498.0, 1498.0]
    assert not corrected.geometry.equals(observations.geometry)
    assert corrected_lines.geometry.iloc[0].equals_exact(
        LineString(corrected.geometry.apply(lambda point: (point.x, point.y))), 0.001
    )


def test_vendor_corrected_series_preserves_observation_order(tmp_path):
    observations = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(
                ["2026-08-24T01:00:01Z", "2026-08-24T01:00:00Z"], utc=True
            ),
            "mag_nt": [100.0, 200.0],
            "track_deg": [0.0, 0.0],
        },
        index=[8, 3],
    )
    path = tmp_path / "compensation.csv"
    pd.DataFrame(
        {
            "timestamp_utc": ["2026-08-24T01:00:00Z", "2026-08-24T01:00:01Z"],
            "corrected_mag_nt": [201.0, 102.0],
        }
    ).to_csv(path, index=False)

    corrected, supplied, _metrics = apply_vendor_compensation(observations, (path,))

    assert supplied
    assert corrected["platform_corrected_nt"].tolist() == [102.0, 201.0]


def test_magnetic_coverage_does_not_downgrade_other_acquired_geophysics():
    readiness = pd.DataFrame(
        {
            "target_id": ["A", "B", "C"],
            "geophysics_complete": ["PASS", "PENDING", "PENDING"],
        }
    )
    campaign = cast(
        CampaignResult,
        SimpleNamespace(
            target_coverage={"A": False, "B": True, "C": False}, target_coverage_evidence={}
        ),
    )

    result = apply_readiness_coverage(readiness, campaign)

    assert result["geophysics_complete"].tolist() == ["PASS", "PENDING", "PENDING"]
    assert result["magnetic_interpreted_coverage"].tolist() == [False, True, False]


def test_igrf14_matches_2026_nergui_undur_reference():
    # An independent IGRF-14 synthesis (ppigrf 2) gives 59211.02 nT, -8.804° and 69.074° at this
    # position 1500 m above the WGS 84 ellipsoid.
    frame = pd.DataFrame(
        {
            "timestamp_utc": ["2026-08-24T01:00:00Z"],
            "latitude": [49.2084],
            "longitude": [113.5405],
            "gps_altitude_m": [1500.0],
            "vertical_reference": ["WGS 84 ellipsoid"],
        }
    )

    field = igrf14(frame).iloc[0]

    assert field["igrf_total_nt"] == pytest.approx(59211.04, abs=0.2)
    assert field["igrf_declination_deg"] == pytest.approx(-8.804, abs=0.01)
    assert field["igrf_inclination_deg"] == pytest.approx(69.074, abs=0.01)


def test_igrf14_is_evaluated_at_the_ellipsoidal_height_however_the_altitude_is_referenced():
    """A GNSS altitude is measured above the geoid, but IGRF is defined on the ellipsoid.

    MagArrow copies the NMEA GGA antenna altitude above mean sea level into ``Altitude`` and the
    GGA geoid separation into ``HeightOverEllipsoid``; at Nergui Undur the receiver reports -21.0 m.
    The same sensor position given as that pair or as a declared ellipsoidal height is one field.
    """

    def evaluated(**heights):
        frame = pd.DataFrame(
            {
                "timestamp_utc": ["2026-08-24T01:00:00Z"],
                "latitude": [49.2084],
                "longitude": [113.5405],
                **{name: [value] for name, value in heights.items()},
            }
        )
        return igrf14(frame).iloc[0]

    receiver = evaluated(gps_altitude_m=1521.0, geoid_separation_m=-21.0)
    declared = evaluated(gps_altitude_m=1500.0, vertical_reference="WGS 84 ellipsoid")
    modelled = evaluated(gps_altitude_m=1521.0)

    assert receiver["igrf_ellipsoidal_height_m"] == declared["igrf_ellipsoidal_height_m"] == 1500.0
    assert receiver["igrf_total_nt"] == pytest.approx(declared["igrf_total_nt"], abs=1e-6)
    # The independent ppigrf value at 1500 m above the ellipsoid.
    assert receiver["igrf_total_nt"] == pytest.approx(59211.02, abs=0.2)
    # With no recorded separation the bundled EGM96 geoid supplies one, within a metre of what
    # the MagArrow receivers record here.
    assert modelled["igrf_ellipsoidal_height_m"] == pytest.approx(1500.0, abs=1.5)
    assert modelled["igrf_total_nt"] == pytest.approx(receiver["igrf_total_nt"], abs=0.05)
    assert (
        len({receiver.igrf_height_basis, declared.igrf_height_basis, modelled.igrf_height_basis})
        == 3
    )


def test_base_correction_does_not_extrapolate_or_bridge_long_gaps():
    observations = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(
                [
                    "2026-08-24T00:00:05Z",
                    "2026-08-24T00:00:30Z",
                    "2026-08-24T00:02:05Z",
                ],
                utc=True,
            ),
            "platform_corrected_nt": [59010.0, 59020.0, 59030.0],
        }
    )
    base = pd.DataFrame(
        {
            "timestamp_utc": pd.to_datetime(
                [
                    "2026-08-24T00:00:00Z",
                    "2026-08-24T00:00:10Z",
                    "2026-08-24T00:02:00Z",
                    "2026-08-24T00:02:10Z",
                ],
                utc=True,
            ),
            "mag_nt": [59000.0, 59002.0, 59008.0, 59010.0],
        }
    )

    corrected, metrics = apply_base_correction(
        observations, base, CampaignSettings(target_epsg=32649)
    )

    assert corrected["base_mag_nt"].notna().tolist() == [True, False, True]
    assert metrics["base_coverage_fraction"] == pytest.approx(2 / 3)


def test_gsm_base_spike_is_removed_before_interpolation(tmp_path):
    path = tmp_path / "Base_0806.txt"
    rows = [
        f"0000{seconds:02d}.0 {59100.0 if seconds == 25 else 59200.0:.2f} 99"
        for seconds in range(0, 55, 5)
    ]
    path.write_text(
        "/Gem Systems GSM-19 1104719 v7.0\n"
        "/ID 1 file 12survey.b   06VIII26\n"
        "/datum 59200.00\n/\n/time nT sq\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )

    base = parse_base_files((path,))

    assert len(base) == 10
    assert base["mag_nt"].eq(59200.0).all()
    assert base.attrs["base_qc"]["base_spike_rejected"] == 1


def test_line_out_rmse_is_pooled_over_squared_residual_energy():
    metrics = _cv_metrics(
        [
            {"observations": 1, "rmse_nt": 3.0, "bias_nt": 1.0},
            {"observations": 3, "rmse_nt": 5.0, "bias_nt": -1.0},
        ]
    )

    assert metrics["lolo_rmse_nt"] == pytest.approx(np.sqrt((3.0**2 + 3 * 5.0**2) / 4))
    assert metrics["lolo_mean_line_rmse_nt"] == pytest.approx(4.5)


def test_level_network_requires_every_production_line_in_one_component():
    disconnected = pd.DataFrame({"line_a": ["L1", "L2"], "line_b": ["T1", "T2"]})
    connected = pd.DataFrame({"line_a": ["L1", "L2"], "line_b": ["T1", "T1"]})

    assert not _level_network_complete(disconnected, {"L1", "L2"})
    assert _level_network_complete(connected, {"L1", "L2"})


def test_gsm19w_base_copies_do_not_invent_a_clock_alignment(tmp_path):
    local = tmp_path / "Base_0928.txt"
    utc = tmp_path / "Base.txt"
    header = (
        "/Gem Systems GSM-19W 2025007 v7.0\n"
        "/ID 1 file 04survey.b   28 IX 25\n"
        "/datum 58750.00\n/\n/time nT sq\n"
    )
    local.write_text(
        header + "075454.0 58361.39 99\n075458.0 58361.83 99\n075502.0 58361.97 99\n",
        encoding="utf-8",
    )
    utc.write_text(
        header + "005454 58361.39 99\n005458 58361.83 99\n005502 58361.97 99\n",
        encoding="utf-8",
    )

    frame = parse_base_files((local, utc))

    assert frame["timestamp_utc"].dt.hour.tolist() == [0, 0, 0, 7, 7, 7]
    assert frame["mag_nt"].tolist() == [58361.39, 58361.83, 58361.97] * 2
    assert set(frame["base_source"]) == {"Base.txt", "Base_0928.txt"}
    assert frame["base_time_basis"].str.contains("unverified").all()


def test_gsm19_base_parses_compact_roman_date(tmp_path):
    path = tmp_path / "Base_0806.txt"
    path.write_text(
        "/Gem Systems GSM-19 1104719 v7.0\n"
        "/ID 1 file 12survey.b   06VIII26\n"
        "/datum 59250.00\n/\n/time nT sq\n"
        "000002.0 59277.85 99\n000007.0 59277.83 99\n",
        encoding="utf-8",
    )

    frame = parse_base_files((path,))

    assert frame["timestamp_utc"].dt.strftime("%Y-%m-%dT%H:%M:%S%z").tolist() == [
        "2026-08-06T00:00:02+0000",
        "2026-08-06T00:00:07+0000",
    ]
    assert frame["mag_nt"].tolist() == [59277.85, 59277.83]


def test_gsm_base_terminal_banner_and_repeated_file_header_are_not_measurements(tmp_path):
    path = tmp_path / "base.txt"
    path.write_text(
        "file 14 .b 18 IX 26\n/time nT sq\n001404.0 59000.00 99\n"
        "Gem Systems GSM-19T 1104708 BL45 Canada\n"
        "001 .b archive entry\nfile 15 .b 19 IX 26\n"
        "/time nT sq\n001404.0 59001.00 99\nGem Systems GSM-19T Canada\n",
        encoding="utf-8",
    )
    frame = parse_base_files((path,))
    assert frame["timestamp_utc"].dt.day.tolist() == [18, 19]
    assert frame["mag_nt"].tolist() == [59000, 59001]


@pytest.mark.parametrize("mode", ["auto", "scalar", "both"])
def test_inversion_runs_with_terrain_when_corrections_are_provisional(mode):
    assert _inversion_execution_allowed(
        terrain_complete=True,
        mode=mode,
    )
    assert not _inversion_execution_allowed(
        terrain_complete=False,
        mode=mode,
    )


def test_campaign_discovery_assigns_every_supported_role(tmp_path):
    for relative in (
        "survey/flight.magdata",
        "base/base.csv",
        "base/backup.BAS",
        "compensation/heading.csv",
        "navigation/trajectory.txt",
        "survey/notes.csv",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"input {relative}", encoding="utf-8")

    inputs = discover_campaign(tmp_path)

    assert [path.name for path in inputs.survey] == ["flight.magdata"]
    assert [path.name for path in inputs.base] == ["backup.BAS", "base.csv"]
    assert [path.name for path in inputs.vendor_compensation] == ["heading.csv"]
    assert [path.name for path in inputs.navigation] == ["trajectory.txt"]
    assert [path.name for path in inputs.ignored] == ["notes.csv"]


def test_campaign_discovers_and_parses_ground_survey_and_qaqc_report(tmp_path):
    survey = tmp_path / "survey" / "flight.magdata"
    ground = tmp_path / "ground" / "Walk_006_0806.txt"
    report = tmp_path / "reports" / "Soronzon_QAQC_Negdsen_Tailan.docx"
    survey.parent.mkdir(parents=True)
    ground.parent.mkdir(parents=True)
    report.parent.mkdir(parents=True)
    survey.write_bytes(b"native")
    report.write_bytes(b"report")
    ground.write_text(
        "/Gem Systems GSM-19W 2025006 v7.0\n"
        "/ID 1 file 03survey.wm  06VIII26\n"
        "/X Y elevation nT sq cor-nT sat time picket-x picket-y\n"
        "0686163.33 5452991.98 000912 59466.73 99 000000.00 10 S 010113.0 * *\n"
        "59442.08 i005 0686163.34 5452992.01 000912 59465.73 99 "
        "000000.00 10 S 010114.0 * *\n",
        encoding="utf-8",
    )

    inputs = discover_campaign(tmp_path)
    frame = _parse_gsm_walking_file(ground)

    assert inputs.survey == (survey,)
    assert inputs.ground_survey == (ground,)
    assert inputs.reports == (report,)
    assert inputs.ignored == ()
    assert len(inputs.consumed) == 3
    assert frame["timestamp_utc"].dt.strftime("%Y-%m-%dT%H:%M:%S%z").tolist() == [
        "2026-08-06T01:01:13+0000",
        "2026-08-06T01:01:14+0000",
    ]
    assert frame["instrument_corrected_nt"].isna().tolist() == [True, False]
    assert frame["mag_nt"].tolist() == [59466.73, 59465.73]


def test_campaign_discovers_gsm_base_from_content_without_base_filename(tmp_path):
    survey = tmp_path / "SRVY0-ACQU28.magdata"
    base = tmp_path / "Proton magnetometer-08.31.txt"
    survey.write_bytes(b"native")
    base.write_text(
        "\nGem Systems GSM-19T 1104708 BL45 Canada\n"
        + "".join(f"{index:03d} .b archive entry\n" for index in range(18))
        + "/Gem Systems GSM-19T 1104708 v7.0\n"
        "/ID 1 file 06.b 31VIII26\n"
        "/datum 59041.35\n"
        "/60Hz AC filter\n"
        "/12.1V\n"
        "/tune initialize Y auto-tune Y 058.1uT\n"
        "/115200bps\n"
        "/BL45 10 III 2023\n"
        "/time nT sq\n"
        "015332.0 59177.94 99\n",
        encoding="utf-8",
    )

    inputs = discover_campaign(tmp_path)

    assert inputs.survey == (survey,)
    assert inputs.base == (base,)
    assert inputs.ignored == ()
    parsed = parse_base_files(inputs.base)
    assert parsed["timestamp_utc"].dt.strftime("%Y-%m-%dT%H:%M:%S%z").tolist() == [
        "2026-08-31T01:53:32+0000"
    ]
    assert parsed["mag_nt"].tolist() == [59177.94]


def test_ground_gps_estimates_stable_dem_vertical_alignment(tmp_path):
    import geopandas as gpd
    from affine import Affine
    from shapely.geometry import box

    survey = tmp_path / "Walk_006_0806.txt"
    start = pd.Timestamp("2026-08-06T01:00:00Z")
    rows = []
    for index in range(120):
        timestamp = (start + pd.Timedelta(seconds=index)).strftime("%H%M%S")
        rows.append(f"500{index:03d}.0 5500000.0 126.0 59200.0 99 0.0 10 S {timestamp}.0 * *")
    survey.write_text(
        "/Gem Systems GSM-19W 2025006 v7.0\n"
        "/ID 1 file 03survey.wm  06VIII26\n"
        "/X Y elevation nT sq cor-nT sat time picket-x picket-y\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )
    dem = tmp_path / "dem.tif"
    _write_test_raster(
        dem,
        width=20,
        height=10,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=Affine(10, 0, 499_990, 0, -10, 5_500_050),
        values=np.full((10, 20), 100.0, dtype="float32"),
        indexes=1,
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(499_900, 5_499_900, 500_200, 5_500_100)], crs="EPSG:32649"
    )

    offset, metrics = estimate_dem_vertical_alignment(
        (survey,),
        dem_path=dem,
        boundary=boundary,
        settings=CampaignSettings(target_epsg=32649),
    )

    assert offset == pytest.approx(26.0)
    assert metrics["dem_vertical_offset_applied"] is True
    assert metrics["dem_ground_offset_robust_sigma_m"] == pytest.approx(0.0)


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_normalized_campaign_runs_end_to_end_as_non_scoring_without_base(tmp_path, mode):
    import geopandas as gpd
    from shapely.geometry import box

    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    rows = []
    for line_number, easting in enumerate((500_000.0, 500_040.0, 500_080.0), start=1):
        northing = np.linspace(5_500_000.0, 5_501_000.0, 101)
        longitude, latitude = inverse.transform(np.full(len(northing), easting), northing)
        for index, (lon, lat, y) in enumerate(zip(longitude, latitude, northing, strict=True)):
            rows.append(
                {
                    "line_id": f"MAG-L{line_number:03d}",
                    "block_id": "MAG-B01",
                    "timestamp_utc": pd.Timestamp("2026-08-24T01:00:00Z")
                    + pd.Timedelta(seconds=len(rows) / 10),
                    "latitude": lat,
                    "longitude": lon,
                    "mag_nt": 59210.0
                    + 80.0
                    * np.exp(-((easting - 500_040.0) ** 2 + (y - 5_500_500.0) ** 2) / 50_000.0)
                    + 0.05 * np.sin(index),
                    "mag_valid": 1,
                    "track_deg": 0.0,
                    "speed_knots": 6.0,
                    "gps_altitude_m": 1540.0,
                }
            )
    source = tmp_path / "campaign"
    source.mkdir()
    pd.DataFrame(rows).to_csv(source / "survey.csv", index=False)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(499_900, 5_499_900, 500_200, 5_501_100)],
        crs="EPSG:32649",
    )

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
        targets=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"target_id": ["T1"]},
            geometry=[box(500_035, 5_500_100, 500_045, 5_500_200)],
            crs=boundary.crs,
        ),
        settings=CampaignSettings(target_epsg=32649, inversion_mode=mode),
    )

    _assert_target_coverage_delivery(result, production=False)
    assert result.status is CampaignStatus.PROVISIONAL_NON_SCORING
    assert result.production_line_count == 3
    assert result.observation_count_10hz == 303
    if mode == "auto":
        assert result.inversion_outputs == ()
        assert any("complete terrain surface" in gap for gap in result.gaps)
        manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
        assert manifest["checks"]["inversion_completed"] is False
    # Eight interpretation grids plus reduction to the pole, which is computed wherever the
    # field is steep enough and carries its caveat rather than being withheld.
    assert len(result.rasters) == 9
    assert any("reduced_to_pole" in path.name for path in result.rasters)
    assert all(path.is_file() and path.stat().st_size for path in result.outputs)
    from openpyxl import load_workbook

    workbook_path = next(path for path in result.outputs if path.suffix == ".xlsx")
    workbook = load_workbook(workbook_path, read_only=False, data_only=True)
    summary_sheet = workbook["summary"]
    assert summary_sheet.freeze_panes == "A2"
    assert summary_sheet.sheet_view.showGridLines is False
    assert summary_sheet.column_dimensions["A"].width >= 46
    assert summary_sheet.tables
    assert summary_sheet["A1"].fill.fgColor.rgb == "FF1F4E78"
    provenance_sheet = workbook["source_provenance"]
    assert provenance_sheet["A2"].alignment.wrap_text is True
    assert provenance_sheet["B2"].alignment.wrap_text is True
    assert provenance_sheet.row_dimensions[2].height == 45


def test_noncontemporaneous_base_does_not_empty_provisional_interpretation(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    rows = []
    for line_number, easting in enumerate((500_000.0, 500_040.0, 500_080.0), start=1):
        northing = np.linspace(5_500_000.0, 5_500_600.0, 41)
        longitude, latitude = inverse.transform(np.full(len(northing), easting), northing)
        for index, (lon, lat) in enumerate(zip(longitude, latitude, strict=True)):
            rows.append(
                {
                    "line_id": f"MAG-L{line_number:03d}",
                    "block_id": "MAG-B01",
                    "timestamp_utc": pd.Timestamp("2026-08-24T01:00:00Z")
                    + pd.Timedelta(seconds=len(rows)),
                    "latitude": lat,
                    "longitude": lon,
                    "mag_nt": 59_210.0 + line_number + np.sin(index / 4),
                    "mag_valid": 1,
                    "track_deg": 0.0,
                    "speed_knots": 6.0,
                    "gps_altitude_m": 1_540.0,
                }
            )
    source = tmp_path / "campaign"
    source.mkdir()
    pd.DataFrame(rows).to_csv(source / "survey.csv", index=False)
    pd.DataFrame(
        {
            "timestamp_utc": pd.date_range("2026-08-06T00:00:00Z", periods=3, freq="5s"),
            "mag_nt": [59_200.0, 59_201.0, 59_200.5],
        }
    ).to_csv(source / "base.csv", index=False)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(499_900, 5_499_900, 500_200, 5_500_700)],
        crs="EPSG:32649",
    )

    result = process_campaign(
        source_root=source,
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Synthetic",
        data_prefix="SYN",
        target_epsg=32649,
        boundary=boundary,
        dem_path=None,
        run_id="noncontemporaneous-base",
        settings=CampaignSettings(target_epsg=32649, inversion_mode="off"),
    )
    observations = gpd.read_file(result.geopackage, layer="magnetic_observations_10hz")

    assert result.status is CampaignStatus.PROVISIONAL_NON_SCORING
    assert result.metrics["base_coverage_fraction"] == 0.0
    assert result.metrics["base_corrected_observations"] == 0
    assert result.metrics["base_uncorrected_observations"] == len(observations)
    assert not observations["diurnal_correction_applied"].any()
    assert observations["tmi_anomaly_nt"].notna().all()
    assert all(path.is_file() and path.stat().st_size for path in result.rasters)


def test_corrected_normalized_campaign_reaches_interpretation_ready(tmp_path):
    import geopandas as gpd
    from affine import Affine
    from shapely.geometry import box

    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    start = pd.Timestamp("2026-08-24T01:00:00Z")
    rows = []
    offsets = (2.0, -1.0, 3.0, -2.0, 0.0)
    for line_number, (easting, offset) in enumerate(
        zip((500_000, 500_040, 500_080, 500_120, 500_160), offsets, strict=True),
        start=1,
    ):
        for northing in np.linspace(5_500_000, 5_500_400, 21):
            longitude, latitude = inverse.transform(easting, northing)
            seconds = len(rows)
            rows.append(
                {
                    "line_id": f"MAG-L{line_number:03d}",
                    "line_kind": "production",
                    "block_id": "MAG-B01",
                    "timestamp_utc": start + pd.Timedelta(seconds=seconds),
                    "latitude": latitude,
                    "longitude": longitude,
                    "mag_nt": 59211.0
                    + 25.0 * np.exp(-(((northing - 5_500_200) / 100.0) ** 2))
                    + offset
                    + 0.01 * seconds,
                    "mag_valid": 1,
                    "track_deg": 0.0,
                    "speed_knots": 6.0,
                    "gps_altitude_m": 1540.0,
                }
            )
    for easting in np.linspace(499_980, 500_180, 11):
        longitude, latitude = inverse.transform(easting, 5_500_200)
        seconds = len(rows)
        rows.append(
            {
                "line_id": "MAG-T001",
                "line_kind": "tie",
                "block_id": "MAG-B01",
                "timestamp_utc": start + pd.Timedelta(seconds=seconds),
                "latitude": latitude,
                "longitude": longitude,
                "mag_nt": 59236.0 + 0.01 * seconds,
                "mag_valid": 1,
                "track_deg": 90.0,
                "speed_knots": 6.0,
                "gps_altitude_m": 1540.0,
            }
        )
    source = tmp_path / "campaign"
    (source / "survey").mkdir(parents=True)
    (source / "base").mkdir()
    (source / "compensation").mkdir()
    pd.DataFrame(rows).to_csv(source / "survey" / "survey.csv", index=False)
    seconds = np.arange(len(rows) + 2)
    pd.DataFrame(
        {
            "timestamp_utc": start + pd.to_timedelta(seconds, unit="s"),
            "mag_nt": 59000.0 + 0.01 * seconds,
        }
    ).to_csv(source / "base" / "base.csv", index=False)
    pd.DataFrame({"heading_deg": [0, 90, 180, 270, 360], "correction_nt": [0, 0, 0, 0, 0]}).to_csv(
        source / "compensation" / "heading.csv", index=False
    )
    dem = tmp_path / "dem.tif"
    _write_test_raster(
        dem,
        width=40,
        height=60,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=Affine(10, 0, 499_900, 0, -10, 5_500_500),
        values=np.full((60, 40), 1500.0, dtype="float32"),
        indexes=1,
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(499_900, 5_499_900, 500_250, 5_500_500)],
        crs="EPSG:32649",
    )

    result = process_campaign(
        source_root=source,
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Synthetic",
        data_prefix="SYN",
        target_epsg=32649,
        boundary=boundary,
        dem_path=dem,
        run_id="synthetic-corrected",
        targets=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"target_id": ["T1"]},
            geometry=[box(500_035, 5_500_100, 500_045, 5_500_200)],
            crs=boundary.crs,
        ),
        settings=CampaignSettings(
            target_epsg=32649,
            inversion_mode="off",
            sensor_qaqc_validated=True,
            vertical_reference_validated=True,
        ),
    )

    assert result.status is CampaignStatus.PRODUCTION
    assert result.stage is CampaignStage.INTERPRETATION_READY
    assert result.metrics["base_coverage_fraction"] == 1.0
    assert result.metrics["crossover_rmse_after_nt"] < result.metrics["crossover_rmse_before_nt"]
    _assert_target_coverage_delivery(result, production=True)


def _assert_target_coverage_delivery(result, *, production):
    evidence = result.target_coverage_evidence["T1"]
    assert evidence["target_area_m2"] == pytest.approx(1000)
    assert evidence["overlap_area_m2"] == pytest.approx(1000)
    assert evidence["coverage_fraction"] == pytest.approx(1.0)
    assert evidence["processing_production"] is production
    assert result.target_coverage == {"T1": production}
    manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
    assert manifest["target_coverage_evidence"] == result.target_coverage_evidence
    with sqlite3.connect(result.geopackage) as connection:
        records = pd.read_sql_query("SELECT * FROM target_coverage", connection)
    stored = records.set_index("target_id").loc["T1"]
    for field, value in evidence.items():
        assert stored[field] == value
    readiness = pd.DataFrame({"target_id": ["T1"], "geophysics_complete": ["PENDING"]})
    enriched = apply_readiness_coverage(readiness, result)
    assert enriched.loc[0, "geophysics_complete"] == "PENDING"
    assert enriched.loc[0, "magnetic_coverage_fraction"] == 1.0


@pytest.mark.parametrize("dedicated_ip_root", [False, True])
def test_phase11_orchestration_attaches_campaign_and_keeps_qgis_portable(
    project, monkeypatch, dedicated_ip_root
):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.products.qgis_project import read_qgz_layers

    config, register, tmp_path = project
    source = tmp_path / "phase11_campaign"
    source.mkdir()
    inverse = Transformer.from_crs(config.target_epsg, 4326, always_xy=True)
    rows = []
    for line_number, easting in enumerate((500_000.0, 500_040.0, 500_080.0), start=1):
        for northing in np.linspace(5_500_000.0, 5_500_400.0, 41):
            longitude, latitude = inverse.transform(easting, northing)
            rows.append(
                {
                    "line_id": f"MAG-L{line_number:03d}",
                    "block_id": "MAG-B01",
                    "timestamp_utc": pd.Timestamp("2026-08-24T01:00:00Z")
                    + pd.Timedelta(seconds=len(rows)),
                    "latitude": latitude,
                    "longitude": longitude,
                    "mag_nt": 59_200.0
                    + 30.0
                    * np.exp(
                        -((easting - 500_040.0) ** 2 + (northing - 5_500_200.0) ** 2) / 30_000.0
                    ),
                    "mag_valid": 1,
                    "track_deg": 0.0,
                    "speed_knots": 6.0,
                    "gps_altitude_m": 1540.0,
                }
            )
    pd.DataFrame(rows).to_csv(source / "survey.csv", index=False)
    # IP may be delivered with the magnetic campaign or in its own configured source tree.
    ip_folder = (tmp_path if dedicated_ip_root else source) / "IP"
    ip_folder.mkdir()
    pd.DataFrame(
        {
            "Station": [0.0, 50.0, 100.0, 150.0],
            "X": [499_960.0, 500_010.0, 500_060.0, 500_110.0],
            "Y": [5_500_200.0] * 4,
            "Z": [1540.0] * 4,
        }
    ).to_excel(ip_folder / "SYN-L1_point.xlsx", index=False)
    pd.DataFrame(
        {
            "X": [25.0, 75.0, 125.0, 75.0],
            "Y": [1527.5, 1527.5, 1527.5, 1515.0],
            "Resistivity": [120.0, 130.0, 110.0, 140.0],
            "Conductivity": [0.008, 0.0077, 0.009, 0.007],
            "I.P.": [3.0, 3.5, 2.5, 4.0],
        }
    ).to_excel(ip_folder / "SYN-L1_data.xlsx", index=False)
    # A digitised historical anomaly map delivered as a GeoPackage beside the survey.
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_style_code": ["solid", "dashed"], "dZ_nT": [200.0, 100.0]},
        geometry=[
            box(500_000.0, 5_500_100.0, 500_060.0, 5_500_180.0),
            box(500_020.0, 5_500_250.0, 500_070.0, 5_500_300.0),
        ],
        crs=f"EPSG:{config.target_epsg}",
    ).to_file(source / "Old_anomaly_map.gpkg", layer="anomaly — final", driver="GPKG")
    configured = config.model_copy(
        update={
            "ip_survey": config.ip_survey.model_copy(update={"source_crs": config.target_epsg}),
            "paths": config.paths.model_copy(
                update={
                    "phase11_magnetic_source": source,
                    "phase11_ip_source": ip_folder if dedicated_ip_root else None,
                }
            ),
        }
    )
    ctx = RunContext(config=configured, register=register, run_id="phase11-magnetic-integration")
    phase10 = ctx.phase_dir("10")
    phase10.mkdir(parents=True, exist_ok=True)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(499_900, 5_499_900, 500_200, 5_500_500)],
        crs=f"EPSG:{config.target_epsg}",
    )
    targets = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "target_id": ["SYN-TGT-0001"],
            "decision": ["GO"],
            "final_rank": [1],
            "mineralized_observations": [1],
            "samples_inside": [1],
            "assayed_samples_inside": [1],
            "geology_score": [15.0],
            "structure_score": [10.0],
            "trench_candidate_inside": [False],
        },
        geometry=[box(499_950, 5_500_050, 500_130, 5_500_350)],
        crs=boundary.crs,
    )
    targets.to_file(phase10 / "SYN_Final_Target_Polygons.gpkg", layer="final_target", driver="GPKG")
    boundary.to_file(
        phase10 / "SYN_Final_Integrated_Evidence.gpkg",
        layer="license_boundary",
        driver="GPKG",
    )
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.processing.resolve_registered_support",
        lambda _config, _register: (boundary, None),
    )
    phase = Phase11Followup()
    phase.prepare(ctx)

    result = phase.run(ctx)
    gate = phase.gate(phase.qaqc(ctx), ctx)
    project_path = next(
        path for path in result.outputs if path.suffix == ".qgz" and "FollowUp" in path.name
    )

    assert gate.can_advance
    assert phase._magnetic_campaign is not None
    assert phase._magnetic_campaign.status is CampaignStatus.PROVISIONAL_NON_SCORING
    assert any("Magnetic_Campaign_Manifest" in path.name for path in result.outputs)
    assert phase._readiness is not None
    assert phase._readiness["geophysics_complete"].tolist() == ["PENDING"]
    assert phase._readiness["magnetic_coverage_fraction"].tolist() == [
        phase._magnetic_campaign.target_coverage_evidence["SYN-TGT-0001"]["coverage_fraction"]
    ]
    readiness_path = next(
        path for path in result.outputs if path.name.endswith("_Scout_Drill_Readiness.xlsx")
    )
    delivered_readiness = pd.read_excel(readiness_path, sheet_name="readiness_matrix")
    assert delivered_readiness["geophysics_complete"].tolist() == ["PENDING"]
    np.testing.assert_allclose(
        delivered_readiness["magnetic_coverage_fraction"],
        phase._readiness["magnetic_coverage_fraction"],
    )
    # The chain ends with the magnetics' own proposal, even when it proposes nothing.
    assert phase._magnetic_proposal is not None
    assert any(path.name.endswith("_Followup_Proposal_v01.json") for path in result.outputs)
    assert any(note.startswith("magnetics-only proposal:") for note in phase._notes)
    # The standalone IP source reaches Phase 11 without being a magnetic acquisition.
    assert phase._ip_support is not None and phase._ip_support.line_count == 1
    ip_packages = [p for p in result.outputs if p.name.endswith("_IP_Line_Support_v01.gpkg")]
    assert len(ip_packages) == (1 if dedicated_ip_root else 2)
    assert any("02_Acquired_IP" in str(p) for p in ip_packages)
    assert any(note.startswith("IP line SYN-L1: 4 stations") for note in phase._notes)
    assert phase._magnetic_campaign.metrics.get("ip_lines", 0) == (0 if dedicated_ip_root else 1)
    # The delivered anomaly map rides along as a portable copy the project can list.
    assert phase._magnetic_campaign.metrics.get("delivered_vector_features") == 2
    assert any(p.name.endswith("_Delivered_Interpretation_v01.gpkg") for p in result.outputs)
    projects = [path for path in result.outputs if path.suffix == ".qgz"]
    assert project_path in projects and any("Magnetic_Interpretation" in p.name for p in projects)
    for project in projects:
        for layer in read_qgz_layers(project):
            datasource = layer["datasource"].partition("|")[0]
            resolved = (project.parent / datasource).resolve()
            assert resolved.is_file(), f"{project.name} has an unresolvable layer: {datasource}"


def test_simpeg_scalar_and_remanence_aware_inversions_run_on_synthetic_block(tmp_path):
    pytest.importorskip("simpeg")
    pytest.importorskip("pyvista")
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.numerical_inversion import _write_model
    from mining_pipeline.core.magnetics.solvers import (
        _scalar_inversion,
        _survey,
        _vector_inversion,
    )

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    east, north = np.meshgrid((-40.0, 0.0, 40.0), (-40.0, 0.0, 40.0))
    locations = np.column_stack((east.ravel(), north.ravel(), np.full(9, 20.0)))
    prepared = {
        "locations": locations,
        "observed": np.zeros(9),
        "uncertainty": np.ones(9),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _data = _survey(prepared)
    mapping = maps.IdentityMap(nP=int(active.sum()))
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=mapping,
        active_cells=active,
        engine="choclo",
    )
    true_model = np.zeros(int(active.sum()))
    centres = mesh.cell_centers[active]
    true_model[
        (np.abs(centres[:, 0]) <= 20) & (np.abs(centres[:, 1]) <= 20) & (centres[:, 2] >= -60)
    ] = 0.03
    prepared["observed"] = simulation.dpred(true_model)

    scalar, scalar_prediction, scalar_sensitivity = _scalar_inversion(mesh, active, prepared)
    vector, vector_prediction, vector_sensitivity = _vector_inversion(mesh, active, prepared)
    model_path = _write_model(
        mesh,
        active,
        {
            "susceptibility_si": scalar,
            "sensitivity": scalar_sensitivity,
            "mvi_amplitude_si": np.linalg.norm(vector, axis=1),
            "mvi_sensitivity": vector_sensitivity,
        },
        tmp_path / "synthetic_model.vtu",
        32649,
    )

    assert np.all(scalar >= 0)
    assert np.isfinite(vector).all()
    assert np.sqrt(np.mean((prepared["observed"] - scalar_prediction) ** 2)) < 5.0
    assert np.sqrt(np.mean((prepared["observed"] - vector_prediction) ** 2)) < 5.0
    assert model_path.is_file() and model_path.stat().st_size > 0


def test_inversion_preparation_centres_read_only_dataframe_values():
    import geopandas as gpd

    from mining_pipeline.core.magnetics.numerical_inversion import _prepare

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": [10.0, 12.0, 14.0],
            "uncertainty_nt": [1.0, 1.0, 1.0],
            "gps_altitude_m": [1_100.0, 1_101.0, 1_102.0],
            "terrain_m": [1_050.0, 1_050.0, 1_050.0],
            "igrf_total_nt": [59_200.0, 59_200.0, 59_200.0],
            "igrf_inclination_deg": [69.0, 69.0, 69.0],
            "igrf_declination_deg": [-8.8, -8.8, -8.8],
        },
        geometry=gpd.points_from_xy([500_000, 500_010, 500_020], [5_500_000] * 3),
        crs="EPSG:32649",
    )

    prepared = _prepare(frame, CampaignSettings(target_epsg=32649))

    assert prepared["observed"].tolist() == [-2.0, 0.0, 2.0]
    assert frame["levelled_nt"].tolist() == [10.0, 12.0, 14.0]


def test_inversion_mesh_resolution_uses_parallel_line_spacing_and_agl():
    import geopandas as gpd

    from mining_pipeline.core.magnetics.numerical_inversion import _mesh_resolution

    records = []
    geometry = []
    for line_index, easting in enumerate((500_000.0, 500_050.0, 500_100.0, 500_150.0)):
        for northing in np.linspace(5_500_000.0, 5_501_000.0, 21):
            records.append({"line_id": f"L{line_index + 1}", "agl_m": 22.0})
            geometry.append((easting, northing))
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        records,
        geometry=gpd.points_from_xy(
            [coordinates[0] for coordinates in geometry],
            [coordinates[1] for coordinates in geometry],
        ),
        crs="EPSG:32649",
    )

    regional_cell, spacing, agl = _mesh_resolution(frame, regional=True)
    target_cell, _, _ = _mesh_resolution(frame, regional=False)

    assert spacing == pytest.approx(50.0)
    assert agl == pytest.approx(22.0)
    assert regional_cell == pytest.approx(25.0)
    assert target_cell == pytest.approx(12.5)


def test_inversion_scopes_disconnected_blocks_and_skips_underconstrained_ones():
    import geopandas as gpd

    from mining_pipeline.core.magnetics.numerical_inversion import _regional_inversion_scopes

    records = []
    geometry = []
    for block_id, line_count, northing in (
        ("MAG-B01", 4, 5_500_000.0),
        ("MAG-B02", 3, 5_502_000.0),
    ):
        for line_number in range(line_count):
            records.append(
                {
                    "block_id": block_id,
                    "line_id": f"{block_id}-L{line_number + 1}",
                }
            )
            geometry.append((500_000.0 + line_number * 50.0, northing))
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        records,
        geometry=gpd.points_from_xy(
            [coordinates[0] for coordinates in geometry],
            [coordinates[1] for coordinates in geometry],
        ),
        crs="EPSG:32649",
    )

    scopes, skipped = _regional_inversion_scopes(
        observations,
        None,
        CampaignSettings(target_epsg=32649, inversion_min_lines_per_scope=4),
    )

    assert [scope[0] for scope in scopes] == ["block_MAG_B01"]
    assert scopes[0][1]["block_id"].unique().tolist() == ["MAG-B01"]
    assert skipped == ("MAG-B02",)


def test_inversion_optimizer_diagnostics_distinguish_tolerance_and_iteration_limit():
    from mining_pipeline.core.magnetics.solvers import _optimizer_diagnostics

    optimizer = SimpleNamespace(
        iter=8,
        maxIter=8,
        f=100.0,
        f_last=100.1,
        f0=1_000.0,
        tolF=0.1,
        xc=np.array([1.0, 2.0]),
        x_last=np.array([1.0, 2.01]),
        x0=np.array([0.0, 0.0]),
        tolX=0.1,
        g=np.array([1.0, 1.0]),
        projection=lambda values: values,
        tolG=0.1,
    )
    problem = SimpleNamespace(phi_d=2_000.0, phi_m=100.0, beta=1.0)

    diagnostics = _optimizer_diagnostics(optimizer, problem)

    assert diagnostics["iteration_limit_reached"] is True
    assert diagnostics["function_tolerance_reached"] is True
    assert diagnostics["step_tolerance_reached"] is True
    assert diagnostics["gradient_tolerance_reached"] is False
    assert diagnostics["optimizer_tolerance_reached"] is False


def test_inversion_exports_qgis_depth_slices_and_point_z_voxels(tmp_path):
    import geopandas as gpd
    import rasterio
    from discretize import TreeMesh
    from shapely.geometry import box

    from mining_pipeline.core.spatial.raster_writers import is_cog
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products
    from mining_pipeline.products.magnetics import _voxel_qgis_display

    mesh = TreeMesh(
        [[(20.0, 8)], [(20.0, 8)], [(20.0, 8)]],
        x0=(0, 0, -160),
        diagonal_balance=True,
    )
    mesh.refine_box(
        np.array([[0.0, 0.0, -160.0]]),
        np.array([[160.0, 160.0, 0.0]]),
        levels=np.array([3]),
        finalize=True,
    )
    active = mesh.cell_centers[:, 2] < 0
    count = int(active.sum())
    scalar = np.linspace(0.0, 0.05, count)
    scalar_sensitivity = np.linspace(1.0, 2.0, count)
    vector = np.column_stack((scalar, scalar / 2.0, scalar / 4.0))
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"terrain_m": [0.0, 0.0, 0.0, 0.0]},
        geometry=gpd.points_from_xy([0.0, 160.0, 0.0, 160.0], [0.0, 0.0, 160.0, 160.0]),
        crs="EPSG:32649",
    )
    outputs = _write_qgis_products(
        mesh,
        active,
        scalar,
        scalar_sensitivity,
        vector,
        scalar_sensitivity,
        frame,
        box(0, 0, 160, 160),
        tmp_path,
        "synthetic",
        100.0,
        CampaignSettings(
            target_epsg=32649,
            inversion_slice_depths_m=(25.0, 75.0),
            output_profile="technical",
        ),
        None,
        {"campaign_status": "PROVISIONAL_NON_SCORING"},
    )

    rasters = [path for path in outputs if path.suffix == ".tif"]
    package = next(path for path in outputs if path.suffix == ".gpkg")
    voxels = gpd.read_file(package, layer="inversion_voxels")

    assert len(rasters) == 4
    assert all(is_cog(path) for path in rasters)
    assert all(rasterio.open(path).crs.to_epsg() == 32649 for path in rasters)
    assert voxels.geometry.has_z.all()
    assert {
        "susceptibility_si",
        "magnetization_amplitude_si",
        "depth_below_terrain_m",
    }.issubset(voxels.columns)
    assert voxels["depth_below_terrain_m"].between(0.0, 100.0).all()
    subset, style = _voxel_qgis_display(((package, "3D inversion voxels"),))
    assert subset == (
        '(("susceptibility_percentile" >= 95 AND '
        '"scalar_sensitivity_percentile" >= 25) OR '
        '("mvi_amplitude_percentile" >= 95 AND "mvi_sensitivity_percentile" >= 25))'
    )
    assert [rule.description for rule in style.color_rules] == [
        "P95-97.5",
        "P97.5-99",
        "P99-99.5",
        "P99.5-99.9",
        "P99.9-100",
    ]
    assert len({rule.color for rule in style.color_rules}) == 5
    mvi_subset, mvi_style = _voxel_qgis_display(
        ((package, "3D inversion voxels"),), model_kind="mvi"
    )
    assert mvi_subset == (
        '(("mvi_amplitude_percentile" >= 95 AND "mvi_sensitivity_percentile" >= 25))'
    )
    assert all("susceptibility" not in rule.filter_expression for rule in mvi_style.color_rules)


def test_base_correction_qgis_layers_are_explicit_and_colour_coded():
    from mining_pipeline.products import qgis_project
    from mining_pipeline.products.magnetics import _base_correction_qgis_layers
    from mining_pipeline.products.qgis_project import QgzLayer

    source = QgzLayer(
        name="Magnetic Observations 10Hz",
        source="campaign.gpkg|layername=magnetic_observations_10hz",
        geometry="Point",
    )

    combined, corrected, unavailable = _base_correction_qgis_layers(source)

    assert combined.visible is False
    assert corrected.name == "Base correction applied"
    assert corrected.group == "Base correction coverage"
    assert corrected.subset_string == '"diurnal_correction_applied" = 1'
    assert corrected.symbol == qgis_project.point_symbol("0,150,70,230", 1.4)
    assert unavailable.name == "Base correction unavailable"
    assert unavailable.group == "Base correction coverage"
    assert unavailable.subset_string == '"diurnal_correction_applied" = 0'
    assert unavailable.symbol == qgis_project.point_symbol("220,40,40,240", 1.4)
    assert corrected.read_only is True
    assert unavailable.read_only is True


def _walked_observations(blocks, *, altitude_noise: bool = True):
    """Readings of a walking survey: ``blocks`` is ``(block_id, line_count, northing)``."""

    import geopandas as gpd

    rng = np.random.default_rng(7)
    records = []
    xs = []
    ys = []
    for block_id, line_count, northing in blocks:
        for line_number in range(line_count):
            for station in range(5):
                records.append(
                    {
                        "block_id": block_id,
                        "line_id": f"GROUND-L{block_id[-2:]}{line_number:02d}",
                        # A handheld GPS wanders by metres from one second to the next.
                        "gps_altitude_m": 1_000.0
                        + (rng.normal(0.0, 4.0) if altitude_noise else 0.0),
                        "uncertainty_nt": 0.5,
                        "levelled_nt": 0.0,
                        "igrf_total_nt": 59_200.0,
                        "igrf_inclination_deg": 69.0,
                        "igrf_declination_deg": -8.8,
                    }
                )
                xs.append(500_000.0 + station * 25.0)
                ys.append(northing + line_number * 50.0)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        records, geometry=gpd.points_from_xy(xs, ys), crs="EPSG:32649"
    )


def test_walked_readings_are_inverted_from_the_terrain_at_the_carried_sensor_height(tmp_path):
    """The GSM-19W's GPS altitude is not the sensor elevation.

    Its metre-scale noise would put the sensor underground on one reading and 5 m up on the
    next, so the inverter stands every reading ``ground_sensor_height_m`` over the terrain: the
    DEM when there is one (shifted by the campaign's datum offset), else the GPS altitude less the
    sensor height. Either way the metadata says which.
    """

    from rasterio.transform import from_origin

    from mining_pipeline.core.magnetics.numerical_inversion import (
        _ground_inversion_scopes,
        ground_inversion_frame,
    )

    observations = _walked_observations(
        (("GROUND-B01", 6, 5_500_000.0), ("GROUND-B02", 2, 5_502_000.0))
    )
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_min_lines_per_scope=4,
        inversion_noise_floor_nt=2.0,
        dem_vertical_offset_m=26.0,
    )

    # One reading without an altitude cannot be placed and is dropped, not propagated as NaN.
    observations.loc[observations.index[3], "gps_altitude_m"] = float("nan")
    without_dem = ground_inversion_frame(observations, dem_path=None, settings=settings)
    assert len(without_dem) == len(observations) - 1
    observations = observations.drop(index=observations.index[3])
    assert (without_dem["agl_m"] == 2.0).all()
    assert np.allclose(without_dem["gps_altitude_recorded_m"], observations["gps_altitude_m"])
    assert np.allclose(without_dem["gps_altitude_m"] - without_dem["terrain_m"], 2.0)
    assert np.allclose(without_dem["terrain_m"], observations["gps_altitude_m"] - 2.0)
    assert (without_dem["uncertainty_nt"] >= 2.0).all()
    assert "no DEM" in without_dem.attrs["observation_elevation_basis"]

    dem_path = tmp_path / "dem.tif"
    _write_test_raster(
        dem_path,
        width=20,
        height=100,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(499_900.0, 5_502_200.0, 25.0, 25.0),
        nodata=-9999.0,
        values=np.full((1, 100, 20), 950.0, dtype="float32"),
    )
    with_dem = ground_inversion_frame(observations, dem_path=dem_path, settings=settings)
    # DEM 950 m + 26 m datum offset = terrain; the sensor rides 2 m over it, noise gone.
    assert np.allclose(with_dem["terrain_m"], 976.0)
    assert np.allclose(with_dem["gps_altitude_m"], 978.0)
    # The caller's frame is not touched: its GPS altitudes stay the measurements they were.
    assert np.std(observations["gps_altitude_m"]) > 1.0
    assert "DEM terrain (datum offset +26.0 m)" in with_dem.attrs["observation_elevation_basis"]

    scopes, skipped = _ground_inversion_scopes(with_dem, None, settings)
    assert [scope[0] for scope in scopes] == ["block_GROUND_B01"]
    assert scopes[0][1]["block_id"].unique().tolist() == ["GROUND-B01"]
    assert scopes[0][1].attrs["observation_elevation_basis"].startswith("DEM terrain")
    assert skipped == ("GROUND-B02",)


def test_an_inversion_with_no_qualifying_block_on_either_platform_says_so(tmp_path):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.engine.workflows.magnetics import run_inversions

    observations = _walked_observations((("GROUND-B01", 3, 5_500_000.0),))
    with pytest.raises(MagneticCampaignError, match="no survey block has enough production lines"):
        run_inversions(
            None,
            None,
            tmp_path / "inversion",
            CampaignSettings(target_epsg=32649, inversion_min_lines_per_scope=4),
            mode="both",
            ground_observations=observations,
        )
    # Switched off, the walked blocks are not even looked at.
    with pytest.raises(MagneticCampaignError, match="no survey block has enough production lines"):
        run_inversions(
            None,
            None,
            tmp_path / "inversion",
            CampaignSettings(
                target_epsg=32649, inversion_min_lines_per_scope=1, invert_ground_survey=False
            ),
            mode="both",
            ground_observations=observations,
        )


def test_the_corrected_survey_beside_a_base_log_is_not_read_as_a_base_record(tmp_path):
    """A base-station correction folder holds both the base log and the flight it corrected.

    Both carry "base" in their path, so the path cannot separate them. The base log is a time
    series at one place; the corrected survey has an easting and a northing on every row. Read as
    a base record the corrected file fails much later, complaining about a missing timestamp
    column rather than about being the wrong kind of file entirely.
    """

    from mining_pipeline.core.magnetics.acquisition import discover_campaign

    root = tmp_path / "campaign"
    folder = root / "02. Base-Station Correction"
    folder.mkdir(parents=True)
    (root / "survey").mkdir()
    (root / "survey" / "SRVY0-ACQU1.magdata").write_bytes(b"\x00native magarrow")

    (folder / "Base-1102.txt").write_text(
        "/Gem Systems GSM-19W 2025007 v7.0\n"
        "/ID 1 file 01survey.b   02 XI 25\n"
        "/datum  58750.00\n"
        "/\n"
        "/time nT sq\n"
        " 014934.0  58321.40 99\n"
        " 014938.0  58322.05 99\n",
        encoding="utf-8",
    )
    (folder / "1102-1103_corr_datum400.txt").write_text(
        "X\tY\televation\tnT\ttime\tlat\tlong\tcor-nT\n"
        "457022.8948\t5102870.45\t1920.9\t58430.32\t73237\t46.078\t92.444\t58485.73\n"
        "456623.1657\t5102975.696\t1930.8\t58431.01\t83609\t46.079\t92.439\t58484.55\n",
        encoding="utf-8",
    )

    inputs = discover_campaign(root)
    base_names = {path.name for path in inputs.base}
    assert "Base-1102.txt" in base_names
    assert "1102-1103_corr_datum400.txt" not in base_names
    # It is a derived product beside native data, so it is carried as ignored, not as survey.
    assert "1102-1103_corr_datum400.txt" in {path.name for path in inputs.ignored}


def test_flights_sharing_a_filename_across_dated_folders_stay_separate():
    """MagArrow writes the same filenames every day; the dated folder is what separates them.

    Keying a flight by its stem collapses every repeat into one - the last read wins and the rest
    never reach line detection. At Khetsuu Khutul ``SRVY0-ACQU1.magdata`` occurs in fourteen dated
    folders, so more than half the survey disappeared before it could be inverted, surfacing only
    as a scatter of days with too few lines per block to invert.
    """

    from pathlib import Path

    from mining_pipeline.core.magnetics.qaqc import source_labels

    sources = [
        Path("/campaign/02. Raw MagArrow Data/0930/SRVY0-ACQU1.magdata"),
        Path("/campaign/02. Raw MagArrow Data/1001/SRVY0-ACQU1.magdata"),
        Path("/campaign/02. Raw MagArrow Data/1003/SRVY0-ACQU1.magdata"),
        Path("/campaign/02. Raw MagArrow Data/1003/SRVY0-ACQU2.magdata"),
    ]
    labels = source_labels(sources)

    assert len(set(labels.values())) == len(sources)
    assert labels[sources[0]] == "0930/SRVY0-ACQU1"
    assert labels[sources[1]] == "1001/SRVY0-ACQU1"
    assert labels[sources[3]] == "1003/SRVY0-ACQU2"


def test_a_campaign_with_distinct_filenames_keeps_the_plain_stem():
    """The label only grows when it has to, so unaffected campaigns read as before."""

    from pathlib import Path

    from mining_pipeline.core.magnetics.qaqc import source_labels

    sources = [
        Path("/campaign/raw/Sant_Uul_line1.magdata"),
        Path("/campaign/raw/Sant_Uul_line2.magdata"),
    ]
    assert set(source_labels(sources).values()) == {"Sant_Uul_line1", "Sant_Uul_line2"}


def test_gsm_base_accepts_redundant_zero_prefix_at_ten_hour_boundary(tmp_path):
    path = tmp_path / "base.txt"
    path.write_text(
        "/Gem Systems GSM-19T 1104708 v7.0\n"
        "/ID 1 file 22 .b 24 IX 26\n/time nT sq\n"
        "095956.0 59076.70 99\n0100000.0 59076.68 99\n0100004.5 59076.67 99\n",
        encoding="utf8",
    )
    frame = parse_base_files((path,))
    assert frame.timestamp_utc.dt.strftime("%Y-%m-%d %H:%M:%S.%f").tolist() == [
        "2026-09-24 09:59:56.000000",
        "2026-09-24 10:00:00.000000",
        "2026-09-24 10:00:04.500000",
    ]
    np.testing.assert_allclose(frame.mag_nt, [59076.70, 59076.68, 59076.67])


@pytest.mark.parametrize(
    "token", ["1100000.0", "0240000.0", "0106000.0", "0100060.0", "00100000.0"]
)
def test_gsm_base_still_rejects_invalid_or_ambiguous_times(tmp_path, token):
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

    path = tmp_path / "base.txt"
    path.write_text(
        "/Gem Systems GSM-19T 1104708 v7.0\n"
        "/ID 1 file 22 .b 24 IX 26\n/time nT sq\n" + token + " 59076.68 99\n",
        encoding="utf8",
    )
    with pytest.raises(MagneticCampaignError, match="invalid GSM-19W time"):
        parse_base_files((path,))


def test_the_sensitivity_kernel_is_stored_only_within_the_memory_budget(monkeypatch):
    from mining_pipeline.core import resource_budget
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.solvers import sensitivity_storage

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 16 * 2**30)
    budget = CampaignSettings(target_epsg=32649, inversion_sensitivity_memory_gib=8.0)
    scalar = sensitivity_storage(12_000, 100_000, budget)
    vector = sensitivity_storage(12_000, 3 * 100_000, budget)

    assert scalar["sensitivity_storage"] == "ram"
    assert scalar["sensitivity_kernel_gib"] == pytest.approx(4.47, abs=0.01)
    assert vector["sensitivity_storage"] == "forward_only"
    assert vector["sensitivity_kernel_gib"] == pytest.approx(13.41, abs=0.01)
    assert vector["sensitivity_memory_budget_gib"] == 8.0
    with pytest.raises(MagneticCampaignError, match="memory budget"):
        CampaignSettings(target_epsg=32649, inversion_sensitivity_memory_gib=0.0)


@pytest.mark.parametrize("solver", ["scalar", "vector"])
def test_an_inversion_without_a_stored_kernel_recovers_the_same_model(solver):
    pytest.importorskip("simpeg")
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import (
        _scalar_inversion,
        _survey,
        _vector_inversion,
    )

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    east, north = np.meshgrid((-40.0, 0.0, 40.0), (-40.0, 0.0, 40.0))
    prepared = {
        "locations": np.column_stack((east.ravel(), north.ravel(), np.full(9, 20.0))),
        "observed": np.zeros(9),
        "uncertainty": np.ones(9),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _data = _survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=int(active.sum())),
        active_cells=active,
        engine="choclo",
    )
    true_model = np.zeros(int(active.sum()))
    centres = mesh.cell_centers[active]
    true_model[
        (np.abs(centres[:, 0]) <= 20) & (np.abs(centres[:, 1]) <= 20) & (centres[:, 2] >= -60)
    ] = 0.03
    prepared["observed"] = simulation.dpred(true_model)
    invert = _scalar_inversion if solver == "scalar" else _vector_inversion

    results = {}
    for budget in (64.0, 1e-9):
        diagnostics: dict = {}
        settings = CampaignSettings(
            target_epsg=32649,
            inversion_sensitivity_memory_gib=budget,
            inversion_max_iterations=8,
            inversion_irls_iterations=2,
        )
        model, predicted, sensitivity = invert(
            mesh, active, dict(prepared), diagnostics=diagnostics, settings=settings
        )
        results[diagnostics["sensitivity_storage"]] = (model, predicted, sensitivity)

    assert set(results) == {"ram", "forward_only"}
    (model, predicted, sensitivity), (unstored_model, unstored_predicted, unstored_sensitivity) = (
        results["ram"],
        results["forward_only"],
    )
    # The unstored kernel is float64 where the stored one is float32. The sensitivity and the fit
    # agree closely, and so does the scalar model. The vector inversion's spherical stage takes a
    # different iteration path from that rounding alone, so only its fit is held to the same bar.
    np.testing.assert_allclose(unstored_sensitivity, sensitivity, rtol=1e-6)
    data_range = float(np.ptp(prepared["observed"]))
    np.testing.assert_allclose(unstored_predicted, predicted, atol=0.01 * data_range)
    if solver == "scalar":
        np.testing.assert_allclose(unstored_model, model, atol=0.01 * float(np.max(model)))
