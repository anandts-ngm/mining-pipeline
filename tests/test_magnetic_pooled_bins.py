"""The pooled bin operator (``inversion_bin_operator`` ``pooled``, audit MAG-01): each
block-averaged bin predicted as the weighted mean of its own readings' responses, against known
answers, the centre operator it sits beside, the keys that keep the two apart and the placement
of readings the ground lifts or refuses."""

from __future__ import annotations

import json
from dataclasses import replace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from scipy import sparse
from simpeg import maps

from mining_pipeline.core.datasets.code_identity import static_dependency_records
from mining_pipeline.core.magnetics import cache
from mining_pipeline.core.magnetics import numerical_inversion as ni
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.pooled_bins import PooledReadings, pooled_readings
from mining_pipeline.core.magnetics.pooled_operator import tmi_simulation
from mining_pipeline.core.magnetics.receiver_heights import stand_above_ground
from mining_pipeline.core.magnetics.response_validation import (
    off_node_planes,
    predict_response,
    validate_original_response,
)
from mining_pipeline.core.magnetics.solvers import _survey
from tests.helpers.magnetics import invert_as_flown, walked_prism_survey

EPSG = 32649
FIELD = (59_200.0, 69.0, -8.8)
TERRAIN = 1000.0


def _settings(**extra) -> CampaignSettings:
    return CampaignSettings(
        target_epsg=EPSG,
        inversion_observation_selection="block",
        inversion_noise_floor_nt=2.0,
        inversion_irls_iterations=0,
        inversion_max_iterations=40,
        target_depth_m=150.0,
        inversion_min_lines_per_scope=4,
        **extra,
    )


def _flown_readings() -> gpd.GeoDataFrame:
    """Drone-like lines 20 m apart, a reading a metre, 15 m over flat ground, wobbling across
    their line as a flown line does."""

    rows = []
    for line, north in enumerate(np.arange(10.0, 200.0, 20.0)):
        east = np.arange(0.5, 200.0, 1.0)
        rows.append(
            np.column_stack((east, north + 0.8 * np.sin(east / 17.0 + line), [line] * len(east)))
        )
    points = np.vstack(rows)
    count = len(points)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": np.zeros(count),
            "gps_altitude_m": np.full(count, TERRAIN + 15.0),
            "terrain_m": np.full(count, TERRAIN),
            "agl_m": np.full(count, 15.0),
            "line_id": points[:, 2].astype(int).astype(str),
            "uncertainty_nt": np.full(count, 0.5),
            "igrf_total_nt": FIELD[0],
            "igrf_inclination_deg": FIELD[1],
            "igrf_declination_deg": FIELD[2],
            "source_id": ["known"] * count,
            "source_record": [str(row) for row in range(count)],
        },
        geometry=gpd.points_from_xy(points[:, 0], points[:, 1]),
        crs=EPSG,
    )


@pytest.fixture(scope="module")
def known():
    """The flown readings' bins placed on their scope's octree, the bins' readings placed for
    the pooled operator, and a known 20 m dyke 10 m down (0.05 SI) on the mesh."""

    frame = _flown_readings()
    prepared = ni._prepare(frame, _settings())
    cell, _spacing, _agl = ni._mesh_resolution(frame, regional=True)
    mesh, active = ni._mesh(prepared["locations"], prepared["topography"], cell, 60.0, 50.0)
    placed, _ = stand_above_ground(
        off_node_planes(prepared["locations"], mesh, cell),
        prepared["topography"][:, 2],
        mesh,
        active,
    )
    prepared["locations"] = off_node_planes(placed, mesh, cell)
    readings, _record = pooled_readings(frame, prepared, mesh, active, cell)
    centres = mesh.cell_centers[active]
    depth = TERRAIN - centres[:, 2]
    dyke = (np.abs(centres[:, 0] - 100.0) <= 10.0) & (depth >= 10.0) & (depth <= 60.0)
    return {
        "frame": frame,
        "prepared": prepared,
        "mesh": mesh,
        "active": active,
        "cell": cell,
        "readings": readings,
        "scalar": np.where(dyke, 0.05, 0.0),
        "vector": np.where(dyke[:, None], [0.03, -0.01, 0.04], 0.0),
    }


