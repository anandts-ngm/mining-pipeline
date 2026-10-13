"""Full measurement maps preserve readings independently of production-line selection."""

import json
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.magnetics import qaqc
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.measurements import (
    _navigation_heights,
    observations_from_paths,
    select_measurements,
)
from mining_pipeline.core.magnetics.processing import _buffer_survey_paths
from mining_pipeline.engine.workflows.magnetics import process_campaign


def _frame():
    x = 450000 + np.arange(8) * 2.0
    y = 5100000 + np.array([0, 0, 0, 0, 1, 4, 8, 12])
    lon, lat = Transformer.from_crs(32646, 4326, always_xy=True).transform(x, y)
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2025-10-01T01:00:00Z", periods=8, freq="s"),
            "Latitude": lat,
            "Longitude": lon,
            "Mag": 58000.0 + np.arange(8),
            "MagValid": 1,
            "LocationSource": "G",
            "Altitude": 1900.0,
            "Track": np.nan,
            "SpeedOverGround": 1.0,
            "source_stem": "flight",
        }
    )


def test_full_selection_keeps_slow_short_curved_readings_once():
    frame = _frame()
    other = frame.copy()
    other["source_stem"] = "copy"
    other.loc[7, "timestamp"] += pd.Timedelta(seconds=100)
    settings = CampaignSettings(target_epsg=32646, survey_selection="all_valid")
    selected, paths, records = select_measurements({"flight": frame, "copy": other}, settings)
    assigned = qaqc._assign_spatial_blocks(paths, maximum_distance_m=100)
    observations = observations_from_paths(selected, assigned, 32646)
    assert len(observations) == 9
    assert observations.mag_nt.tolist().count(58007) == 2
    assert sum(r["duplicate_measurements"] for r in records) == 7
    assert set(paths.line_acceptance) == {"ALL_VALID_MEASUREMENTS"}
    assert observations.gps_altitude_m.eq(1900).all()
    assert frame.equals(_frame())


def test_invalid_measurements_are_counted_and_time_gaps_do_not_create_paths():
    frame = _frame()
    frame.loc[0, "MagValid"] = 0
    frame.loc[1, "Mag"] = np.inf
    frame.loc[2, "Latitude"] = np.nan
    frame.loc[3, "timestamp"] = pd.NaT
    frame.loc[6:, "timestamp"] += pd.Timedelta(seconds=100)
    selected, paths, records = select_measurements(
        {"flight": frame}, CampaignSettings(target_epsg=32646, survey_selection="all_valid")
    )
    assert len(selected["flight"]) == 4
    assert records[0]["invalid_field_time_or_position"] == 4
    assert len(paths) == 2
    assert paths.duration_s.tolist() == [1.0, 1.0]


def test_conflicting_same_time_readings_are_not_duplicated_by_path_assignment():
    frame = _frame()
    frame.loc[1, "timestamp"] = frame.loc[0, "timestamp"]
    selected, paths, _ = select_measurements({"flight": frame}, CampaignSettings(target_epsg=32646))
    assigned = qaqc._assign_spatial_blocks(paths, maximum_distance_m=100)
    result = observations_from_paths(selected, assigned, 32646)
    assert len(result) == len(frame)
    assert sorted(result.mag_nt) == sorted(frame.Mag)


def test_height_interpolation_does_not_extrapolate_or_bridge_missing_navigation():
    frame = _frame()
    frame["timestamp"] = pd.Timestamp("2025-10-01T01:00:00Z") + pd.to_timedelta(
        [-1, 0, 0.5, 1, 5, 20, 21, 22], unit="s"
    )
    frame["LocationSource"] = ["I", "G", "I", "G", "I", "G", "G", "I"]
    frame["Altitude"] = [np.nan, 1900, np.nan, 1902, np.nan, 1920, 1922, np.nan]
    assert np.allclose(
        _navigation_heights(frame, 2),
        [np.nan, 1900, 1901, 1902, np.nan, 1920, 1922, np.nan],
        equal_nan=True,
    )


