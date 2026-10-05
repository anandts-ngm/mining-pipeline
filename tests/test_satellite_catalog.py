"""Product capabilities must follow delivered observations, not mission branding."""

import hashlib
from datetime import date
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificProvenance,
    SpatialDeclaration,
)


def test_sentinel2_surface_product_has_no_thermal_or_cirrus_measurement():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("SENTINEL_2", "L2A")
    assert product is not None
    assert "B10" not in {band.name for band in product.channels}
    assert product.measured_regions == ("VNIR", "SWIR")
    assert next(band for band in product.channels if band.name == "B11").native_support_m == 20.0


def contract(names=("B04",), *, unit="1", **updates):
    values = {
        "family": "satellite",
        "representation": "raster",
        "evidence_kind": "derived",
        "quantities": tuple(QuantityDeclaration(name=name, unit=unit) for name in names),
        "spatial": SpatialDeclaration(
            processing_crs="EPSG:32649",
            coordinate_convention="x easting; y northing",
            horizontal_unit="m",
            native_resolution=(10.0, 10.0),
            support_kind="grid",
        ),
        "quality": QualityDeclaration(
            validity_fields=("validity",), support_status="recorded", data_validation="pass"
        ),
        "acquisition_ids": ("test-acquisition",),
        "provenance": ScientificProvenance(
            source_id="a" * 64,
            source_components=(HashedAsset(name="metadata", sha256="b" * 64),),
            payloads=(HashedAsset(name="raster", sha256="c" * 64),),
        ),
    }
    values.update(updates)
    return ScientificDatasetContract.model_validate(values)


def source(sensor="SENTINEL_2", product="L2A", channels=("B04",), **updates):
    from mining_pipeline.core.remote_sensing.satellite_catalog import (
        ChannelBinding,
        SatelliteSourceDescriptor,
    )

    values = {
        "sensor": sensor,
        "product": product,
        "provider": "independent-fixture",
        "platform": "fixture-platform",
        "product_version": "fixture-version",
        "acquisition_id": "test-acquisition",
        "acquired_on": date(2020, 1, 1),
        "contract_source_id": "a" * 64,
        "metadata_component": "metadata",
        "channels": tuple(ChannelBinding(channel=name, quantity=name) for name in channels),
    }
    values.update(updates)
    return SatelliteSourceDescriptor.model_validate(values)


def route(data=None, descriptor=None, **requirements):
    from mining_pipeline.core.remote_sensing.satellite_catalog import RoutingRequest, route_dataset

    return route_dataset(data or contract(), descriptor or source(), RoutingRequest(**requirements))


@pytest.mark.parametrize("sensor", ["SENTINEL_1", "ALOS_1_PALSAR", "ALOS_2_PALSAR_2"])
def test_radar_cannot_supply_optical_spectral_regions(sensor):
    result = route(contract(("VV",)), source(sensor, "L1_SLC", ("VV",)), regions=("VNIR",))
    assert result.status == "UNSUPPORTED"
    assert any("VNIR" in item for item in result.reasons)


def test_available_sensor_band_is_not_present_in_an_incomplete_product():
    result = route(regions=("SWIR",))
    assert result.status == "UNSUPPORTED"
    assert any("delivered channels" in item for item in result.reasons)


def test_unknown_input_retains_identity_as_diagnostic():
    data = contract()
    result = route(data, source("UNRECOGNIZED", "UNKNOWN"))
    assert result.status == "DIAGNOSTIC_ONLY"
    assert result.contract_fingerprint == data.fingerprint()
    assert result.available_channels == ("B04",)


@pytest.mark.parametrize(
    "update",
    [
        {"contract_source_id": "d" * 64},
        {"metadata_component": "absent-metadata"},
        {"provider": None},
        {"product_version": None},
        {"acquisition_id": "wrong-acquisition"},
    ],
)
def test_source_identity_must_be_bound_to_the_scientific_payload(update):
    result = route(descriptor=source(**update))
    assert result.status == "DIAGNOSTIC_ONLY"


def test_unrecorded_units_crs_and_support_are_not_invented():
    result = route(
        contract(unit=None, spatial=SpatialDeclaration(), quality=QualityDeclaration()),
        horizontal=True,
        support=True,
        validity_mask=True,
    )
    assert result.status == "DIAGNOSTIC_ONLY"
    assert any("unit" in reason for reason in result.reasons)
    assert any("CRS" in reason for reason in result.reasons)
    assert any("support" in reason for reason in result.reasons)
    assert any("validity" in reason for reason in result.reasons)


