from __future__ import annotations

import json

import pytest

from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificPrerequisiteError,
    ScientificProvenance,
    SpatialDeclaration,
)
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    bind_spectral_processing,
    read_spectral_processing,
    require_spectral_processing,
)


def _contract(*, unit="1", resolution=30.0):
    return ScientificDatasetContract(
        family="test_sensor",
        representation="raster",
        evidence_kind="derived",
        quantities=(QuantityDeclaration(name="source_product", unit=unit),),
        spatial=SpatialDeclaration(
            processing_crs="EPSG:32649",
            coordinate_convention="projected easting,northing",
            horizontal_unit="m",
            native_resolution=(resolution, resolution),
            support_kind="grid",
        ),
        quality=QualityDeclaration(
            validity_fields=("raster_mask",),
            support_status="recorded",
            decision_qualification="diagnostic_only",
        ),
        acquisition_ids=("scene-a",),
        provenance=ScientificProvenance(
            source_id="a" * 64,
            source_components=(HashedAsset(name="original", sha256="a" * 64),),
            payloads=(HashedAsset(name="product", sha256="b" * 64, path="index.tif"),),
            parameters_json='{"retained_parameter":42}',
        ),
    )


def _processing(
    *, region="SWIR", quantity="spectral_index", input_quantity="surface_reflectance", screened=True
):
    return SpectralProcessing(
        sensor="test_sensor",
        source_product="Level-2",
        output_quantity=quantity,
        bands=(
            SpectralBand(
                band_id="B6",
                region=region,
                radiometric_quantity=input_quantity,
                source_asset_sha256="a" * 64,
                source_record_locator="band6.tif:band1",
                native_resolution_m=30.0,
            ),
        ),
        stages=(
            SpectralStage(
                name="calibration",
                status="provider_applied",
                basis="Provider calibrated physical values",
            ),
            SpectralStage(
                name="quality_mask",
                status="applied" if screened else "not_applied",
                basis="Declared pixel QA",
            ),
        ),
        method="independent-test-method",
    )


def test_shared_declaration_roundtrips_inside_existing_scientific_contract():
    original = _contract()
    bound = bind_spectral_processing(original, _processing())
    restored = ScientificDatasetContract.model_validate_json(bound.model_dump_json())
    assert restored.fingerprint() == bound.fingerprint()
    assert bound.fingerprint() != original.fingerprint()
    assert restored.provenance.parameters["retained_parameter"] == 42
    assert restored.provenance.payloads == original.provenance.payloads
    assert restored.quality == original.quality
    assert (
        require_spectral_processing(restored, regions=("SWIR",), screened=True).sensor
        == "test_sensor"
    )
    with pytest.raises(ScientificPrerequisiteError):
        restored.require_decision_support()


def test_legacy_or_display_records_cannot_be_used_as_calibrated_spectral_evidence():
    with pytest.raises(ScientificPrerequisiteError, match="spectral"):
        read_spectral_processing(_contract())
    display = bind_spectral_processing(
        _contract(unit="display_code"), _processing(quantity="display_rgb")
    )
    with pytest.raises(ScientificPrerequisiteError, match="quantity"):
        require_spectral_processing(display, output_quantities=("surface_reflectance",))


def test_temperature_cannot_satisfy_emissivity_method():
    temperature = bind_spectral_processing(
        _contract(unit="K"),
        _processing(
            region="TIR", quantity="surface_temperature", input_quantity="surface_temperature"
        ),
    )
    with pytest.raises(ScientificPrerequisiteError, match="quantity"):
        require_spectral_processing(temperature, output_quantities=("surface_emissivity",))
    with pytest.raises(ScientificPrerequisiteError, match="SWIR"):
        require_spectral_processing(temperature, regions=("SWIR",))


@pytest.mark.parametrize("unit", ["K", "ppm", "display_code"])
def test_reflectance_requires_dimensionless_physical_units(unit):
    with pytest.raises(ValueError, match="unit"):
        bind_spectral_processing(_contract(unit=unit), _processing(quantity="surface_reflectance"))


