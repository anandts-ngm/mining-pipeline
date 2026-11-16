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
from mining_pipeline.core.remote_sensing.spectral_contract import require_spectral_processing
from tests.helpers.rasters import write_raster as _write_test_raster


def _scene(
    tmp_path,
    *,
    offsets=True,
    spectral_xml="",
    resolution_override=None,
    source_crs=32649,
    checkered=False,
):
    """A SAFE archive over an 80 m square; with ``checkered`` the red band alternates between
    3000 and 3400 from one 10 m pixel to the next."""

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
            f"{offset_xml}{spectral_xml}</Level2A_User_Product>",
        )
        for band in sentinel.REQUIRED_BANDS:
            resolution = resolution_override or (10 if band in {"B02", "B03", "B04", "B08"} else 20)
            size = 80 // resolution
            values = np.full(
                (size, size),
                5 if band == "SCL" else 3000,
                dtype="uint8" if band == "SCL" else "uint16",
            )
            if checkered and band == "B04":
                values += (400 * (np.indices(values.shape).sum(axis=0) % 2)).astype(values.dtype)
            path = tmp_path / f"{band}.tif"
            _write_test_raster(
                path,
                count=1,
                height=size,
                width=size,
                dtype=values.dtype,
                crs=source_crs,
                transform=from_origin(600000, 5100000, resolution, resolution),
                nodata=0,
                values=values,
                indexes=1,
            )
            filename = (
                f"SCENE_{band}.tif" if resolution_override else f"SCENE_{band}_{resolution}m.tif"
            )
            bundle.write(path, f"SCENE.SAFE/GRANULE/G/IMG_DATA/R{resolution}m/{filename}")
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
        assert tags["delivered_resolution_m"] == "20"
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


def test_public_safe_processing_binds_shared_scientific_meaning(tmp_path):
    archive, aoi, outputs, record_path = _scene(
        tmp_path,
        spectral_xml=(
            '<Spectral_Information bandId="11" physicalBand="B11"><Wavelength>'
            '<MIN unit="nm">1560</MIN><MAX unit="nm">1660</MAX>'
            "</Wavelength></Spectral_Information>"
        ),
    )
    result = _process(archive, aoi, outputs, record_path)
    product = next(item for item in result.record.outputs if item.product == "ClaySWIRIndex_B11B12")
    contract = product.scientific_contract
    declaration = require_spectral_processing(
        contract,
        output_quantities=("spectral_index",),
        regions=("VNIR", "SWIR"),
        input_quantities=("surface_reflectance",),
        screened=True,
    )
    assert contract.provenance.source_id == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert (
        contract.provenance.payloads[0].sha256
        == hashlib.sha256(outputs[product.product].read_bytes()).hexdigest()
    )
    assert contract.spatial.native_resolution == (20, 20)
    assert contract.provenance.parameters["delivered_resolution_m"] == 20
    assert contract.provenance.parameters["source_band_offsets"]["B11"] == -1000
    assert declaration.acquisition_time == "2026-07-04T03:00:00Z"
    assert declaration.processing_version == "05.11"
    bands = {band.band_id: band for band in declaration.bands}
    assert bands["B11"].wavelength_range_um == (1.56, 1.66)
    assert bands["B11"].region == "SWIR"
    assert bands["B02"].region == "VNIR"
    assert bands["B02"].wavelength_range_um is None
    assert bands["SCL"].role == "quality"
    assert bands["SCL"].region is None
    assert result.record.band_members["B11"] in bands["B11"].source_record_locator
    assert "row,column" in bands["B11"].source_record_locator
    stages = {stage.name: stage for stage in declaration.stages}
    assert stages["atmospheric_correction"].status == "provider_applied"
    assert stages["terrain_illumination_correction"].status == "unrecorded"
    assert stages["emissivity_retrieval"].status == "not_applicable"
    assert {asset.name for asset in contract.provenance.reader_code} >= {
        "spectral_contract.py",
        "scientific_contract.py",
    }
    with pytest.raises(ValueError, match="TIR|region"):
        require_spectral_processing(contract, regions=("TIR",))
    raw = next(item for item in result.record.outputs if item.product == "NaturalRGB")
    with pytest.raises(ValueError, match="quality|screen"):
        require_spectral_processing(raw.scientific_contract, screened=True)


def test_source_wavelength_units_are_not_guessed(tmp_path):
    archive, _, _, _ = _scene(
        tmp_path,
        spectral_xml=(
            '<Spectral_Information bandId="11"><Wavelength>'
            "<MIN>1560</MIN><MAX>1660</MAX></Wavelength></Spectral_Information>"
        ),
    )
    with pytest.raises(sentinel.SentinelProcessingError, match="explicit nm"):
        sentinel.inspect_safe_archive(archive)


