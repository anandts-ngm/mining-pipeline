"""Numerical contracts must load and validate without documentation archives."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from mining_pipeline.core import methodology
from mining_pipeline.core.methodology import (
    MethodologyError,
    load_phase04_migration_contract,
    load_terrain_profiles,
    methodology_resource_bytes,
)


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


def test_scoring_contract_retains_legacy_compatibility():
    contract = load_phase04_migration_contract()
    current = hashlib.sha256(methodology_resource_bytes("phase04_migration.json")).hexdigest()
    assert contract.compatible_authority_sha256s == (
        "ea4493c405f8b27af8fd3e627d7004c3743c5e96137b8dd13eaa9ccdbdb7fa7c",
    )
    assert current not in contract.compatible_authority_sha256s


def test_contract_loaders_do_not_depend_on_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_terrain_profiles().format_version == "2.0.0"
    assert load_phase04_migration_contract().phase_id == "04"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "payload", [b'{"format_version":"2.0.0","format_version":"2.0.0"}', b"not json"]
)
def test_runtime_contracts_reject_malformed_json(monkeypatch, payload):
    monkeypatch.setattr(methodology, "methodology_resource_bytes", lambda filename: payload)
    with pytest.raises(MethodologyError, match="JSON is invalid"):
        load_terrain_profiles()


def test_only_active_processing_resources_remain():
    root = Path(__file__).resolve().parents[1] / "config" / "methodology"
    assert {p.name for p in root.iterdir()} == {
        "execution_policy.json",
        "phase04_migration.json",
        "terrain_profiles.json",
    }


def test_terrain_profiles_keep_each_product_on_its_own_surface_and_datum():
    profiles = {p.product_id: p for p in load_terrain_profiles().dem_profiles}
    assert {k: (p.surface_type, p.vertical_datum) for k, p in profiles.items()} == {
        "COPERNICUS_GLO30": ("DSM", "EGM2008"),
        "GEDTM30": ("estimated_DTM", "EGM2008"),
        "ALOS_AW3D30": ("DSM", "EGM96"),
    }
    assert {
        (p.clip_buffer_m, p.contour_interval_m, p.stream_threshold_cells, p.minimum_basin_area_ha)
        for p in profiles.values()
    } == {(5000, 20.0, 1000, 25.0)}
