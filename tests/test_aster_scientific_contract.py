from __future__ import annotations

import json
import subprocess
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_bounds, from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.normalized_data import load_dataset
from mining_pipeline.core.datasets.scientific_contract import (
    ScientificDatasetContract,
    ScientificPrerequisiteError,
)
from mining_pipeline.core.remote_sensing import aster_spectral, aster_support
from tests.helpers.aster import spectral_scene as _spectral_scene_fixture

spectral_scene = _spectral_scene_fixture


def test_every_native_product_has_a_typed_hash_bound_contract(spectral_scene, tmp_path):
    source, geometry = spectral_scene
    output = tmp_path / "products"
    products, _, scene = aster_spectral.process_scene(source, output, geometry, epsg=32649)
    manifest = output / scene["canonical_source_manifest"]
    data = load_dataset(manifest.parent, family="aster_scene_sources")
    original = data.frame_with_provenance("source_bands")
    assert len(original) == 14
    assert original.source_asset_sha256.eq(sha256_file(source)).all()
    assert original._source_id.eq(sha256_file(source)).all()
    assert original.source_record_locator.is_unique
    assert set(original.source_unit) == {"DN"}
    assert set(original.native_sensor_sampling_m) == {15.0, 30.0, 90.0}
    assert original.set_index("band_id").loc["3N", "wavelength_lower_um"] == 0.78
    assert original.set_index("band_id").loc["14", "wavelength_upper_um"] == 11.65
    source_contract = ScientificDatasetContract.model_validate_json(
        json.dumps(scene["source_scientific_contract"])
    )
    assert source_contract.fingerprint() == scene["source_scientific_contract_sha256"]
    assert "NASA/JPL" in scene["wavelength_reference"]["title"]
    assert scene["access_use_terms"]["status"] == "unrecorded"
    for product in products:
        contract = ScientificDatasetContract.model_validate_json(
            json.dumps(product["scientific_contract"])
        )
        assert contract.fingerprint() == product["scientific_contract_sha256"]
        assert contract.evidence_kind == "derived"
        assert contract.spatial.processing_crs
        assert contract.spatial.source_crs is None
        assert contract.spatial.source_vertical_datum is None
        assert contract.spatial.processing_vertical_datum is None
        assert contract.spatial.horizontal_unit == "m"
        assert contract.quality.decision_qualification == "diagnostic_only"
        assert contract.quantities[0].uncertainty.kind == "unrecorded"
        with pytest.raises(ScientificPrerequisiteError):
            contract.require_decision_support()
        for asset in contract.provenance.payloads:
            assert sha256_file(output / asset.path) == asset.sha256
        assert contract.provenance.source_id == sha256_file(source)
        assert contract.original_record_locators[0].fields == (
            "source_asset_sha256",
            "source_record_locator",
            "band_id",
        )
        assert contract.provenance.parameters["product"] == Path(product["path"]).name
        processing = contract.provenance.parameters["spectral_processing"]
        assert processing["sensor"] == "ASTER"
        assert processing["output_quantity"] == contract.quantities[0].name
        assert all(
            band["source_asset_sha256"] == sha256_file(source) for band in processing["bands"]
        )
        assert {stage["name"] for stage in processing["stages"]} == {
            "calibration",
            "quality_mask",
            "alignment",
            "atmospheric_correction",
            "terrain_illumination_correction",
            "emissivity_retrieval",
        }
        assert (
            "Nominal instrument" in contract.provenance.parameters["wavelength_reference"]["basis"]
        )