def test_default_selection_does_not_discard_unvalidated_low_altitude_measurements(tmp_path):
    dem = _terrain(tmp_path / "terrain.tif", np.full((40, 40), 1895.0))
    selected, _, records = select_measurements(
        {"flight": _frame()},
        CampaignSettings(target_epsg=32646, survey_selection="all_valid"),
        dem_path=dem,
    )
    assert len(selected["flight"]) == 8
    assert records[0]["below_minimum_terrain_clearance"] == 0


def test_positive_clearance_requires_a_validated_reference_or_an_explicit_basis():
    with pytest.raises(MagneticCampaignError, match="clearance.*basis"):
        CampaignSettings(target_epsg=32646, minimum_terrain_clearance_m=20)


def test_explicit_clearance_assumption_records_unknown_terrain_and_does_not_claim_validation(
    tmp_path,
):
    settings = CampaignSettings(
        target_epsg=32646,
        survey_selection="all_valid",
        minimum_terrain_clearance_m=20,
        terrain_clearance_basis="Conservative survey-quality cutoff",
    )
    selected, _, records = select_measurements({"flight": _frame()}, settings)
    assert len(selected["flight"]) == 8
    assert records[0]["terrain_clearance_unknown"] == 8
    assert records[0]["terrain_clearance_basis"] == settings.terrain_clearance_basis
    assert not settings.vertical_reference_validated


def test_rebuilt_paths_do_not_bridge_missing_readings_or_licence_holes():
    from mining_pipeline.core.magnetics.measurements import rebuild_acquisition_paths

    points = gpd.GeoDataFrame(
        {
            "line_id": ["A"] * 4,
            "timestamp_utc": pd.date_range("2025-01-01", periods=4, freq="s"),
            "acquisition_sequence": [0, 1, 3, 4],
        },
        geometry=[Point(x, 0) for x in [0, 10, 30, 40]],
        crs=32646,
    )  # ty: ignore[no-matching-overload]
    paths = gpd.GeoDataFrame(
        {"line_id": ["A"]}, geometry=[LineString([(0, 0), (40, 0)])], crs=32646
    )  # ty: ignore[no-matching-overload]
    settings = CampaignSettings(target_epsg=32646, survey_selection="all_valid")
    rebuilt = rebuild_acquisition_paths(points, paths, box(-5, -5, 45, 5), settings)
    assert rebuilt.geometry.iloc[0].length == pytest.approx(20)
    assert not rebuilt.geometry.iloc[0].covers(Point(20, 0))
    points.acquisition_sequence = [0, 1, 2, 3]
    boundary = box(-5, -5, 45, 5).difference(box(15, -2, 25, 2))
    rebuilt = rebuild_acquisition_paths(points, paths, boundary, settings)
    assert rebuilt.geometry.iloc[0].length == pytest.approx(30)
    assert boundary.covers(rebuilt.geometry.iloc[0])


def test_rebuilt_paths_accept_mixed_iso_timestamp_precision():
    from mining_pipeline.core.magnetics.measurements import rebuild_acquisition_paths

    points = gpd.GeoDataFrame(
        {
            "line_id": ["A", "A"],
            "timestamp_utc": ["2025-01-01T00:00:00.100+00:00", "2025-01-01T00:00:01+00:00"],
        },
        geometry=[Point(0, 0), Point(10, 0)],
        crs=32646,
    )  # ty: ignore[no-matching-overload]
    paths = gpd.GeoDataFrame(
        {"line_id": ["A"]}, geometry=[LineString([(0, 0), (10, 0)])], crs=32646
    )  # ty: ignore[no-matching-overload]
    result = rebuild_acquisition_paths(
        points, paths, box(-5, -5, 15, 5), CampaignSettings(target_epsg=32646)
    )
    assert list(result.geometry.iloc[0].coords) == [(0, 0), (10, 0)]