def _simulation(known, kind, storage, readings="pooled", **extra):
    count = int(known["active"].sum()) * (3 if kind == "vector" else 1)
    survey, _data = _survey(known["prepared"])
    options = {
        "survey": survey,
        "mesh": known["mesh"],
        "chiMap": maps.IdentityMap(nP=count),
        "active_cells": known["active"],
        "engine": "choclo",
        "store_sensitivities": storage,
        **extra,
    }
    return tmi_simulation(kind, options, known["readings"] if readings == "pooled" else readings)


def _field(prepared):
    """The inducing field the fit uses: its declination is the grid's, not the true one."""

    return tuple(float(prepared[name]) for name in ("amplitude", "inclination", "declination"))


def _exact_pooled(known, kind):
    """Each bin's readings' own responses, from the original-response check's forward model,
    averaged by the bins' weights: what each bin observes."""

    readings = known["readings"]
    response = predict_response(
        known["mesh"],
        known["active"],
        known[kind],
        readings.positions,
        _field(known["prepared"]),
        model_type=kind,
    )[:, 0]
    return np.bincount(readings.observation, weights=readings.weights * response)


@pytest.mark.parametrize("kind", ["scalar", "vector"])
@pytest.mark.parametrize(("storage", "tolerance"), [("forward_only", 1e-9), ("ram", 1e-5)])
def test_a_pooled_bin_reads_the_mean_of_its_readings_responses_where_its_centre_does_not(
    known, kind, storage, tolerance
):
    """MAG-01 on a known dyke: the pooled operator gives each bin the exact pooled response of
    its readings, to rounding (float64 without a stored kernel, float32 with one); the centre
    operator, at the same bins, misses it by far more where the field curves inside a bin."""

    model = known[kind].reshape(-1, order="F")
    exact = _exact_pooled(known, kind)
    peak = np.abs(exact).max()
    pooled = _simulation(known, kind, storage).dpred(model)
    centre = _simulation(known, kind, storage, readings=None).dpred(model)
    assert np.abs(pooled - exact).max() <= tolerance * peak
    assert np.abs(centre - exact).max() > 1e-3 * peak
    assert np.abs(centre - exact).max() > 100 * np.abs(pooled - exact).max()


@pytest.mark.parametrize("kind", ["scalar", "vector"])
@pytest.mark.parametrize(("storage", "adjoint"), [("forward_only", 1e-9), ("ram", 2e-5)])
def test_the_pooled_products_and_sensitivity_are_those_of_the_pooled_kernel(
    known, kind, storage, adjoint
):
    """The transpose product is the adjoint of the forward product, and the weighted
    sensitivity diagonal is the dense pooled kernel's, whether the kernel is kept or not. A kept
    kernel is float32, as SimPEG keeps the centre operator's, whose own adjoint test misses by
    up to 3e-6 of the product on these bins."""

    rng = np.random.default_rng(4)
    dense = np.asarray(_simulation(known, kind, "ram", sensitivity_dtype=np.float64).G)
    simulation = _simulation(known, kind, storage)
    model = known[kind].reshape(-1, order="F")
    v, w = rng.normal(size=dense.shape[1]), rng.normal(size=dense.shape[0])
    jv, jtw = simulation.Jvec(model, v), simulation.Jtvec(model, w)
    assert abs(w @ jv - v @ jtw) <= adjoint * abs(w @ jv)
    np.testing.assert_allclose(jv, dense @ v, rtol=0, atol=1e-5 * np.abs(dense @ v).max())
    weights = np.linspace(0.5, 2.0, dense.shape[0])
    diagonal = simulation.getJtJdiag(model, W=sparse.diags(weights))
    exact = np.einsum("i,ij,ij->j", weights**2, dense, dense)
    np.testing.assert_allclose(diagonal, exact, rtol=0, atol=1e-6 * exact.max())


@pytest.mark.parametrize("kind", ["scalar", "vector"])
def test_the_pooled_kernel_is_the_same_whatever_block_it_is_built_in(known, kind):
    """The block size is an execution setting: a kernel built a few hundred bytes at a time,
    split across cells and bins, is the one built in a single block, bit for bit."""

    whole = np.asarray(_simulation(known, kind, "ram", block_bytes=2**30).G)
    pieces = np.asarray(_simulation(known, kind, "ram", block_bytes=512).G)
    assert np.array_equal(whole, pieces)


