"""The terrain-aware inversion's uncertainty: the posterior about the fit and its layers.

The posterior, noise, level and floor terms of the model's uncertainty (``posterior``), the
layers built from them with the attenuation's (``sigma_layers``), and their check against the
held-out errors (``predictive_coverage``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import sparse

from mining_pipeline.core import survey_lines
from mining_pipeline.core.radiometrics import gridding, terrain_kernel
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.inversion_fit import (
    Fit,
    Operator,
)
from mining_pipeline.core.radiometrics.inversion_readings import (
    Readings,
)


def coarse_basis(ground: terrain_kernel.Surface, spacing_cells: int) -> sparse.csr_matrix:
    """Bilinear hat functions on nodes every ``spacing_cells`` cells: model cells by nodes.

    They sum to one in every cell and hold every plane, so the smooth, long-range part of a
    model or of its posterior covariance lies in their span.
    """

    rows, columns = np.nonzero(ground.active)
    number = ground.number[rows, columns]
    u, v = rows / spacing_cells, columns / spacing_cells
    top, left = np.floor(u).astype(int), np.floor(v).astype(int)
    fu, fv = u - top, v - left
    width = int(np.ceil(ground.active.shape[1] / spacing_cells)) + 2
    entries = [
        (top + a, left + b, (fu if a else 1 - fu) * (fv if b else 1 - fv))
        for a in (0, 1)
        for b in (0, 1)
    ]
    node = np.concatenate([row * width + column for row, column, _ in entries])
    weight = np.concatenate([value for _, _, value in entries])
    cell = np.tile(number, 4)
    keep = weight > 0
    _used, node = np.unique(node[keep], return_inverse=True)
    return sparse.csr_matrix(
        (weight[keep], (cell[keep], node)), shape=(ground.cells, int(node.max()) + 1)
    )


@dataclass(frozen=True)
class LevelErrors:
    """The flights' level errors in the readings: each reading's coefficient on its group's level
    error (its value on the log scale, one on the additive), its group's index and the groups'
    covariance (``gridding.level_errors``)."""

    coefficient: np.ndarray
    groups: np.ndarray
    covariance: np.ndarray
    basis: str

    def in_readings(self) -> np.ndarray:
        """Readings by groups: ``E`` with ``E E'`` the readings' level covariance."""

        values, vectors = np.linalg.eigh(0.5 * (self.covariance + self.covariance.T))
        root = (vectors * np.sqrt(np.clip(values, 0.0, None))) @ vectors.T
        return self.coefficient[:, None] * root[self.groups]


@dataclass(frozen=True)
class Posterior:
    """The fit's uncertainty, per model cell (NaN where not estimated), and at sampled readings.

    ``sigma`` is the posterior standard deviation, ``noise_sigma`` the part the readings' noise
    alone carries, ``level_sigma`` the flights' level errors carried through the fit (None where
    they cannot be identified) and ``floor_sigma`` the response to the readings' shared floor.
    ``predictive`` holds, for each sampled reading (``reading``, its position in the data), the
    variance of the fitted model's prediction of it (``posterior``), its noise-only part
    (``noise``) and the variance of its level error less the prediction's (``level``).
    """

    sigma: np.ndarray
    noise_sigma: np.ndarray
    resolution: np.ndarray
    floor_sigma: np.ndarray
    level_sigma: np.ndarray | None
    predictive: pd.DataFrame
    report: dict


#: Columns handled together when the coarse basis is applied.
_COARSE_CHUNK = 128


def posterior(
    operator: Operator,
    sigma: np.ndarray,
    floor: np.ndarray,
    result: Fit,
    ground: terrain_kernel.Surface,
    settings: RadiometricSettings,
    *,
    probe_cells: np.ndarray,
    check_cells: np.ndarray,
    level: LevelErrors | None = None,
    predictive_readings: np.ndarray | None = None,
    rtol: float = 1e-4,
    maxiter: int = 3000,
) -> Posterior:
    """The fit's uncertainty about the final model, by probing and exact solves.

    The objective SimPEG minimises is ``||W(Gm - d)||^2 + beta phi_m``; read as minus twice a log
    posterior, its covariance is ``A^-1`` with ``A = G'W'WG + (beta / 2) H``, ``H`` being the
    regularisation's ``deriv2``. With ``B = G'W'WG``, ``A^-1 = A^-1 B A^-1 + A^-1 (beta / 2) H
    A^-1``: the first term is what the readings' noise (counting and the consecutive excess,
    through ``W``) puts in the model, the second the regulariser read as a prior, the expected
    smoothing error. ``sigma`` is the whole (diag ``A^-1``), ``noise_sigma`` the first term
    alone. The bounds are left out, so where the model sits at zero the sigma is that of the
    unbounded problem. The resolution is the diagonal of ``A^-1 B``. The floor's response is
    ``A^-1 G'W'W f`` for the readings' shared floor ``f``, the change one shared error moves the
    model by. The flights' level errors in the readings, ``E`` with ``E E'`` their covariance
    (``level``), move the model by ``L = A^-1 G'W'W E``, one solve with a column per flight
    group; ``level_sigma`` is the root of the row sums of ``L^2``.

    A smooth regulariser correlates the posterior over long distances, which colour probing
    alone would read as error. With ``Z`` the coarse hat functions (``coarse_basis``, nodes one
    probe spacing apart) and ``M = Z'AZ``, ``A^-1`` is ``Z M^-1 Z'`` plus a remainder that
    reaches about one node spacing; the noise term's coarse part is ``Z M^-1 (Z'BZ) M^-1 Z'``.
    The coarse parts' diagonals are computed exactly; only the remainders are probed, so the
    probes, whose cells of one colour lie a node spacing apart, meet only their small tails.
    The noise term is probed as ``A^-1 B X`` from the covariance probes ``X = A^-1 V``. The
    resolution is probed whole: ``A^-1 B`` is already local (each column is a cell's
    point-spread function), while its coarse part is not, because ``B`` spreads a cell over
    twice the kernel radius and ``Z M^-1 Z'`` undoes only the smooth part of that.
    ``Z M^-1 Z'`` also serves as the conjugate-gradient preconditioner, beside the diagonal (a
    two-level additive preconditioner): on a synthetic survey it cut the iterations from about
    600 to under 200. Exact solves at ``check_cells`` measure the probing error.

    A reading's prediction ``g'm`` has variance ``g'A^-1 g``, of which ``||W G A^-1 g||^2`` is
    the noise's; both come from one solve per reading in ``predictive_readings`` (positions in
    the data), exactly, as a reading's row reaches too far for probes to keep apart.

    Sigma and resolution are estimated at ``probe_cells`` (model order) and are NaN elsewhere.
    Beyond the readings the posterior is broad, and probes there would add to the error of
    cells inside the survey.
    """

    from scipy.linalg import cho_factor, cho_solve

    from mining_pipeline.core.linearised_posterior import conjugate_gradients, probe_colours

    weights = 1.0 / np.asarray(sigma, dtype=float) ** 2
    root_weights = np.sqrt(weights)
    half = 0.5 * result.beta * result.hessian

    def data_term(block):
        return operator.rmatvec(weights[:, None] * operator.matvec(block))

    def apply(block):
        return data_term(block) + half @ block

    def solve(block):
        solution, iterations, relative = conjugate_gradients(
            apply, block, precondition, relative_tolerance=rtol, max_iterations=maxiter
        )
        return (
            solution,
            int(iterations.max()) if iterations.size else 0,
            float(relative.max()) if relative.size else 0.0,
        )

    def noise_norms(solved):
        """``||W G x||^2`` for every column ``x``: its ``x'Bx``."""

        return np.sum((root_weights[:, None] * operator.matvec(solved)) ** 2, axis=0)

    start = time.perf_counter()
    cells = ground.cells
    spacing = settings.inversion_probe_spacing_cells
    basis = coarse_basis(ground, spacing)
    nodes = basis.shape[1]
    coarse = np.zeros((nodes, nodes))
    coarse_data = np.zeros((nodes, nodes))
    for first in range(0, nodes, _COARSE_CHUNK):
        chunk = slice(first, min(first + _COARSE_CHUNK, nodes))
        columns = basis[:, chunk].toarray()
        applied = data_term(columns)
        coarse_data[:, chunk] = basis.T @ applied
        coarse[:, chunk] = basis.T @ (applied + half @ columns)
    factor = cho_factor(0.5 * (coarse + coarse.T))

    def project(block):
        return basis @ cho_solve(factor, basis.T @ block)

    diagonal = operator.weighted_column_squares(weights) + half.diagonal()
    inverse_diagonal = np.where(diagonal > 0, 1.0 / np.maximum(diagonal, 1e-300), 0.0)

    def precondition(block):
        return block * inverse_diagonal[:, None] + project(block)

    # The coarse parts, exactly: diag(Z M^-1 Z') and diag(Z M^-1 (Z'BZ) M^-1 Z').
    inverse = cho_solve(factor, np.eye(nodes))
    noise_coarse = inverse @ (0.5 * (coarse_data + coarse_data.T)) @ inverse

    def coarse_diagonal(matrix):
        out = np.zeros(cells)
        for first in range(0, nodes, _COARSE_CHUNK):
            chunk = slice(first, min(first + _COARSE_CHUNK, nodes))
            out += np.asarray((basis @ matrix[:, chunk]) * basis[:, chunk].toarray()).sum(axis=1)
        return out

    coarse_variance = coarse_diagonal(inverse)
    coarse_noise = coarse_diagonal(noise_coarse)
    number = ground.number
    rows, columns_index = np.nonzero(ground.active)
    position_of = np.empty((cells, 2))
    position_of[number[rows, columns_index]] = np.column_stack((rows, columns_index))
    colour = probe_colours(position_of, 1.0, spacing)
    probed = np.flatnonzero(np.asarray(probe_cells, dtype=bool))
    rng = np.random.default_rng(settings.seed)
    signs = rng.choice((-1.0, 1.0), len(probed))
    used, position = np.unique(colour[probed], return_inverse=True)
    probes = np.zeros((cells, len(used)))
    probes[probed, position] = signs
    variance = np.full(cells, np.nan)
    noise_variance = np.full(cells, np.nan)
    resolution = np.full(cells, np.nan)
    iterations: dict[str, int] = {}
    residuals: dict[str, float] = {}
    if len(probed):
        solved, iterations["covariance"], residuals["covariance"] = solve(probes)
        remainder = solved - project(probes)
        variance[probed] = coarse_variance[probed] + signs * remainder[probed, position]
        del remainder
        noise, iterations["noise"], residuals["noise"] = solve(data_term(solved))
        del solved
        noise -= basis @ (noise_coarse @ (basis.T @ probes))
        noise_variance[probed] = coarse_noise[probed] + signs * noise[probed, position]
        del noise
        solved, iterations["resolution"], residuals["resolution"] = solve(data_term(probes))
        resolution[probed] = signs * solved[probed, position]
        del solved
    del probes
    floor_response, _, _ = solve(
        operator.rmatvec(weights * np.asarray(floor, dtype=float))[:, None]
    )
    level_variance = None
    readings_level = np.zeros((len(weights), 0))
    response_level = np.zeros((cells, 0))
    if level is not None:
        readings_level = level.in_readings()
        response_level, iterations["level"], residuals["level"] = solve(
            operator.rmatvec(weights[:, None] * readings_level)
        )
        level_variance = np.sum(response_level**2, axis=1)
    sampled = np.asarray(
        predictive_readings if predictive_readings is not None else [], dtype=np.int64
    )
    predictive = pd.DataFrame(
        {"reading": sampled, "posterior": np.nan, "noise": np.nan, "level": np.nan}
    )
    if len(sampled):
        rows_of = operator.matrix[sampled].T.toarray()
        solved, iterations["predictive"], residuals["predictive"] = solve(rows_of)
        predictive["posterior"] = np.sum(rows_of * solved, axis=0)
        predictive["noise"] = noise_norms(solved)
        del solved, rows_of
        if level is not None:
            # The held-out reading's own level error less the prediction's.
            left = readings_level[sampled] - operator.matrix[sampled] @ response_level
            predictive["level"] = np.sum(np.asarray(left) ** 2, axis=1)
    del response_level, readings_level
    checks: dict = {"cells": len(check_cells)}
    if len(check_cells):
        unit = np.zeros((cells, len(check_cells)))
        unit[check_cells, np.arange(len(check_cells))] = 1.0
        exact = solve(unit)[0]
        exact_variance = exact[check_cells, np.arange(len(check_cells))]
        exact_noise = noise_norms(exact)
        del exact
        exact_resolution = solve(data_term(unit))[0][check_cells, np.arange(len(check_cells))]

        def relative_sigma_error(estimate, truth):
            return np.sqrt(np.maximum(estimate, 0)) / np.sqrt(truth) - 1

        sigma_error = relative_sigma_error(variance[check_cells], exact_variance)
        noise_error = relative_sigma_error(noise_variance[check_cells], exact_noise)
        # The resolution can be near zero at a cell, where a relative error means nothing, so
        # its error is measured against the probed cells' median resolution.
        resolution_error = (resolution[check_cells] - exact_resolution) / np.nanmedian(
            resolution[probed]
        )
        checks.update(
            {
                "sigma_relative_error_median_abs": float(np.median(np.abs(sigma_error))),
                "sigma_relative_error_max_abs": float(np.max(np.abs(sigma_error))),
                "noise_sigma_relative_error_median_abs": float(np.median(np.abs(noise_error))),
                "noise_sigma_relative_error_max_abs": float(np.max(np.abs(noise_error))),
                "resolution_error_over_median_resolution_median_abs": float(
                    np.median(np.abs(resolution_error))
                ),
                "resolution_error_over_median_resolution_max_abs": float(
                    np.max(np.abs(resolution_error))
                ),
            }
        )
    return Posterior(
        sigma=np.sqrt(np.where(variance > 0, variance, np.nan)),
        noise_sigma=np.sqrt(np.where(noise_variance > 0, noise_variance, np.nan)),
        resolution=resolution,
        floor_sigma=np.abs(floor_response[:, 0]),
        level_sigma=np.sqrt(level_variance) if level_variance is not None else None,
        predictive=predictive,
        report={
            "method": "probing with a distance colouring and random signs (Bekas, Kokiopoulou "
            "& Saad 2007), one preconditioned conjugate-gradient solve per probe; the coarse "
            "parts of the covariance and of its noise term on hat functions one probe spacing "
            "apart taken exactly and only their remainders probed; bounds ignored",
            "coarse_nodes": nodes,
            "probes": len(used),
            "probed_cells": len(probed),
            "probe_spacing_cells": spacing,
            "cg_relative_tolerance": rtol,
            "cg_stopping": "the estimated error in the energy norm relative to the solution "
            "(linearised_posterior.conjugate_gradients)",
            "cg_iterations": iterations,
            "cg_estimated_relative_error": residuals,
            "variance_estimates_at_or_below_zero": int(np.count_nonzero(variance[probed] <= 0)),
            "noise_variance_estimates_at_or_below_zero": int(
                np.count_nonzero(noise_variance[probed] <= 0)
            ),
            "level": level.basis if level is not None else "flight levels not identifiable",
            "level_groups": int(level.covariance.shape[0]) if level is not None else 0,
            "predictive_readings": len(sampled),
            "checks_against_exact_solves": checks,
            "seconds": time.perf_counter() - start,
        },
    )


