from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing import aster, aster_spectral
from mining_pipeline.core.spatial.raster_writers import is_cog


@pytest.fixture
def spectral_scene(tmp_path, monkeypatch):
    source = tmp_path / "scene.hdf"
    source.write_bytes(b"independent analytical ASTER radiometry fixture")
    metadata = {"CALENDARDATE": "2003-01-04", "SOLARDIRECTION": "100,90"}
    for band in ("1", "2", "3N", "4", "5", "6", "7", "8", "9"):
        metadata["INCL" + band] = "5"
        metadata["OFFSET" + band] = "-5"
    for band in ("10", "11", "12", "13", "14"):
        metadata["INCL" + band] = "0.1"
        metadata["OFFSET" + band] = "-0.1"
    monkeypatch.setattr(aster_spectral.toolchain, "find_gdalinfo", lambda: Path("gdalinfo.exe"))
    monkeypatch.setattr(aster_spectral.toolchain, "find_gdalwarp", lambda: Path("gdalwarp.exe"))

    def supplied_gdal_output(command, **kwargs):
        if command[1] == "-json":
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps({"metadata": {"": metadata}})
            )
        resolution = int(command[command.index("-tr") + 1])
        height = width = 360 // resolution
        values = np.full((height, width), 21, dtype="uint16")
        values[0, 0] = 0
        with rasterio.open(
            command[-1],
            "w",
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="uint16",
            crs="EPSG:32649",
            transform=from_origin(600030, 5100030, resolution, resolution),
            nodata=0,
        ) as output:
            output.write(values, 1)
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(aster_spectral.subprocess, "run", supplied_gdal_output)
    return source, box(600030, 5099670, 600390, 5100030)


def test_process_scene_embeds_radiance_and_reflectance_units_without_double_calibration(
    spectral_scene, tmp_path
):
    source, geometry = spectral_scene
    output = tmp_path / "products"
    aster_spectral.process_scene(source, output, geometry, epsg=32649)
    with rasterio.open(output / "ASTER_B2_Radiance.tif") as dataset:
        assert dataset.units == ("W/m2/sr/um",)
        assert dataset.scales == (1,) and dataset.offsets == (0,)
        assert dataset.read(1)[1, 1] == pytest.approx(100)
        assert dataset.read_masks(1)[0, 0] == 0
        tags = dataset.tags(1)
        assert tags["quantity"] == "at_sensor_radiance"
        assert tags["source_sha256"] == sha256_file(source)
        assert tags["acquisition_date"] == "2003-01-04"
        assert tags["native_sensor_resolution_m"] == "15"
        assert json.loads(tags["source_calibration"])["2"]["slope"] == 5
        assert json.loads(tags["source_calibration"])["2"]["offset"] == -5
        assert tags["calibration_reference"]
        assert "heuristic" not in tags["quality_screening"]
    with rasterio.open(output / "ASTER_B2_TOA_Reflectance.tif") as dataset:
        assert dataset.units == ("1",)
        assert dataset.tags(1)["quantity"] == "toa_reflectance"
        assert dataset.scales == (1,) and dataset.offsets == (0,)
        assert dataset.read(1)[1, 1] == pytest.approx(100 * np.pi * 0.98328**2 / 1549)
        assert dataset.tags(1)["solar_direction"] == "100,90"
        assert json.loads(dataset.tags(1)["solar_irradiance"])["2"] == 1549
    assert is_cog(output / "ASTER_B2_Radiance.tif")
    assert is_cog(output / "ASTER_B2_TOA_Reflectance.tif")


def test_scene_scalar_indices_qa_and_rgb_preserve_distinct_scientific_meanings(
    spectral_scene, tmp_path
):
    source, geometry = spectral_scene
    output = tmp_path / "products"
    products, _, _ = aster_spectral.process_scene(source, output, geometry, epsg=32649)
    for product in products:
        with rasterio.open(product["path"]) as dataset:
            assert all(unit is not None for unit in dataset.units)
            assert dataset.tags(1)["source_sha256"] == sha256_file(source)
    with rasterio.open(output / "TIR_Quartz_Index.tif") as dataset:
        assert dataset.units == ("1",)
        tags = dataset.tags(1)
        assert tags["quantity"] == "spectral_index"
        assert tags["formula"] == "L11^2/(L10*L12)"
        assert tags["radiometric_basis"] == "at_sensor_radiance"
        assert tags["native_sensor_resolution_m"] == "90"
        assert tags["decision_use"] == "support_evidence_only"
        assert "heuristic" in tags["quality_screening"]
    with rasterio.open(output / "ASTER_VNIR_QA_Bits.tif") as dataset:
        assert dataset.units == ("bitfield",)
        assert dataset.tags(1)["quantity"] == "quality_flags"
        assert dataset.tags(1)["decision_use"] == "quality_only"
        assert json.loads(dataset.tags(1)["qa_bits"])["1"] == "fill/invalid"
        assert dataset.read(1)[0, 0] & 1
        assert dataset.read(1, masked=True)[1, 1] == 0
    with rasterio.open(output / "ASTER_VNIR_RGB.tif") as dataset:
        assert dataset.units == ("display_code",) * 3
        assert dataset.tags(1)["quantity"] == "display_rgb"
        assert dataset.tags(1)["decision_use"] == "display_only"
        assert dataset.tags(1)["source_band"] == "3N"
        assert dataset.tags(3)["source_band"] == "1"
        assert dataset.tags(1)["radiometric_basis"] == "toa_reflectance"
        assert "not physical" in dataset.tags(1)["display_encoding"]
        assert dataset.read_masks(1)[0, 0] == 0
    with rasterio.open(output / "ASTER_Coincident_Spectral_Groups.tif") as dataset:
        assert dataset.units == ("1",)
        assert dataset.tags(1)["quantity"] == "spectral_group_count"
        assert "correlated" in dataset.tags(1)["limitation"]


