"""The per-cell standard deviation of an inversion's linearised posterior."""

from __future__ import annotations

import json

import numpy as np
import pytest
import scipy.sparse as sp

from mining_pipeline.core.linearised_posterior import (
    NormalOperator,
    PosteriorRefused,
    PosteriorSettings,
    conjugate_gradients,
    posterior_spread,
    prior_scale,
    probe_colours,
    verification,
)


def _grid(nx, ny, nz, cell=10.0):
    x, y, z = np.meshgrid(
        (np.arange(nx) + 0.5) * cell,
        (np.arange(ny) + 0.5) * cell,
        -(np.arange(nz) + 0.5) * cell,
        indexing="ij",
    )
    return np.column_stack((x.ravel(), y.ravel(), z.ravel()))


def _smoothing(shape, weight):
    """A smallness term plus first differences between neighbours, one cell long."""

    count = int(np.prod(shape))
    index = np.arange(count).reshape(shape)
    first, second = [], []
    for axis in range(len(shape)):
        first.append(np.take(index, np.arange(shape[axis] - 1), axis=axis).ravel())
        second.append(np.take(index, np.arange(1, shape[axis]), axis=axis).ravel())
    a, b = np.concatenate(first), np.concatenate(second)
    pairs = np.arange(len(a))
    difference = sp.csr_matrix(
        (np.r_[np.ones(len(a)), -np.ones(len(a))], (np.r_[pairs, pairs], np.r_[a, b])),
        shape=(len(a), count),
    )
    return sp.csr_matrix(weight * (sp.identity(count) + difference.T @ difference))


def _linear_problem(nx=10, ny=10, nz=8, readings=60, prior_weight=0.05, seed=3):
    """A regularised linear problem on a grid of 10 m cells: readings 2 m above the grid whose
    sensitivity decays with distance as a potential field's does, and a smoothing prior.
    Returns the cell centres, the operator and the dense Hessian over two."""

    rng = np.random.default_rng(seed)
    centres = _grid(nx, ny, nz)
    sensors = np.column_stack(
        (
            rng.uniform(0, nx * 10.0, readings),
            rng.uniform(0, ny * 10.0, readings),
            np.full(readings, 2.0),
        )
    )
    distance = np.linalg.norm(sensors[:, None, :] - centres[None, :, :], axis=2)
    jacobian = 1e4 / distance**3 / 2.0
    data = jacobian.T @ jacobian
    prior = _smoothing((nx, ny, nz), prior_weight)
    operator = NormalOperator(lambda block: data @ block, np.diag(data).copy(), prior)
    return centres, operator, data + prior.toarray()


def test_the_estimate_matches_the_exact_inverse_within_its_measured_error():
    centres, operator, hessian = _linear_problem()
    exact = np.sqrt(np.diag(np.linalg.inv(hessian)))
    prior_exact = np.sqrt(np.diag(np.linalg.inv(operator.prior.toarray())))
    spread = posterior_spread(operator, centres, 10.0, settings=PosteriorSettings(check_cells=24))
    error = spread.standard_deviation / exact - 1.0
    rms = float(np.sqrt(np.mean(error**2)))
    check = spread.record["check"]
    # The error is small everywhere, and the cells checked exactly show it.
    assert check["cells"] == 24
    assert rms < 0.002 and np.abs(error).max() < 0.02
    assert check["rms_relative_error_sd"] < 0.002 and check["max_abs_relative_error_sd"] < 0.02
    # Sixty readings set at most sixty directions, so the low-rank form is exact.
    directions = spread.record["data_directions"]
    assert directions["degrees_of_freedom_for_signal"] <= 60
    assert check["rank_rms_relative_error_sd"] < 1e-6
    np.testing.assert_allclose(spread.prior[:, 0, 0] ** 0.5, prior_exact, rtol=0.03)
    ratio = spread.ratio
    assert np.all((ratio > 0) & (ratio <= 1.0 + 1e-6))


def test_cells_under_the_readings_are_better_resolved_than_deep_ones():
    centres, operator, _hessian = _linear_problem()
    spread = posterior_spread(operator, centres, 10.0, settings=PosteriorSettings(check_cells=0))
    depth = -centres[:, 2]
    shallow, deep = depth < 10.0, depth > 60.0
    assert np.median(spread.standard_deviation[shallow]) < 0.6 * np.median(
        spread.standard_deviation[deep]
    )
    # The readings narrow the shallow cells by nearly half and leave the deep ones as the prior
    # has them.
    assert np.median(spread.ratio[shallow]) < 0.6 and np.median(spread.ratio[deep]) > 0.99


