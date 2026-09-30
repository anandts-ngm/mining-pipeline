"""Physical values, CRS declarations and support survive raster handoffs."""

import json

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform
from shapely.geometry import Point, Polygon, box

from mining_pipeline.core.spatial import crs, raster_writers, vector_io
from mining_pipeline.core.terrain import dem, drone_survey, hydrology
from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain


def _scaled(path, *, x=500000, offset=1000, scale=0.1, mask=True, count=2):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=12,
        height=12,
        count=count,
        dtype="int16",
        crs="EPSG:32649",
        transform=from_origin(x, 5100000, 10, 10),
    ) as dst:
        for band in dst.indexes:
            dst.write(np.tile(np.arange(12, dtype="int16"), (12, 1)) * band, band)
            dst.set_band_description(band, f"elevation {band}")
            dst.set_band_unit(band, "m")
            dst.update_tags(band, source_band=str(band))
            dst.update_tags(band, ns="CALIBRATION", certificate=f"band-{band}")
        dst.scales = tuple(scale * band for band in dst.indexes)
        dst.offsets = tuple(offset + band for band in dst.indexes)
        dst.update_tags(vertical_datum="EGM96", source_hash="fixture-source")
        dst.update_tags(ns="PROVENANCE", observation="measured elevation")
        if mask:
            valid = np.ones((12, 12), dtype="uint8") * 255
            valid[4:6, 4:6] = 0
            dst.write_mask(valid)
    return path


def _assert_metadata(path, bands=(1, 2)):
    with rasterio.open(path) as ds:
        assert ds.scales == tuple(0.1 * b for b in bands)
        assert ds.offsets == tuple(1000 + b for b in bands)
        assert ds.units == tuple("m" for _ in bands)
        assert ds.descriptions == tuple(f"elevation {b}" for b in bands)
        assert ds.tags()["vertical_datum"] == "EGM96"
        assert ds.tags()["source_hash"] == "fixture-source"
        archive = json.loads(ds.tags().get(raster_writers.METADATA_TAG, "{}"))
        provenance = ds.tags(ns="PROVENANCE") or archive["0"]["PROVENANCE"]
        assert provenance["observation"] == "measured elevation"
        for i, original in enumerate(bands, 1):
            assert ds.tags(i)["source_band"] == str(original)
            calibration = ds.tags(i, ns="CALIBRATION") or archive[str(i)]["CALIBRATION"]
            assert calibration["certificate"] == f"band-{original}"


def test_declared_projected_coordinates_near_origin_are_unchanged():
    frame = gpd.GeoDataFrame({"geometry": [Point(100, 10)]}, crs=3857)  # ty: ignore[no-matching-overload]
    assert vector_io.source_epsg(frame) == 3857
    result = vector_io.to_target_crs(frame, 3857)
    assert result.geometry.iloc[0].equals(Point(100, 10))


def test_unknown_vector_crs_requires_explicit_source():
    frame = gpd.GeoDataFrame({"geometry": [Point(100, 10)]})
    with pytest.raises(ValueError, match="source CRS"):
        vector_io.to_target_crs(frame, 3857)
    result = vector_io.to_target_crs(frame, 3857, source_crs=3857)
    assert result.crs.to_epsg() == 3857
    assert result.geometry.iloc[0].equals(Point(100, 10))
    assert frame.crs is None


def test_explicit_crs_cannot_override_declared_crs():
    frame = gpd.GeoDataFrame({"geometry": [Point(100, 10)]}, crs=3857)  # ty: ignore[no-matching-overload]
    with pytest.raises(ValueError, match="conflict"):
        vector_io.to_target_crs(frame, 32649, source_crs=4326)


def test_geographic_transform_roundtrip():
    frame = gpd.GeoDataFrame({"geometry": [Point(111, 0)]}, crs=4326)  # ty: ignore[no-matching-overload]
    result = vector_io.to_target_crs(frame, 32649)
    assert result.geometry.iloc[0].x == pytest.approx(500000, abs=1e-7)
    assert result.geometry.iloc[0].y == pytest.approx(0, abs=1e-7)
    assert vector_io.to_target_crs(result, 4326).geometry.iloc[0].x == pytest.approx(111)