def test_linear_radiometry_and_display_and_tir_quantities_remain_distinct(spectral_scene, tmp_path):
    source, geometry = spectral_scene
    products, _, _ = aster_spectral.process_scene(
        source, tmp_path / "products", geometry, epsg=32649
    )
    contracts = {
        Path(product["path"]).name: ScientificDatasetContract.model_validate_json(
            json.dumps(product["scientific_contract"])
        )
        for product in products
    }
    radiance = contracts["ASTER_B2_Radiance.tif"].require_quantity(
        "at_sensor_radiance", unit="W/m2/sr/um", calibrated=True
    )
    assert radiance.source_unit == "DN"
    assert radiance.calibration_scale == 5.0 and radiance.calibration_offset == -5.0
    assert (
        json.loads(
            contracts["ASTER_B2_Radiance.tif"].provenance.parameters["product_metadata"][
                "source_calibration"
            ]
        )["2"]["gain"]
        == "unrecorded"
    )
    reflectance = contracts["ASTER_B2_TOA_Reflectance.tif"]
    assert reflectance.quantities[0].unit == "1"
    assert reflectance.quantities[0].calibration_applied
    assert reflectance.quantities[0].source_unit == "DN"
    assert reflectance.quantities[0].calibration_scale == pytest.approx(
        5 * np.pi * 0.98328**2 / 1549
    )
    reflectance.require_quantity("toa_reflectance", unit="1", calibrated=True)
    assert reflectance.provenance.parameters["product_metadata"]["formula"].startswith("rho_TOA=")
    tir = contracts["TIR_Quartz_Index.tif"]
    assert tir.spatial.native_resolution == (90.0, 90.0)
    assert (
        tir.provenance.parameters["product_metadata"]["radiometric_basis"] == "at_sensor_radiance"
    )
    assert {
        band["radiometric_quantity"]
        for band in tir.provenance.parameters["spectral_processing"]["bands"]
    } == {"at_sensor_radiance"}
    assert tir.quantities[0].name == "spectral_index"
    assert any(asset.name == "ASTER_VNIR_QA_Bits" for asset in tir.provenance.payloads)
    rgb = contracts["ASTER_VNIR_RGB.tif"]
    assert rgb.representation == "image"
    assert rgb.quantities[0].unit == "display_code"
    assert rgb.provenance.parameters["product_metadata"]["decision_use"] == "display_only"
    with rasterio.open(tmp_path / "products" / "ASTER_B2_Radiance.tif") as dataset:
        assert json.loads(dataset.tags(1)["source_wavelength_ranges_um"]) == {"2": [0.63, 0.69]}


def test_corrected_tir_contract_preserves_original_band_locators_and_provider_mask(
    spectral_scene, tmp_path
):
    source, geometry = spectral_scene
    surface = tmp_path / "emissivity.tif"
    mask = tmp_path / "provider_valid_mask.tif"
    profile = {
        "driver": "GTiff",
        "height": 4,
        "width": 4,
        "dtype": "uint16",
        "crs": "EPSG:32649",
        "transform": from_origin(600030, 5100030, 90, 90),
    }
    with rasterio.open(surface, "w", **profile, count=5) as dataset:
        dataset.write(np.full((5, 4, 4), 9000, dtype="uint16"))
    with rasterio.open(mask, "w", **profile, count=1) as dataset:
        dataset.write(np.ones((4, 4), dtype="uint16"), 1)
    corrected = (
        {
            "product": "AST_05",
            "version": "003",
            "acquisition_date": "2003-01-04",
            "valid_mask": str(mask),
            "bands": {
                band: {
                    "path": str(surface),
                    "index": index,
                    "scale": 0.0001,
                    "offset": 0,
                    "valid_range": [0, 10000],
                }
                for index, band in enumerate(("10", "11", "12", "13", "14"), 1)
            },
        },
    )
    output = tmp_path / "products"
    products, _, scene = aster_spectral.process_scene(
        source, output, geometry, epsg=32649, corrected_products=corrected
    )
    data = load_dataset((output / scene["canonical_source_manifest"]).parent)
    bands = data.frame("source_bands")
    assert len(bands) == 19
    provider = bands[bands.source_asset_sha256.eq(sha256_file(surface))]
    assert set(provider.source_record_locator) == {f"raster_band:{index}" for index in range(1, 6)}
    assert provider.source_asset.eq(surface.name).all()
    contract = next(
        ScientificDatasetContract.model_validate_json(json.dumps(product["scientific_contract"]))
        for product in products
        if Path(product["path"]).name == "ASTER_B10_Surface_Emissivity.tif"
    )
    assert contract.spatial.source_crs
    assert contract.quantities[0].calibration_scale == 0.0001
    assert contract.quantities[0].name == "surface_emissivity"
    processing = contract.provenance.parameters["spectral_processing"]
    assert {band["radiometric_quantity"] for band in processing["bands"]} == {"surface_emissivity"}
    assert (
        next(stage for stage in processing["stages"] if stage["name"] == "emissivity_retrieval")[
            "status"
        ]
        == "provider_applied"
    )
    assert {asset.sha256 for asset in contract.provenance.source_components} == {
        sha256_file(source),
        sha256_file(surface),
        sha256_file(mask),
    }
    tir = next(
        product["scientific_contract"]
        for product in products
        if Path(product["path"]).name == "TIR_Quartz_Index.tif"
    )
    assert (
        json.loads(tir["provenance"]["parameters_json"])["product_metadata"]["radiometric_basis"]
        == "at_sensor_radiance"
    )
    processing = json.loads(tir["provenance"]["parameters_json"])["spectral_processing"]
    assert {band["radiometric_quantity"] for band in processing["bands"]} == {"at_sensor_radiance"}
    assert (
        next(stage for stage in processing["stages"] if stage["name"] == "emissivity_retrieval")[
            "status"
        ]
        == "not_applied"
    )
    aster_spectral.verify_scientific_contracts(output, scene)
    (output / "ASTER_B10_Surface_Emissivity.tif").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="payload integrity"):
        aster_spectral.verify_scientific_contracts(output, scene)


