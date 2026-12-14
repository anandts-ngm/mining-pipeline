from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
import rasterio
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import sentinel
from tests.helpers.rasters import is_cog
from tests.helpers.sentinel import _safe_zip


def test_safe_archive_requires_every_band(tmp_path: Path) -> None:
    archive = _safe_zip(tmp_path, omit="B12")
    with pytest.raises(sentinel.SentinelProcessingError, match="B12"):
        sentinel.inspect_safe_archive(archive)


def test_safe_archive_produces_complete_cog_set_and_record(tmp_path: Path) -> None:
    archive = _safe_zip(tmp_path)
    source = sentinel.inspect_safe_archive(archive)
    assert source.quantification_value == 10000
    assert source.additive_offsets["B08"] == -1000
    assert set(source.band_members) == set(sentinel.REQUIRED_BANDS)

    aoi = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["AOI"]},
        geometry=[box(300000, 5099880, 300120, 5100000)],
        crs="EPSG:32647",
    )
    outputs = {key: tmp_path / "out" / f"{key}.tif" for key in sentinel.PRODUCT_KEYS}
    record_path = tmp_path / "out" / "sentinel-record.json"
    result = sentinel.process_safe_archive(
        archive,
        aoi,
        outputs,
        record_path,
        source_run_id="source-run",
        processing_run_id="processing-run",
        target_epsg=32647,
    )

    assert result.record.valid_pixel_count == 144
    assert len(result.outputs) == len(sentinel.PRODUCT_KEYS)
    assert (
        sentinel.SentinelProcessingRecord.model_validate_json(
            record_path.read_text(encoding="utf-8")
        )
        == result.record
    )
    for path in result.outputs:
        assert is_cog(path)

    with rasterio.open(outputs["NDVI"]) as dataset:
        ndvi = dataset.read(1)
        assert ndvi[0, 0] == pytest.approx(0.5)
        assert dataset.crs.to_epsg() == 32647
        assert dataset.nodata == -9999.0
    with rasterio.open(outputs["NaturalRGB"]) as dataset:
        assert dataset.count == 3
        assert dataset.descriptions == ("Red B04", "Green B03", "Blue B02")
        assert tuple(item.name for item in dataset.colorinterp) == ("red", "green", "blue")
    with rasterio.open(outputs["CloudShadowMask"]) as dataset:
        mask = dataset.read(1)
        assert mask[3, 3] == 1
        assert dataset.nodata == 255


def test_a_scene_with_no_usable_ground_gives_context_but_no_geological_products(tmp_path: Path):
    from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

    archive = _safe_zip(tmp_path, vegetated=True)
    aoi = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["AOI"]}, geometry=[box(300000, 5099880, 300120, 5100000)], crs="EPSG:32647"
    )

    def run(products, name):
        outputs = {key: tmp_path / name / f"{key}.tif" for key in products}
        return sentinel.process_safe_archive(
            archive,
            aoi,
            outputs,
            tmp_path / name / "record.json",
            source_run_id="source-run",
            processing_run_id="processing-run",
            target_epsg=32647,
            products=products,
        )

    # Every pixel is clear vegetation: the natural colour is an observation, but every
    # geological product would be empty.
    assert run(("NaturalRGB",), "context").outputs
    with pytest.raises(NoUsableData, match="no usable pixel"):
        run(("NaturalRGB", "IronOxideIndex_B04B02"), "geology")


def test_the_record_gives_the_extent_sampled_and_no_buffer_that_was_not_applied(tmp_path: Path):
    """SAT-17: process_safe_archive recorded a 1,000 m clip buffer by default, and a scene's
    clip_buffer_m was recorded, but neither moved a pixel: the grid is drawn over the polygon
    as supplied. The record now gives the polygon's extent in the target CRS, which the
    delivered grid covers, and a declared buffer is refused rather than recorded."""

    from mining_pipeline.core.remote_sensing import processing

    archive = _safe_zip(tmp_path)

    def run(extra: float, name: str):
        aoi = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": ["AOI"]},
            geometry=[box(300040 - extra, 5099920 - extra, 300080 + extra, 5099960 + extra)],
            crs="EPSG:32647",
        )
        output = tmp_path / name / "NDVI.tif"
        result = sentinel.process_safe_archive(
            archive,
            aoi,
            {"NDVI": output},
            tmp_path / name / "record.json",
            source_run_id="source-run",
            processing_run_id="processing-run",
            target_epsg=32647,
            products=["NDVI"],
        )
        with rasterio.open(output) as dataset:
            return result.record, tuple(dataset.bounds)

    record, bounds = run(0, "interior")
    assert "clip_buffer_m" not in record.model_dump()
    assert record.analysis_extent["bounds"] == [300040.0, 5099920.0, 300080.0, 5099960.0]
    assert record.analysis_extent["area_m2"] == pytest.approx(1600.0)
    assert bounds == (300040.0, 5099920.0, 300080.0, 5099960.0)
    widened, widened_bounds = run(20, "widened")
    assert widened.analysis_extent["bounds"] == [300020.0, 5099900.0, 300100.0, 5099980.0]
    assert widened_bounds == (300020.0, 5099900.0, 300100.0, 5099980.0)
    with pytest.raises(ValueError, match="buffer the boundary"):
        processing._optical(
            {"sensor": "SENTINEL2", "source": str(archive), "clip_buffer_m": 20},
            {"boundary": "aoi.gpkg", "epsg": 32647},
            tmp_path / "declared",
            tmp_path,
            aoi=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                geometry=[box(300040, 5099920, 300080, 5099960)], crs=32647
            ),
        )


def test_a_screened_index_names_every_band_whose_support_shaped_its_footprint(tmp_path: Path):
    """SAT-11: a geological index is masked where any band read for the scene lacks clear,
    resampled support, including bands its formula does not use, so another product's
    selection can change its footprint. Its tags and contract now name those bands beside its
    formula's own."""

    import json

    archive = _safe_zip(tmp_path)
    aoi = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["AOI"]}, geometry=[box(300000, 5099880, 300120, 5100000)], crs="EPSG:32647"
    )

    def masked_by(products, name):
        output = tmp_path / name
        result = sentinel.process_safe_archive(
            archive,
            aoi,
            {product: output / f"{product}.tif" for product in products},
            output / "record.json",
            source_run_id="source-run",
            processing_run_id=name,
            target_epsg=32647,
            products=products,
        )
        with rasterio.open(output / "IronOxideIndex_B04B02.tif") as dataset:
            tagged = json.loads(dataset.tags()["support_mask_bands"])
        (item,) = [o for o in result.record.outputs if o.product == "IronOxideIndex_B04B02"]
        recorded = json.loads(item.scientific_contract.provenance.parameters_json)
        assert recorded["support_mask_bands"] == tagged
        return tagged

    alone = masked_by(["IronOxideIndex_B04B02"], "alone")
    beside = masked_by(["IronOxideIndex_B04B02", "ClaySWIRIndex_B11B12"], "beside")
    assert {"B02", "B04"} <= set(alone) <= set(beside)
    assert {"B11", "B12"} <= set(beside)
