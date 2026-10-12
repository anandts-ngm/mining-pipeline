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
    assert contract.format_version == "1.7.0"
    sentinel = contract.sentinel_profile
    assert sentinel.input_numbers == (74, 77, 78)
    assert sentinel.operation == "reproject-and-clip"
    assert sentinel.clip_buffer_m == 1000
    safe = contract.supplementary_sentinel_safe
    assert safe.source_sha256 == "8c1134357c149e76921cc275636f2d82608cacfd88d85d55d882a1f27bcf62eb"
    assert safe.source_size_bytes == 1098751535
    assert safe.target_resolution_m == 10
    assert safe.clip_buffer_m == 1000
    basemaps = {item.input_number: item for item in contract.basemap_assets}
    assert basemaps[75].operation == "reproject-full-extent"
    assert basemaps[75].clip_buffer_m is None
    assert basemaps[76].operation == "reproject-and-clip"
    assert basemaps[76].clip_buffer_m == 1000
    profiles = {item.profile_id: item for item in contract.dem_profiles}
    primary = profiles["copernicus-glo30-support-v1"]
    assert primary.clip_buffer_m == 5000
    assert primary.contour_interval_m == 20
    assert primary.stream_threshold_cells == 1000
    assert primary.minimum_basin_area_ha == 25
    assert primary.sink_treatment == "fill-depressions"
    assert profiles["aster-gdem-30m-support-v1"].vector_hydrology is False
    assert profiles["aster-gdem-30m-support-v1"].contour_interval_m is None
    assert not any("palsar" in key for key in profiles)
    assert primary.product_id == "COPERNICUS_GLO30" and primary.surface_type == "DSM"
    assert profiles["gedtm30-support-v1"].surface_type == "estimated_DTM"
    assert profiles["alos-aw3d30-support-v1"].vertical_datum == "EGM96"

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
