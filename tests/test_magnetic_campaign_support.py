"""A fitted magnetic model cannot override its source campaign's decision exclusion."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.model_quality import magnetic_model_support


def _metadata(campaign_status="PROVISIONAL_NON_SCORING"):
    result = {
        "fit": {"scalar_normalized_rmse": 0.9, "mvi_normalized_rmse": 0.8},
        "model_quality": {
            "scalar": {"status": "FIT_TARGET_REACHED"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
    }
    if campaign_status is not None:
        result["campaign_status"] = campaign_status
    return result


@pytest.mark.parametrize("campaign_status", ["PROVISIONAL_NON_SCORING", "DATA_GAP"])
@pytest.mark.parametrize("kind,doi_state", [("scalar", "computed"), ("mvi", "not_estimated")])
def test_campaign_exclusion_preserves_successful_fit_and_real_doi(campaign_status, kind, doi_state):
    result = magnetic_model_support(_metadata(campaign_status), kind)
    assert not result.eligible
    assert result.decision_use == "diagnostic_only"
    assert result.fit_status.endswith("FIT_TARGET_REACHED")
    assert result.doi_state == doi_state
    assert campaign_status in result.decision_basis


@pytest.mark.parametrize("kind", ["scalar", "mvi"])
def test_current_production_state_is_not_deduced_from_historical_gap_text(kind):
    record = _metadata("PRODUCTION")
    record["data_gaps"] = ["A previous inversion refresh was stopped by its operator."]
    assert magnetic_model_support(record, kind).eligible


@pytest.mark.parametrize("kind", ["scalar", "mvi"])
def test_legacy_numerical_support_does_not_claim_campaign_production_readiness(kind):
    result = magnetic_model_support(_metadata(None), kind)
    assert result.eligible
    assert "campaign" in result.decision_basis.lower()
    assert "unrecorded" in result.decision_basis.lower()


@pytest.mark.parametrize("campaign_status", ["PROVISIONAL_NON_SCORING", "DATA_GAP"])
@pytest.mark.parametrize("previous_status", [None, "PRODUCTION"])
def test_body_rendering_preserves_current_campaign_context(
    tmp_path, monkeypatch, campaign_status, previous_status
):
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    captured = {}

    def capture(**kwargs):
        captured.update(kwargs["model_support"])
        return ()

    monkeypatch.setattr(bodies, "write_scope_bodies", capture)
    mesh = SimpleNamespace(h_gridded=np.full((8, 3), 10.0), cell_centers=np.zeros((8, 3)))
    numerical_metadata = _metadata(previous_status)
    _write_qgis_products(
        mesh,
        np.ones(8, dtype=bool),
        np.ones(8),
        np.ones(8),
        np.ones((8, 3)),
        np.ones(8),
        None,
        box(-100, -100, 100, 100),
        tmp_path,
        "block_LITERAL",
        100.0,
        CampaignSettings(target_epsg=32649, output_profile="essentials"),
        None,
        {"campaign_status": campaign_status},
        model_metadata=numerical_metadata,
    )
    assert set(captured) == {"susceptibility", "mvi_amplitude"}
    assert all(not support.eligible for support in captured.values())
    assert all(campaign_status in support.decision_basis for support in captured.values())


def test_real_body_exports_and_public_followup_keep_campaign_exclusion(tmp_path, monkeypatch):
    from shapely.geometry import box

    from mining_pipeline.core.interpretation import magnetic_followup
    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products import magnetic_inversion

    axis = np.arange(10.0, 110.0, 20.0)
    x, y, z = np.meshgrid(axis, axis, -axis, indexing="ij")
    centres = np.column_stack((x.ravel(), y.ravel(), z.ravel()))
    amplitude = 0.001 + 0.02 * np.exp(-np.sum(((centres - [50, 50, -50]) / 30) ** 2, axis=1))
    mesh = SimpleNamespace(h_gridded=np.full_like(centres, 20.0), cell_centers=centres)
    monkeypatch.setattr(magnetic_inversion, "_terrain_values", lambda x, y, *args: np.zeros_like(x))
    output = tmp_path / "inversion" / "block_LITERAL"
    output.mkdir(parents=True)
    metadata = _metadata()
    (output / "block_LITERAL_Inversion_Metadata_v01.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    magnetic_inversion._write_qgis_products(
        mesh,
        np.ones(len(centres), dtype=bool),
        amplitude,
        np.ones(len(centres)),
        np.column_stack((amplitude, np.zeros((len(centres), 2)))),
        np.ones(len(centres)),
        None,
        box(0, 0, 100, 100),
        output,
        "block_LITERAL",
        120.0,
        CampaignSettings(target_epsg=32649, output_profile="essentials"),
        None,
        {"campaign_status": "PROVISIONAL_NON_SCORING"},
        doi_index=np.full(len(centres), 0.1),
        model_metadata=_metadata(None),
    )
    document = json.loads((output / "block_LITERAL_Inversion_Bodies_v01.json").read_text())
    assert document["bodies"]
    assert all(body["decision_use"] == "diagnostic_only" for body in document["bodies"])
    assert all(
        part["decision_use"] == "diagnostic_only"
        for body in document["bodies"]
        for part in body["parts"]
    )
    scene_records = bodies.load_bodies(tmp_path / "inversion")
    assert scene_records
    assert all(body["decision_use"] == "diagnostic_only" for body in scene_records)
    parts = magnetic_followup.load_parts(tmp_path)
    assert not parts.empty
    assert set(parts.decision_use) == {"diagnostic_only"}
    collars, notes = magnetic_followup.propose_collars(parts, None, crs=32649)
    assert collars.empty and notes
    assert all("PROVISIONAL_NON_SCORING" in note for note in notes)
