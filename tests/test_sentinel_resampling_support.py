from __future__ import annotations

from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import sentinel
from tests.helpers.rasters import write_raster as _write_test_raster


def test_a_cloudy_20m_cell_masks_exactly_the_10m_cells_it_covers(tmp_path):
    archive = tmp_path / "scene.SAFE.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "SCENE.SAFE/MTD_MSIL2A.xml",
            "<Level2A_User_Product><BOA_QUANTIFICATION_VALUE>10000</BOA_QUANTIFICATION_VALUE></Level2A_User_Product>",
        )
        for band in sentinel.REQUIRED_BANDS:
            resolution = 10 if band in {"B02", "B03", "B04", "B08"} else 20
            size = 60 // resolution
            values = np.full(
                (size, size),
                5 if band == "SCL" else 2000,
                dtype="uint8" if band == "SCL" else "uint16",
            )
            if band == "SCL":
                values[:, 0] = 9
            elif band == "B11":
                values[:, 0] = 12000
            path = tmp_path / f"{band}.tif"
            _write_test_raster(
                path,
                count=1,
                height=size,
                width=size,
                dtype=values.dtype,
                crs=32649,
                transform=from_origin(600000, 5100000, resolution, resolution),
                nodata=0,
                values=values,
                indexes=1,
            )
            bundle.write(
                path, f"SCENE.SAFE/GRANULE/G/IMG_DATA/R{resolution}m/SCENE_{band}_{resolution}m.tif"
            )
    source = sentinel.inspect_safe_archive(archive)
    aoi = gpd.GeoDataFrame(geometry=[box(600000, 5099940, 600060, 5100000)], crs=32649)  # ty: ignore[no-matching-overload]
    arrays, _, inside = sentinel._read_aligned(source, aoi, target_epsg=32649, resolution_m=10)
    # The 20 m bands reach the 10 m grid by nearest neighbour: the cloudy 20 m column covers
    # the first two 10 m columns and no more, and no reflectance is blended across cells.
    assert arrays["SCL"][2].tolist() == [9, 9, 5, 5, 5, 5]
    products, _ = sentinel._build_products(arrays, inside)
    assert products["CloudShadowMask"][0][2, 1] == 1 and products["CloudShadowMask"][0][2, 2] == 0
    assert products["UsablePixelMask"][0][2, 1] == 0 and products["UsablePixelMask"][0][2, 2] == 1
    assert np.isnan(products["ClaySWIRIndex_B11B12"][0][2, 1])
    assert products["ClaySWIRIndex_B11B12"][0][2, 2] == 1


def test_coarsened_10m_spectra_cannot_bypass_20m_classification_support(tmp_path):
    archive = tmp_path / "coarsening.SAFE.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "SCENE.SAFE/MTD_MSIL2A.xml",
            "<Level2A_User_Product><BOA_QUANTIFICATION_VALUE>10000</BOA_QUANTIFICATION_VALUE>"
            "<PROCESSING_BASELINE>03.01</PROCESSING_BASELINE></Level2A_User_Product>",
        )
        for band in sentinel.REQUIRED_BANDS:
            resolution = 10 if band in {"B02", "B03", "B04", "B08"} else 20
            size = 80 // resolution
            values = np.full(
                (size, size),
                5 if band == "SCL" else 2000,
                dtype="uint8" if band == "SCL" else "uint16",
            )
            if band == "SCL":
                values[:, 0] = 9
            elif band == "B04":
                values[:, :2] = 12000
            path = tmp_path / f"{band}.tif"
            _write_test_raster(
                path,
                count=1,
                height=size,
                width=size,
                dtype=values.dtype,
                crs=32649,
                transform=from_origin(600000, 5100000, resolution, resolution),
                nodata=0,
                values=values,
                indexes=1,
            )
            bundle.write(
                path,
                f"SCENE.SAFE/GRANULE/G/IMG_DATA/R{resolution}m/SCENE_{band}_{resolution}m.tif",
            )
    aoi = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(600000, 5099920, 600080, 5100000)], crs=32649
    )
    outputs = {key: tmp_path / "out" / f"{key}.tif" for key in sentinel.PRODUCT_KEYS}
    sentinel.process_safe_archive(
        archive,
        aoi,
        outputs,
        tmp_path / "out" / "record.json",
        source_run_id="literal-source",
        processing_run_id="literal-processing",
        target_epsg=32649,
        target_resolution_m=20,
    )
    # Each 20 m cell holds the mean of the four 10 m cells it covers: the cloudy cell, whose
    # bright B04 lies within it, is masked; its clear neighbour keeps its own 10 m cells.
    with rasterio.open(outputs["CloudShadowMask"]) as cloud:
        assert cloud.read(1)[1, :2].tolist() == [1, 0]
    with rasterio.open(outputs["UsablePixelMask"]) as usable:
        assert usable.read(1)[1, :3].tolist() == [0, 1, 1]
    with rasterio.open(outputs["LithologyIndex_B11B12_B08B11_B04B03"]) as ratios:
        assert ratios.read(3, masked=True).mask[1, 0]
        assert ratios.read(3)[1, 1] == 1
