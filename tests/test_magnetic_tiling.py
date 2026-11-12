import numpy as np
import pytest
from simpeg import maps
from simpeg.potential_fields import magnetics

from mining_pipeline.core.magnetics.numerical_inversion import _mesh
from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation
from mining_pipeline.core.magnetics.tiling import plan_tiles, tiled_simulation


def _survey_grid():
    x, y = np.meshgrid(np.arange(0.0, 400.0, 20.0), np.arange(0.0, 400.0, 20.0))
    x, y = x.ravel() + 3.0, y.ravel() + 3.0
    ground = 1000.0 + 0.02 * x
    prepared = {
        "locations": np.column_stack((x, y, ground + 30.0)),
        "topography": np.column_stack((x, y, ground)),
        "amplitude": 58000.0,
        "inclination": 68.0,
        "declination": -4.0,
        "observed": np.zeros(len(x)),
        "uncertainty": np.full(len(x), 2.0),
    }
    mesh, active = _mesh(prepared["locations"], prepared["topography"], 20.0, 120.0)
    return prepared, mesh, active


def _global_simulation(prepared, mesh, active, kind, chi_map):
    receiver = magnetics.receivers.Point(prepared["locations"], components=["tmi"])
    source = magnetics.sources.UniformBackgroundField(
        receiver_list=[receiver], amplitude=58000.0, inclination=68.0, declination=-4.0
    )
    options = {
        "survey": magnetics.survey.Survey(source),
        "mesh": mesh,
        "chiMap": chi_map,
        "active_cells": active,
        "engine": "choclo",
        "store_sensitivities": "ram",
    }
    if kind == "vector":
        return TmiVectorSimulation(model_type="vector", **options)
    return magnetics.simulation.Simulation3DIntegral(**options)


def _body(mesh, active):
    centres = mesh.cell_centers[active]
    inside = np.hypot(centres[:, 0] - 200.0, centres[:, 1] - 200.0) < 60.0
    return np.where(inside & (centres[:, 2] > 900.0), 0.05, 0.0)


@pytest.fixture(scope="module")
def setup():
    return _survey_grid()


def test_tiles_cover_every_reading_once_with_coarser_meshes(setup):
    prepared, mesh, active = setup
    tiles = plan_tiles(
        mesh,
        active,
        prepared["locations"],
        prepared["topography"],
        size_m=200.0,
        buffer_m=40.0,
    )

    rows = np.sort(np.concatenate([tile.rows for tile in tiles]))
    assert len(tiles) == 4
    assert np.array_equal(rows, np.arange(len(prepared["observed"])))
    assert all(tile.local_cells < int(active.sum()) for tile in tiles)


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_tiled_prediction_matches_the_global_operator(setup, kind):
    prepared, mesh, active = setup
    count = int(active.sum())
    components = 3 if kind == "vector" else 1
    body = _body(mesh, active)
    model = np.tile(body, components) if kind == "vector" else body
    tiles = plan_tiles(
        mesh,
        active,
        prepared["locations"],
        prepared["topography"],
        size_m=200.0,
        buffer_m=60.0,
    )
    tiled, _, order = tiled_simulation(
        tiles,
        prepared,
        kind=kind,
        parameters={"store_sensitivities": "ram"},
        global_map=maps.IdentityMap(nP=components * count),
    )
    reference = _global_simulation(
        prepared, mesh, active, kind, maps.IdentityMap(nP=components * count)
    ).dpred(model)

    predicted = np.empty_like(reference)
    predicted[order] = tiled.dpred(model)
    misfit = np.sqrt(np.mean((predicted - reference) ** 2))
    assert misfit < 0.05 * np.max(np.abs(reference))
    assert misfit < 2.0


def _explicit_jacobian(simulation, model, data_count):
    return np.vstack(
        [simulation.Jtvec(model, np.eye(data_count)[row]) for row in range(data_count)]
    )


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_tiled_sensitivity_diagonal_is_exact_for_the_tiled_operator(setup, kind):
    prepared, mesh, active = setup
    subset = dict(prepared)
    keep = np.arange(0, len(prepared["observed"]), 7)
    for key in ("locations", "topography", "observed", "uncertainty"):
        subset[key] = prepared[key][keep]
    count = int(active.sum())
    tiles = plan_tiles(
        mesh,
        active,
        subset["locations"],
        subset["topography"],
        size_m=200.0,
        buffer_m=40.0,
        minimum_readings=5,
    )
    rng = np.random.default_rng(1)
    if kind == "vector":
        mapping = maps.SphericalSystem(nP=3 * count)
        model = np.r_[
            rng.uniform(0.01, 0.05, count), rng.uniform(-1, 1, count), rng.uniform(-3, 3, count)
        ]
    else:
        mapping = maps.IdentityMap(nP=count)
        model = rng.uniform(0.0, 0.05, count)
    tiled, observed, _ = tiled_simulation(
        tiles,
        subset,
        kind=kind,
        parameters={"store_sensitivities": "ram"},
        global_map=mapping,
    )
    weights = np.diag(1.0 / observed.standard_deviation)

    jacobian = _explicit_jacobian(tiled, model, len(keep))
    expected = np.sum((weights @ jacobian) ** 2, axis=0)
    import scipy.sparse as sp

    assert np.allclose(
        tiled.getJtJdiag(model, W=sp.diags(np.diag(weights))), expected, rtol=1e-5, atol=1e-12
    )


