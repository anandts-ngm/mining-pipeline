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

#: Sparse cycles for each solver's storage checks: the scalar fit's smooth path takes none, and a
#: vector fit takes one because without sparse cycles its spherical stage, the one that maps
#: through ``SphericalSystem``, does not run.
_SPHERICAL_STAGE_CYCLES = {"scalar": 0, "vector": 1}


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


def test_explicit_ram_rejects_current_pressure_before_kernel_allocation(monkeypatch):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "total_memory_bytes", lambda: 32 * 2**30)
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 1 * 2**30)
    settings = CampaignSettings(target_epsg=32649, inversion_sensitivity_storage="ram")
    with pytest.raises(MagneticCampaignError, match="available memory"):
        sensitivity_storage(10_000, 100_000, settings)


def test_auto_rechecks_pressure_and_owns_temporary_disk_fallback(monkeypatch, tmp_path):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "total_memory_bytes", lambda: 32 * 2**30)
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 16 * 2**30)
    settings = CampaignSettings(target_epsg=32649)
    storage = sensitivity_storage(10_000, 100_000, settings)
    assert storage["sensitivity_storage"] == "ram"
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 1 * 2**30)
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.solver_resources.tempfile.gettempdir", lambda: str(tmp_path)
    )
    with solver_resources(storage, settings) as resources:
        assert resources.parameters["store_sensitivities"] == "disk"
        assert storage["sensitivity_dtype"] == "float32"
        path = Path(resources.parameters["sensitivity_path"])
        assert path.parent.parent == tmp_path
        assert path.parent.is_dir()
    assert not path.parent.exists()
    assert storage["sensitivity_disk_cleanup"] == "COMPLETED"


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_auto_pressure_spill_preserves_actual_ram_solution(monkeypatch, tmp_path, kind):
    from mining_pipeline.core import resource_budget

    mesh, active, prepared = _fixture()
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_directory=tmp_path,
        inversion_max_iterations=2,
        inversion_irls_iterations=_SPHERICAL_STAGE_CYCLES[kind],
        inversion_numba_threads=1,
    )
    solve = _scalar_inversion if kind == "scalar" else _vector_inversion
    results = []
    for free_bytes, mode in ((16 * 2**30, "ram"), (1, "disk")):
        monkeypatch.setattr(
            resource_budget, "available_memory_bytes", lambda free_bytes=free_bytes: free_bytes
        )
        diagnostics = {}
        results.append(solve(mesh, active, prepared, settings=settings, diagnostics=diagnostics))
        assert diagnostics["sensitivity_storage"] == mode
        assert diagnostics["sensitivity_dtype"] == "float32"
    for actual, expected in zip(results[1], results[0], strict=True):
        np.testing.assert_array_equal(actual, expected)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mapping_kind", ["scalar", "cartesian", "spherical"])
def test_actual_disk_ram_and_forward_operators_adjoint_and_finite_difference(
    tmp_path, mapping_kind
):
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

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
                (TmiVectorSimulation if vector else magnetics.simulation.Simulation3DIntegral)(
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
            if storage_mode == "ram":
                jacobian = simulation.G @ mapping.deriv(model)
                explicit_diagonal = np.sum(np.asarray(jacobian) ** 2, axis=0)
            np.testing.assert_allclose(diagonal, explicit_diagonal, rtol=2e-12, atol=1e-9)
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
            inversion_irls_iterations=_SPHERICAL_STAGE_CYCLES[kind],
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
            stage["cg_max_iterations"] == (30 if kind == "scalar" else 15) for stage in stages
        )
        if kind == "vector":
            diagonal = diagnostics["sensitivity_diagonal"]
            assert diagonal["method"] == "EXACT_TMI_CELL_GRAM"
            assert diagonal["mapping"] == "SphericalSystem"
            assert diagonal["geometry_sha256"]
            assert diagonal["gram_builds"] == 1  # Unit data errors share the unweighted Gram.
        if mode == "disk":
            assert diagnostics["sensitivity_disk_cleanup"] == "COMPLETED"
    for disk, ram in zip(results[1], results[0], strict=True):
        np.testing.assert_array_equal(disk, ram)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["ram", "disk", "forward_only"])
