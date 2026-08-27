from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer

from mining_pipeline.core.magnetic_processing import (
    MagneticProcessingError,
    MagneticTrialSettings,
    _detect_production_lines,
    _fourth_difference_noise,
    _run_converter,
    _survey_axis,
)
from mining_pipeline.core.magnetics import (
    CampaignResult,
    CampaignStage,
    CampaignStatus,
    process_campaign,
)
from mining_pipeline.core.magnetics.acquisition import build_export_cache, discover_campaign
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.corrections import (
    apply_base_correction,
    apply_vendor_compensation,
    igrf14,
)
from mining_pipeline.core.magnetics.qaqc import _apply_precision_navigation
from mining_pipeline.core.magnetics.workflow import (
    _inversion_execution_allowed,
    apply_readiness_coverage,
)
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import InputStatus
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase10_integration import Phase10Integration
from mining_pipeline.phases.phase11_followup import Phase11Followup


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
    settings = MagneticTrialSettings(target_epsg=32649)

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


def test_fourth_difference_noise_recovers_white_noise_scale():
    values = np.random.default_rng(42).normal(0, 0.2, 50_000)

    assert abs(_fourth_difference_noise(values) - 0.2) < 0.01


def test_phase10_discovers_every_native_magnetic_file(project):
    config, register, tmp_path = project
    source = tmp_path / "magnetic"
    source.mkdir()
    first = source / "ACQU01.magdata"
    second = source / "ACQU02.magdata"
    ignored = source / "notes.pdf"
    for path in (first, second, ignored):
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

    assert {candidate.path.name for candidate in candidates if candidate.path} == {
        first.name,
        second.name,
    }
    assert all(candidate.status is InputStatus.CONSUMED for candidate in candidates)


def test_converter_refresh_replaces_cache_only_after_validation(tmp_path, monkeypatch):
    converter = tmp_path / "MagArrowConverter.exe"
    converter.write_bytes(b"executable")
    source = tmp_path / "ACQU01.magdata"
    source.write_bytes(b"native")
    output = tmp_path / "ACQU01_10Hz.csv"
    output.write_text("previous valid export\n", encoding="utf-8")

    def converted(command, **_kwargs):
        staged = Path(
            next(value.split("=", 1)[1] for value in command if value.startswith("output="))
        )
        staged.write_text("Counter,Latitude,Mag\n1,49.0,59000\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr("mining_pipeline.core.magnetic_processing.subprocess.run", converted)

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
        "mining_pipeline.core.magnetic_processing.subprocess.run",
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
        source / "compensation" / "heading.csv",
        source / "navigation" / "trajectory.parquet",
        source / "survey" / "ACQU01_100Hz.csv",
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
        if candidate.path and candidate.status is InputStatus.CONSUMED
    }
    assert consumed == {"ACQU01.magdata", "base.csv", "heading.csv", "trajectory.parquet"}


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
        SimpleNamespace(target_coverage={"A": False, "B": True, "C": False}),
    )

    result = apply_readiness_coverage(readiness, campaign)

    assert result["geophysics_complete"].tolist() == ["PASS", "PASS", "PENDING"]


def test_igrf14_matches_2026_nergui_undur_reference():
    frame = pd.DataFrame(
        {
            "timestamp_utc": ["2026-08-24T01:00:00Z"],
            "latitude": [49.2084],
            "longitude": [113.5405],
            "gps_altitude_m": [1500.0],
        }
    )

    field = igrf14(frame).iloc[0]

    assert field["igrf_total_nt"] == pytest.approx(59211.04, abs=0.2)
    assert field["igrf_declination_deg"] == pytest.approx(-8.804, abs=0.01)
    assert field["igrf_inclination_deg"] == pytest.approx(69.074, abs=0.01)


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


@pytest.mark.parametrize("mode", ["scalar", "both"])
def test_explicit_inversion_mode_runs_with_terrain_when_corrections_are_provisional(mode):
    assert _inversion_execution_allowed(
        production=False,
        terrain_complete=True,
        mode=mode,
    )
    assert not _inversion_execution_allowed(
        production=False,
        terrain_complete=False,
        mode=mode,
    )
    assert not _inversion_execution_allowed(
        production=False,
        terrain_complete=True,
        mode="auto",
    )


def test_campaign_discovery_assigns_every_supported_role(tmp_path):
    for relative in (
        "survey/flight.magdata",
        "base/base.csv",
        "compensation/heading.csv",
        "navigation/trajectory.txt",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("input", encoding="utf-8")

    inputs = discover_campaign(tmp_path)

    assert [path.name for path in inputs.survey] == ["flight.magdata"]
    assert [path.name for path in inputs.base] == ["base.csv"]
    assert [path.name for path in inputs.vendor_compensation] == ["heading.csv"]
    assert [path.name for path in inputs.navigation] == ["trajectory.txt"]


def test_normalized_campaign_runs_end_to_end_as_non_scoring_without_base(tmp_path):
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
        settings=CampaignSettings(target_epsg=32649, inversion_mode="off"),
    )

    assert result.status is CampaignStatus.PROVISIONAL_NON_SCORING
    assert result.production_line_count == 3
    assert result.observation_count_10hz == 303
    assert len(result.rasters) == 8
    assert all(path.is_file() and path.stat().st_size for path in result.outputs)


def test_corrected_normalized_campaign_reaches_interpretation_ready(tmp_path):
    import geopandas as gpd
    import rasterio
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
    with rasterio.open(
        dem,
        "w",
        driver="GTiff",
        width=40,
        height=60,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=Affine(10, 0, 499_900, 0, -10, 5_500_500),
    ) as dataset:
        dataset.write(np.full((60, 40), 1500.0, dtype="float32"), 1)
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
        settings=CampaignSettings(target_epsg=32649, inversion_mode="off"),
    )

    assert result.status is CampaignStatus.PRODUCTION
    assert result.stage is CampaignStage.INTERPRETATION_READY
    assert result.metrics["base_coverage_fraction"] == 1.0
    assert result.metrics["crossover_rmse_after_nt"] < result.metrics["crossover_rmse_before_nt"]


def test_phase11_orchestration_attaches_campaign_and_keeps_qgis_portable(project, monkeypatch):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.qgis_project import read_qgz_layers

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
    configured = config.model_copy(
        update={"paths": config.paths.model_copy(update={"phase11_magnetic_source": source})}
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
        "mining_pipeline.core.magnetic_processing.resolve_registered_support",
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
    for layer in read_qgz_layers(project_path):
        datasource = layer["datasource"].partition("|")[0]
        assert (project_path.parent / datasource).resolve().is_file()


def test_simpeg_scalar_and_remanence_aware_inversions_run_on_synthetic_block(tmp_path):
    pytest.importorskip("simpeg")
    pytest.importorskip("pyvista")
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.inversion import (
        _scalar_inversion,
        _survey,
        _vector_inversion,
        _write_model,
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


def test_inversion_exports_qgis_depth_slices_and_point_z_voxels(tmp_path):
    import geopandas as gpd
    import rasterio
    from discretize import TreeMesh
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.inversion import _write_qgis_products
    from mining_pipeline.core.raster_writers import is_cog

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