def test_the_centre_operator_is_simpeg_s_own_simulation(known):
    """At the default the fit builds the simulations it built before the pooled operator."""

    from simpeg.potential_fields.magnetics.simulation import Simulation3DIntegral

    from mining_pipeline.core.magnetics.sensitivity import TmiVectorSimulation

    assert type(_simulation(known, "scalar", "ram", readings=None)) is Simulation3DIntegral
    assert type(_simulation(known, "vector", "ram", readings=None)) is TmiVectorSimulation


def test_tiles_pool_their_own_bins_readings(known):
    """Each tile of a tiled fit pools the readings of its own bins, in its own order."""

    from mining_pipeline.core.magnetics.inversion_mesh import levels_of
    from mining_pipeline.core.magnetics.tiling import plan_tiles, tiled_simulation

    prepared = {**known["prepared"], "pooled_readings": known["readings"]}
    mesh, active, model = known["mesh"], known["active"], known["scalar"]
    tiles = plan_tiles(
        mesh,
        active,
        prepared["locations"],
        prepared["topography"],
        size_m=80.0,
        buffer_m=40.0,
        surface_levels=levels_of(mesh, known["cell"]),
    )
    assert len(tiles) > 1
    simulation, _observed, order = tiled_simulation(
        tiles,
        prepared,
        kind="scalar",
        parameters={"store_sensitivities": "forward_only"},
        global_map=maps.IdentityMap(nP=int(active.sum())),
    )
    predicted = np.empty(len(order))
    predicted[order] = simulation.dpred(model)
    readings = known["readings"]
    for tile in tiles:
        local = np.bincount(tile.cell, weights=tile.weight * model, minlength=tile.local_cells)
        held = np.isin(readings.observation, tile.rows)
        response = predict_response(
            tile.mesh, tile.local_active, local, readings.positions[held], _field(prepared)
        )[:, 0]
        pooled = np.bincount(
            readings.observation[held],
            weights=readings.weights[held] * response,
            minlength=readings.bins,
        )[tile.rows]
        np.testing.assert_allclose(predicted[tile.rows], pooled, rtol=0, atol=1e-9)
    # A tile's ground coarsens away from it, so the tiled operator departs a little from the
    # untiled one.
    whole = _exact_pooled(known, "scalar")
    assert np.sqrt(np.mean((predicted - whole) ** 2)) < 0.05 * np.sqrt(np.mean(whole**2))


def test_pooled_readings_must_cover_their_bins_whole():
    positions = np.zeros((3, 3))
    with pytest.raises(MagneticCampaignError, match="order of their bins"):
        PooledReadings(positions, np.array([1, 0, 1]), np.array([0.5, 1.0, 0.5]), 2)
    with pytest.raises(MagneticCampaignError, match="needs readings"):
        PooledReadings(positions, np.array([0, 0, 2]), np.array([0.5, 0.5, 1.0]), 3)
    with pytest.raises(MagneticCampaignError, match="summing to 1"):
        PooledReadings(positions, np.array([0, 0, 1]), np.array([0.5, 0.4, 1.0]), 2)
    readings = PooledReadings(
        positions + [[0, 0, 1], [0, 0, 2], [0, 0, 3]],
        np.array([0, 0, 1]),
        np.array([0.5, 0.5, 1.0]),
        2,
    )
    reordered = readings.subset([1, 0])
    assert reordered.observation.tolist() == [0, 1, 1]
    assert reordered.positions[:, 2].tolist() == [3.0, 1.0, 2.0]


#: The key f86737e1, before the pooled operator, gave these observations; the centre operator
#: keeps it.
CENTRE_KEY = "74efe05780431b490902e8272a24f0c8a7531a631a417d7cf7b07a567ff36e0e"
CENTRE_OMITTED_KEY = "6ce52292dc3e0e3ec5a3e320ef47b99da0d14c1f52791fd9d199f0041d15404d"