@pytest.mark.parametrize("block_bytes", [48, 64 * 2**20])
def test_exact_vector_diagonal_weight_cache_and_bounded_kernel(
    tmp_path, monkeypatch, mode, block_bytes
):
    from scipy import sparse
    from simpeg import maps
    from simpeg.potential_fields.magnetics.simulation import Simulation3DIntegral

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    mesh, active, prepared = _fixture()
    count = int(active.sum())
    model = np.r_[
        np.linspace(0.01, 0.03, count), np.linspace(-0.5, 0.3, count), np.linspace(-0.7, 0.6, count)
    ]
    survey, _ = _survey(prepared)
    mapping = maps.SphericalSystem()
    oracle = Simulation3DIntegral(
        mesh=mesh,
        active_cells=active,
        survey=survey,
        chiMap=mapping,
        model_type="vector",
        engine="choclo",
        sensitivity_dtype=np.float64,
    )
    jacobian = oracle.G @ mapping.deriv(model)
    step = 1e-6
    numerical_jacobian = np.column_stack(
        [
            (oracle.dpred(model + step * basis) - oracle.dpred(model - step * basis)) / (2 * step)
            for basis in np.eye(len(model))
        ]
    )
    np.testing.assert_allclose(jacobian, numerical_jacobian, rtol=2e-8, atol=1e-7)
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_storage=mode,
        inversion_sensitivity_directory=tmp_path,
        inversion_numba_threads=1,
    )
    storage = sensitivity_storage(len(prepared["observed"]), 3 * count, settings)
    workspace_bytes = max(1024, block_bytes) if mode == "forward_only" else block_bytes
    weights = sparse.diags([1.0, 2.0, 0.5])
    with solver_resources(storage, settings) as resources:
        simulation = resources.track(
            TmiVectorSimulation(
                mesh=mesh,
                active_cells=active,
                survey=survey,
                chiMap=maps.IdentityMap(nP=3 * count),
                model_type="vector",
                engine="choclo",
                sensitivity_dtype=np.float64,
                gram_block_bytes=workspace_bytes,
                **resources.parameters,
            )
        )

        def global_jacobian_forbidden(*args, **kwargs):
            pytest.fail("diagonal must use bounded Gram blocks, not a global J or parameter probes")

        for name in ("getJ", "Jvec", "Jtvec"):
            monkeypatch.setattr(simulation, name, global_jacobian_forbidden)
        cartesian = mapping * model
        expected_cartesian = np.sum((weights @ oracle.G) ** 2, axis=0)
        np.testing.assert_allclose(
            simulation.getJtJdiag(cartesian, weights), expected_cartesian, rtol=2e-12
        )
        simulation.chiMap = maps.SphericalSystem()
        expected = np.sum((weights @ jacobian) ** 2, axis=0)
        np.testing.assert_allclose(simulation.getJtJdiag(model, weights), expected, rtol=2e-12)
        assert simulation.sensitivity_diagonal_metadata["gram_builds"] == 1

        changed_model = model.copy()
        changed_model[count:] += 0.2
        changed_jacobian = oracle.G @ mapping.deriv(changed_model)
        changed_expected = np.sum((weights @ changed_jacobian) ** 2, axis=0)
        changed_actual = simulation.getJtJdiag(changed_model, weights)
        np.testing.assert_allclose(changed_actual, changed_expected, rtol=2e-12)
        assert not np.allclose(changed_actual, expected)
        assert simulation.sensitivity_diagonal_metadata["gram_builds"] == 1

        np.testing.assert_allclose(
            simulation.getJtJdiag(model), np.sum(jacobian**2, axis=0), rtol=2e-12
        )
        assert simulation.sensitivity_diagonal_metadata["gram_builds"] == 2
        simulation.getJtJdiag(model, weights)
        assert simulation.sensitivity_diagonal_metadata["gram_builds"] == 2
        weights.data[0] = 3.0
        expected_new_weights = np.sum((weights @ jacobian) ** 2, axis=0)
        np.testing.assert_allclose(
            simulation.getJtJdiag(model, weights), expected_new_weights, rtol=2e-12
        )
        metadata = simulation.sensitivity_diagonal_metadata
        assert metadata["gram_builds"] == 3
        assert len(metadata["weight_sha256"]) == 2
        assert metadata["gram_cache_bytes"] == 2 * 6 * count * 8
        assert 0 < metadata["kernel_workspace_peak_bytes"] <= workspace_bytes
        if mode == "forward_only":
            assert not isinstance(getattr(simulation, "_G", None), np.ndarray)
    assert not list(tmp_path.iterdir())