def level_errors(data: Readings, quantity: str, levelling: dict | None) -> LevelErrors | str:
    """The flights' level errors in the readings, as Stage 2 carries them
    (``gridding.level_errors``: the same groups, offset covariance and spread for levels kept as
    flown), or why they cannot be identified."""

    entry = (levelling or {}).get("quantities", {}).get(gridding.LEVELLING[quantity], {})
    found = gridding.level_errors(
        data.frame.assign(_observed=data.observed), quantity, "_observed", entry
    )
    if isinstance(found, str):
        return found
    coefficient, groups, covariance, basis = found
    position = {label: index for index, label in enumerate(covariance.index)}
    return LevelErrors(
        np.asarray(coefficient, dtype=float),
        np.array([position[group] for group in groups], dtype=np.int64),
        covariance.to_numpy(dtype=float),
        basis,
    )


def predictive_sample(frame: pd.DataFrame, settings: RadiometricSettings) -> np.ndarray:
    """Up to ``inversion_predictive_readings`` readings drawn at random from each block, as
    positions in ``frame``."""

    rng = np.random.default_rng(settings.seed)
    blocks = frame.block_id.astype(str).to_numpy()
    picked = [
        rng.choice(members, min(settings.inversion_predictive_readings, len(members)), False)
        for members in (np.flatnonzero(blocks == block) for block in np.unique(blocks))
    ]
    return np.sort(np.concatenate(picked)) if picked else np.array([], dtype=np.int64)