def test_tiled_jacobian_passes_the_adjoint_test(setup):
    prepared, mesh, active = setup
    count = int(active.sum())
    tiles = plan_tiles(
        mesh,
        active,
        prepared["locations"],
        prepared["topography"],
        size_m=200.0,
        buffer_m=40.0,
    )
    tiled, _, _ = tiled_simulation(
        tiles,
        prepared,
        kind="vector",
        parameters={"store_sensitivities": "ram"},
        global_map=maps.SphericalSystem(nP=3 * count),
    )
    rng = np.random.default_rng(2)
    model = np.r_[np.full(count, 0.02), rng.uniform(-1, 1, count), rng.uniform(-3, 3, count)]
    w = rng.normal(size=3 * count)
    v = rng.normal(size=len(prepared["observed"]))

    # The stored kernel is float32, so agreement is to its precision, not to float64's.
    assert np.isclose(v @ tiled.Jvec(model, w), tiled.Jtvec(model, v) @ w, rtol=1e-5)


def _reference_products(tiles, tiled, mesh, active, components, model, w, v):
    """Jvec and Jtvec through SimPEG's own TileMap projection, one tile at a time."""

    derivative = tiled._shared.derivative(model)
    cartesian = tiled.global_map * model
    jvec, jtvec = [], 0
    for index, (tile, sim) in enumerate(zip(tiles, tiled.simulations, strict=True)):
        projection = maps.TileMap(mesh, active, tile.mesh, components=components).P.tocsr()
        assert np.array_equal(sim.model, projection @ cartesian)
        jvec.append(sim.G @ (projection @ (derivative @ w)).astype(np.float32))
        part = v[tiled._data_offsets[index] : tiled._data_offsets[index + 1]]
        local = (sim.G.T @ part.astype(np.float32)).astype(np.float64)
        jtvec = jtvec + derivative.T @ (projection.T @ local)
    return np.concatenate(jvec), jtvec


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_tiled_disk_kernels_match_ram_and_are_removed(setup, tmp_path, kind):
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.solvers import _scalar_inversion, _vector_inversion

    prepared, mesh, active = setup
    count = int(active.sum())
    survey = dict(prepared)
    survey["observed"] = _global_simulation(
        prepared, mesh, active, "scalar", maps.IdentityMap(nP=count)
    ).dpred(_body(mesh, active))
    solve = _scalar_inversion if kind == "scalar" else _vector_inversion
    results = []
    for mode in ("ram", "disk"):
        settings = CampaignSettings(
            target_epsg=32649,
            inversion_sensitivity_storage=mode,
            inversion_sensitivity_directory=tmp_path,
            inversion_tile_size_m=200.0,
            inversion_tile_buffer_m=40.0,
            inversion_max_iterations=2,
            # A vector fit's spherical stage, mapped through the tiles' global map, runs only
            # with sparse cycles.
            inversion_irls_iterations=0 if kind == "scalar" else 1,
            inversion_numba_threads=1,
        )
        diagnostics = {}
        results.append(solve(mesh, active, survey, settings=settings, diagnostics=diagnostics))
        assert diagnostics["tiles"] == 4
        if kind == "vector":
            assert diagnostics["spherical"]["ran"]
        if mode == "disk":
            assert diagnostics["sensitivity_disk_cleanup"] == "COMPLETED"
    for disk, ram in zip(results[1], results[0], strict=True):
        np.testing.assert_array_equal(disk, ram)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_tiled_products_match_simpeg_tile_projections(setup, kind):
    prepared, mesh, active = setup
    count = int(active.sum())
    components = 3 if kind == "vector" else 1
    tiles = plan_tiles(
        mesh, active, prepared["locations"], prepared["topography"], size_m=200.0, buffer_m=40.0
    )
    rng = np.random.default_rng(3)
    if kind == "vector":
        mapping = maps.SphericalSystem(nP=3 * count)
        model = np.r_[
            rng.uniform(0.01, 0.05, count), rng.uniform(-1, 1, count), rng.uniform(-3, 3, count)
        ]
    else:
        mapping = maps.IdentityMap(nP=count)
        model = rng.uniform(0.0, 0.05, count)
    tiled, _, _ = tiled_simulation(
        tiles,
        prepared,
        kind=kind,
        parameters={"store_sensitivities": "ram"},
        global_map=mapping,
    )
    w = rng.normal(size=components * count)
    v = rng.normal(size=len(prepared["observed"]))

    jvec, jtvec = tiled.Jvec(model, w), tiled.Jtvec(model, v)
    expected_jvec, expected_jtvec = _reference_products(
        tiles, tiled, mesh, active, components, model, w, v
    )

    assert np.array_equal(jvec, expected_jvec)
    if kind == "scalar":
        assert np.array_equal(jtvec, expected_jtvec)
    else:
        # The spherical derivative is applied once to the tiles' sum rather than to each tile.
        assert np.allclose(jtvec, expected_jtvec, rtol=1e-12, atol=1e-12 * np.abs(jtvec).max())