def test_a_weak_prior_beside_strong_readings_is_still_estimated_exactly():
    # The trade-off of a chargeability fit can sit ten orders of magnitude under the readings'
    # weight, where conjugate gradients on the full Hessian do not converge.
    centres, operator, hessian = _linear_problem(nx=6, ny=6, nz=5, readings=20, prior_weight=1e-7)
    exact = np.sqrt(np.diag(np.linalg.inv(hessian)))
    spread = posterior_spread(
        operator, centres, 10.0, settings=PosteriorSettings(period_cells=6, check_cells=8)
    )
    # Six cells a side and a period of six: every cell is its own colour and the probing exact.
    np.testing.assert_allclose(spread.standard_deviation, exact, rtol=1e-4)
    assert spread.record["check"]["rms_relative_error_sd"] < 1e-4


def test_cells_held_at_a_bound_are_conditioned_on_and_left_blank():
    centres, operator, hessian = _linear_problem(nx=6, ny=6, nz=5, readings=20)
    held = np.zeros(len(centres), bool)
    held[[3, 40, 77, 120]] = True
    free = ~held
    exact = np.diag(np.linalg.inv(hessian[np.ix_(free, free)]))
    spread = posterior_spread(
        operator,
        centres,
        10.0,
        held=held,
        settings=PosteriorSettings(period_cells=6, check_cells=4),
    )
    assert np.isnan(spread.variance[held]).all() and np.isnan(spread.ratio[held]).all()
    np.testing.assert_allclose(spread.variance[free], exact, rtol=1e-6)
    assert spread.record["held_cells_excluded"] == 4


def test_a_vector_models_component_covariance_is_estimated_per_cell():
    rng = np.random.default_rng(5)
    centres = _grid(4, 4, 3)
    cells = len(centres)
    jacobian = rng.normal(size=(12, 3 * cells))
    data = jacobian.T @ jacobian
    prior = sp.block_diag([_smoothing((4, 4, 3), 0.3)] * 3, format="csr")
    operator = NormalOperator(lambda block: data @ block, np.diag(data).copy(), prior)
    exact = np.linalg.inv(data + prior.toarray())
    spread = posterior_spread(
        operator,
        centres,
        10.0,
        components=3,
        settings=PosteriorSettings(period_cells=4, check_cells=3),
    )
    # Four cells a side, period four: every cell is its own colour and the blocks are exact.
    for cell in (0, 17, cells - 1):
        rows = [cell, cells + cell, 2 * cells + cell]
        np.testing.assert_allclose(
            spread.blocks[cell], exact[np.ix_(rows, rows)], rtol=1e-6, atol=1e-12
        )


def test_the_rank_cap_is_recorded_and_bounds_the_error():
    centres, operator, hessian = _linear_problem(nx=6, ny=6, nz=5, readings=40)
    exact = np.sqrt(np.diag(np.linalg.inv(hessian)))
    capped = posterior_spread(
        operator,
        centres,
        10.0,
        settings=PosteriorSettings(period_cells=6, max_rank=8, block=4, check_cells=6),
    )
    directions = capped.record["data_directions"]
    assert directions["rank"] == 8 and directions["stopped"] == "rank cap"
    # Leaving directions out can only leave variance in: the estimate errs high, and the check
    # measures it.
    assert np.all(capped.standard_deviation >= exact * (1 - 1e-6))
    assert capped.record["check"]["rank_rms_relative_error_sd"] > 1e-3