def sigma_layers(
    ground: terrain_kernel.Surface,
    spread: Posterior,
    attenuation_relative: np.ndarray,
    model: np.ndarray,
    blocks: np.ndarray,
    published: np.ndarray,
) -> tuple[dict[str, np.ndarray], dict]:
    """The uncertainty layers, named as Stage 2's (``gridding``), on the frame.

    ``posterior_sigma`` holds the readings' noise (counting and the consecutive excess) and the
    regulariser read as a prior, ``noise_sigma`` the noise's part alone, ``level_sigma`` the
    flights' level errors and ``floor_sigma`` the readings' shared floor carried through the
    fit. The attenuation's uncertainty moves every cell of a block by about the same share:
    each cell's relative change ``r`` between the fits at the attenuation's 5% and 95% values
    (``attenuation_relative``, model order) is split into the block's median ``r_b``, a scale
    every place of the block shares, and the rest, ``sqrt(max(r^2 - r_b^2, 0))``, which differs
    between places. ``anomaly_sigma``, for judging one place against another, combines the
    posterior, level and local attenuation sigmas; ``total_sigma``, for an absolute value, adds
    the floor and the shared attenuation. Both are missing where the level sigma is, as Stage
    2's are. ``blocks`` names each frame cell's Stage 2 block and ``published`` the cells shown.
    """

    relative = ground.to_grid(attenuation_relative)
    estimate = ground.to_grid(model)
    shared = np.full(relative.shape, np.nan)
    medians = {}
    for block in np.unique(blocks[published & (blocks != "")]):
        own = published & (blocks == block) & np.isfinite(relative)
        if own.any():
            medians[str(block)] = float(np.median(relative[own]))
            shared[blocks == block] = medians[str(block)]
    known = np.isfinite(relative)
    local = np.where(
        known, np.sqrt(np.maximum(relative**2 - np.nan_to_num(shared) ** 2, 0.0)), np.nan
    )
    attenuation_sigma = np.abs(estimate) * np.where(known, relative, np.nan)
    local_sigma = np.abs(estimate) * np.where(known, local, 0.0)
    shared_sigma = np.abs(estimate) * np.where(known, np.nan_to_num(shared), 0.0)
    posterior_sigma = ground.to_grid(spread.sigma)
    level_sigma = (
        ground.to_grid(spread.level_sigma)
        if spread.level_sigma is not None
        else np.full(relative.shape, np.nan)
    )
    floor_sigma = ground.to_grid(spread.floor_sigma)
    anomaly = np.sqrt(posterior_sigma**2 + level_sigma**2 + local_sigma**2)
    layers = {
        "anomaly_sigma": anomaly,
        "total_sigma": np.sqrt(anomaly**2 + floor_sigma**2 + shared_sigma**2),
        "posterior_sigma": posterior_sigma,
        "noise_sigma": ground.to_grid(spread.noise_sigma),
        "level_sigma": level_sigma,
        "floor_sigma": floor_sigma,
        "attenuation_sigma": attenuation_sigma,
    }
    return layers, {
        "attenuation_shared_relative_by_block": medians,
        "attenuation_known": bool(known.any()),
        "rule": "anomaly_sigma = posterior, level and local attenuation sigmas in quadrature; "
        "total_sigma adds the shared floor and the block's shared attenuation scale",
    }


