"""Small regularised linear problems whose linearised posterior is known exactly: the dense
inverse of their Hessian (``tests/test_linearised_posterior.py``,
``tests/test_posterior_acceptance.py``)."""

from __future__ import annotations

import numpy as np
import scipy.sparse as sp

from mining_pipeline.core.linearised_posterior import NormalOperator


def grid(nx, ny, nz, cell=10.0):
    x, y, z = np.meshgrid(
        (np.arange(nx) + 0.5) * cell,
        (np.arange(ny) + 0.5) * cell,
        -(np.arange(nz) + 0.5) * cell,
        indexing="ij",
    )
    return np.column_stack((x.ravel(), y.ravel(), z.ravel()))


def smoothing(shape, weight):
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


def linear_problem(nx=10, ny=10, nz=8, readings=60, prior_weight=0.05, seed=3):
    """A regularised linear problem on a grid of 10 m cells: readings 2 m above the grid whose
    sensitivity decays with distance as a potential field's does, and a smoothing prior.
    Returns the cell centres, the operator and the dense Hessian over two."""

    centres, operator, hessian, _ = linear_problem_with_readings(
        nx, ny, nz, readings, prior_weight, seed
    )
    return centres, operator, hessian


def linear_problem_with_readings(nx=10, ny=10, nz=8, readings=60, prior_weight=0.05, seed=3):
    """:func:`linear_problem` with its weighted sensitivity matrix, ``(readings, cells)``, so a
    caller can make readings of a known model and fit them."""

    rng = np.random.default_rng(seed)
    centres = grid(nx, ny, nz)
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
    prior = smoothing((nx, ny, nz), prior_weight)
    operator = NormalOperator(lambda block: data @ block, np.diag(data).copy(), prior)
    return centres, operator, data + prior.toarray(), jacobian
