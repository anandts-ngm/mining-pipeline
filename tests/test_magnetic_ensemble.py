import numpy as np

from mining_pipeline.core.magnetics import ensemble
from mining_pipeline.core.magnetics.contracts import CampaignSettings


def test_failed_induced_model_does_not_hide_valid_vector_scenarios(monkeypatch):
    def scalar(mesh, active, prepared, *, settings, diagnostics, **kwargs):
        return np.ones(2), np.full(3, 10.0), np.ones(2)

    def vector(mesh, active, prepared, *, settings, diagnostics, **kwargs):
        diagnostics["spherical"] = {}
        return np.full((2, 3), settings.inversion_regularization_scale), np.zeros(3), np.ones(2)

    monkeypatch.setattr(ensemble, "_scalar_inversion", scalar)
    monkeypatch.setattr(ensemble, "_vector_inversion", vector)
    fields, metadata = ensemble.run(
        None,
        np.ones(2, bool),
        {"observed": np.zeros(3), "uncertainty": np.ones(3)},
        CampaignSettings(target_epsg=32649),
        scalar=np.ones(2),
        vector=np.ones((2, 3)),
        baseline_quality={
            "scalar": {"status": "MISFIT_ABOVE_TARGET"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        scalar_options={},
    )
    assert len(metadata["members"]) == 9
    assert metadata["outcomes"]["scalar"]["accepted_members"] == 0
    assert metadata["outcomes"]["mvi"]["accepted_members"] == 9
    assert "scalar" not in fields
    np.testing.assert_allclose(
        fields["mvi"]["magnetization_amplitude_si_ensemble_max"], np.sqrt(3) * 2
    )
    assert len([key for key in fields["mvi"] if "_member_" in key]) == 9
    np.testing.assert_allclose(
        fields["mvi"]["magnetization_amplitude_si_member_01"], np.sqrt(3) * 0.5
    )


def test_nonfinite_models_cannot_produce_an_uncertainty_envelope(monkeypatch):
    def scalar(*args, **kwargs):
        return np.array([np.nan, 1.0]), np.zeros(3), np.ones(2)

    monkeypatch.setattr(ensemble, "_scalar_inversion", scalar)
    fields, metadata = ensemble.run(
        None,
        np.ones(2, bool),
        {"observed": np.zeros(3), "uncertainty": np.ones(3)},
        CampaignSettings(target_epsg=32649),
        scalar=np.ones(2),
        vector=None,
        baseline_quality={"scalar": {"status": "FIT_TARGET_REACHED"}},
        scalar_options={},
    )
    assert metadata["outcomes"]["scalar"]["accepted_members"] == 1
    # Only the accepted baseline member survives, whole; no envelope is built from one model.
    assert set(fields["scalar"]) == {"susceptibility_si_member_05"}
    assert metadata["outcomes"]["scalar"]["member_fields"] == ["susceptibility_si_member_05"]