def test_exact_vector_diagonal_rejects_unsupported_maps_and_non_diagonal_errors():
    from scipy import sparse
    from simpeg import maps

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    mesh, active, prepared = _fixture()
    survey, _ = _survey(prepared)
    count = 3 * int(active.sum())
    simulation = TmiVectorSimulation(
        mesh=mesh,
        active_cells=active,
        survey=survey,
        chiMap=maps.ExpMap(nP=count),
        model_type="vector",
        engine="choclo",
    )
    with pytest.raises(NotImplementedError, match="IdentityMap or SphericalSystem"):
        simulation.getJtJdiag(np.ones(count))
    simulation.chiMap = maps.IdentityMap(nP=count)
    non_diagonal = sparse.eye(survey.nD).tolil()
    non_diagonal[0, 1] = 0.1
    with pytest.raises(ValueError, match="finite and diagonal"):
        simulation.getJtJdiag(np.ones(count), non_diagonal.tocsr())


def test_public_vector_stored_kernel_budget_excludes_diagonal_workspace():
    mesh, active, prepared = _fixture()
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_memory_gib=1e-9,
        inversion_max_iterations=2,
        inversion_irls_iterations=_SPHERICAL_STAGE_CYCLES["vector"],
        inversion_numba_threads=1,
    )
    diagnostics = {}
    vector, prediction, sensitivity = _vector_inversion(
        mesh, active, prepared, settings=settings, diagnostics=diagnostics
    )
    assert np.isfinite(vector).all() and np.isfinite(sensitivity).all()
    assert len(prediction) == len(prepared["observed"])
    assert diagnostics["sensitivity_storage"] == "forward_only"
    assert "temporary arrays" in diagnostics["sensitivity_memory_estimate_scope"]
    diagonal = diagnostics["sensitivity_diagonal"]
    assert diagonal["kernel_workspace_limit_bytes"] == 64 * 2**20
    assert 0 < diagonal["kernel_workspace_peak_bytes"] <= diagonal["kernel_workspace_limit_bytes"]
    assert diagonal["gram_cache_maximum_bytes"] == 96 * int(active.sum())


@pytest.mark.parametrize("budget_bytes", [48, 512])
def test_explicit_vector_diagonal_workspace_rejects_irreducible_tiles(budget_bytes):
    from simpeg import maps

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    mesh, active, prepared = _fixture()
    survey, _ = _survey(prepared)
    simulation = TmiVectorSimulation(
        mesh=mesh,
        active_cells=active,
        survey=survey,
        chiMap=maps.IdentityMap(nP=3 * int(active.sum())),
        model_type="vector",
        engine="choclo",
        store_sensitivities="forward_only",
        numba_parallel=False,
        gram_block_bytes=budget_bytes,
    )
    with pytest.raises(ValueError, match="workspace must hold at least one cell.*728 bytes"):
        simulation.getJtJdiag(np.full(3 * int(active.sum()), 0.01))