def test_product_channel_cannot_be_bound_to_missing_or_reused_quantity():
    from pydantic import ValidationError

    from mining_pipeline.core.remote_sensing.satellite_catalog import ChannelBinding

    assert route(contract(), source(channels=("B11",))).status == "DIAGNOSTIC_ONLY"
    with pytest.raises(ValidationError, match="unique"):
        source().model_copy(
            update={
                "channels": (
                    ChannelBinding(channel="B04", quantity="B04"),
                    ChannelBinding(channel="B11", quantity="B04"),
                )
            }
        )


@pytest.mark.parametrize("decision", ["unrecorded", "diagnostic_only", "eligible"])
def test_ingestion_route_does_not_invent_global_decision_eligibility(decision):
    result = route(
        contract(
            quality=QualityDeclaration(support_status="recorded", decision_qualification=decision)
        ),
        regions=("VNIR",),
    )
    assert result.status == "READY"


@pytest.mark.parametrize(
    ("sensor", "product", "channel", "native", "delivered"),
    [
        ("LANDSAT_8", "C2_L1", "B10", 100.0, 30.0),
        ("LANDSAT_9", "C2_L2SP", "ST_B10", 100.0, 30.0),
        ("SENTINEL_3_SLSTR", "SL_1_RBT", "S6", 500.0, 500.0),
        ("SENTINEL_3_SLSTR", "SL_1_RBT", "S8", 1000.0, 1000.0),
        ("SENTINEL_3_OLCI", "OL_1_ERR", "Oa01", 300.0, 1200.0),
        ("ASTER", "AST_L1T", "B11", 90.0, 90.0),
    ],
)
def test_delivered_sampling_never_replaces_original_sensor_support(
    sensor, product, channel, native, delivered
):
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    descriptor = get_product(sensor, product)
    assert descriptor is not None
    band = next(item for item in descriptor.channels if item.name == channel)
    assert band.native_support_m == native
    assert band.delivered_spacing_m == delivered


def test_landsat_l2_temperature_is_not_a_second_thermal_band_or_full_spectrum():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("LANDSAT_8", "C2_L2SP")
    assert product is not None
    assert "ST_B11" not in {band.name for band in product.channels}
    assert "TIR" not in product.measured_regions
    result = route(
        contract(("ST_B10",), unit="K"),
        source("LANDSAT_8", "C2_L2SP", ("ST_B10",)),
        regions=("TIR",),
    )
    assert result.status == "UNSUPPORTED"
    assert (
        route(
            contract(("ST_B10",), unit="K"),
            source("LANDSAT_8", "C2_L2SP", ("ST_B10",)),
            quantity_kinds=("surface_temperature",),
        ).status
        == "READY"
    )


def test_sentinel3_land_parameters_do_not_supply_21_surface_reflectance_bands():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("SENTINEL_3_OLCI", "OL_2_LFR")
    assert product is not None
    assert {band.name for band in product.channels} == {"RC681", "RC865", "GIFAPAR", "OTCI", "IWV"}
    assert product.measured_regions == ()
    result = route(
        contract(("RC681",)),
        source("SENTINEL_3_OLCI", "OL_2_LFR", ("RC681",)),
        quantity_kinds=("surface_reflectance",),
    )
    assert result.status == "UNSUPPORTED"


@pytest.mark.parametrize("acquired", [None, date(2008, 4, 1), date(2019, 1, 1)])
def test_aster_swir_requires_a_usable_historical_acquisition(acquired):
    result = route(
        contract(("B04",)),
        source("ASTER", "AST_07XT", ("B04",), acquired_on=acquired),
        regions=("SWIR",),
    )
    assert result.status == ("DIAGNOSTIC_ONLY" if acquired is None else "UNSUPPORTED")


def test_aster_advisory_does_not_discard_independent_vnir_or_tir():
    assert (
        route(contract(("B01",)), source("ASTER", "AST_07XT", ("B01",)), regions=("VNIR",)).status
        == "READY"
    )
    assert (
        route(
            contract(("B11",), unit="1"), source("ASTER", "AST_05", ("B11",)), regions=("TIR",)
        ).status
        == "READY"
    )


def test_aster_pre_failure_swir_still_requires_scene_quality_in_saturation_interval():
    result = route(
        contract(("B04",)),
        source("ASTER", "AST_07XT", ("B04",), acquired_on=date(2007, 8, 1)),
        regions=("SWIR",),
    )
    assert result.status == "DIAGNOSTIC_ONLY"
    assert any("saturation" in item for item in result.reasons)