def test_band_lineage_cannot_reference_an_unbound_source():
    processing = _processing()
    band = processing.bands[0].model_copy(update={"source_asset_sha256": "c" * 64})
    with pytest.raises(ValueError, match="source"):
        bind_spectral_processing(_contract(), processing.model_copy(update={"bands": (band,)}))


def test_upsampled_output_cannot_claim_finer_native_support():
    with pytest.raises(ValueError, match="support"):
        bind_spectral_processing(_contract(resolution=10.0), _processing())


def test_coarser_supplied_grid_does_not_change_nominal_sensor_sampling():
    processing = _processing()
    band = processing.bands[0].model_copy(
        update={
            "source_resolution_m": (60.0, 60.0),
            "source_resolution_basis": "Supplied projected raster affine in metres",
        }
    )
    processing = processing.model_copy(update={"bands": (band,)})
    with pytest.raises(ValueError, match="support"):
        bind_spectral_processing(_contract(), processing)
    bound = bind_spectral_processing(_contract(resolution=60.0), processing)
    observed = read_spectral_processing(bound).bands[0]
    assert observed.native_resolution_m == 30.0
    assert observed.source_resolution_m == (60.0, 60.0)


def test_masks_and_radiometric_basis_are_method_prerequisites():
    unscreened = bind_spectral_processing(_contract(), _processing(screened=False))
    with pytest.raises(ScientificPrerequisiteError, match="quality"):
        require_spectral_processing(unscreened, screened=True)
    toa = bind_spectral_processing(_contract(), _processing(input_quantity="toa_reflectance"))
    with pytest.raises(ScientificPrerequisiteError, match="radiometric"):
        require_spectral_processing(toa, input_quantities=("surface_reflectance",))


def test_incompatible_thermal_reflectance_is_rejected():
    with pytest.raises(ValueError, match="TIR"):
        _processing(region="TIR")


def test_declaration_revalidation_detects_unknown_schema_or_unit_tampering():
    bound = bind_spectral_processing(_contract(), _processing())
    data = bound.model_dump(mode="json")
    data["quantities"][0]["unit"] = "K"
    tampered = ScientificDatasetContract.model_validate_json(json.dumps(data))
    with pytest.raises(ScientificPrerequisiteError, match="unit"):
        read_spectral_processing(tampered)
    parameters = bound.provenance.parameters
    parameters["spectral_processing"]["format_version"] = "99.0.0"
    corrupt = bound.model_copy(
        update={
            "provenance": bound.provenance.model_copy(
                update={"parameters_json": json.dumps(parameters)}
            )
        }
    )
    with pytest.raises(ScientificPrerequisiteError, match="spectral"):
        read_spectral_processing(corrupt)


@pytest.mark.parametrize("sensor", ["sentinel", "aster"])
def test_unbound_legacy_products_cannot_enter_native_anomaly_evidence(tmp_path, sensor):
    import geopandas as gpd
    import numpy as np
    from rasterio.transform import from_origin
    from shapely.geometry import box

    from mining_pipeline.core.interpretation.anomaly_stack import assemble_remote_sensing_anomalies
    from tests.helpers.rasters import write_raster

    if sensor == "sentinel":
        values = np.ones((3, 32, 32), dtype="float32")
        values[:, 8:16, 8:16] = 5
        source = write_raster(
            tmp_path / "legacy_lithology.tif",
            values,
            crs=32649,
            transform=from_origin(600000, 5100000, 30, 30),
            tags={"quality_mask_applied": "true"},
        )
        result = assemble_remote_sensing_anomalies(tmp_path, target_epsg=32649, outputs=(source,))
    else:
        source = tmp_path / "legacy_aster.gpkg"
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"alteration_id": ["A-1"]},
            geometry=[box(600000, 5100000, 600300, 5100300)],
            crs=32649,
        )
        frame.to_file(source, layer="aster_high_alteration_support", driver="GPKG")
        result = assemble_remote_sensing_anomalies(
            tmp_path, target_epsg=32649, aster_polygons=(source,)
        )
    assert result.frame is None
    assert result.failed_sources == (source,)
    assert len(result.failures) == 1
    assert "contract" in result.failures[0].lower()
