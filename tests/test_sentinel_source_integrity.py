from __future__ import annotations

import hashlib
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import sentinel


def _scene(tmp_path, *, offsets=True):
    archive = tmp_path / "scene.SAFE.zip"
    offset_xml = (
        "".join(
            f'<BOA_ADD_OFFSET band_id="{band_id}">-1000</BOA_ADD_OFFSET>' for band_id in range(13)
        )
        if offsets
        else ""
    )
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "SCENE.SAFE/MTD_MSIL2A.xml",
            f"<Level2A_User_Product><BOA_QUANTIFICATION_VALUE>10000</BOA_QUANTIFICATION_VALUE>"
            f"<PROCESSING_BASELINE>05.11</PROCESSING_BASELINE>"
            f"<PRODUCT_START_TIME>2026-07-04T03:00:00Z</PRODUCT_START_TIME>"
            f"<SPACECRAFT_NAME>Sentinel-2C</SPACECRAFT_NAME>"
            f"<PRODUCT_URI>EXPLICIT_SOURCE_PRODUCT.SAFE</PRODUCT_URI>"
            f"{offset_xml}</Level2A_User_Product>",
        )
        for band in sentinel.REQUIRED_BANDS:
            resolution = 10 if band in {"B02", "B03", "B04", "B08"} else 20
            size = 80 // resolution
            values = np.full(
                (size, size),
                5 if band == "SCL" else 3000,
                dtype="uint8" if band == "SCL" else "uint16",
            )
            path = tmp_path / f"{band}.tif"
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                count=1,
                height=size,
                width=size,
                dtype=values.dtype,
                crs=32649,
                transform=from_origin(600000, 5100000, resolution, resolution),
                nodata=0,
            ) as dataset:
                dataset.write(values, 1)
            bundle.write(
                path, f"SCENE.SAFE/GRANULE/G/IMG_DATA/R{resolution}m/SCENE_{band}_{resolution}m.tif"
            )
    aoi = gpd.GeoDataFrame(geometry=[box(600000, 5099920, 600080, 5100000)], crs=32649)  # ty: ignore[no-matching-overload]
    outputs = {key: tmp_path / "out" / f"{key}.tif" for key in sentinel.PRODUCT_KEYS}
    return archive, aoi, outputs, tmp_path / "out" / "processing.json"


def _process(archive, aoi, outputs, record, **kwargs):
    return sentinel.process_safe_archive(
        archive,
        aoi,
        outputs,
        record,
        source_run_id="acquisition",
        processing_run_id="processing",
        target_epsg=32649,
        **kwargs,
    )


@pytest.mark.parametrize("alias", ["product", "record"])
def test_processing_cannot_overwrite_source_archive(tmp_path, alias):
    archive, aoi, outputs, record = _scene(tmp_path)
    before = archive.read_bytes()
    if alias == "product":
        outputs["NaturalRGB"] = archive
    else:
        record = archive
    with pytest.raises(sentinel.SentinelProcessingError, match="source|distinct"):
        _process(archive, aoi, outputs, record)
    assert archive.read_bytes() == before
    assert not (tmp_path / "out").exists()


def test_processing_rejects_archive_changed_after_reading(tmp_path, monkeypatch):
    archive, aoi, outputs, record = _scene(tmp_path)
    original = sentinel._read_aligned

    def replace_after_read(*args, **kwargs):
        result = original(*args, **kwargs)
        with ZipFile(archive, "a") as bundle:
            bundle.writestr("changed.txt", "a different acquisition payload")
        return result

    monkeypatch.setattr(sentinel, "_read_aligned", replace_after_read)
    with pytest.raises(sentinel.SentinelProcessingError, match="changed"):
        _process(archive, aoi, outputs, record)
    assert not record.exists()
    assert not (tmp_path / "out").exists()


def test_current_processing_baseline_requires_recorded_band_offsets(tmp_path):
    archive, _, _, _ = _scene(tmp_path, offsets=False)
    with pytest.raises(sentinel.SentinelProcessingError, match="offset"):
        sentinel.inspect_safe_archive(archive)


def test_actual_processing_exports_acquisition_calibration_and_support(tmp_path):
    archive, aoi, outputs, record = _scene(tmp_path)
    expected_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
    result = _process(archive, aoi, outputs, record)
    with rasterio.open(outputs["ClaySWIRIndex_B11B12"]) as dataset:
        tags = dataset.tags()
        assert tags["source_archive_sha256"] == expected_hash
        assert tags["acquisition_time"] == "2026-07-04T03:00:00Z"
        assert tags["source_product_id"] == "EXPLICIT_SOURCE_PRODUCT.SAFE"
        assert tags["spacecraft_name"] == "Sentinel-2C"
        assert tags["native_sensor_resolution_m"] == "20"
        assert tags["delivered_resolution_m"] == "10"
        assert tags["quantity"] == "spectral_index"
        assert tags["source_reflectance_basis"] == "surface_reflectance"
        assert (
            tags["source_calibration_formula"] == "(DN + BOA_ADD_OFFSET) / BOA_QUANTIFICATION_VALUE"
        )
        assert dataset.scales == (1.0,)
        assert dataset.offsets == (0.0,)
        assert dataset.units == ("1",)
        assert dataset.read(1)[3, 3] == 1
    assert result.record.source_sha256 == expected_hash
    assert result.record.processing_baseline == "05.11"
    assert result.record.software_versions["rasterio"] == rasterio.__version__
    assert result.record.processing_code_sha256