def test_sar_corrections_are_not_inferred_from_the_product_name():
    result = route(
        contract(("HH",)),
        source("ALOS_1_PALSAR", "ASF_RTC", ("HH",)),
        sar_calibrated=True,
        sar_terrain_corrected=True,
        sar_encoding="linear_power",
    )
    assert result.status == "DIAGNOSTIC_ONLY"
    assert any("calibration" in item for item in result.reasons)
    assert any("terrain" in item for item in result.reasons)


def test_explicit_uncorrected_sar_requests_processing_instead_of_a_success():
    from mining_pipeline.core.remote_sensing.satellite_catalog import SARDeclaration

    result = route(
        contract(("VV",)),
        source(
            "SENTINEL_1",
            "L1_GRD",
            ("VV",),
            sar=SARDeclaration(
                calibrated=False, terrain_corrected=False, convention="sigma0", encoding="amplitude"
            ),
        ),
        sar_calibrated=True,
        sar_terrain_corrected=True,
        sar_encoding="linear_power",
    )
    assert result.status == "NEEDS_PROCESSING"
    assert len(result.reasons) >= 3


def test_radar_prerequisites_cannot_be_satisfied_by_optical_inputs():
    assert route(sar_calibrated=True).status == "UNSUPPORTED"


def test_asf_bundled_dem_is_not_a_palsar_observation_or_new_12m_terrain():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("ALOS_1_PALSAR", "ASF_RTC_AUX_DEM")
    assert product is not None
    assert product.role == "rtc_auxiliary_terrain"
    assert product.channels[0].native_support_m is None
    assert product.measured_regions == ()
    result = route(
        contract(("DEM",), unit="m"),
        source("ALOS_1_PALSAR", "ASF_RTC_AUX_DEM", ("DEM",)),
        terrain_analysis=True,
    )
    assert result.status == "DIAGNOSTIC_ONLY"
    assert any("vertical datum" in item for item in result.reasons)


def test_declared_auxiliary_dem_can_support_explicit_terrain_use_at_source_resolution():
    data = contract(
        ("DEM",),
        unit="m",
        spatial=SpatialDeclaration(
            source_crs="EPSG:4326",
            processing_crs="EPSG:32649",
            coordinate_convention="easting,northing,height",
            horizontal_unit="m",
            vertical_unit="m",
            processing_vertical_datum="WGS 84 ellipsoid; provider EGM96 geoid conversion recorded",
            native_resolution=(30.0, 30.0),
            support_kind="grid",
        ),
    )
    result = route(
        data, source("ALOS_1_PALSAR", "ASF_RTC_AUX_DEM", ("DEM",)), terrain_analysis=True
    )
    assert result.status == "READY"
    assert data.spatial.native_resolution == (30.0, 30.0)
    assert result.available_regions == ()
    assert any("dependent" in item.casefold() for item in result.limitations)


def test_rights_are_evaluated_separately_from_supported_scientific_processing():
    result = route(regions=("VNIR",), commercial_use=True)
    assert result.status == "READY"
    assert result.rights_status == "UNRECORDED"


def test_known_rights_require_exact_policy_and_version_and_retain_conditions():
    from pydantic import ValidationError

    from mining_pipeline.core.remote_sensing.satellite_catalog import SatelliteRightsDeclaration

    with pytest.raises(ValidationError, match="policy"):
        SatelliteRightsDeclaration(commercial_use="allowed")
    rights = SatelliteRightsDeclaration(
        access="registered",
        commercial_use="conditional",
        redistribution="conditional",
        terms_url="https://earth.jaxa.jp/en/data/policy/",
        policy_version="2026-10-05 capture",
        checked_on=date(2026, 10, 5),
        conditions=("Advance commercial-use notification to JAXA",),
    )
    result = route(descriptor=source(rights=rights), commercial_use=True)
    assert result.status == "READY"
    assert result.rights_status == "CONDITIONS_PENDING"
    assert result.rights_conditions == rights.conditions


def test_scientific_and_access_identity_are_both_bound_to_the_route_fingerprint():
    result = route()
    changed = route(descriptor=source(product_version="another-version"))
    assert result.contract_fingerprint == changed.contract_fingerprint
    assert result.routing_fingerprint != changed.routing_fingerprint


