"""Metadata-declared satellite assets survive the actual archive/processing boundary."""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.config import InputRecord
from mining_pipeline.core.remote_sensing import landsat
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from tests.helpers.rasters import write_raster as _write_test_raster


def _local_scene(project):
    config, _, _ = project
    source = config.raw_root / "received" / "landsat"
    source.mkdir(parents=True)
    product = "LC08_L2SP_131027_20260101_20260105_02_T1"
    contents = {
        "LANDSAT_PRODUCT_ID": product,
        "PROCESSING_LEVEL": "L2SP",
        "COLLECTION_NUMBER": "02",
    }
    assets = {
        "SR_B4": ("FILE_NAME_BAND_4", [[18639, 18639], [18639, 18639]], "uint16", 0),
        "SR_B5": ("FILE_NAME_BAND_5", [[20000, 20000], [20000, 20000]], "uint16", 0),
        "QA_PIXEL": (
            "FILE_NAME_QUALITY_L1_PIXEL",
            [[21824, 8], [21824, 21824]],
            "uint16",
            None,
        ),
        "QA_RADSAT": (
            "FILE_NAME_QUALITY_L1_RADIOMETRIC_SATURATION",
            [[0, 0], [0, 0]],
            "uint16",
            None,
        ),
        "ST_B10": (
            "FILE_NAME_BAND_ST_B10",
            [[44947, 44947], [44947, 44947]],
            "uint16",
            0,
        ),
        "ST_QA": (
            "FILE_NAME_QUALITY_L2_SURFACE_TEMPERATURE",
            [[220, 220], [220, 220]],
            "int16",
            -9999,
        ),
    }
    for band, (key, values, dtype, nodata) in assets.items():
        filename = f"{product}_{band}.TIF"
        contents[key] = filename
        _write_test_raster(
            source / filename,
            width=2,
            height=2,
            count=1,
            dtype=dtype,
            crs=32649,
            transform=from_origin(600000, 5100000, 30, 30),
            nodata=nodata,
            values=np.asarray(values, dtype=dtype),
            indexes=1,
        )
    browse = f"{product}_thumb.jpg"
    contents["FILE_NAME_BROWSE"] = browse
    (source / browse).write_bytes(b"provider browse transport asset; not a science band")
    metadata = {
        "LANDSAT_METADATA_FILE": {
            "PRODUCT_CONTENTS": contents,
            "IMAGE_ATTRIBUTES": {
                "SPACECRAFT_ID": "LANDSAT_8",
                "SENSOR_ID": "OLI_TIRS",
                "DATE_ACQUIRED": "2026-01-01",
                "SCENE_CENTER_TIME": "03:10:00.0000000Z",
            },
            "LEVEL2_SURFACE_REFLECTANCE_PARAMETERS": {
                "REFLECTANCE_MULT_BAND_4": 0.0000275,
                "REFLECTANCE_ADD_BAND_4": -0.2,
                "REFLECTANCE_MULT_BAND_5": 0.0000275,
                "REFLECTANCE_ADD_BAND_5": -0.2,
            },
            "LEVEL2_SURFACE_TEMPERATURE_PARAMETERS": {
                "TEMPERATURE_MULT_BAND_ST_B10": 0.00341802,
                "TEMPERATURE_ADD_BAND_ST_B10": 149,
            },
        }
    }
    path = source / f"{product}_MTL.json"
    path.write_text(json.dumps(metadata), encoding="utf-8")
    record = InputRecord(
        no=91,
        evidence_group="Landsat",
        filename=path.name,
        relative_path=path.relative_to(config.raw_root).as_posix(),
        file_type="metadata",
        primary_phase="02",
        processing_role="landsat-scene",
    )
    return RunContext(config=config, register=[record], run_id="satellite-handoff"), path, metadata


def _hashes(directory):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.iterdir()
        if path.is_file()
    }


def _external_mask(path, values):
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False), rasterio.open(path, "r+") as image:
        image.write_mask(np.asarray(values, dtype="uint8"))
    assert path.with_suffix(path.suffix + ".msk").is_file()


def test_mask_only_source_change_invalidates_scene_cache(project):
    ctx, metadata_path, metadata = _local_scene(project)
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    source_band = metadata_path.parent / contents["FILE_NAME_BAND_4"]
    _external_mask(source_band, [[255, 255], [255, 255]])
    original_tif_hash = hashlib.sha256(source_band.read_bytes()).hexdigest()
    output = ctx.phase_dir("02") / "isolated-mask-check"
    initial = landsat.normalize_scene(metadata_path, output)
    _external_mask(source_band, [[255, 255], [255, 0]])
    assert hashlib.sha256(source_band.read_bytes()).hexdigest() == original_tif_hash
    changed = landsat.normalize_scene(metadata_path, output)
    assert not changed.cache_reused
    assert initial.manifest["fingerprint"] != changed.manifest["fingerprint"]
    with rasterio.open(
        changed.directory / changed.manifest["products"]["SR_B4"]["file"]
    ) as product:
        assert product.read_masks(1)[1, 1] == 0


@pytest.mark.parametrize("filename", ["../outside.TIF", "C:\\outside.TIF", "OTHER_SR_B4.TIF"])
def test_metadata_asset_escape_or_cross_scene_identity_is_rejected_before_copy(project, filename):
    ctx, metadata_path, metadata = _local_scene(project)
    contents = metadata["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"]
    contents["FILE_NAME_BAND_4"] = filename
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    original = _hashes(metadata_path.parent)
    with pytest.raises(ValueError):
        Phase00Archive().run(ctx)
    assert _hashes(metadata_path.parent) == original
    working = ctx.phase_dir("00") / ctx.register[0].evidence_group
    assert not working.exists() or not any(working.iterdir())