def _diagonal_problem(cells=64):
    """Readings of precision 4 on every cell and a unit prior: each posterior variance is
    exactly 1 / (1 + 4) = 0.2, and the data term has one direction per cell."""

    centres = np.indices((8, cells // 8)).reshape(2, cells).T.astype(float)
    operator = NormalOperator(
        lambda block: 4.0 * block, np.full(cells, 4.0), sp.eye(cells, format="csr")
    )
    return centres, operator


def test_the_memory_free_when_an_estimate_starts_never_changes_it():
    """NUM-02: a memory budget once lowered the rank cap, so another process's memory changed a
    variance (0.2 at rank 64, 0.6 at rank 32 on this problem). The estimate is now the one its
    settings give, or it is refused."""

    centres, operator = _diagonal_problem()
    count = len(centres)
    settings = PosteriorSettings(block=8, max_rank=64, check_cells=16)
    free = posterior_spread(operator, centres, [1.0, 1.0], settings=settings)
    np.testing.assert_allclose(free.variance, 0.2, rtol=1e-12)
    ample = posterior_spread(
        operator, centres, [1.0, 1.0], settings=settings, memory_bytes=8.0 * count * 64
    )
    np.testing.assert_array_equal(ample.blocks, free.blocks)
    np.testing.assert_array_equal(ample.prior, free.prior)
    cap = ample.record["data_directions"]["rank_cap"]
    assert cap["settings"] == cap["used"] == 64
    with pytest.raises(PosteriorRefused, match="refused"):
        posterior_spread(
            operator, centres, [1.0, 1.0], settings=settings, memory_bytes=8.0 * count * 32
        )


def test_a_budget_the_estimate_fits_in_leaves_a_dense_problem_bit_for_bit_unchanged():
    centres, operator, _hessian = _linear_problem(nx=6, ny=6, nz=5, readings=40)
    count = len(centres)
    settings = PosteriorSettings(period_cells=6, block=4, check_cells=4)
    free = posterior_spread(operator, centres, 10.0, settings=settings)
    rank = free.record["data_directions"]["basis"]
    fitted = posterior_spread(
        operator, centres, 10.0, settings=settings, memory_bytes=8.0 * count * (rank + 4)
    )
    np.testing.assert_array_equal(fitted.blocks, free.blocks)
    with pytest.raises(PosteriorRefused):
        posterior_spread(operator, centres, 10.0, settings=settings, memory_bytes=8.0 * count * 12)


def test_a_check_whose_reference_solves_did_not_converge_verifies_nothing():
    """NUM-03: the check's reference is itself a conjugate-gradient solve; where it stops short
    its error measures are not the estimate's, and the record must not call it exact."""

    centres, operator, _hessian = _linear_problem(nx=6, ny=6, nz=5, readings=20, prior_weight=1e-7)
    short = posterior_spread(
        operator,
        centres,
        10.0,
        settings=PosteriorSettings(
            period_cells=6, max_rank=8, block=4, check_cells=6, max_iterations=1,
            relative_tolerance=1e-12,
        ),
    )  # fmt: skip
    check = short.record["check"]
    assert check["solves"]["unconverged"] > 0
    assert check["verified"] is False and check["status"].startswith("not verified")
    assert "exactly" not in check["basis"]
    assert verification(check) == {"verified": False, "status": check["status"]}
    settled = posterior_spread(
        operator, centres, 10.0, settings=PosteriorSettings(period_cells=6, check_cells=6)
    ).record["check"]
    assert settled["solves"]["unconverged"] == 0 and settled["verified"] is True
    assert verification({"cells": 0, "reason": "no cells were checked"})["verified"] is False
    assert verification(None)["status"] == "not checked"


def test_cells_of_one_colour_lie_a_period_apart():
    from discretize import TreeMesh

    mesh = TreeMesh(
        [[(5.0, 32)], [(5.0, 32)], [(5.0, 16)]], origin=(0.0, 0.0, -80.0), diagonal_balance=True
    )
    mesh.refine_ball(np.array([[80.0, 80.0, -10.0]]), np.array([30.0]), mesh.max_level)
    mesh.finalize()
    centres = mesh.cell_centers
    period = 3
    colours = probe_colours(centres, mesh.h_gridded.min(axis=0), period)
    for colour in np.unique(colours)[:6]:
        members = centres[colours == colour]
        apart = np.abs(members[:, None, :] - members[None, :, :]).max(axis=2)
        np.fill_diagonal(apart, np.inf)
        assert apart.min() > (period - 1) * 5.0


def test_conjugate_gradients_stop_on_the_energy_error():
    rng = np.random.default_rng(1)
    factor = rng.normal(size=(40, 40))
    matrix = factor @ factor.T + 40 * np.eye(40)
    rhs = rng.normal(size=(40, 3))
    rhs[:, 1] = 0.0
    solution, iterations, relative = conjugate_gradients(
        lambda block: matrix @ block,
        rhs,
        lambda block: block / np.diag(matrix)[:, None],
        relative_tolerance=1e-10,
        max_iterations=200,
    )
    np.testing.assert_allclose(matrix @ solution, rhs, atol=1e-8)
    assert iterations[1] == 0 and relative[1] == 0.0


def test_the_settings_refuse_a_period_that_probes_neighbours_together():
    with pytest.raises(ValueError, match="period_cells"):
        PosteriorSettings(period_cells=1)


def test_a_prior_wider_than_numpy_bounds_is_recorded_as_a_plain_flag():
    # A NumPy float on the right of a comparison makes the result a NumPy bool, which JSON
    # refuses; the 2.5-D sections pass their bounds as NumPy floats.
    record = prior_scale(np.full(4, 2.0), np.ones(4, bool), np.float64(0.5))
    assert record["prior_wider_than_bounds"] is True and "ratio" in record["reading"]
    assert type(record["bounds_span"]) is float
    assert json.loads(json.dumps(record))["prior_wider_than_bounds"] is True
