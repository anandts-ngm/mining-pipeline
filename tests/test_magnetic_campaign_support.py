"""A fitted magnetic model cannot override its source campaign's decision exclusion, unless the
licence accepted its provisional campaigns for decision use."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

ACCEPTANCE = {
    "accepted_on": "2026-11-05",
    "basis": "Owner decision of 5 November 2026: the licence's magnetic data are walking surveys.",
}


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


def _accepted(campaign_status="PROVISIONAL_NON_SCORING"):
    return {**_metadata(campaign_status), "provisional_decision_use": dict(ACCEPTANCE)}


def _rendered_support(tmp_path, monkeypatch, context, model_metadata):
    """The decision support the body writer is given for each quantity of one rendered scope."""

    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    captured = {}

    def capture(**kwargs):
        captured.update(kwargs["model_support"])
        return ()

    monkeypatch.setattr(bodies, "write_scope_bodies", capture)
    mesh = SimpleNamespace(h_gridded=np.full((8, 3), 10.0), cell_centers=np.zeros((8, 3)))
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
        context,
        model_metadata=model_metadata,
    )
    assert set(captured) == {"susceptibility", "mvi_amplitude"}
    return captured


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


@pytest.mark.parametrize("kind,doi_state", [("scalar", "computed"), ("mvi", "not_estimated")])
def test_an_accepted_provisional_campaign_lets_a_fitted_model_support_decisions(kind, doi_state):
    result = magnetic_model_support(_accepted(), kind)
    assert result.eligible
    assert result.fit_status.endswith("FIT_TARGET_REACHED")
    assert result.doi_state == doi_state
    assert "excludes decision use" not in result.decision_basis
    assert (
        "The source campaign is PROVISIONAL_NON_SCORING and was accepted for decision use on "
        "2026-11-05." in result.decision_basis
    )
    assert result.decision_basis.endswith(ACCEPTANCE["basis"])


@pytest.mark.parametrize("kind", ["scalar", "mvi"])
def test_a_data_gap_campaign_is_never_accepted(kind):
    result = magnetic_model_support(_accepted("DATA_GAP"), kind)
    assert not result.eligible
    assert "source campaign DATA_GAP excludes decision use" in result.decision_basis
    assert "accepted" not in result.decision_basis


def test_an_accepted_campaign_s_models_still_answer_for_their_fit_and_doi():
    unfitted = _accepted()
    unfitted["model_quality"]["scalar"]["status"] = "MISFIT_ABOVE_TARGET"
    result = magnetic_model_support(unfitted, "scalar")
    assert not result.eligible
    assert result.decision_basis.startswith("scalar susceptibility fit MISFIT_ABOVE_TARGET.")

    failed_doi = _accepted()
    failed_doi["depth_of_investigation"] = {"status": "FAILED", "reason": "the pair diverged"}
    result = magnetic_model_support(failed_doi, "scalar")
    assert not result.eligible
    assert result.doi_state == "failed"
    assert "excludes decision use" not in result.decision_basis


@pytest.mark.parametrize(
    "recorded",
    [
        {"accepted_on": "2026-11-05"},
        {"accepted_on": "5 November 2026", "basis": "owner decision"},
        {"accepted_on": "2026-11-05", "basis": "  "},
        "accepted",
    ],
)
def test_an_incomplete_recorded_acceptance_accepts_nothing(recorded):
    record = {**_metadata(), "provisional_decision_use": recorded}
    result = magnetic_model_support(record, "scalar")
    assert not result.eligible
    assert "source campaign PROVISIONAL_NON_SCORING excludes decision use" in result.decision_basis


def test_an_acceptance_adds_nothing_to_a_production_campaign():
    result = magnetic_model_support(_accepted("PRODUCTION"), "scalar")
    assert result.eligible
    assert (
        result.decision_basis
        == magnetic_model_support(_metadata("PRODUCTION"), "scalar").decision_basis
    )


@pytest.mark.parametrize(
    "acceptance",
    [
        {"accepted_on": "2026-11-05"},
        {"basis": "owner decision"},
        {"accepted_on": "2026-13-05", "basis": "owner decision"},
        {"accepted_on": "2026-11-05", "basis": "owner decision", "scope": "walking"},
    ],
)
def test_campaign_settings_refuse_an_incomplete_acceptance(acceptance):
    with pytest.raises(MagneticCampaignError, match="provisional_decision_use"):
        CampaignSettings(target_epsg=32649, provisional_decision_use=acceptance)


@pytest.mark.parametrize("campaign_status", ["PROVISIONAL_NON_SCORING", "DATA_GAP"])
@pytest.mark.parametrize("previous_status", [None, "PRODUCTION"])
def test_body_rendering_preserves_current_campaign_context(
    tmp_path, monkeypatch, campaign_status, previous_status
):
    captured = _rendered_support(
        tmp_path, monkeypatch, {"campaign_status": campaign_status}, _metadata(previous_status)
    )
    assert all(not support.eligible for support in captured.values())
    assert all(campaign_status in support.decision_basis for support in captured.values())


def test_body_rendering_takes_the_acceptance_from_the_current_campaign(tmp_path, monkeypatch):
    """The acceptance the run declares qualifies its bodies; one recorded with the numerical
    model but no longer declared does not."""

    current = {"campaign_status": "PROVISIONAL_NON_SCORING", "provisional_decision_use": ACCEPTANCE}
    declared = _rendered_support(tmp_path, monkeypatch, current, _metadata(None))
    assert all(support.eligible for support in declared.values())
    assert all(ACCEPTANCE["basis"] in support.decision_basis for support in declared.values())

    withdrawn = _rendered_support(
        tmp_path, monkeypatch, {"campaign_status": "PROVISIONAL_NON_SCORING"}, _accepted()
    )
    assert all(not support.eligible for support in withdrawn.values())


def test_only_a_walked_block_s_record_carries_the_acceptance(tmp_path, monkeypatch):
    """The licence accepts its walking surveys. A flown block inverted in the same campaign,
    provisional for reasons of its own, is judged on the campaign's status alone."""

    from discretize import TensorMesh

    from mining_pipeline.core.magnetics import base_fits
    from mining_pipeline.core.magnetics import numerical_inversion as driver
    from mining_pipeline.core.magnetics.inversion_scopes import GROUND_SCOPE_PREFIX
    from tests.test_magnetic_field_basis import _frame

    frame = _frame()
    walked = f"{GROUND_SCOPE_PREFIX}B01"
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *_a: ([("regional", frame, 100, True, None), (walked, frame, 100, False, None)], ()),
    )
    mesh = TensorMesh([[40.0], [40.0], [40.0]], x0=(685_504, 5_452_360.7, -60))
    monkeypatch.setattr(driver, "_mesh", lambda *_a: (mesh, np.ones(1, dtype=bool)))
    monkeypatch.setattr(driver.constraint_models, "build_for_scope", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        base_fits, "estimate_scalar_doi", lambda *_a, **_kw: ({}, {"status": "DISABLED"})
    )
    monkeypatch.setattr(
        base_fits,
        "_scalar_inversion",
        lambda _m, _a, prepared, **_kw: (np.array([0.03]), prepared["observed"].copy(), np.ones(1)),
    )
    rendered = {}

    def render(*args, **_kw):
        rendered[args[9]] = args[13]
        return ()

    outputs, _metrics = driver.run_inversions(
        frame,
        None,
        tmp_path,
        CampaignSettings(target_epsg=32649, provisional_decision_use=ACCEPTANCE),
        mode="scalar",
        render_products=render,
        context={"campaign_status": "PROVISIONAL_NON_SCORING"},
    )
    records = {
        path.name.removesuffix("_Inversion_Metadata_v01.json"): json.loads(path.read_text())
        for path in outputs
        if path.name.endswith("_Inversion_Metadata_v01.json")
    }
    assert set(records) == {"regional", walked}
    assert records[walked]["provisional_decision_use"] == ACCEPTANCE
    assert "provisional_decision_use" not in records["regional"]
    assert records["regional"]["campaign_status"] == "PROVISIONAL_NON_SCORING"
    assert rendered[walked].get("provisional_decision_use") == ACCEPTANCE
    assert "provisional_decision_use" not in rendered["regional"]


def test_real_body_exports_and_loaded_parts_keep_campaign_exclusion(tmp_path, monkeypatch):
    from shapely.geometry import box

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
    parts = bodies.load_parts(tmp_path)
    assert not parts.empty
    assert set(parts.decision_use) == {"diagnostic_only"}
    assert all("PROVISIONAL_NON_SCORING" in basis for basis in parts.decision_basis)