def test_post_march_2008_source_contract_excludes_invalid_swir_capabilities(
    spectral_scene, tmp_path, monkeypatch
):
    source, geometry = spectral_scene
    original_run = aster_spectral.subprocess.run

    def later_acquisition(command, **kwargs):
        result = original_run(command, **kwargs)
        if command[1] == "-json":
            metadata = json.loads(result.stdout)
            metadata["metadata"][""]["CALENDARDATE"] = "2010-06-05"
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(metadata))
        return result

    monkeypatch.setattr(aster_spectral.subprocess, "run", later_acquisition)
    output = tmp_path / "products"
    products, _, scene = aster_spectral.process_scene(source, output, geometry, epsg=32649)
    data = load_dataset((output / scene["canonical_source_manifest"]).parent)
    assert len(data.frame("source_bands")) == 8
    assert set(data.frame("source_bands").telescope) == {"VNIR", "TIR"}
    assert not scene["swir_available"]
    assert "Post-March-2008" in scene["data_gaps"][0]
    assert not any("SWIR" in product["path"] for product in products)
    assert scene["execution"]["selected_backend"] == "cpu"
    for product in products:
        contract = ScientificDatasetContract.model_validate_json(
            json.dumps(product["scientific_contract"])
        )
        assert not contract.provenance.parameters["swir_available"]


def test_public_support_installs_and_reuses_the_contract_bound_generation(spectral_scene, tmp_path):
    source, geometry = spectral_scene
    aoi = gpd.GeoDataFrame(geometry=[geometry], crs="EPSG:32649")  # ty: ignore[no-matching-overload]
    output = tmp_path / "support"
    first = aster_support.process_support_scene(
        source,
        output,
        aoi,
        processing_run_id="consumer-one",
        target_epsg=32649,
        data_prefix="fixture",
        source_run_id="immutable-fixture",
    )
    assert not first.cache_reused
    assert aster_support.verify_result(first).metadata == first.metadata
    assert all(product["scientific_contract_sha256"] for product in first.metadata["products"])
    assert "scientific_contract.py" in first.metadata["dependencies"]["reader_code"]
    assert "normalized_data.py" in first.metadata["dependencies"]["reader_code"]
    assert "gpu.py" in first.metadata["dependencies"]["reader_code"]
    assert first.metadata["dependencies"]["spectral_backend"] == "auto"
    second = aster_support.process_support_scene(
        source,
        output,
        aoi,
        processing_run_id="consumer-two",
        target_epsg=32649,
        data_prefix="fixture",
        source_run_id="immutable-fixture",
    )
    assert second.cache_reused
    assert second.generation_sha256 == first.generation_sha256
    assert second.consuming_processing_run_id == "consumer-two"


