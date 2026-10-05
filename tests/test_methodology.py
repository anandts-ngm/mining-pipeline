"""Numerical contracts must load and validate without documentation archives."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from mining_pipeline.core import methodology
from mining_pipeline.core.methodology import (
    MethodologyError,
    load_phase02_processing_contract,
    load_phase04_migration_contract,
    methodology_resource_bytes,
)


def test_phase02_numerical_parameters_are_preserved() -> None:
    from mining_pipeline.core.terrain.hydrology import HydrologyParams
    from mining_pipeline.phases import phase02_remote_sensing

    contract = load_phase02_processing_contract()
    assert contract.scientific_use == "support-evidence-only"
    assert contract.format_version == "1.5.0"
    sentinel = contract.sentinel_profile
    assert sentinel.input_numbers == (74, 77, 78)
    assert sentinel.operation == "reproject-and-clip"
    assert sentinel.clip_buffer_m == 1000
    safe = contract.supplementary_sentinel_safe
    assert safe.source_sha256 == "8c1134357c149e76921cc275636f2d82608cacfd88d85d55d882a1f27bcf62eb"
    assert safe.source_size_bytes == 1098751535
    assert safe.target_resolution_m == 10
    assert safe.clip_buffer_m == 1000
    kompsat = contract.kompsat_profile
    assert kompsat.input_numbers == (24, 28, 32, 36, 40)
    assert kompsat.rpc_dem_input_number == 12
    assert kompsat.clip_buffer_m == 1000
    assert kompsat.pan_resolution_m == 1.0
    assert kompsat.multispectral_resolution_m == 4.0
    assert kompsat.multispectral_band_order == ("BLUE", "GREEN", "RED", "NIR")
    assert kompsat.pansharpen_method == "Brovey-RGB"
    assert not kompsat.external_egress_allowed
    assert not kompsat.external_publication_allowed
    basemaps = {item.input_number: item for item in contract.basemap_assets}
    assert basemaps[75].operation == "reproject-full-extent"
    assert basemaps[75].clip_buffer_m is None
    assert basemaps[76].operation == "reproject-and-clip"
    assert basemaps[76].clip_buffer_m == 1000
    profiles = {item.input_number: item for item in contract.dem_profiles}
    primary = profiles[12]
    assert primary.clip_buffer_m == 5000
    assert primary.contour_interval_m == 20
    assert primary.stream_threshold_cells == 1000
    assert primary.minimum_basin_area_ha == 25
    assert primary.sink_treatment == "fill-depressions"
    assert profiles[9].vector_hydrology is False
    assert profiles[9].contour_interval_m is None

    # The versioned contract freezes the current support-only implementation rather than
    # creating a second, drifting parameter source.
    params = HydrologyParams()
    assert sentinel.clip_buffer_m == phase02_remote_sensing._SENTINEL_CLIP_M
    assert primary.clip_buffer_m == phase02_remote_sensing._DEM_CLIP_M
    assert basemaps[76].clip_buffer_m == phase02_remote_sensing._BASEMAP_CLIP_M
    assert params.contour_interval_m == primary.contour_interval_m
    assert params.stream_threshold_cells == primary.stream_threshold_cells
    assert params.min_basin_area_ha == primary.minimum_basin_area_ha


def test_prospect_weights_and_class_bands_are_preserved():
    contract = load_phase04_migration_contract()
    assert [(c.criterion_id, c.maximum_points) for c in contract.criteria] == [
        ("geology", 20),
        ("occurrence", 15),
        ("geochemistry", 20),
        ("remote_sensing", 15),
        ("structure", 10),
        ("deposit_model_fit", 10),
        ("access", 5),
        ("confidence", 5),
    ]
    assert [(b.class_id, b.minimum_score, b.maximum_score) for b in contract.class_bands] == [
        ("A", 75, 100),
        ("B", 55, 74),
        ("C", 35, 54),
        ("D", 0, 34),
    ]
    changed = contract.model_dump(mode="python")
    changed["criteria"][0]["maximum_points"] = 19
    with pytest.raises(ValidationError, match="adopted desktop matrix"):
        type(contract).model_validate(changed)


def test_scoring_identity_binds_the_active_contract_and_retains_legacy_compatibility():
    contract = load_phase04_migration_contract()
    assert (
        contract.authority_sha256
        == hashlib.sha256(methodology_resource_bytes("phase04_migration.json")).hexdigest()
    )
    assert contract.compatible_authority_sha256s == (
        "ea4493c405f8b27af8fd3e627d7004c3743c5e96137b8dd13eaa9ccdbdb7fa7c",
    )
    assert contract.authority_sha256 not in contract.compatible_authority_sha256s


def test_contract_loaders_do_not_depend_on_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_phase02_processing_contract().phase_id == "02"
    assert load_phase04_migration_contract().phase_id == "04"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("payload", [b'{"phase_id":"02","phase_id":"04"}', b"not json"])
def test_runtime_contracts_reject_malformed_json(monkeypatch, payload):
    monkeypatch.setattr(methodology, "methodology_resource_bytes", lambda filename: payload)
    with pytest.raises(MethodologyError, match="JSON is invalid"):
        load_phase02_processing_contract()


def test_only_active_processing_resources_remain():
    root = Path(__file__).resolve().parents[1] / "config" / "methodology"
    assert {p.name for p in root.iterdir()} == {
        "execution_policy.json",
        "phase02_processing.json",
        "phase04_migration.json",
    }
