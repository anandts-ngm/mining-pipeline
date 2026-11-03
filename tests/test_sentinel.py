from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
import rasterio
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import sentinel
from mining_pipeline.core.spatial import raster_writers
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
        assert raster_writers.is_cog(path)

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
