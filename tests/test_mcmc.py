import numpy as np
import pytest

from mining_pipeline.core.mcmc import effective_sample_size, elliptical_slice, slice_sweep


def test_elliptical_slice_moves_each_block_to_its_own_posterior():
    # Two independent blocks with a standard normal prior: one observed at 2 with unit noise
    # (posterior N(1, 1/2)), the other only known to be positive (a half-normal).
    rng = np.random.default_rng(0)
    blocks = np.array([0, 1])

    def log_likelihood(values, wanted):
        return np.array(
            [-0.5 * (values[0] - 2.0) ** 2, 0.0 if values[1] > 0 else -np.inf], dtype=float
        )

    state = np.array([0.0, 0.5])
    current = log_likelihood(state, np.ones(2, dtype=bool))
    draws = np.empty((6000, 2))
    for step in range(len(draws)):
        state, current, proposals = elliptical_slice(
            state, rng.standard_normal(2), log_likelihood, current, rng, blocks=blocks
        )
        draws[step] = state
    kept = draws[500:]
    assert (kept[:, 1] > 0).all()
    assert kept[:, 0].mean() == pytest.approx(1.0, abs=0.05)
    assert kept[:, 0].var() == pytest.approx(0.5, abs=0.05)
    assert kept[:, 1].mean() == pytest.approx(np.sqrt(2.0 / np.pi), abs=0.05)


def test_slice_sweeps_sample_a_correlated_normal():
    rng = np.random.default_rng(1)
    precision = np.linalg.inv(np.array([[1.0, 0.8], [0.8, 1.0]]))

    def log_density(x):
        return -0.5 * float(x @ precision @ x)

    x = np.zeros(2)
    current = log_density(x)
    draws = np.empty((5000, 2))
    for step in range(len(draws)):
        x, current, evaluations = slice_sweep(x, log_density, current, [1.0, 1.0], rng)
        assert evaluations >= 2
        draws[step] = x
    assert np.cov(draws.T) == pytest.approx(np.array([[1.0, 0.8], [0.8, 1.0]]), abs=0.1)
    assert np.abs(draws.mean(axis=0)).max() < 0.1


def test_effective_sample_size_counts_correlated_and_unmixed_draws_as_fewer():
    rng = np.random.default_rng(2)
    independent = rng.standard_normal((1, 4000, 1))
    assert effective_sample_size(independent)[0] == pytest.approx(4000, rel=0.15)
    rho = 0.9
    chain = np.empty(20000)
    chain[0] = 0.0
    for step in range(1, len(chain)):
        chain[step] = rho * chain[step - 1] + np.sqrt(1 - rho**2) * rng.standard_normal()
    expected = len(chain) * (1 - rho) / (1 + rho)
    assert effective_sample_size(chain[None, :, None])[0] == pytest.approx(expected, rel=0.3)
    # Chains that sit apart from each other have not mixed, whatever each looks like alone.
    apart = rng.standard_normal((4, 500, 1)) + np.arange(4)[:, None, None] * 5.0
    assert effective_sample_size(apart)[0] < 20
    assert effective_sample_size(np.ones((2, 50, 1)))[0] == 100
