"""A smooth magnetic fit is converged at its target misfit, not left where its cooling first
crossed it."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.solvers import _scalar_inversion, _vector_inversion
from tests.helpers.magnetics import synthetic_block

EPSG = 32649


def _noisy_block():
    """The synthetic block's readings with 1 nT noise, the uncertainty they are given."""

    mesh, active, prepared = synthetic_block()
    prepared["observed"] = prepared["observed"] + np.random.default_rng(11).normal(0.0, 1.0, 9)
    return mesh, active, prepared


def _nrms(prepared, predicted) -> float:
    residual = (prepared["observed"] - predicted) / prepared["uncertainty"]
    return float(np.sqrt(np.mean(residual**2)))


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_a_smooth_fit_ends_at_its_target_and_records_the_search(kind):
    mesh, active, prepared = _noisy_block()
    settings = CampaignSettings(
        target_epsg=EPSG, inversion_irls_iterations=0, inversion_max_iterations=40
    )
    diagnostics: dict = {}
    invert = _scalar_inversion if kind == "scalar" else _vector_inversion
    _model, predicted, _sensitivity = invert(
        mesh, active, prepared, diagnostics=diagnostics, settings=settings
    )
    record = diagnostics if kind == "scalar" else diagnostics["cartesian"]
    search = record["trade_off"]
    assert search["rule"] == "landed_at_target" and search["reached"]
    # Halving the trade-off left the cooled fit wherever its last step fell, under the target.
    assert search["cooled_normalised_rms"] <= 1.0
    assert _nrms(prepared, predicted) == pytest.approx(1.0, abs=0.05)
    assert record["stop_reason"] == "objective_settled"
    assert record["beta"] == pytest.approx(search["beta"])
    # The history is the kept fit's own; the cooling that led to it is in the search's record.
    assert len(record["history"]["phi_d"]) == record["iterations"]
    assert len(search["cooled"]["phi_d"]) >= 1
    assert search["cooled"]["phi_d"][-1] <= len(prepared["observed"])


def test_a_sparse_or_fixed_fit_is_not_searched():
    mesh, active, prepared = _noisy_block()
    settings = CampaignSettings(target_epsg=EPSG, inversion_max_iterations=20)
    fixed: dict = {}
    _scalar_inversion(
        mesh, active, prepared, diagnostics=fixed, settings=settings, irls_iterations=0, beta=1e3
    )
    assert fixed["trade_off"] == {"rule": "fixed"}
    sparse: dict = {}
    _scalar_inversion(
        mesh, active, prepared, diagnostics=sparse, settings=settings, irls_iterations=2
    )
    assert sparse["trade_off"] == {"rule": "irls"}