def test_resealed_legacy_product_without_spectral_declaration_is_rejected(spectral_scene, tmp_path):
    source, geometry = spectral_scene
    output = tmp_path / "products"
    _, _, scene = aster_spectral.process_scene(source, output, geometry, epsg=32649)
    product = scene["products"][0]
    contract = ScientificDatasetContract.model_validate_json(
        json.dumps(product["scientific_contract"])
    )
    parameters = contract.provenance.parameters
    parameters.pop("spectral_processing", None)
    contract = contract.model_copy(
        update={
            "provenance": contract.provenance.model_copy(
                update={"parameters_json": json.dumps(parameters)}
            )
        }
    )
    product["scientific_contract"] = contract.model_dump(mode="json")
    product["scientific_contract_sha256"] = contract.fingerprint()
    with pytest.raises(ScientificPrerequisiteError, match="spectral"):
        aster_spectral.verify_scientific_contracts(output, scene)


def test_support_loader_rejects_legacy_generation_without_canonical_sources(
    spectral_scene, tmp_path
):
    source, geometry = spectral_scene
    aoi = gpd.GeoDataFrame(geometry=[geometry], crs="EPSG:32649")  # ty: ignore[no-matching-overload]
    result = aster_support.process_support_scene(
        source,
        tmp_path / "support",
        aoi,
        target_epsg=32649,
        data_prefix="fixture",
        source_run_id="raw",
        processing_run_id="consumer",
    )
    record = json.loads(result.record_path.read_text(encoding="utf8"))
    record["scene"].pop("canonical_source_manifest")
    record.pop("generation_sha256")
    record["generation_sha256"] = sha256_value(record)
    result.record_path.write_text(json.dumps(record), encoding="utf8")
    with pytest.raises(ValueError, match="Legacy ASTER"):
        aster_support.verify_result(result)


def test_index_calculation_requires_shared_declaration_before_evaluating(
    spectral_scene, tmp_path, monkeypatch
):
    source, geometry = spectral_scene
    publish = aster_spectral._publish_scientific_contracts

    def missing_declaration(*args, **kwargs):
        result = publish(*args, **kwargs)
        for product in args[2]:
            contract = product["scientific_contract"]
            parameters = json.loads(contract["provenance"]["parameters_json"])
            parameters.pop("spectral_processing")
            contract["provenance"]["parameters_json"] = json.dumps(parameters)
        return result

    monkeypatch.setattr(aster_spectral, "_publish_scientific_contracts", missing_declaration)
    monkeypatch.setattr(
        aster_spectral.gpu,
        "compute_spectral_indices",
        lambda *args, **kwargs: pytest.fail(
            "An undeclared radiometric input reached spectral calculation"
        ),
    )
    with pytest.raises(ScientificPrerequisiteError, match="spectral"):
        aster_spectral.process_scene(source, tmp_path / "products", geometry, epsg=32649)


def test_geographic_surface_product_does_not_invent_metric_pixel_support(spectral_scene, tmp_path):
    source, geometry = spectral_scene
    west, south, east, north = Transformer.from_crs(32649, 4326, always_xy=True).transform_bounds(
        *geometry.bounds
    )
    raster = tmp_path / "angular_surface.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        width=24,
        height=24,
        count=3,
        dtype="uint16",
        crs="EPSG:4326",
        transform=from_bounds(west, south, east, north, 24, 24),
    ) as dataset:
        dataset.write(np.full((3, 24, 24), 1500, dtype="uint16"))
    product = {
        "product": "AST_07XT",
        "version": "003",
        "acquisition_date": "2003-01-04",
        "bands": {
            band: {
                "path": str(raster),
                "index": index,
                "scale": 0.0001,
                "offset": 0,
                "valid_range": [0, 10000],
            }
            for index, band in enumerate(("1", "2", "3N"), 1)
        },
    }
    output = tmp_path / "products"
    with pytest.raises(ScientificPrerequisiteError, match="support is unrecorded"):
        aster_spectral.process_scene(
            source, output, geometry, epsg=32649, corrected_products=(product,)
        )
    assert (output / "ASTER_B2_Surface_Reflectance.tif").is_file()
    assert not (output / "VNIR_Ferric_Proxy.tif").exists()
