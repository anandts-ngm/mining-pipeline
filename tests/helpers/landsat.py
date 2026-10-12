"""Shared synthetic fixtures for landsat tests."""

from __future__ import annotations

import json

import numpy as np
from rasterio.transform import from_origin

from tests.helpers.rasters import write_raster as _write_test_raster


def _tif(path, values, *, dtype="uint16", nodata=None, transform=None):
    values = np.asarray(values, dtype=dtype)
    _write_test_raster(
        path,
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype=dtype,
        crs="EPSG:32649",
        transform=transform or from_origin(600000, 5100000, 30, 30),
        nodata=nodata,
        values=values,
        indexes=1,
    )
    return path


def _scene(tmp_path, *, level="L2SP", spacecraft=8, cloud=False):
    source = tmp_path / "input"
    source.mkdir()
    scene_id = f"LC0{spacecraft}_{level}_131027_20260101_20260105_02_T1"
    contents = {"LANDSAT_PRODUCT_ID": scene_id, "PROCESSING_LEVEL": level, "COLLECTION_NUMBER": 2}
    assets = {
        "SR_B4": ("FILE_NAME_BAND_4", [[18639, 0], [1, 20000]], "uint16", 0),
        "SR_B5": ("FILE_NAME_BAND_5", [[20000, 21000], [22000, 23000]], "uint16", 0),
        "QA_PIXEL": (
            "FILE_NAME_QUALITY_L1_PIXEL",
            [[8 if cloud else 21824, 21824], [21824, 21824]],
            "uint16",
            None,
        ),
        "QA_RADSAT": ("FILE_NAME_QUALITY_L1_RADIOMETRIC_SATURATION", [[0, 0], [8, 0]], "uint16", 0),
        "SR_QA_AEROSOL": ("FILE_NAME_QUALITY_L2_AEROSOL", [[66, 66], [66, 194]], "uint8", None),
    }
    if level == "L2SP":
        assets.update(
            {
                "ST_B10": ("FILE_NAME_BAND_ST_B10", [[44947, 0], [44947, 44947]], "uint16", 0),
                "ST_QA": (
                    "FILE_NAME_QUALITY_L2_SURFACE_TEMPERATURE",
                    [[220, -9999], [0, 350]],
                    "int16",
                    -9999,
                ),
                "ST_TRAD": (
                    "FILE_NAME_THERMAL_RADIANCE",
                    [[12000, -9999], [0, 13000]],
                    "int16",
                    -9999,
                ),
            }
        )
    for band, (key, values, dtype, nodata) in assets.items():
        filename = f"{scene_id}_{band}.TIF"
        contents[key] = filename
        _tif(source / filename, values, dtype=dtype, nodata=nodata)
    metadata = {
        "LANDSAT_METADATA_FILE": {
            "PRODUCT_CONTENTS": contents,
            "IMAGE_ATTRIBUTES": {
                "SPACECRAFT_ID": f"LANDSAT_{spacecraft}",
                "SENSOR_ID": "OLI_TIRS",
                "DATE_ACQUIRED": "2026-01-01",
                "SCENE_CENTER_TIME": "03:10:00.0000000Z",
            },
            "PROJECTION_ATTRIBUTES": {
                "MAP_PROJECTION": "UTM",
                "DATUM": "WGS84",
                "UTM_ZONE": 49,
                "GRID_CELL_SIZE_REFLECTIVE": 30,
                "GRID_CELL_SIZE_THERMAL": 30,
                "REFLECTIVE_LINES": 2,
                "REFLECTIVE_SAMPLES": 2,
                "THERMAL_LINES": 2,
                "THERMAL_SAMPLES": 2,
            },
            "LEVEL2_SURFACE_REFLECTANCE_PARAMETERS": {
                "REFLECTANCE_MULT_BAND_4": 0.0000275,
                "REFLECTANCE_ADD_BAND_4": -0.2,
                "REFLECTANCE_MULT_BAND_5": 0.0000275,
                "REFLECTANCE_ADD_BAND_5": -0.2,
            },
            "LEVEL2_SURFACE_TEMPERATURE_PARAMETERS": {
                "TEMPERATURE_MULT_BAND_ST_B10": 0.00341802,
                "TEMPERATURE_ADD_BAND_ST_B10": 149.0,
            },
        }
    }
    path = source / f"{scene_id}_MTL.json"
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return path, metadata