def test_prepare_survey_preserves_a_self_crossing_acquisition_path(tmp_path):
    from mining_pipeline.core.magnetics.contracts import CampaignInputs

    frame = _frame()
    x = 450000 + np.array([0, 10, 0, 10, 20, 20, 10, 0])
    y = 5100000 + np.array([0, 10, 10, 0, 0, 10, 10, 0])
    frame["Longitude"], frame["Latitude"] = Transformer.from_crs(
        32646, 4326, always_xy=True
    ).transform(x, y)
    settings = CampaignSettings(target_epsg=32646, survey_selection="all_valid")
    source = tmp_path / "flight.csv"
    frame.to_csv(source, index=False)
    boundary = gpd.GeoDataFrame(geometry=[box(449990, 5099990, 450100, 5100100)], crs=32646)  # ty: ignore[no-matching-overload]
    result = qaqc.prepare_survey(
        CampaignInputs(root=tmp_path, survey=(source,)),
        (),
        boundary=boundary,
        dem_path=None,
        settings=settings,
    )
    assert len(result[1]) == 1
    assert result[1].geometry.iloc[0].geom_type == "LineString"
    assert result[1].geometry.iloc[0].length == pytest.approx(
        LineString(zip(x, y, strict=True)).length
    )
    np.testing.assert_allclose(result[0].mag_nt, frame.Mag)
    assert result[1].spacing_from_previous_m.isna().all()
    assert result[-1]["survey_axis_deg"] is None


def _terrain(path, elevation):
    import rasterio
    from rasterio.transform import from_origin

    values = np.asarray(elevation, dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=values.shape[0],
        width=values.shape[1],
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        # Cell edges fall halfway between the test readings, never on one.
        transform=from_origin(449895, 5100205, 10, 10),
        nodata=-9999,
    ) as dataset:
        dataset.write(values, 1)
    return path


def test_readings_near_the_terrain_are_dropped_and_end_the_acquisition_path(tmp_path):
    frame = pd.concat([_frame(), _frame().iloc[:2]], ignore_index=True)
    frame["timestamp"] = pd.date_range("2025-10-01T01:00:00Z", periods=10, freq="s")
    # On the ground, climbing through 20 m, surveying, landed for a battery change, surveying.
    frame["Altitude"] = [1881, 1900, 1950, 1950, 1882, 1882, 1882, 1950, 1950, 1950]
    dem = _terrain(tmp_path / "terrain.tif", np.full((40, 40), 1880.0))
    settings = CampaignSettings(
        target_epsg=32646,
        survey_selection="all_valid",
        minimum_terrain_clearance_m=20,
        vertical_reference_validated=True,
    )

    selected, paths, records = select_measurements({"flight": frame}, settings, dem_path=dem)

    assert records[0]["below_minimum_terrain_clearance"] == 4
    assert selected["flight"].Altitude.tolist() == [1900, 1950, 1950, 1950, 1950, 1950]
    assert paths.duration_s.tolist() == [2.0, 2.0]
    _, _, records = select_measurements({"flight": frame}, settings)
    assert records[0]["below_minimum_terrain_clearance"] == 0
    kept = CampaignSettings(
        target_epsg=32646, survey_selection="all_valid", minimum_terrain_clearance_m=0
    )
    selected, _, _ = select_measurements({"flight": frame}, kept, dem_path=dem)
    assert len(selected["flight"]) == len(frame)


@pytest.mark.parametrize("height", [-1.0, float("nan"), float("inf")])
def test_minimum_terrain_clearance_must_be_a_finite_height(height):
    with pytest.raises(MagneticCampaignError, match="terrain clearance"):
        CampaignSettings(target_epsg=32646, minimum_terrain_clearance_m=height)


def _point_survey(tmp_path, **columns):
    source = tmp_path / "input"
    source.mkdir()
    frame = _frame().iloc[:1].assign(**columns)
    frame = pd.concat([frame] * 200, ignore_index=True)
    x = 450000 + np.tile(np.arange(20) * 10.0, 10)
    y = 5100000 + np.repeat(np.arange(10) * 10.0, 20)
    lon, lat = Transformer.from_crs(32646, 4326, always_xy=True).transform(x, y)
    frame["Latitude"], frame["Longitude"] = lat, lon
    frame["Counter"] = np.arange(len(frame))
    frame["Date"] = "2025/10/01"
    frame["Time"] = pd.date_range("2025-10-01T01:00:00Z", periods=200, freq="s").strftime(
        "%H:%M:%S"
    )
    frame["Mag"] = 58000 + 40 * np.sin(np.arange(200) / 20)
    frame = gpd.GeoDataFrame(frame, geometry=gpd.points_from_xy(lon, lat), crs=4326)  # ty: ignore[no-matching-overload]
    frame.drop(columns="timestamp").to_file(source / "points.gpkg", layer="readings")
    frame.drop(columns="timestamp").to_file(source / "reexport.gpkg", layer="readings")
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame({"geometry": [box(449990, 5099990, 450200, 5100100)]}), crs=32646
    )
    return source, boundary