@pytest.mark.parametrize("operation", ["clip", "reproject", "cog", "subset", "plain"])
def test_raster_transforms_preserve_calibration_and_metadata(tmp_path, operation):
    source = _scaled(tmp_path / "source.tif")
    output = tmp_path / "output.tif"
    bands = (1, 2)
    if operation == "clip":
        raster_writers.clip_to_aoi_raster(source, output, box(500000, 5099880, 500120, 5100000))
    elif operation == "reproject":
        crs.reproject_raster(source, output, 32649, resampling="nearest")
    elif operation == "cog":
        raster_writers.write_cog(source, output, compress="DEFLATE")
    elif operation == "subset":
        output = source
        raster_writers.subset_cog_bands(output, [2, 1])
        bands = (2, 1)
    else:
        drone_survey.write_plain_copy(source, output)
    _assert_metadata(output, bands)
    with rasterio.open(output) as ds:
        for index in ds.indexes:
            band = ds.read(index, masked=True)
            assert band.mask[4:6, 4:6].all()
            assert not band.mask[0, 0]
            assert (
                band[0, 0] * ds.scales[index - 1] + ds.offsets[index - 1] == 1000 + bands[index - 1]
            )


def test_nodata_free_clip_preserves_valid_zero_and_masks_outside(tmp_path):
    source = _scaled(tmp_path / "source.tif", mask=False)
    triangle = Polygon([(500000, 5100000), (500120, 5100000), (500000, 5099880)])
    output = tmp_path / "triangle.tif"
    raster_writers.clip_to_aoi_raster(source, output, triangle)
    with rasterio.open(output) as ds:
        band = ds.read(1, masked=True)
        assert band.mask[-1, -1]
        assert not band.mask[0, 0]
        assert band[0, 0] == 0


def test_reproject_masks_uncovered_pixels_and_preserves_source_hole(tmp_path):
    source = _scaled(tmp_path / "source.tif")
    output = tmp_path / "rotated.tif"
    crs.reproject_raster(source, output, 3413, resampling="nearest")
    with rasterio.open(output) as ds:
        assert np.ma.getmaskarray(ds.read(1, masked=True)).any()
        x, y = transform("EPSG:32649", ds.crs, [500045], [5099955])
        row, col = ds.index(x[0], y[0])
        assert ds.read(1, masked=True).mask[row, col]
    _assert_metadata(output)


@pytest.mark.parametrize("cache_bytes", [0, 1024 * 1024])
def test_terrain_sampler_decodes_elevation_before_datum_offset(tmp_path, cache_bytes):
    source = _scaled(tmp_path / "source.tif")
    terrain = RasterTerrain(source, epsg=32649, fallback=np.nan, offset=26, cache_bytes=cache_bytes)
    values = terrain([500015, 500045], [5099995, 5099955])
    assert values[0] == pytest.approx(1027.1)
    assert np.isnan(values[1])


def test_dem_derivative_uses_physical_elevation(tmp_path):
    source = _scaled(tmp_path / "source.tif", mask=False, count=1)
    output = tmp_path / "slope.tif"
    dem.derive_terrain(source, {"slope": output})
    with rasterio.open(output) as ds:
        assert ds.read(1)[3, 3] == pytest.approx(np.degrees(np.arctan(0.01)), rel=1e-6)


def test_object_height_uses_physical_values_and_rejects_shifted_grid(tmp_path):
    surface = _scaled(tmp_path / "surface.tif", offset=1010, scale=0.2, count=1)
    terrain = _scaled(tmp_path / "terrain.tif", count=1)
    output = tmp_path / "height.tif"
    drone_survey.write_object_height(surface, terrain, output)
    with rasterio.open(output) as ds:
        assert ds.read(1)[0, 1] == pytest.approx(10.1)
        assert ds.units == ("m",)
        assert ds.scales == (1,)
    shifted = _scaled(tmp_path / "shifted.tif", x=500010, count=1)
    with pytest.raises(drone_survey.Phase05DataError, match="grid"):
        drone_survey.write_object_height(surface, shifted, tmp_path / "bad.tif")


def test_mosaic_preserves_calibration_masks_and_uncovered_gap(tmp_path):
    first = _scaled(tmp_path / "first.tif", count=1)
    second = _scaled(tmp_path / "second.tif", x=500150, count=1)
    sources = tuple(drone_survey.inspect_raster(path, tmp_path) for path in (first, second))
    output = tmp_path / "mosaic.tif"
    drone_survey.build_mosaic(sources, output, target_epsg=32649)
    _assert_metadata(output, (1,))
    with rasterio.open(output) as ds:
        band = ds.read(1, masked=True)
        assert band.mask[:, 12:15].all()
        assert band.mask[4:6, 4:6].all()
        assert not band.mask[0, 0]
        assert band[0, 0] == 0