@pytest.mark.parametrize("change", ["receiver", "source_field", "active_mask", "mesh_origin"])
def test_vector_diagonal_rejects_changed_fixed_geometry(change):
    from simpeg import maps

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    mesh, active, prepared = _fixture()
    survey, _ = _survey(prepared)
    simulation = TmiVectorSimulation(
        mesh=mesh,
        active_cells=active,
        survey=survey,
        chiMap=maps.IdentityMap(nP=3 * int(active.sum())),
        model_type="vector",
        engine="choclo",
        store_sensitivities="forward_only",
        numba_parallel=False,
    )
    model = np.full(3 * int(active.sum()), 0.01)
    simulation.getJtJdiag(model)
    if change == "receiver":
        survey.source_field.receiver_list[0].locations[0, 2] += 100
    elif change == "source_field":
        survey.source_field.inclination += 5
    elif change == "active_mask":
        simulation.active_cells[0] = ~simulation.active_cells[0]
    else:
        mesh.origin = mesh.origin + np.array([1.0, 0.0, 0.0])
    with pytest.raises(ValueError, match="geometry changed.*fresh simulation"):
        simulation.getJtJdiag(model)


@pytest.mark.parametrize("parallel", [False, True])
def test_forward_vector_gram_compacts_nodes_and_accounts_for_kernel_scratch(monkeypatch, parallel):
    import numba
    from simpeg import maps
    from simpeg.potential_fields.magnetics.simulation import NUMBA_FUNCTIONS_3D

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    mesh, active, prepared = _fixture()
    survey, _ = _survey(prepared)
    limit = 4096 if parallel else 1024
    original = NUMBA_FUNCTIONS_3D["sensitivity"]["tmi"][parallel]
    calls = []

    def tracked_kernel(receivers, nodes, output, cell_nodes, *args):
        unique = np.unique(cell_nodes)
        assert len(nodes) == len(unique)
        np.testing.assert_array_equal(unique, np.arange(len(nodes)))
        workers = min(len(receivers), numba.get_num_threads()) if parallel else 1
        scratch = workers * (6 * len(nodes) * 8 + 8 * cell_nodes.dtype.itemsize)
        geometry = nodes.nbytes + cell_nodes.nbytes
        calls.append({"block": output.nbytes, "scratch": scratch, "geometry": geometry})
        original(receivers, nodes, output, cell_nodes, *args)

    monkeypatch.setitem(NUMBA_FUNCTIONS_3D["sensitivity"]["tmi"], parallel, tracked_kernel)
    simulation = TmiVectorSimulation(
        mesh=mesh,
        active_cells=active,
        survey=survey,
        chiMap=maps.IdentityMap(nP=3 * int(active.sum())),
        model_type="vector",
        engine="choclo",
        store_sensitivities="forward_only",
        numba_parallel=parallel,
        gram_block_bytes=limit,
    )
    simulation.getJtJdiag(np.full(3 * int(active.sum()), 0.01))
    metadata = simulation.sensitivity_diagonal_metadata
    assert calls
    expected_peak = max(item["block"] + item["scratch"] + item["geometry"] for item in calls)
    assert expected_peak == metadata["kernel_workspace_peak_bytes"]
    assert expected_peak <= limit


def test_vector_geometry_owner_is_bound_before_forward_builds_cached_kernel():
    from simpeg import maps

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    mesh, active, prepared = _fixture()
    survey, _ = _survey(prepared)
    simulation = TmiVectorSimulation(
        mesh=mesh,
        active_cells=active,
        survey=survey,
        chiMap=maps.IdentityMap(nP=3 * int(active.sum())),
        model_type="vector",
        engine="choclo",
        numba_parallel=False,
    )
    model = np.full(3 * int(active.sum()), 0.01)
    simulation.dpred(model)
    survey.source_field.receiver_list[0].locations[0, 2] += 100
    with pytest.raises(ValueError, match="geometry changed.*fresh simulation"):
        simulation.getJtJdiag(model)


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


@pytest.mark.parametrize("mode", ["disk", "auto"])
def test_disk_space_failure_occurs_before_kernel_creation(monkeypatch, tmp_path, mode):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 1)
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_storage=mode,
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
