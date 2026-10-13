import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing.aster_products import read_products
from mining_pipeline.core.remote_sensing.aster_spectral import spectral_indices
from tests.helpers.rasters import write_raster


def fixture(tmp_path):
    profile = {
        "driver": "GTiff",
        "count": 1,
        "width": 3,
        "height": 3,
        "dtype": "uint16",
        "crs": "EPSG:32649",
        "transform": from_origin(500000, 5100000, 15, 15),
        "nodata": 65535,
    }
    bands = {}
    for i, band in enumerate(("1", "2", "3N"), 1):
        path = tmp_path / f"B{band}.tif"
        values = np.full((3, 3), i * 1000, "uint16")
        values[0, 0] = 65535
        write_raster(
            path,
            values,
            crs=profile["crs"],
            transform=profile["transform"],
            nodata=profile["nodata"],
        )
        bands[band] = {
            "path": str(path),
            "scale": 0.0001,
            "offset": 0.01,
            "valid_range": [1, 10000],
        }
    product = {
        "product": "AST_07XT",
        "version": "004",
        "acquisition_date": "2002-09-27",
        "bands": bands,
    }
    return product, {"VNIR": profile}


def test_corrected_reflectance_uses_declared_scale_offset_and_fill(tmp_path):
    product, profiles = fixture(tmp_path)
    bands, records = read_products([product], profiles, acquisition_date="2002-09-27")
    assert bands["2"][1, 1] == pytest.approx(0.21)
    assert np.isnan(bands["2"][0, 0])
    assert {r["units"] for r in records} == {"surface reflectance"}
    assert all(len(r["source_sha256"]) == 64 for r in records)


def test_corrected_products_reject_guessed_scaling_and_mixed_scene(tmp_path):
    product, profiles = fixture(tmp_path)
    with pytest.raises(ValueError, match="matching acquisition"):
        read_products([product], profiles, acquisition_date="2005-08-05")
    del product["bands"]["1"]["scale"]
    with pytest.raises(ValueError, match="scale and offset"):
        read_products([product], profiles, acquisition_date="2002-09-27")


def test_invalid_swir_does_not_prevent_vnir_and_tir_indices():
    bands = {b: np.ones((3, 3)) for b in ("1", "2", "3N", "10", "11", "12", "13", "14")}
    result = spectral_indices(bands)
    assert set(result) == {
        "VNIR_Ferric_Proxy",
        "TIR_Quartz_Index",
        "TIR_Carbonate_Index",
        "TIR_Mafic_Index",
    }
    assert result["TIR_Quartz_Index"][0][1, 1] == 1
