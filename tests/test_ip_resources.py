"""IP Jacobian admission preserves scientific controls and resolved cache identities."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core import resource_budget
from mining_pipeline.core.ip import inversion
from mining_pipeline.core.ip.contracts import Settings3D
from mining_pipeline.core.ip.solvers import FitResult


def _fitted_models():
    fit = FitResult(np.zeros(1), np.zeros(1), np.zeros(1), {})
    return inversion.ElectricalModels(
        fit, fit, None, np.zeros(1), np.zeros(1), {}, np.ones(1), np.ones(1), 1.0
    )


def test_explicit_oversized_dense_jacobian_fails_before_simulation_allocation(monkeypatch):
    from discretize import TensorMesh

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 1024)

    def unexpected_allocation(*args, **kwargs):
        raise AssertionError("oversized dense simulation was allocated before admission")

    monkeypatch.setattr(inversion, "simulation_classes", unexpected_allocation)
    with pytest.raises(MemoryError, match="dense|Jacobian"):
        inversion.solve_models(
            TensorMesh([[(1.0, 10)]] * 3),
            np.ones(1000, bool),
            SimpleNamespace(nD=1000),
            SimpleNamespace(nD=1000),
            None,
            None,
            Settings3D(sensitivity_mode="dense"),
            100.0,
        )


def test_low_memory_auto_selects_bounded_without_changing_physical_controls(monkeypatch):
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 50000)
    captured = []
    expected = _fitted_models()

    def inspect(mesh, active, survey, ip_survey, frame, ip_frame, settings, rho, **kwargs):
        captured.append(settings)
        return expected

    monkeypatch.setattr(inversion, "_solve_models", inspect)
    settings = Settings3D(sensitivity_mode="auto", doi=True, sensitivity_ensemble=True)
    result = inversion.solve_models(
        SimpleNamespace(dim=3, nN=100),
        np.ones(100, bool),
        SimpleNamespace(nD=1000),
        SimpleNamespace(nD=500),
        None,
        None,
        settings,
        100.0,
    )
    assert captured[0].sensitivity_mode == "bounded"
    assert 1 <= captured[0].sensitivity_batch_rows < settings.sensitivity_batch_rows
    assert (
        replace(
            captured[0],
            sensitivity_mode="auto",
            sensitivity_batch_rows=settings.sensitivity_batch_rows,
        )
        == settings
    )
    assert result.resources["sensitivity_storage_requested"] == "auto"
    assert result.resources["sensitivity_dtype"] == "float64"
    assert result.resources["factorization_memory_bound"] is None


def test_bounded_rows_are_sized_on_the_mesh_the_potential_is_solved_on(monkeypatch, tmp_path):
    """A row of the Jacobian has a column per model cell, and is assembled from fields on the
    nodes of the finer mesh the potential is solved on."""

    from mining_pipeline.core.ip.resources import admit_sensitivities

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 10**9)
    settings = Settings3D(sensitivity_mode="bounded", sensitivity_directory=tmp_path)
    surveys = (SimpleNamespace(nD=1000), SimpleNamespace(nD=500))
    model = (SimpleNamespace(dim=3, nN=100), np.ones(100, bool))
    _, own = admit_sensitivities(*model, *surveys, settings)
    _, finer = admit_sensitivities(*model, *surveys, settings, solved_on=SimpleNamespace(nN=400))
    assert own["sensitivity_row_working_bytes"] == 8 * (2 * 100 + 3 * 100)
    assert finer["sensitivity_row_working_bytes"] == 8 * (2 * 100 + 3 * 400)
    assert finer["sensitivity_kernel_bytes"] == own["sensitivity_kernel_bytes"] == 1000 * 100 * 8


def test_resolved_memory_mode_and_batch_enter_checkpoint_identity(monkeypatch):
    from mining_pipeline.core.ip.checkpoints import fingerprint

    captured = []
    fitted = _fitted_models()

    def inspect(mesh, active, survey, ip_survey, frame, ip_frame, settings, rho, **kwargs):
        captured.append(fingerprint(settings, [active]))
        return fitted

    monkeypatch.setattr(inversion, "_solve_models", inspect)
    settings = Settings3D(sensitivity_mode="auto")
    for available in (50_000, 100_000, 10_000_000, 20_000_000):
        monkeypatch.setattr(
            resource_budget, "available_memory_bytes", lambda available=available: available
        )
        inversion.solve_models(
            SimpleNamespace(dim=3, nN=100),
            np.ones(100, bool),
            SimpleNamespace(nD=1000),
            SimpleNamespace(nD=500),
            None,
            None,
            settings,
            100.0,
        )
    assert len(set(captured[:3])) == 3
    assert captured[2] == captured[3]


@pytest.mark.parametrize(
    ("available", "free_disk", "error", "message"),
    [(1000, 10**9, MemoryError, "one bounded"), (10**9, 1, OSError, "disk space")],
)
def test_bounded_capacity_failure_precedes_numerical_work(
    monkeypatch, available, free_disk, error, message
):
    from mining_pipeline.core.ip import resources

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: available)
    monkeypatch.setattr(resources.shutil, "disk_usage", lambda _: SimpleNamespace(free=free_disk))

    def unexpected_work(*args, **kwargs):
        raise AssertionError("numerical work began without bounded workspace capacity")

    monkeypatch.setattr(inversion, "_solve_models", unexpected_work)
    with pytest.raises(error, match=message):
        inversion.solve_models(
            SimpleNamespace(dim=3, nN=100),
            np.ones(100, bool),
            SimpleNamespace(nD=1000),
            SimpleNamespace(nD=500),
            None,
            None,
            Settings3D(sensitivity_mode="bounded"),
            100.0,
        )
