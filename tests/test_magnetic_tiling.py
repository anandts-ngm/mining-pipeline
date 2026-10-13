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
        components=1,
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
        components=components,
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
    components = 3 if kind == "vector" else 1
    tiles = plan_tiles(
        mesh,
        active,
        subset["locations"],
        subset["topography"],
        size_m=200.0,
        buffer_m=40.0,
        components=components,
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
        components=3,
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