def test_the_centre_keeps_its_keys_and_the_pooled_operator_has_its_own():
    prepared = {
        "locations": np.array([[3.0, 4.0, 50.0], [25.0, 5.0, 55.0]]),
        "topography": np.array([[3.0, 4.0, 40.0], [25.0, 5.0, 41.0]]),
        "observed": np.array([1.0, 2.0]),
        "uncertainty": np.array([0.5, 0.75]),
        "amplitude": 50_000.0,
        "inclination": 65.0,
        "declination": 5.0,
        "removed_median_nt": 12.5,
        "source_row_to_observation": np.array([0, 0, 1, -1]),
        "source_weights": np.array([0.5, 0.5, 1.0, 0.0]),
        "original_observation_sha256": "readings",
    }
    resolution = (10.0, 20.0, 30.0)
    centre = cache.prepared_digest(prepared, resolution, 250.0, None)
    assert centre == CENTRE_KEY
    assert cache.prepared_digest(prepared, resolution, 250.0, None, bin_operator="centre") == centre
    assert (
        cache.prepared_digest(prepared, resolution, 250.0, None, omitted_from=centre)
        == CENTRE_OMITTED_KEY
    )
    pooled = cache.prepared_digest(prepared, resolution, 250.0, None, bin_operator="pooled")
    pooled_omitted = cache.prepared_digest(
        prepared, resolution, 250.0, None, omitted_from=pooled, bin_operator="pooled"
    )
    assert len({centre, CENTRE_OMITTED_KEY, pooled, pooled_omitted}) == 4
    settings = _settings()
    assert cache.solver_identity(None, settings=settings) != cache.solver_identity(
        None, settings=replace(settings, inversion_bin_operator="pooled")
    )


def test_the_solver_identity_reaches_the_pooled_operator_code():
    """The fits import the pooled operator only inside their functions; its code is still in
    the import closure the solver identity hashes, so a scope sealed by one version of it is
    not reused by another."""

    paths = {
        record.path
        for record in static_dependency_records(
            ("mining_pipeline.core.magnetics.numerical_inversion",)
        )
    }
    assert {
        "mining_pipeline/core/magnetics/pooled_bins.py",
        "mining_pipeline/core/magnetics/pooled_operator.py",
    } <= paths


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"inversion_bin_operator": "nearest"}, "must be one of"),
        (
            {"inversion_bin_operator": "pooled", "inversion_observation_selection": "index"},
            "inversion_observation_selection block",
        ),
        (
            {"inversion_bin_operator": "pooled", "inversion_continuation_height_m": 40.0},
            "cannot be pooled",
        ),
        (
            {
                "inversion_bin_operator": "pooled",
                "inversion_unplaceable_readings": "accepted",
                "inversion_unplaceable_readings_basis": "a review",
            },
            "cannot accept",
        ),
    ],
)
def test_settings_refuse_what_cannot_be_pooled(extra, message):
    with pytest.raises(MagneticCampaignError, match=message):
        replace(_settings(), **extra)


@pytest.fixture(scope="module")
def walked():
    survey = walked_prism_survey()
    survey["source_id"] = "synthetic"
    survey["source_record"] = [str(row) for row in range(len(survey))]
    return survey


def test_each_reading_is_placed_as_the_original_response_check_places_it(walked):
    """Readings on sloping ground, 2 m up, many inside the octree's ground cells: the pooled
    operator raises each by itself, to where the original-response check evaluates it."""

    prepared = ni._prepare(walked, _settings())
    cell, _spacing, _agl = ni._mesh_resolution(walked, regional=True)
    mesh, active = ni._mesh(prepared["locations"], prepared["topography"], cell, 150.0, 200.0)
    readings, record = pooled_readings(walked, prepared, mesh, active, cell)
    assert record["raised"] > 0 and record["receivers"] == len(walked)
    check = validate_original_response(
        mesh, active, np.zeros(int(active.sum())), walked, prepared, cell_size_m=cell
    )
    original = pd.DataFrame(check.original).sort_values(
        ["observation_ordinal", "source_row_ordinal"], kind="stable"
    )
    np.testing.assert_array_equal(
        original[["model_easting_m", "model_northing_m", "model_altitude_m"]].to_numpy(),
        readings.positions,
    )
    np.testing.assert_array_equal(original["aggregation_weight"].to_numpy(), readings.weights)


