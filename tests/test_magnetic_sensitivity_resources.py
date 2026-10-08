"""Disk sensitivities preserve the public Cartesian/spherical operator and owned-file lifetime."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.solver_resources import solver_resources
from mining_pipeline.core.magnetics.solvers import (
    _scalar_inversion,
    _survey,
    _vector_inversion,
    sensitivity_storage,
)


def _fixture():
    from discretize import TensorMesh

    mesh = TensorMesh([[20.0] * 2] * 3, x0="CCC")
    active = mesh.cell_centers[:, 2] < 0
    prepared = {
        "locations": np.array([[3.0, 4.0, 50.0], [25.0, 5.0, 55.0], [-15.0, -3.0, 45.0]]),
        "observed": np.array([1.0, 2.0, 1.0]),
        "uncertainty": np.ones(3),
        "amplitude": 50_000.0,
        "inclination": 65.0,
        "declination": 5.0,
    }
    return mesh, active, prepared


@pytest.mark.parametrize("mapping_kind", ["scalar", "cartesian", "spherical"])
def test_actual_disk_ram_and_forward_operators_adjoint_and_finite_difference(
    tmp_path, mapping_kind
):
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    mesh, active, prepared = _fixture()
    count = int(active.sum())
    vector = mapping_kind != "scalar"
    parameters = count * (3 if vector else 1)
    model = np.linspace(0.01, 0.03, parameters)
    if mapping_kind == "spherical":
        model[count : 2 * count] = np.linspace(-0.5, 0.3, count)
        model[2 * count :] = np.linspace(-0.7, 0.6, count)
    mapping = (
        maps.SphericalSystem() if mapping_kind == "spherical" else maps.IdentityMap(nP=parameters)
    )
    direction = np.linspace(-0.4, 0.6, parameters)
    data_direction = np.array([-0.3, 0.5, 0.1])
    outcomes = []
    for storage_mode in ("ram", "disk", "forward_only"):
        settings = CampaignSettings(
            target_epsg=32649,
            inversion_sensitivity_storage=storage_mode,
            inversion_sensitivity_directory=tmp_path,
            inversion_numba_threads=1,
        )
        storage = sensitivity_storage(3, parameters, settings)
        with solver_resources(storage, settings) as resources:
            survey, _ = _survey(prepared)
            simulation = resources.track(
                magnetics.simulation.Simulation3DIntegral(
                    mesh=mesh,
                    active_cells=active,
                    survey=survey,
                    chiMap=mapping,
                    model_type="vector" if vector else "scalar",
                    engine="choclo",
                    sensitivity_dtype=np.float64,
                    **resources.parameters,
                )
            )
            prediction = simulation.dpred(model)
            jv = simulation.Jvec(model, direction)
            jtv = simulation.Jtvec(model, data_direction)
            np.testing.assert_allclose(
                np.dot(jv, data_direction), np.dot(direction, jtv), rtol=2e-12, atol=1e-10
            )
            step = 1e-5
            finite_difference = (
                simulation.dpred(model + step * direction)
                - simulation.dpred(model - step * direction)
            ) / (2 * step)
            np.testing.assert_allclose(jv, finite_difference, rtol=2e-8, atol=1e-7)
            simulation.model = model
            diagonal = simulation.getJtJdiag(model)
            outcomes.append((prediction.copy(), jv.copy(), jtv.copy(), diagonal.copy()))
            if storage_mode == "disk":
                assert isinstance(simulation.G, np.memmap)
                path = Path(resources.parameters["sensitivity_path"])
                assert path.is_file()
        if storage_mode == "disk":
            assert not path.exists()
            assert storage["sensitivity_disk_cleanup"] == "COMPLETED"
    for result in outcomes[1:]:
        for actual, expected in zip(result, outcomes[0], strict=True):
            np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=1e-9)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_disk_solver_matches_ram_result_and_closes_file(tmp_path, kind):
    mesh, active, prepared = _fixture()
    results = []
    for mode in ("ram", "disk"):
        settings = CampaignSettings(
            target_epsg=32649,
            inversion_sensitivity_storage=mode,
            inversion_sensitivity_directory=tmp_path,
            inversion_max_iterations=2,
            inversion_irls_iterations=0,
            inversion_numba_threads=1,
        )
        diagnostics = {}
        solve = _scalar_inversion if kind == "scalar" else _vector_inversion
        results.append(solve(mesh, active, prepared, settings=settings, diagnostics=diagnostics))
        stages = (
            [diagnostics]
            if kind == "scalar"
            else [diagnostics["cartesian"], diagnostics["spherical"]]
        )
        assert all(
            stage["cg_max_iterations"] == (12 if kind == "scalar" else 15) for stage in stages
        )
        if mode == "disk":
            assert diagnostics["sensitivity_disk_cleanup"] == "COMPLETED"
    for disk, ram in zip(results[1], results[0], strict=True):
        np.testing.assert_array_equal(disk, ram)
    assert not list(tmp_path.iterdir())


def test_failed_fit_closes_owned_memmap_and_restores_threads(tmp_path):
    import numba

    before = numba.get_num_threads()
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_storage="disk",
        inversion_sensitivity_directory=tmp_path,
        inversion_numba_threads=1,
    )
    storage = sensitivity_storage(2, 3, settings)
    with (
        pytest.raises(RuntimeError, match="fit failed"),
        solver_resources(storage, settings) as resources,
    ):
        path = Path(resources.parameters["sensitivity_path"])
        matrix = np.memmap(path, mode="w+", shape=(2, 3), dtype=np.float32)
        simulation = resources.track(SimpleNamespace(_G=matrix))
        matrix[:] = 1.0
        raise RuntimeError("fit failed")
    assert not path.exists()
    assert not hasattr(simulation, "_G")
    assert numba.get_num_threads() == before


def test_disk_space_failure_occurs_before_kernel_creation(monkeypatch, tmp_path):
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_storage="disk",
        inversion_sensitivity_directory=tmp_path,
    )
    storage = sensitivity_storage(100, 100, settings)
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.solver_resources.shutil.disk_usage",
        lambda _: SimpleNamespace(free=1),
    )
    with (
        pytest.raises(MagneticCampaignError, match="insufficient sensitivity disk space"),
        solver_resources(storage, settings),
    ):
        pytest.fail("kernel construction must not start")
    assert not list(tmp_path.iterdir())


def test_cleanup_failure_cannot_return_a_successful_fit(monkeypatch, tmp_path):
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_storage="disk",
        inversion_sensitivity_directory=tmp_path,
    )
    storage = sensitivity_storage(2, 3, settings)
    with (
        pytest.raises(ExceptionGroup, match="resource cleanup failed"),
        solver_resources(storage, settings) as resources,
    ):
        original = resources.directory.cleanup

        def failed_cleanup():
            original()
            raise OSError("controlled permission failure")

        monkeypatch.setattr(resources.directory, "cleanup", failed_cleanup)
    assert storage["sensitivity_disk_cleanup"] == "FAILED"
