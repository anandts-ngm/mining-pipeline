"""Markov chain Monte Carlo moves for posteriors with no closed form.

* :func:`elliptical_slice` moves a vector with a Gaussian prior under any likelihood (Murray,
  Adams and MacKay 2010, "Elliptical slice sampling", AISTATS, JMLR W&CP 9, 541-548). Every
  move is accepted: the new state lies on the ellipse through the current state and a fresh
  draw from the prior, at an angle found by shrinking a bracket until the likelihood clears a
  level drawn below its current value. It has no step size, so a prior whose scales differ
  greatly along its directions needs no tuning.
* :func:`slice_sweep` moves each coordinate of a short vector in turn by univariate slice
  sampling with stepping out and shrinkage (Neal 2003, "Slice sampling", Annals of Statistics
  31, 705-767, sections 4.1 and 4.2): a level is drawn below the density, an interval around
  the point is stepped out until both ends lie below it, and draws within it shrink it until
  one lies above.
* :func:`effective_sample_size` says how many independent draws one or more chains are worth,
  from their autocorrelation pooled over the chains, summed by Geyer's initial positive
  sequence (Geyer 1992, "Practical Markov chain Monte Carlo", Statistical Science 7, 473-483).
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

__all__ = ["effective_sample_size", "elliptical_slice", "slice_sweep"]


def elliptical_slice(
    state: np.ndarray,
    prior_draw: np.ndarray,
    log_likelihood: Callable[[np.ndarray, np.ndarray], np.ndarray],
    current: np.ndarray,
    rng: np.random.Generator,
    *,
    blocks: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """One elliptical slice move of every block of ``state``.

    ``state`` is the departure from the prior's mean and ``prior_draw`` a draw from the
    zero-mean prior. ``blocks`` numbers each element's block from zero (one block without it),
    ``log_likelihood(values, wanted)`` returns the log-likelihood of each block of a state (only
    the blocks ``wanted`` marks are read), and ``current`` holds them at ``state``. Blocks must
    be independent under the prior and under the likelihood; each then moves on an ellipse of
    its own, exactly as if it alone were sampled, so a block whose slice is narrow does not hold
    the others still.

    Returns the new state, its log-likelihoods and the proposals each block needed.
    """

    f = np.asarray(state, dtype=float)
    nu = np.asarray(prior_draw, dtype=float)
    labels = np.zeros(len(f), dtype=np.int64) if blocks is None else np.asarray(blocks)
    value = np.array(current, dtype=float)
    count = len(value)
    level = value + np.log(rng.uniform(size=count))
    angle = rng.uniform(0.0, 2.0 * math.pi, size=count)
    low, high = angle - 2.0 * math.pi, angle.copy()
    proposals = np.ones(count, dtype=np.int64)
    pending = np.ones(count, dtype=bool)
    out = f.copy()
    # The elements of the blocks still pending; an accepted block's elements keep the
    # proposal they were accepted at.
    elements = np.arange(len(f))
    while True:
        # A bracket shrunk to nothing leaves the current state, the shrinkage's own limit.
        settled = pending & (high - low < 1e-12)
        angle[settled] = 0.0
        own = labels[elements]
        turned = angle[own]
        out[elements] = f[elements] * np.cos(turned) + nu[elements] * np.sin(turned)
        proposed = np.asarray(log_likelihood(out, pending), dtype=float)
        accepted = pending & ((proposed > level) | settled)
        value[accepted] = np.where(settled[accepted], value[accepted], proposed[accepted])
        pending &= ~accepted
        if not pending.any():
            return out, value, proposals
        elements = elements[pending[own]]
        below = pending & (angle < 0.0)
        above = pending & (angle >= 0.0)
        low[below] = angle[below]
        high[above] = angle[above]
        angle[pending] = rng.uniform(low[pending], high[pending])
        proposals[pending] += 1


def slice_sweep(
    point,
    log_density: Callable[[np.ndarray], float],
    current: float,
    widths,
    rng: np.random.Generator,
    *,
    max_steps: int = 8,
) -> tuple[np.ndarray, float, int]:
    """One sweep of univariate slice sampling over each coordinate of ``point`` in turn.

    ``current`` is ``log_density(point)``. Each coordinate's interval starts ``widths`` wide at
    a random offset and steps out at most ``max_steps`` widths in all (Neal 2003, figure 3),
    then shrinks towards the point on each rejection (figure 5). Returns the new point, its log
    density and the number of density evaluations made.
    """

    x = np.array(point, dtype=float)
    evaluations = 0

    def at(index: int, value: float) -> float:
        nonlocal evaluations
        evaluations += 1
        trial = x.copy()
        trial[index] = value
        return float(log_density(trial))

    for k, width in enumerate(np.asarray(widths, dtype=float)):
        level = current - rng.exponential()
        left = x[k] - width * rng.uniform()
        right = left + width
        steps_left = int(math.floor(max_steps * rng.uniform()))
        steps_right = max_steps - 1 - steps_left
        while steps_left > 0 and at(k, left) > level:
            left -= width
            steps_left -= 1
        while steps_right > 0 and at(k, right) > level:
            right += width
            steps_right -= 1
        while True:
            candidate = float(rng.uniform(left, right))
            value = at(k, candidate)
            if value > level:
                x[k], current = candidate, value
                break
            if candidate < x[k]:
                left = candidate
            else:
                right = candidate
    return x, current, evaluations


def effective_sample_size(draws) -> np.ndarray:
    """The effective sample size of each column of ``draws`` (chains, steps, columns).

    The autocorrelation is pooled over the chains as Gelman et al. pool it (Bayesian Data
    Analysis, third edition, 2013, section 11.5, in the form Vehtari et al. 2021 give it,
    "Rank-normalization, folding, and localization", Bayesian Analysis 16, 667-718), so chains
    that disagree, because they have not yet forgotten where they started, count as fewer
    draws. It is at most the number of draws; a column that never moves counts every draw.
    """

    x = np.asarray(draws, dtype=float)
    chains, steps = x.shape[:2]
    x = x.reshape(chains, steps, -1)
    out = np.full(x.shape[2], float(chains * steps))
    if steps < 4:
        return out
    centred = x - x.mean(axis=1, keepdims=True)
    spectrum = np.fft.rfft(centred, n=2 * steps, axis=1)
    autocovariance = np.fft.irfft(spectrum * np.conj(spectrum), axis=1)[:, :steps] / steps
    within = autocovariance[:, 0].mean(axis=0) * steps / (steps - 1)
    between = x.mean(axis=1).var(axis=0, ddof=1) if chains > 1 else 0.0
    pooled = within * (steps - 1) / steps + between
    moving = pooled > 1e-300
    rho = 1.0 - (within[moving] - autocovariance[:, :, moving].mean(axis=0)) / pooled[moving]
    rho[0] = 1.0
    pairs = steps // 2
    sums = rho[0 : 2 * pairs : 2] + rho[1 : 2 * pairs : 2]
    # Geyer's initial positive sequence: the sums of neighbouring autocorrelations up to the
    # first that is not positive, beyond which the estimates are noise.
    positive = np.cumprod(sums > 0.0, axis=0).astype(bool)
    time = -1.0 + 2.0 * np.sum(np.where(positive, sums, 0.0), axis=0)
    out[moving] = np.minimum(chains * steps / np.maximum(time, 1e-12), chains * steps)
    return out
