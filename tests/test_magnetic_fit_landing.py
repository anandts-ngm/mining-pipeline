"""A smooth magnetic fit is converged at its target misfit, not left where its cooling first
crossed it."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.solvers import (
    _landed,
    _Run,
    _scalar_inversion,
    _vector_inversion,
)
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
    # A settled fit: the refining fit kept starts beside it, so the optimiser's own tolerances
    # may stop it before the objective test does, but never its iteration limit or the cooling.
    assert record["stop_reason"] in {"objective_settled", "optimizer_tolerance"}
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


class _Fitted:
    """What a magnetic ``fit_at`` returns, as ``solvers._landed`` reads it."""

    def __init__(self, beta, phi_d, phi_m, settled=True):
        self.model = np.full(4, beta)
        self.problem = type("Problem", (), {"phi_d": phi_d, "phi_m": phi_m})()
        self.optimizer = type("Optimizer", (), {"iter": 10 if settled else 50, "maxIter": 50})()
        self._phi_m = phi_m

    def history_record(self):
        return {"phi_m": [self._phi_m]}


class _Path:
    def __init__(self, betas, phi_d):
        self.beta, self.phi_d = list(betas), list(phi_d)

    def record(self):
        return {"beta": self.beta, "phi_d": self.phi_d}


def test_a_magnetic_fit_takes_the_smoothest_settled_fit_at_its_target():
    """A magnetic fit's trade-off is chosen as the DC/IP fits' is (``core/trade_off.py``): from
    the cooling's first trade-off down, not from where its cooling stopped, so a cooling run on
    to 1e-12 keeps the smoothest settled fit that meets the target, near 5."""

    target = 100.0

    def nrms(beta):
        return float(np.sqrt(0.3 + 0.7 * np.sqrt(beta / 5.0)))

    calls = []

    def fit_at(trial, begin):
        calls.append(trial)
        return _Fitted(trial, target * nrms(trial) ** 2, 10.0 / np.sqrt(trial))

    last = _Fitted(1e-12, 0.9 * target, 1e6)
    path = _Path([500.0 / 2.0**k for k in range(48)], [0.9 * target] * 48)
    cooled = _Run(last.model, last.optimizer, last.problem, [], None, path)
    run, record = _landed(
        fit_at, cooled, target, start=np.zeros(4), reference_misfit=lambda: 50.0 * target
    )
    assert record["rule"] == "landed_at_target" and record["reached"]
    assert record["searched_from"] == "the smooth side"
    assert calls[0] == pytest.approx(500.0) and min(calls) > 1e-2
    assert 3.0 < record["beta"] < 8.0 and run.model[0] == pytest.approx(record["beta"])
    assert record["cooled"]["beta"][-1] < 1e-11