def test_mosaic_rejects_incompatible_calibration(tmp_path):
    first = _scaled(tmp_path / "first.tif", count=1)
    second = _scaled(tmp_path / "second.tif", x=500150, scale=0.2, count=1)
    sources = tuple(drone_survey.inspect_raster(path, tmp_path) for path in (first, second))
    with pytest.raises(ValueError, match="calibration"):
        drone_survey.build_mosaic(sources, tmp_path / "mosaic.tif", target_epsg=32649)


def test_reproject_retains_compound_vertical_crs_without_changing_heights(tmp_path):
    from pyproj import CRS
    from pyproj.crs import CompoundCRS

    source = _scaled(tmp_path / "compound.tif", count=1, mask=False)
    with rasterio.open(source, "r+") as ds:
        ds.crs = CompoundCRS("UTM with EGM96 height", [CRS(32649), CRS(5773)]).to_wkt()
    output = tmp_path / "warped.tif"
    crs.reproject_raster(source, output, 32648, resampling="nearest")
    with rasterio.open(output) as ds:
        result_crs = CRS(ds.crs)
        assert result_crs.is_compound
        assert result_crs.sub_crs_list[0].to_epsg() == 32648
        assert result_crs.sub_crs_list[1].to_epsg() == 5773
        valid = ds.read(1, masked=True).compressed()
        assert np.isin(valid, np.arange(12)).all()


def test_explicit_mask_overrides_nodata_value_during_reproject(tmp_path):
    source = _scaled(tmp_path / "source.tif", count=1)
    with rasterio.open(source, "r+") as ds:
        ds.nodata = 0
    output = tmp_path / "warped.tif"
    crs.reproject_raster(source, output, 32649, resampling="nearest")
    with rasterio.open(output) as ds:
        band = ds.read(1, masked=True)
        assert not band.mask[0, 0]
        assert band[0, 0] == 0
        assert band.mask[4, 4]


def test_mosaic_does_not_attribute_second_source_to_first_hash(tmp_path):
    first = _scaled(tmp_path / "first.tif", count=1)
    second = _scaled(tmp_path / "second.tif", x=500150, count=1)
    with rasterio.open(second, "r+") as ds:
        ds.update_tags(source_hash="second-source")
    sources = tuple(drone_survey.inspect_raster(path, tmp_path) for path in (first, second))
    output = tmp_path / "mosaic.tif"
    drone_survey.build_mosaic(sources, output, target_epsg=32649)
    with rasterio.open(output) as ds:
        assert "source_hash" not in ds.tags()
        lineage = json.loads(ds.tags()["mosaic_sources"])
        assert [item["metadata"]["0"][""]["source_hash"] for item in lineage] == [
            "fixture-source",
            "second-source",
        ]


def test_cog_archive_is_restored_by_subsequent_clip(tmp_path):
    source = _scaled(tmp_path / "source.tif")
    cog = raster_writers.write_cog(source, tmp_path / "cog.tif", compress="DEFLATE")
    output = tmp_path / "clipped.tif"
    raster_writers.clip_to_aoi_raster(cog, output, box(500000, 5099880, 500120, 5100000))
    with rasterio.open(output) as ds:
        assert ds.tags(1, ns="CALIBRATION")["certificate"] == "band-1"
        assert ds.tags(ns="PROVENANCE")["observation"] == "measured elevation"


def test_hydrology_executable_receives_calibrated_elevations(tmp_path):
    source = _scaled(tmp_path / "source.tif", count=1)
    seen = []

    class WhiteboxProbe:
        def fill_depressions(self, source_path, _destination):
            with rasterio.open(source_path) as ds:
                seen.append(float(ds.read(1)[0, 1]))
                assert ds.scales == (1,)
                assert ds.offsets == (0,)
            return 1

    with pytest.raises(hydrology.HydrologyError, match="FillDepressions failed"):
        hydrology.build_hydrology(source, tmp_path / "hydrology", wbt=WhiteboxProbe())
    assert seen == pytest.approx([1001.1])