def test_a_pooled_fit_carries_no_centre_bias_and_records_its_operator(walked, tmp_path):
    """The walked block of the MAG-01 tests, fitted end to end with each operator: the centre
    fit's predictions miss their readings' pooled response beyond the bins' whole uncertainty in
    some bins; the pooled fit's equal it to float32 rounding, and its record names the
    operator, its readings and its own key."""

    import contextlib
    import io

    records = {}
    for operator in ("centre", "pooled"):
        with contextlib.redirect_stdout(io.StringIO()):
            outputs, _metrics = ni.run_inversions(
                None,
                None,
                tmp_path / operator,
                _settings(
                    inversion_bin_operator=operator, inversion_validate_original_response=True
                ),
                mode="scalar",
                render_products=lambda *_a, **_k: (),
                ground_observations=walked,
            )
        records[operator] = json.loads(
            next(p for p in outputs if "Inversion_Metadata" in p.name).read_text()
        )
    centre = records["centre"]["original_response_validation"]["scalar"]
    pooled = records["pooled"]["original_response_validation"]["scalar"]
    assert centre["centroid_error_against_bin_errors"]["beyond_bin_uncertainty"] > 0
    assert pooled["centroid_error_against_bin_errors"]["beyond_bin_uncertainty"] == 0
    assert pooled["centroid_minus_pooled_nt"]["absolute_p50_p90_p95_p99_max"][-1] < 1e-3
    assert "pooled" in pooled["centroid_prediction_basis"]
    assert centre["prepared_sha256"] != pooled["prepared_sha256"]
    operator = records["pooled"]["bin_operator"]
    assert operator["method"] == "pooled" and operator["readings"] == len(walked)
    assert "bin_operator" not in records["centre"]
    assert records["pooled"]["settings"]["inversion_bin_operator"] == "pooled"
    assert records["centre"]["settings"]["inversion_bin_operator"] == "centre"
    assert 0.9 <= records["pooled"]["fit"]["scalar_normalized_rmse"] <= 1.1


def _one_low_reading(survey):
    """``survey`` with one reading of a bin of at least twelve readings recorded 20 m below the
    terrain, deeper than half a model cell, so it lies in a ground cell wherever the mesh falls,
    while the bin's mean stays above the terrain; and that bin's readings."""

    prepared = ni._prepare(survey, _settings())
    membership = np.asarray(prepared["source_row_to_observation"])
    held = np.bincount(membership)
    chosen = int(np.flatnonzero(held >= 12)[len(np.flatnonzero(held >= 12)) // 2])
    rows = np.flatnonzero(membership == chosen)
    low = survey.copy()
    low.loc[low.index[rows[len(rows) // 2]], "gps_altitude_m"] = (
        low["terrain_m"].iloc[rows[len(rows) // 2]] - 20.0
    )
    bins = ni._prepare(low, _settings())
    assert bins["locations"][chosen, 2] > bins["topography"][chosen, 2]
    return low, membership == chosen


def test_a_pooled_bin_holding_a_reading_below_the_ground_is_refused_or_omitted(
    walked, tmp_path, monkeypatch
):
    """A bin whose mean stands above the ground but one of whose readings lies inside a ground
    cell below the terrain: the pooled operator would evaluate that reading where the prism
    response does not hold, so the fit stops, and under a declared omission it leaves the bin
    out and records why."""

    low, rows = _one_low_reading(walked)
    with pytest.raises(MagneticCampaignError, match="inversion_unplaceable_observations"):
        invert_as_flown(
            low, tmp_path / "refused", monkeypatch, _settings(inversion_bin_operator="pooled")
        )
    _outputs, record = invert_as_flown(
        low,
        tmp_path / "omitted",
        monkeypatch,
        _settings(
            inversion_bin_operator="pooled",
            inversion_unplaceable_observations="omitted",
            inversion_unplaceable_observations_basis="the owner's decision",
        ),
    )
    omission = record["receiver_heights"]["unplaceable_observations"]
    assert omission["decision"] == "omitted" and omission["observations_omitted"] == 1
    assert omission["observations_holding_unplaceable_readings"] == 1
    assert omission["readings_omitted"] == int(rows.sum())
    assert omission["omitted"][0]["height_above_terrain_m"] > 0
    assert "each of its readings" in omission["rule"]
    assert record["receiver_heights"]["original_readings"]["status"] == "ALL_PLACEABLE"
    assert record["bin_operator"]["readings"] == len(walked) - int(rows.sum())
    assert (
        record["receiver_heights"]["pooled_readings"]["receivers"]
        == record["bin_operator"]["readings"]
    )