def test_optional_writer_metadata_survives_actual_cog_creation(tmp_path):
    values = np.array([[1.2, np.nan], [0.0, 0.7]], dtype="float32")
    profile = {"crs": "EPSG:32649", "transform": from_origin(600000, 5100000, 30, 30)}
    output = aster.write_index_raster(
        values,
        profile,
        tmp_path / "index.tif",
        unit="1",
        description="Independent index",
        metadata={"quantity": "spectral_index", "source_sha256": "a" * 64},
    )
    with rasterio.open(output) as dataset:
        assert dataset.units == ("1",)
        assert dataset.descriptions == ("Independent index",)
        assert dataset.tags(1)["quantity"] == "spectral_index"
        assert dataset.tags()["source_sha256"] == "a" * 64
        np.testing.assert_array_equal(dataset.read_masks(1), [[255, 0], [255, 255]])
        assert dataset.read(1)[1, 0] == 0
    assert is_cog(output)


def test_corrected_products_keep_provider_scaling_and_do_not_change_radiance_basis(
    spectral_scene, tmp_path
):
    source, geometry = spectral_scene
    surface_products = []
    for product, channels in (
        ("AST_07XT", ("1", "2", "3N")),
        ("AST_05", ("10", "11", "12", "13", "14")),
    ):
        configs = {}
        for band in channels:
            path = tmp_path / f"surface_{band}.tif"
            resolution = 30 if product == "AST_07XT" else 90
            size = 360 // resolution
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                height=size,
                width=size,
                count=1,
                dtype="uint16",
                crs="EPSG:32649",
                transform=from_origin(600030, 5100030, resolution, resolution),
            ) as dataset:
                dataset.write(
                    np.full((size, size), 1000 if product == "AST_07XT" else 9000, "uint16"), 1
                )
            configs[band] = {
                "path": str(path),
                "scale": 0.0001,
                "offset": 0,
                "valid_range": [0, 10000],
            }
        surface_products.append(
            {
                "product": product,
                "version": "003",
                "acquisition_date": "2003-01-04",
                "bands": configs,
            }
        )
    output = tmp_path / "products"
    aster_spectral.process_scene(
        source, output, geometry, epsg=32649, corrected_products=surface_products
    )
    with rasterio.open(output / "ASTER_B2_Surface_Reflectance.tif") as dataset:
        assert dataset.units == ("1",)
        assert dataset.tags(1)["quantity"] == "surface_reflectance"
        assert dataset.read(1)[1, 1] == pytest.approx(0.1)
        provenance = json.loads(dataset.tags(1)["source_band_provenance"])["2"]
        assert provenance["product"] == "AST_07XT"
        assert provenance["source_sha256"] == sha256_file(tmp_path / "surface_2.tif")
        assert provenance["source_grid"]["resolution"] == [30, 30]
        calibration = json.loads(dataset.tags(1)["source_calibration"])["2"]
        assert calibration["scale"] == 0.0001 and calibration["offset"] == 0
        assert dataset.scales == (1,) and dataset.offsets == (0,)
    with rasterio.open(output / "ASTER_B10_Surface_Emissivity.tif") as dataset:
        assert dataset.units == ("1",)
        assert dataset.tags(1)["quantity"] == "surface_emissivity"
        assert dataset.read(1)[1, 1] == pytest.approx(0.9)
    with rasterio.open(output / "TIR_Quartz_Index.tif") as dataset:
        assert dataset.tags(1)["radiometric_basis"] == "at_sensor_radiance"
        provenance = json.loads(dataset.tags(1)["source_band_provenance"])
        assert provenance["10"]["product"] == "ASTER L1B"