def test_coarser_source_grid_retains_its_actual_support_after_its_native_warp(tmp_path):
    archive, aoi, outputs, record_path = _scene(tmp_path, resolution_override=60)
    result = _process(archive, aoi, outputs, record_path)
    product = next(item for item in result.record.outputs if item.product == "ClaySWIRIndex_B11B12")
    contract = product.scientific_contract
    assert contract.spatial.native_resolution == (60.0, 60.0)
    processing = require_spectral_processing(contract, screened=True)
    bands = {band.band_id: band for band in processing.bands}
    assert bands["B11"].native_resolution_m == 20
    assert bands["B11"].source_resolution_m == (60.0, 60.0)
    assert bands["B02"].native_resolution_m == 10
    assert bands["B02"].source_resolution_m == (60.0, 60.0)
    assert "metre" in str(bands["B02"].source_resolution_basis)
    with rasterio.open(outputs[product.product]) as dataset:
        assert dataset.res == (20, 20)
        assert dataset.tags()["native_sensor_resolution_m"] == "20"
        assert dataset.tags()["effective_support_resolution_m"] == "60"


def test_source_grid_degrees_cannot_be_declared_as_metric_support(tmp_path):
    archive, aoi, outputs, record_path = _scene(tmp_path, source_crs=4326)
    with pytest.raises(sentinel.SentinelProcessingError, match="source grid.*projected metres"):
        _process(archive, aoi, outputs, record_path)
    assert not record_path.exists()


TEN_METRE_PRODUCTS = {
    "NaturalRGB",
    "FalseColor_B08_B04_B03",
    "NDVI",
    "NDWI",
    "VegetationMask",
    "WaterMask",
    "CloudShadowMask",
    "UsablePixelMask",
    "IronOxideIndex_B04B02",
    "BrightnessIndex",
}


def test_each_product_is_delivered_at_the_native_sampling_of_its_coarsest_band(tmp_path):
    archive, aoi, outputs, record = _scene(tmp_path, checkered=True)
    result = _process(archive, aoi, outputs, record)
    delivered = {item.product: item.resolution_m for item in result.record.outputs}
    assert delivered == {
        product: 10.0 if product in TEN_METRE_PRODUCTS else 20.0
        for product in sentinel.PRODUCT_KEYS
    }
    assert result.record.target_resolution_m is None
    assert result.record.grids["10"]["width"] == result.record.grids["10"]["height"] == 8
    assert result.record.grids["20"]["width"] == result.record.grids["20"]["height"] == 4
    assert set(result.record.grids["10"]["products"]) == TEN_METRE_PRODUCTS
    assert result.record.valid_pixel_count == result.record.grids["10"]["valid_pixels"] == 64
    for product, resolution in delivered.items():
        with rasterio.open(outputs[product]) as dataset:
            assert dataset.res == (resolution, resolution)
            # The grids nest: a 20 m cell holds four 10 m cells.
            assert (dataset.transform.c, dataset.transform.f) == (600000, 5100000)
            assert dataset.tags()["delivered_resolution_m"] == f"{resolution:g}"
            assert dataset.tags()["delivered_grid_basis"] == sentinel.PRODUCT_GRID_BASIS
    with rasterio.open(outputs["NaturalRGB"]) as dataset:
        red = dataset.read(1)
    # The 10 m red band keeps every pixel: (3000 - 1000) / 10000 and (3400 - 1000) / 10000.
    assert red[0, 0] == pytest.approx(0.2) and red[0, 1] == pytest.approx(0.24)
    with rasterio.open(outputs["LithologyIndex_B11B12_B08B11_B04B03"]) as dataset:
        ratio = dataset.read(3)
    # On a 20 m product the red band is the mean of the four 10 m pixels each cell holds (the
    # corner cells of this 80 m source read past its edge).
    assert np.allclose(ratio[1:-1, 1:-1], 0.22 / 0.2)


def test_a_declared_coarser_resolution_delivers_every_product_at_it(tmp_path):
    archive, aoi, outputs, record = _scene(tmp_path)
    result = _process(archive, aoi, outputs, record, target_resolution_m=20)
    assert {item.resolution_m for item in result.record.outputs} == {20.0}
    assert list(result.record.grids) == ["20"]
    with rasterio.open(outputs["NaturalRGB"]) as dataset:
        assert dataset.res == (20, 20)