def _unified_campaign(tmp_path, source, boundary, dem_path, **settings):
    return process_campaign(
        source_root=source,
        output_dir=tmp_path / "out",
        cache_root=tmp_path / "cache",
        project_name="Test",
        data_prefix="Test",
        target_epsg=32646,
        boundary=boundary,
        dem_path=dem_path,
        run_id="unified-test",
        settings=CampaignSettings(
            target_epsg=32646,
            survey_selection="all_valid",
            inversion_mode="off",
            lolo_max_lines=2,
            **settings,
        ),
        link_external_context=False,
    )


def test_full_mapping_workflow_deduplicates_reexports_and_writes_real_grids(tmp_path):
    source, boundary = _point_survey(tmp_path)
    result = _unified_campaign(tmp_path, source, boundary, None)
    assert result.observation_count_10hz == 200
    manifest = json.loads(result.manifest.read_text())
    assert manifest["metrics"]["point_survey_duplicate_rows"] == 0
    assert manifest["metrics"]["point_survey_native_duplicates"] == 200
    assert not manifest["checks"]["geometry_valid"]
    assert manifest["metrics"]["production_lines"] == 0
    assert manifest["metrics"]["acquisition_paths"] > 0
    import rasterio

    for path in result.rasters:
        with rasterio.open(path) as ds:
            assert ds.read(1, masked=True).count() > 0
    assert any("reduced_to_pole" in p.name for p in result.rasters)
    assert len(gpd.read_file(result.geopackage, layer="magnetic_observations_10hz")) == 200


def test_recorded_measurement_uncertainty_bounds_the_delivered_uncertainty(tmp_path):
    """Processing may add error components to a reading but never makes it more precise."""

    source, boundary = _point_survey(tmp_path, uncertainty_nt=17.0, HeightOverEllipsoid=-21.0)
    result = _unified_campaign(tmp_path, source, boundary, None)
    readings = gpd.read_file(result.geopackage, layer="magnetic_observations_10hz")
    assert len(readings) == 200
    assert readings.measurement_uncertainty_nt.eq(17.0).all()
    assert (readings.uncertainty_nt >= 17.0).all()
    np.testing.assert_allclose(readings.igrf_ellipsoidal_height_m, readings.gps_altitude_m - 21.0)
    manifest = json.loads(result.manifest.read_text())
    assert manifest["metrics"]["measurement_uncertainty_recorded_observations"] == 200


def test_full_mapping_workflow_drops_readings_below_the_terrain_clearance(tmp_path):
    source, boundary = _point_survey(tmp_path)
    terrain = np.full((40, 40), 1800.0)
    # The eastern five columns of readings pass 10 m above this ridge.
    terrain[:, 25:30] = 1890.0
    dem = _terrain(tmp_path / "terrain.tif", terrain)
    result = _unified_campaign(
        tmp_path,
        source,
        boundary,
        dem,
        minimum_terrain_clearance_m=20,
        vertical_reference_validated=True,
    )
    manifest = json.loads(result.manifest.read_text())
    assert manifest["metrics"]["below_minimum_terrain_clearance_removed"] == 50
    assert result.observation_count_10hz == 150
    retained = gpd.read_file(result.geopackage, layer="magnetic_observations_10hz")
    assert retained.geometry.x.max() < 450145
    assert any("50 readings below 20 m terrain clearance" in gap for gap in manifest["data_gaps"])


def test_unknown_measurement_selection_fails_early():
    with pytest.raises(MagneticCampaignError, match="survey selection"):
        CampaignSettings(target_epsg=32646, survey_selection="typo")