def test_catalogue_models_are_immutable_and_validate_copy_updates():
    from pydantic import ValidationError

    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("SENTINEL_2", "L2A")
    assert product is not None
    with pytest.raises(ValidationError):
        attribute = "native_support_m"
        setattr(product.channels[0], attribute, 0.0)
    with pytest.raises(ValidationError):
        product.channels[0].model_copy(update={"native_support_m": float("nan")})


def test_unrequested_unknown_units_do_not_discard_supported_independent_channels():
    data = contract(("B04", "B11")).model_copy(
        update={
            "quantities": (
                QuantityDeclaration(name="B04", unit="1"),
                QuantityDeclaration(name="B11"),
            )
        }
    )
    assert route(data, source(channels=("B04", "B11")), regions=("VNIR",)).status == "READY"
    assert (
        route(data, source(channels=("B04", "B11")), regions=("SWIR",)).status == "DIAGNOSTIC_ONLY"
    )


def test_known_digital_counts_require_calibration_and_are_not_physical_reflectance():
    assert route(contract(unit="DN"), regions=("VNIR",)).status == "NEEDS_PROCESSING"


def test_aster_quantity_request_cannot_bypass_the_swir_historical_gate():
    from mining_pipeline.core.remote_sensing.satellite_catalog import QuantityRequirement

    assert (
        route(
            contract(("B04",)),
            source("ASTER", "AST_07XT", ("B04",)),
            quantities=(QuantityRequirement(name="B04", unit="1"),),
        ).status
        == "UNSUPPORTED"
    )


def test_aster_saturation_quality_evidence_must_reference_a_hashed_asset():
    descriptor = source("ASTER", "AST_07XT", ("B04",), acquired_on=date(2007, 8, 1))
    assert (
        route(
            contract(("B04",)),
            descriptor.model_copy(update={"aster_swir_quality_reference": "invented"}),
            regions=("SWIR",),
        ).status
        == "DIAGNOSTIC_ONLY"
    )
    assert (
        route(
            contract(("B04",)),
            descriptor.model_copy(
                update={
                    "aster_swir_quality_reference": "metadata",
                    "aster_swir_quality_status": "pass",
                }
            ),
            regions=("SWIR",),
        ).status
        == "READY"
    )


def test_explicit_unknown_provider_cannot_establish_source_identity():
    assert route(descriptor=source(provider="unknown")).status == "DIAGNOSTIC_ONLY"


def test_olci_reduced_product_support_includes_averaging_footprint():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("SENTINEL_3_OLCI", "OL_1_ERR")
    assert product is not None
    band = product.channels[0]
    assert band.native_support_m == 300.0
    assert band.effective_support_m == 1200.0
    assert band.delivered_spacing_m == 1200.0


def test_alos2_display_compression_cannot_supply_quantitative_backscatter():
    result = route(
        contract(("HH",)), source("ALOS_2_PALSAR_2", "L3.1", ("HH",)), sar_calibrated=True
    )
    assert result.status == "UNSUPPORTED"


@pytest.mark.parametrize("sensor", ["KOMPSAT", "PLANETSCOPE", "SKYSAT", "WORLDVIEW", "GEOEYE"])
def test_commercial_family_does_not_invent_bands_or_permissions(sensor):
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product(sensor, "PRODUCT_SPECIFIC")
    assert product is not None
    assert product.channels == ()
    assert product.measured_regions == ()
    result = route(descriptor=source(sensor, "PRODUCT_SPECIFIC"), commercial_use=True)
    assert result.status == "DIAGNOSTIC_ONLY"
    assert result.rights_status == "UNRECORDED"


def test_source_and_route_roundtrip_have_stable_hashes():
    from mining_pipeline.core.remote_sensing.satellite_catalog import SatelliteSourceDescriptor

    descriptor = source()
    reloaded = SatelliteSourceDescriptor.model_validate_json(descriptor.model_dump_json())
    assert (
        route(descriptor=descriptor).routing_fingerprint
        == route(descriptor=reloaded).routing_fingerprint
    )


def test_terms_url_without_policy_version_and_checked_date_is_not_known_rights():
    from mining_pipeline.core.remote_sensing.satellite_catalog import SatelliteRightsDeclaration

    result = route(
        descriptor=source(rights=SatelliteRightsDeclaration(terms_url="https://example.org/terms"))
    )
    assert result.rights_status == "UNRECORDED"