def test_derived_terrain_records_input_calibration_and_vertical_datum(tmp_path):
    source = _scaled(tmp_path / "source.tif", mask=False, count=1)
    output = tmp_path / "slope.tif"
    dem.derive_terrain(source, {"slope": output})
    with rasterio.open(output) as ds:
        lineage = json.loads(ds.tags()["source_raster_contract"])
        assert lineage["scales"] == [0.1]
        assert lineage["offsets"] == [1001]
        assert lineage["metadata"]["0"][""]["vertical_datum"] == "EGM96"
        assert ds.units == ("degree",)
        assert ds.scales == (1,)


def test_declared_feet_converted_before_metre_terrain_offset(tmp_path):
    source = _scaled(tmp_path / "feet.tif", count=1, mask=False)
    with rasterio.open(source, "r+") as ds:
        ds.set_band_unit(1, "ft")
    terrain = RasterTerrain(source, epsg=32649, fallback=np.nan, offset=26)
    assert terrain([500015], [5099995])[0] == pytest.approx(1001.1 * 0.3048 + 26)


@pytest.mark.parametrize("raises", [False, True])
def test_hydrology_keeps_bounded_failure_diagnostics_and_restores_sdk(tmp_path, raises):
    source = _scaled(tmp_path / "source.tif", count=1)

    class FailingSdk:
        verbose = False
        default_callback = print

        def fill_depressions(self, _source, _destination):
            if self.verbose:
                for number in range(100):
                    self.default_callback(f"child failure {number}")
            if raises:
                raise RuntimeError("SDK execution error")
            return 0

    sdk = FailingSdk()
    with pytest.raises(hydrology.HydrologyError, match="child failure 99") as caught:
        hydrology.build_hydrology(source, tmp_path / "hydrology", wbt=sdk)
    assert "child failure 0\n" not in str(caught.value)
    assert sdk.verbose is False
    assert sdk.default_callback is print


def test_mosaic_retains_later_explicitly_valid_nodata_code(tmp_path):
    first = _scaled(tmp_path / "first.tif", mask=False, count=1)
    second = _scaled(tmp_path / "second.tif", x=500150, count=1)
    with rasterio.open(first, "r+") as ds:
        ds.nodata = 0
    sources = tuple(drone_survey.inspect_raster(path, tmp_path) for path in (first, second))
    output = tmp_path / "mosaic.tif"
    drone_survey.build_mosaic(sources, output, target_epsg=32649)
    with rasterio.open(output) as ds:
        band = ds.read(1, masked=True)
        assert band.mask[0, 0]
        assert not band.mask[0, 15]
        assert band[0, 15] == 0


def test_mosaic_preserves_valid_values_when_sources_use_different_nodata(tmp_path):
    first = _scaled(tmp_path / "first.tif", mask=False, count=1)
    second = _scaled(tmp_path / "second.tif", x=500150, mask=False, count=1)
    with rasterio.open(first, "r+") as ds:
        ds.nodata = 0
    with rasterio.open(second, "r+") as ds:
        ds.nodata = -9999
    sources = tuple(drone_survey.inspect_raster(path, tmp_path) for path in (first, second))
    output = tmp_path / "mosaic.tif"
    drone_survey.build_mosaic(sources, output, target_epsg=32649)
    with rasterio.open(output) as ds:
        band = ds.read(1, masked=True)
        assert band.mask[0, 0]
        assert not band.mask[0, 15]
        assert band[0, 15] == 0


@pytest.mark.parametrize("operation", ["clip", "reproject"])
def test_changed_raster_grid_archives_pixel_geolocation_and_statistics(tmp_path, operation):
    source = _scaled(tmp_path / "source.tif", count=1)
    with rasterio.open(source, "r+") as ds:
        ds.update_tags(ns="GEOLOCATION", X_DATASET="original_x.tif", Y_DATASET="original_y.tif")
        ds.update_tags(1, STATISTICS_MINIMUM="0", STATISTICS_MAXIMUM="11")
    output = tmp_path / "output.tif"
    if operation == "clip":
        raster_writers.clip_to_aoi_raster(source, output, box(500020, 5099900, 500100, 5099980))
    else:
        crs.reproject_raster(source, output, 32648)
    with rasterio.open(output) as ds:
        assert not ds.tags(ns="GEOLOCATION")
        assert "STATISTICS_MAXIMUM" not in ds.tags(1)
        provenance = json.loads(ds.tags()["source_raster_contract"])
        assert provenance["metadata"]["0"]["GEOLOCATION"]["X_DATASET"] == "original_x.tif"