#: Normal coverage of one and of 1.96 standard deviations.
_COVERAGE = (1.0, 1.96)


def predictive_coverage(
    errors: np.ndarray,
    data: Readings,
    predictive: pd.DataFrame,
    blocks: np.ndarray,
) -> dict:
    """How well each uncertainty covers the held-out errors at the sampled readings.

    ``errors`` are each reading's held-out error (observed less the fold fit's prediction).
    Each is standardised by its counting sigma, its fit sigma (counting and consecutive
    excess), and the fit sigma with the prediction's variance added: its noise-only part, the
    whole posterior, and the posterior with the level error. The prediction's variances come
    from the full fit, whose readings include the held-out one, so they are a little narrower
    than a fold fit's. Reported: the RMS standardised error and the shares within one and 1.96
    sigma (68% and 95% for a normal error).
    """

    sampled = predictive.reading.to_numpy(dtype=np.int64)
    error = np.asarray(errors, dtype=float)[sampled]
    fit_variance = data.sigma[sampled] ** 2
    variances = {
        "counting": data.counting[sampled] ** 2,
        "fit": fit_variance,
        "fit_and_noise": fit_variance + predictive.noise.to_numpy(dtype=float),
        "fit_and_posterior": fit_variance + predictive.posterior.to_numpy(dtype=float),
        "fit_posterior_and_level": fit_variance
        + predictive.posterior.to_numpy(dtype=float)
        + np.nan_to_num(predictive.level.to_numpy(dtype=float)),
    }
    groups = np.asarray(blocks).astype(str)[sampled]

    def measure(chosen: np.ndarray) -> dict:
        out: dict = {"readings": int(chosen.sum())}
        for name, variance in variances.items():
            usable = chosen & np.isfinite(error) & (variance > 0)
            if not usable.any():
                continue
            standard = error[usable] / np.sqrt(variance[usable])
            out[name] = {
                "rms_standardised": survey_lines.rms(standard),
                "within_1_sigma": float(np.mean(np.abs(standard) <= _COVERAGE[0])),
                "within_1_96_sigma": float(np.mean(np.abs(standard) <= _COVERAGE[1])),
            }
        return out

    return {
        "basis": "held-out errors at readings drawn at random per block, against each sigma; "
        "the prediction's variances are the full fit's, a little narrower than a fold's",
        "all": measure(np.ones(len(sampled), dtype=bool)),
        "blocks": {
            str(block): measure(groups == block) for block in np.unique(groups) if block != "nan"
        },
    }