def test_prohibited_redistribution_does_not_claim_publication_permission():
    from mining_pipeline.core.remote_sensing.satellite_catalog import SatelliteRightsDeclaration

    result = route(
        descriptor=source(
            rights=SatelliteRightsDeclaration(
                redistribution="prohibited",
                terms_url="https://example.org/fixture-terms",
                policy_version="fixture-v1",
                checked_on=date(2026, 10, 5),
            )
        ),
        redistribution=True,
    )
    assert result.status == "READY"
    assert result.rights_status == "PROHIBITED"


def test_corrections_and_support_must_be_declared_for_a_ready_sar_route():
    from mining_pipeline.core.remote_sensing.satellite_catalog import SARDeclaration

    declaration = SARDeclaration(
        calibrated=True,
        terrain_corrected=True,
        noise_corrected=True,
        convention="gamma0",
        encoding="linear_power",
        terrain_source_reference="SRTMGL1",
        correction_method_reference="fixture-atbd",
        layover_shadow_mask_reference="mask",
    )
    assert (
        route(
            contract(("HH",)),
            source("ALOS_1_PALSAR", "ASF_RTC", ("HH",), sar=declaration),
            sar_calibrated=True,
            sar_noise_corrected=True,
            sar_terrain_corrected=True,
            sar_layover_shadow_mask=True,
            sar_convention="gamma0",
            sar_encoding="linear_power",
        ).status
        == "READY"
    )
    assert (
        route(
            contract(("HH",)),
            source(
                "ALOS_1_PALSAR",
                "ASF_RTC",
                ("HH",),
                sar=declaration.model_copy(update={"terrain_source_reference": None}),
            ),
            sar_terrain_corrected=True,
        ).status
        == "DIAGNOSTIC_ONLY"
    )


def test_aster_l1t_excludes_the_backward_stereo_band():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    l1t = get_product("ASTER", "AST_L1T")
    l1b = get_product("ASTER", "AST_L1B")
    assert l1t is not None and l1b is not None
    assert "B3B" not in {band.name for band in l1t.channels}
    assert "B3B" in {band.name for band in l1b.channels}


def test_wrong_physical_dimension_cannot_be_declared_ready_reflectance():
    result = route(contract(unit="K"), regions=("VNIR",))
    assert result.status == "DIAGNOSTIC_ONLY"
    assert any("unit" in item for item in result.reasons)


def test_existing_aster_quality_asset_does_not_invent_a_passed_quality_check():
    descriptor = source(
        "ASTER",
        "AST_07XT",
        ("B04",),
        acquired_on=date(2007, 8, 1),
        aster_swir_quality_reference="metadata",
    )
    assert route(contract(("B04",)), descriptor, regions=("SWIR",)).status == "DIAGNOSTIC_ONLY"


def test_unknown_product_channel_requirements_retain_diagnostic_status():
    assert (
        route(descriptor=source("UNKNOWN", "UNKNOWN", channels=()), channels=("B11",)).status
        == "DIAGNOSTIC_ONLY"
    )


def test_aster_gdem_is_separate_terrain_and_does_not_invent_metric_native_support():
    from mining_pipeline.core.remote_sensing.satellite_catalog import get_product

    product = get_product("ASTER", "ASTGTM")
    assert product is not None
    assert product.role == "terrain"
    assert product.measured_regions == ()
    assert product.channels[0].native_support_m is None
    assert (
        route(
            contract(("DEM",), unit="m"), source("ASTER", "ASTGTM", ("DEM",)), terrain_analysis=True
        ).status
        == "READY"
    )


def test_failed_historical_swir_quality_does_not_remove_independent_vnir():
    descriptor = source(
        "ASTER",
        "AST_07XT",
        ("B01", "B04"),
        acquired_on=date(2006, 1, 1),
        aster_swir_quality_status="fail",
    )
    assert route(contract(("B01", "B04")), descriptor, regions=("VNIR",)).status == "READY"
    assert route(contract(("B01", "B04")), descriptor, regions=("SWIR",)).status == "UNSUPPORTED"


def test_unknown_delivered_inventory_is_diagnostic_for_possible_sensor_capabilities():
    result = route(
        descriptor=source(channels=()), regions=("VNIR",), quantity_kinds=("surface_reflectance",)
    )
    assert result.status == "DIAGNOSTIC_ONLY"
    assert result.available_channels == ()


def test_route_records_the_actual_catalogue_and_routing_code_bytes():
    import mining_pipeline.core.remote_sensing.satellite_catalog as module

    assert (
        route().routing_code_sha256
        == hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    )