def test_spatial_blocks_join_transitive_paths_at_threshold_and_keep_isolated_points():
    paths = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(
            {
                "source_stem": ["isolated", "last", "first", "middle"],
                "azimuth_deg": [0.0] * 4,
                "length_m": [0.0, 10.0, 10.0, 10.0],
                "start_utc": ["2025-10-01T01:00:00Z"] * 4,
                "geometry": [
                    Point(1000, 0),
                    LineString([(390, 0), (390, 10)]),
                    LineString([(0, 0), (0, 10)]),
                    LineString([(195, 0), (195, 10)]),
                ],
            }
        ),
        geometry="geometry",
        crs=32646,
    )
    result = qaqc._assign_spatial_blocks(paths, maximum_distance_m=195)
    assignments = result.set_index("source_stem").block_id.to_dict()
    assert assignments == {
        "first": "MAG-B01",
        "middle": "MAG-B01",
        "last": "MAG-B01",
        "isolated": "MAG-B02",
    }
    assert result.line_id.is_unique


def test_long_path_coverage_preserves_distance_support_and_has_no_chunk_seams():
    x = np.linspace(0, 2000, 4001)
    line = LineString(np.c_[x, np.zeros_like(x)])
    coverage = _buffer_survey_paths([line], 35)
    assert coverage.geom_type == "Polygon"
    assert not coverage.interiors
    assert coverage.bounds == pytest.approx((-35, -35, 2035, 35))
    assert coverage.area == pytest.approx(2000 * 70 + np.pi * 35**2, rel=1e-4)
    for x_value in (0, 255.5, 511, 766.5, 1022, 2000):
        assert coverage.covers(Point(x_value, 34.9))
        assert not coverage.covers(Point(x_value, 35.1))


def test_full_rate_export_streams_repeated_filenames_and_preserves_optional_fields(tmp_path):
    import pyarrow.parquet as parquet

    from mining_pipeline.products.magnetics import write_compact_100hz

    lon, lat = Transformer.from_crs(32646, 4326, always_xy=True).transform(450001, 5100001)
    exports, rows = [], []
    for day, count in ((1, 20004), (2, 3)):
        dates = pd.date_range(f"2025-10-0{day}T00:00:00Z", periods=count, freq="10ms")
        frame = pd.DataFrame(
            {
                "Date": dates.strftime("%Y/%m/%d"),
                "Time": dates.strftime("%H:%M:%S.%f"),
                "Latitude": str(lat),
                "Longitude": str(lon),
                "MagValid": "1",
                "Mag": "58000.125",
            }
        )
        if day == 1:
            frame.loc[1, "MagValid"] = "0"
            frame.loc[2, "Latitude"] = ""
            frame.loc[3, "Longitude"] = "0"
        else:
            frame["Auxiliary"] = [1.1, 2.2, 3.3]
        source = tmp_path / f"day{day}" / "flight.magdata"
        source.parent.mkdir()
        cache = source.with_suffix(".parquet")
        frame.to_parquet(cache, index=False)
        exports.append(SimpleNamespace(source=source, parquet_100hz=cache))
        row = {
            "source_stem": f"day{day}/flight",
            "start_utc": dates[0],
            "end_utc": dates[-1],
        }
        rows.extend([row, row.copy()])
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame({"geometry": [box(449990, 5099990, 450100, 5100100)]}), crs=32646
    )
    output = write_compact_100hz(tmp_path, "Test", exports, pd.DataFrame(rows), boundary, 32646)
    assert output is not None
    result = gpd.read_parquet(output)
    assert result.source_file.value_counts().to_dict() == {
        "day1/flight.magdata": 20001,
        "day2/flight.magdata": 3,
    }
    assert result.crs.to_epsg() == 32646
    assert np.allclose(result.geometry.x, 450001)
    assert np.allclose(result.geometry.y, 5100001)
    assert result.Mag.eq("58000.125").all()
    assert result.Auxiliary.dropna().tolist() == [1.1, 2.2, 3.3]
    assert result.timestamp_utc.dt.tz is not None
    metadata = json.loads(parquet.read_schema(output).metadata[b"geo"])
    assert "bbox" not in metadata["columns"]["geometry"]
