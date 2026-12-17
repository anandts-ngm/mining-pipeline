"""Numerical contracts must load and validate without documentation archives."""

from __future__ import annotations

from pathlib import Path

import pytest

from mining_pipeline.core import methodology
from mining_pipeline.core.methodology import (
    MethodologyError,
    load_terrain_profiles,
)


def test_contract_loaders_do_not_depend_on_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_terrain_profiles().format_version == "2.0.0"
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
        "alteration_types.json",
        "deposit_models.json",
        "element_scales.json",
        "execution_policy.json",
        "grade_tonnage_models.json",
        "mine_economics.json",
        "mineral_systems.json",
        "processing_standard.json",
        "terrain_profiles.json",
        "trench_log_layouts.json",
        "validation_protocol.json",
        "validation_scorecard.json",
    }


def test_terrain_profiles_keep_each_product_on_its_own_surface_and_datum():
    profiles = {p.product_id: p for p in load_terrain_profiles().dem_profiles}
    assert {k: (p.surface_type, p.vertical_datum) for k, p in profiles.items()} == {
        "COPERNICUS_GLO30": ("DSM", "EGM2008"),
        "GEDTM30": ("estimated_DTM", "EGM2008"),
        "ALOS_AW3D30": ("DSM", "EGM96"),
    }
    assert {p.clip_buffer_m for p in profiles.values()} == {5000}
