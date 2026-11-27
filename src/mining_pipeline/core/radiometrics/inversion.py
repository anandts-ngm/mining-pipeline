"""Terrain-aware inversion of gamma-ray readings for ground-surface concentrations.

"3-D" here means the 3-D ground surface and flight path, not depth: gamma rays come from the top
30-50 cm. Each accepted line reading is modelled as the sum over ground facets of concentration
times the facet's sensitivity (``terrain_kernel``), and the concentrations are found by a
regularised least-squares fit with SimPEG (Minty & Brodie 2016):

- the data are the onboard values as flown, not height-normalised (the kernel models height),
  converted to concentration units, with each flight's multiplicative level offset where the
  levelling applied one, and weighted by their random error: the random counting variance plus
  the scatter consecutive readings show beyond it (``core/radiometrics/noise``). What of the
  counting floor that scatter leaves is one error shared by every reading, so it is kept out of
  the weights and carried as its own layer;
- the model is one value per 2-D cell, at least zero (``ProjectedGNCG`` with a lower bound),
  regularised by second differences along both axes as Minty & Brodie do, plus a weak pull
  towards the survey's median ground value that matters only where no reading constrains a
  cell (``inversion_smallness_length_m``);
- the trade-off is chosen by the discrepancy principle: beta is cooled from an eigenvalue
  estimate until the misfit reaches the number of data, and then searched with converged fits
  until a converged fit sits at that misfit.

The posterior standard deviation (diag of (G'W'WG + beta R)^-1, bounds ignored) and the model
resolution (diag of (G'W'WG + beta R)^-1 G'W'WG) are estimated by probing (Bekas, Kokiopoulou &
Saad 2007): the cells are coloured so that cells of one colour lie at least
``inversion_probe_spacing_cells`` apart in both directions, one probe vector per colour carries
random signs on its cells, and each probe takes one conjugate-gradient solve. The off-diagonal
terms between cells of one colour are what the estimate misses; exact solves at
``inversion_probe_checks`` cells measure that error.

A flat-earth variant fits the same readings with the ground a level plane under each reading's
footprint clearance: the 2-D deconvolution of Billings, Minty & Newsam (2003). Its ratio to the
terrain fit is the terrain effect. The Stage 2 grids, divided by the flat-ground kernel's
response at the reference clearance, are the before layer.

Validation: lines are split into folds, each fold left out in turn and its readings predicted
from a fit of the rest at the same trade-off per datum; the Stage 2 kriging is scored on the same
folds and records, its errors carried from the height-normalised scale to the flown values by
each reading's height factor. The take-off spots, measured on the ground at about the
calibration height, are compared with the fitted ground at the spot, within the spread between a
pad and its surroundings that the climbs measure.
"""

from __future__ import annotations

import gc
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

import numba
import numpy as np
import pandas as pd
import shapely
from scipy import sparse

from mining_pipeline.core import geostatistics, survey_lines
from mining_pipeline.core.radiometrics import gridding, height, noise, terrain_kernel
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.corrections import U_FROM_K_WEIGHT, UNIT_FACTORS

_prange = cast(Callable[[int], range], numba.prange)

#: Inverted quantity -> onboard column, its reported sigma, the nuclide whose unit factor and
#: variance floor apply (None for the total count, counted from the spectrum), the levelling
#: report's quantity and its height-factor column.
QUANTITIES = {
    "k_pct": ("k40_bq_kg", "k40_sigma_bq_kg", "k40", "k", "k40_height_factor", "%"),
    "eu_ppm": ("u238_bq_kg", "u238_sigma_bq_kg", "u238", "eu", "u238_height_factor", "ppm"),
    "eth_ppm": ("th232_bq_kg", "th232_sigma_bq_kg", "th232", "eth", "th232_height_factor", "ppm"),
    "tc_cps": ("tc_cps", "tc_sigma_cps", None, "tc", "tc_height_factor", "cps"),
}
#: Quantity -> the climb fit that calibrates its attenuation. U-238 is interpolated between K-40
#: and Th-232, as its height coefficient is (``corrections.U_FROM_K_WEIGHT``).
_CLIMB_FITS = {"k_pct": "k40_bq_kg", "eth_ppm": "th232_bq_kg", "tc_cps": "tc_cps"}
LAYERS = (
    "estimate",
    "anomaly_sigma",
    "total_sigma",
    "posterior_sigma",
    "noise_sigma",
    "level_sigma",
    "floor_sigma",
    "attenuation_sigma",
    "resolution",
    "flat_estimate",
    "terrain_effect",
    "before_after",
)
#: Take-off spots measured on more than one day are one site when within this distance.
_SITE_RADIUS_M = 15.0
#: Valleys and ridges for the terrain-effect summary: a cell this far below or above the mean
#: elevation of the square of ``_TPI_HALF_WIDTH_M`` around it.
_TPI_THRESHOLD_M = 10.0
_TPI_HALF_WIDTH_M = 150.0
#: A take-off spot agrees when its log ratio to the fitted ground is within this many of its
#: combined spreads, and the spots pass when this share of them agree.
_SPOT_Z = 2.0
_SPOT_PASS_SHARE = 0.9


@numba.njit(parallel=True, cache=True)
def _matmat(indptr, indices, data, block, out):
    for row in _prange(len(indptr) - 1):
        for position in range(indptr[row], indptr[row + 1]):
            column = indices[position]
            value = data[position]
            for k in range(block.shape[1]):
                out[row, k] += value * block[column, k]


@numba.njit(parallel=True, cache=True)
def _weighted_squares(indptr, indices, data, weights, out):
    for row in _prange(len(indptr) - 1):
        total = 0.0
        for position in range(indptr[row], indptr[row + 1]):
            total += data[position] * data[position] * weights[indices[position]]
        out[row] = total


class Operator:
    """A sparse kernel and its transpose, multiplied in parallel (scipy's products run on one core)."""

    def __init__(self, matrix: sparse.csr_matrix):
        self.matrix = matrix.tocsr()
        self.transpose = self.matrix.T.tocsr()

    @staticmethod
    def _product(matrix: sparse.csr_matrix, block: np.ndarray) -> np.ndarray:
        vector = block.ndim == 1
        values = np.ascontiguousarray(block[:, None] if vector else block, dtype=float)
        out = np.zeros((matrix.shape[0], values.shape[1]))
        _matmat(matrix.indptr, matrix.indices, matrix.data, values, out)
        return out[:, 0] if vector else out

    def matvec(self, block: np.ndarray) -> np.ndarray:
        return self._product(self.matrix, block)

    def rmatvec(self, block: np.ndarray) -> np.ndarray:
        return self._product(self.transpose, block)

    def weighted_column_squares(self, weights: np.ndarray) -> np.ndarray:
        """diag(G' diag(weights) G), without a squared copy of the kernel."""

        out = np.zeros(self.transpose.shape[0])
        _weighted_squares(
            self.transpose.indptr,
            self.transpose.indices,
            self.transpose.data,
            np.ascontiguousarray(weights, dtype=float),
            out,
        )
        return out


def _simulation(operator: Operator, cells: int):
    from simpeg import maps, simulation

    class KernelSimulation(simulation.LinearSimulation):
        """SimPEG's linear simulation with the kernel's parallel products."""

        def fields(self, m):
            self.model = m
            return operator.matvec(np.asarray(m, dtype=float))

        def Jvec(self, m, v, f=None):
            return operator.matvec(np.asarray(v, dtype=float))

        def Jtvec(self, m, v, f=None):
            return operator.rmatvec(np.asarray(v, dtype=float))

        def getJtJdiag(self, m, W=None, f=None):
            weights = (
                np.ones(operator.matrix.shape[0]) if W is None else np.asarray(W.diagonal()) ** 2
            )
            return operator.weighted_column_squares(weights)

    return KernelSimulation(G=operator.matrix, model_map=maps.IdentityMap(nP=cells))


@dataclass(frozen=True)
class Fit:
    model: np.ndarray
    beta: float
    misfit: float
    data: int
    iterations: int
    #: Hessian of the regularisation (SimPEG's ``deriv2``, twice the quadratic form's matrix).
    hessian: sparse.csr_matrix
    settled: bool = True
    search: dict = field(default_factory=dict)

    def summary(self) -> dict:
        return {
            "beta": self.beta,
            "misfit_chi2": self.misfit,
            "target_chi2": self.data,
            "misfit_over_target": self.misfit / self.data if self.data else None,
            "iterations": self.iterations,
            "settled": self.settled,
            **self.search,
        }


def _run(
    operator: Operator,
    observed: np.ndarray,
    sigma: np.ndarray,
    ground: terrain_kernel.Surface,
    settings: RadiometricSettings,
    *,
    reference: float,
    beta: float | None,
    start: np.ndarray,
    max_iterations: int,
):
    """One SimPEG run: cooled from an eigenvalue estimate to the target misfit when ``beta`` is
    None, otherwise converged at that fixed trade-off. Returns the run's pieces."""

    from simpeg import (
        data,
        data_misfit,
        directives,
        inverse_problem,
        inversion,
        optimization,
        regularization,
    )

    from mining_pipeline.core.magnetics.regularization import ObjectiveSettled
    from mining_pipeline.core.simpeg_runtime import (
        cache_constant_derivatives,
        without_evaluation_gc,
    )

    cells = ground.cells
    simulation = _simulation(operator, cells)
    observations = data.Data(
        simulation.survey,
        dobs=np.asarray(observed, dtype=float),
        standard_deviation=np.asarray(sigma, dtype=float),
    )
    misfit = data_misfit.L2DataMisfit(data=observations, simulation=simulation)
    # The second-difference terms are integrals of squared curvature over area and the smallness
    # an integral of squared departure, so their ratio is a length to the fourth power: features
    # shorter than about 2 pi times the length are governed by curvature.
    smoothing = settings.inversion_smallness_length_m**4
    regulariser = cache_constant_derivatives(
        regularization.WeightedLeastSquares(
            ground.mesh(),
            active_cells=ground.mesh_active(),
            alpha_s=1.0,
            alpha_x=0.0,
            alpha_y=0.0,
            alpha_xx=smoothing,
            alpha_yy=smoothing,
            reference_model=np.full(cells, reference),
        )
    )
    optimiser = optimization.ProjectedGNCG(
        maxIter=max_iterations,
        lower=0.0,
        upper=np.inf,
        cg_maxiter=settings.inversion_cg_max_iterations,
        cg_rtol=1e-4,
    )
    problem = inverse_problem.BaseInvProblem(
        misfit, regulariser, optimiser, **({"beta": float(beta)} if beta is not None else {})
    )
    history = directives.SaveOutputEveryIteration(on_disk=False)
    schedule = (
        [
            directives.BetaEstimate_ByEig(
                beta0_ratio=settings.inversion_beta0_ratio, random_seed=settings.seed
            ),
            directives.BetaSchedule(coolingFactor=settings.inversion_cooling_factor, coolingRate=1),
            directives.TargetMisfit(chifact=1.0),
        ]
        if beta is None
        else [ObjectiveSettled(misfit_change=1e-3)]
    )
    runner = inversion.BaseInversion(
        problem, directiveList=[*schedule, directives.UpdatePreconditioner(), history]
    )
    with without_evaluation_gc():
        model = np.asarray(runner.run(np.asarray(start, dtype=float)), dtype=float)
    iterations = int(getattr(optimiser, "iter", 0))
    # SimPEG's problem graphs are cyclic and the evaluations run without collection, so each
    # run frees what the runs before it left; successive fits do not pile up solver state.
    gc.collect()
    return {
        "model": model,
        "beta": float(problem.beta),
        "misfit": float(misfit(model)),
        "iterations": iterations,
        "settled": iterations < max_iterations,
        "regulariser": regulariser,
        "beta_history": [float(value) for value in (getattr(history, "beta", None) or [])],
        "misfit_history": [float(value) for value in (getattr(history, "phi_d", None) or [])],
    }


def fit(
    operator: Operator,
    observed: np.ndarray,
    sigma: np.ndarray,
    ground: terrain_kernel.Surface,
    settings: RadiometricSettings,
    *,
    reference: float,
    beta: float | None = None,
    start: np.ndarray | None = None,
    max_iterations: int | None = None,
) -> Fit:
    """A bounded, regularised fit of the readings, converged at its trade-off.

    Without ``beta`` the trade-off is found by the discrepancy principle: SimPEG cools beta from
    its eigenvalue estimate until the misfit first reaches the number of data, and that fit,
    which stops before its model has settled, starts a search for the trade-off whose converged
    fit sits within 5% in normalised misfit of the target (``reference_doi.trade_off_at_target``,
    the search the reference-model DOI pairs use). With ``beta`` the fit is converged there.
    """

    from mining_pipeline.core.reference_doi import trade_off_at_target

    cells = ground.cells
    initial = np.full(cells, reference) if start is None else np.asarray(start, dtype=float)
    limit = max_iterations or settings.inversion_max_iterations
    common: dict = {"reference": reference, "max_iterations": int(limit)}
    if beta is not None:
        run = _run(operator, observed, sigma, ground, settings, beta=beta, start=initial, **common)
        search: dict = {}
    else:
        cooled = _run(
            operator, observed, sigma, ground, settings, beta=None, start=initial, **common
        )

        def converge(trade_off: float, model):
            result = _run(
                operator, observed, sigma, ground, settings, beta=trade_off, start=model, **common
            )
            return result, result["misfit"], result["model"], result["settled"]

        _chosen, run, search = trade_off_at_target(
            converge, cooled["beta"], cooled["model"], target_phi=float(len(observed))
        )
        if run is None:
            run = cooled
        search = {
            "cooled": {
                "beta": cooled["beta"],
                "misfit_chi2": cooled["misfit"],
                "iterations": cooled["iterations"],
                "beta_history": cooled["beta_history"],
                "misfit_history": cooled["misfit_history"],
            },
            "trade_off_search": search,
        }
    return Fit(
        model=run["model"],
        beta=run["beta"],
        misfit=run["misfit"],
        data=len(observed),
        iterations=run["iterations"],
        hessian=sparse.csr_matrix(run["regulariser"].deriv2(run["model"])),
        settled=bool(run["settled"]),
        search=search,
    )


def _block_cg(apply, rhs: np.ndarray, precondition, *, rtol: float, maxiter: int):
    """Preconditioned conjugate gradients on every column of ``rhs`` at once."""

    solution = np.zeros_like(rhs)
    residual = rhs.copy()
    scale = np.linalg.norm(rhs, axis=0)
    scale[scale == 0] = 1.0
    preconditioned = precondition(residual)
    direction = preconditioned.copy()
    product = np.sum(residual * preconditioned, axis=0)
    relative = np.linalg.norm(residual, axis=0) / scale
    iterations = 0
    while iterations < maxiter and not np.all(relative < rtol):
        iterations += 1
        applied = apply(direction)
        curvature = np.sum(direction * applied, axis=0)
        step = np.divide(product, curvature, out=np.zeros_like(product), where=curvature > 0)
        solution += direction * step
        residual -= applied * step
        relative = np.linalg.norm(residual, axis=0) / scale
        preconditioned = precondition(residual)
        updated = np.sum(residual * preconditioned, axis=0)
        ratio = np.divide(updated, product, out=np.zeros_like(updated), where=product > 0)
        direction = preconditioned + direction * ratio
        product = updated
    return solution, iterations, float(np.max(relative))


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

    weights = 1.0 / np.asarray(sigma, dtype=float) ** 2
    root_weights = np.sqrt(weights)
    half = 0.5 * result.beta * result.hessian

    def data_term(block):
        return operator.rmatvec(weights[:, None] * operator.matvec(block))

    def apply(block):
        return data_term(block) + half @ block

    def solve(block):
        return _block_cg(apply, block, precondition, rtol=rtol, maxiter=maxiter)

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
    colour = np.empty(cells, dtype=np.int64)
    colour[number[rows, columns_index]] = (rows % spacing) * spacing + (columns_index % spacing)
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
            "cg_iterations": iterations,
            "cg_final_relative_residual": residuals,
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


@dataclass(frozen=True)
class Readings:
    """The readings of one quantity as flown, in concentration units, with their errors.

    ``sigma`` weights the fit: the random counting sigma and the scatter between consecutive
    readings beyond it (``noise.consecutive_excess``), in quadrature. ``counting`` is the random
    counting sigma alone and ``floor`` the part of the counting floor that scatter leaves shared
    (``noise.shared_floor``).
    """

    frame: pd.DataFrame
    observed: np.ndarray
    sigma: np.ndarray
    counting: np.ndarray
    floor: np.ndarray
    excess: dict = field(default_factory=dict)


def readings(
    records: pd.DataFrame,
    quantity: str,
    settings: RadiometricSettings,
    variance_floors: dict[str, dict[str, float]] | None,
) -> Readings:
    """Accepted line readings of ``quantity`` as flown, with the flight's level where applied.

    The level offsets are on the log scale (a gain), except eU's, which are additive and never
    applied. The random counting sigma is the reported counting sigma less the segment's
    variance floor; the fit's sigma adds the consecutive readings' excess scatter, and only what
    of the floor the excess leaves is returned as the shared floor (``core/radiometrics/noise``).
    """

    column, sigma_column, nuclide, level, _factor, _unit = QUANTITIES[quantity]
    chosen = records[
        records.accepted.astype(bool)
        & records.line_id.notna()
        & np.isfinite(records.x)
        & np.isfinite(records.y)
        & np.isfinite(records[column])
        & np.isfinite(records[sigma_column])
        & (records[sigma_column] > 0)
    ]
    scale = UNIT_FACTORS[settings.unit_factors][nuclide] if nuclide else 1.0
    offset = (
        chosen[f"level_offset_{level}"].to_numpy(dtype=float)
        if f"level_offset_{level}" in chosen
        else np.full(len(chosen), np.nan)
    )
    offset = np.nan_to_num(offset, nan=0.0)
    values = chosen[column].to_numpy(dtype=float) / scale
    reported = chosen[sigma_column].to_numpy(dtype=float) / scale
    floor_variance = (
        chosen.segment.map(
            {
                segment: float(entry.get(column, 0.0))
                for segment, entry in (variance_floors or {}).items()
            }
        )
        .fillna(0.0)
        .to_numpy(dtype=float)
        / scale**2
        if nuclide and "segment" in chosen
        else np.zeros(len(chosen))
    )
    if level == "eu":
        observed = values + offset
        gain = np.ones(len(chosen))
    else:
        gain = np.exp(offset)
        observed = values * gain
    random = np.sqrt(np.maximum(reported**2 - floor_variance, 0.0)) * gain
    floor = np.sqrt(floor_variance) * gain
    usable = random > 0
    kept = chosen[usable]
    measured = noise.consecutive_excess(
        kept.line_id,
        kept.centre_time_ms,
        observed[usable],
        random[usable],
        blocks=kept.block_id,
        x=kept.x,
        y=kept.y,
    )
    return Readings(
        kept,
        observed[usable],
        np.sqrt(random[usable] ** 2 + measured.variance),
        random[usable],
        noise.shared_floor(floor[usable], measured.variance),
        measured.report,
    )


#: GNSS heights further than this from the running median of this many records of their
#: recording are spikes, not flight.
_GNSS_SPIKE_M = 30.0
_GNSS_MEDIAN_RECORDS = 9


@dataclass(frozen=True)
class DetectorHeights:
    """Each record's detector elevation (``records``' index; NaN where none) and how it was
    taken."""

    elevation: pd.Series
    report: dict


def _screened_gnss(records: pd.DataFrame) -> np.ndarray:
    """Orthometric heights with spikes, ``_GNSS_SPIKE_M`` from their recording's running median
    of ``_GNSS_MEDIAN_RECORDS`` records, set missing."""

    heights = records.orthometric_height_m.to_numpy(dtype=float).copy()
    order = np.lexsort((records.centre_time_ms.to_numpy(), records.recording.astype(str)))
    ordered = pd.Series(heights[order])
    median = (
        ordered.groupby(records.recording.astype(str).to_numpy()[order])
        .transform(
            lambda part: part.rolling(_GNSS_MEDIAN_RECORDS, center=True, min_periods=1).median()
        )
        .to_numpy()
    )
    spikes = np.zeros(len(heights), dtype=bool)
    spikes[order] = np.abs(ordered.to_numpy() - median) > _GNSS_SPIKE_M
    heights[spikes] = np.nan
    return heights


def detector_elevation(
    records: pd.DataFrame,
    ground: terrain_kernel.Surface,
    settings: RadiometricSettings,
    readings_index: pd.Index,
) -> DetectorHeights:
    """The detector's elevation at every record, by ``inversion_detector_height``.

    The terrain under a record plus its laser range places the detector in the model's own
    frame, but the laser range jitters by about 1.5 m from reading to reading while the
    readings do not follow it. ``track_mean`` averages it along the track over the footprint
    length, as the footprint clearance averages the laser range
    (``corrections.along_track_mean``); over curved ground that average is biased. ``gnss``
    takes the receiver's orthometric height, spikes screened, which is smooth, and adds its
    difference from the terrain plus laser range averaged along the track over the same length:
    the geoid, the antenna's offset, the receiver's drift and the terrain model's errors longer
    than the footprint come from the terrain plus laser range, the shape within it from the
    receiver. Where the receiver's height is screened out or missing, the track mean stands in.
    Terrain is sampled only inside ``ground``'s frame. The report's spreads are over
    ``readings_index``.
    """

    from mining_pipeline.core.radiometrics.corrections import along_track_mean

    frame = ground.frame
    x = records.x.to_numpy(dtype=float)
    y = records.y.to_numpy(dtype=float)
    inside = (
        np.isfinite(x)
        & np.isfinite(y)
        & (x >= frame.west)
        & (x <= frame.west + frame.columns * frame.cell_m)
        & (y <= frame.north)
        & (y >= frame.north - frame.rows * frame.cell_m)
    )
    terrain = np.full(len(records), np.nan)
    terrain[inside] = ground.sample(x[inside], y[inside])
    laser_top = terrain + records.clearance_m.to_numpy(dtype=float)

    def along(values: np.ndarray) -> np.ndarray:
        return along_track_mean(
            records,
            values,
            settings.clearance_footprint_m,
            min_speed_m_s=settings.speed_window_m_s[0],
        )

    track = along(laser_top)
    chosen = records.index.get_indexer(readings_index)

    def spread(values: np.ndarray) -> dict:
        finite = values[chosen][np.isfinite(values[chosen])]
        return (
            {
                "median_m": float(np.median(finite)),
                "percentiles_5_95_m": [float(v) for v in np.percentile(finite, [5, 95])],
            }
            if finite.size
            else {}
        )

    window = (
        f"averaged along the track over {settings.clearance_footprint_m:g} m among records "
        f"moving at {settings.speed_window_m_s[0]:g} m/s or faster"
    )
    report: dict = {
        "model": settings.inversion_detector_height,
        "track_mean": {
            "basis": f"terrain under each record plus its laser range, {window}",
            "minus_terrain_plus_laser": spread(track - laser_top),
        },
    }
    elevation = track
    if settings.inversion_detector_height == "gnss":
        if "orthometric_height_m" not in records:
            raise ValueError("inversion_detector_height gnss needs the records' GNSS heights")
        gnss = _screened_gnss(records)
        anchored = gnss + along(laser_top - gnss)
        stand_in = ~np.isfinite(anchored)
        elevation = np.where(stand_in, track, anchored)
        report["gnss"] = {
            "basis": "receiver orthometric height, spikes more than "
            f"{_GNSS_SPIKE_M:g} m from the running median of {_GNSS_MEDIAN_RECORDS} records "
            "screened out, plus its difference from the terrain plus laser range "
            f"{window}; the track mean where it has none",
            "screened_spikes": int(
                np.count_nonzero(np.isfinite(records.orthometric_height_m) & ~np.isfinite(gnss))
            ),
            "track_mean_stand_ins": int(np.count_nonzero(stand_in[chosen])),
            "receiver_minus_terrain_plus_laser": spread(gnss - laser_top),
            "minus_terrain_plus_laser": spread(elevation - laser_top),
            "minus_track_mean": spread(elevation - track),
        }
    return DetectorHeights(pd.Series(elevation, index=records.index), report)


def track_positions(
    frame: pd.DataFrame, records: pd.DataFrame, elevation: pd.Series
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Where the spectra each reading of ``frame`` sums were taken: three positions a reading.

    A reading sits at the middle of the one-second spectra it sums (``records.analysis_records``),
    so a reading of three spectra, as every Artsat reading is, was taken at its centre and one
    second either side; other counts are taken as three positions over the same window. The
    positions lie along the reading's heading at its speed. Their elevation is ``elevation``
    (one per record of ``records``, ``detector_elevation``) interpolated in time along the
    reading's recording. Returns x, y and z with one row per reading.
    """

    half_s = (
        (frame.spectra_in_window.to_numpy(dtype=float) - 1) / 2
        if "spectra_in_window" in frame
        else np.ones(len(frame))
    )
    seconds = half_s[:, None] * np.array([-1.0, 0.0, 1.0])[None, :]
    heading = np.radians(frame.heading_deg.to_numpy(dtype=float))
    step = np.nan_to_num(frame.horizontal_speed_m_s.to_numpy(dtype=float))[:, None] * seconds
    x = frame.x.to_numpy(dtype=float)[:, None] + np.nan_to_num(step * np.sin(heading)[:, None])
    y = frame.y.to_numpy(dtype=float)[:, None] + np.nan_to_num(step * np.cos(heading)[:, None])
    times = frame.centre_time_ms.to_numpy(dtype=float)[:, None] + 1000.0 * seconds
    z = np.full(x.shape, np.nan)
    own = elevation.reindex(records.index).to_numpy(dtype=float)
    recordings = frame.recording.astype(str).to_numpy()
    for recording, part in records.groupby(records.recording.astype(str), sort=False):
        mine = recordings == recording
        if not mine.any():
            continue
        position = records.index.get_indexer(part.index)
        known = np.isfinite(own[position])
        source_times = part.centre_time_ms.to_numpy(dtype=float)[known]
        order = np.argsort(source_times)
        if not order.size:
            continue
        z[mine] = np.interp(times[mine], source_times[order], own[position][known][order])
    return x, y, z


def line_folds(line_ids, folds: int, seed: int) -> np.ndarray:
    """Each reading's fold: whole lines are dealt to folds in a seeded random order."""

    lines = np.unique(np.asarray(line_ids).astype(str))
    order = np.random.default_rng(seed).permutation(len(lines))
    fold_of = {line: int(position % folds) for position, line in zip(order, lines, strict=True)}
    return np.array([fold_of[str(line)] for line in line_ids], dtype=int)


#: A held-out reading's sigma: its weight in the misfit is zero to machine precision.
_HELD_OUT_SIGMA = 1e30


def held_out(
    operator: Operator,
    data: Readings,
    folds: np.ndarray,
    ground: terrain_kernel.Surface,
    settings: RadiometricSettings,
    *,
    reference: float,
    beta: float,
) -> tuple[np.ndarray, int]:
    """Each reading predicted from a fit without its fold, at the full fit's beta per datum,
    and how many of the fold fits settled within their iteration budget.

    A fold is left out by giving its readings no weight rather than by cutting the kernel's
    rows: every fold then shares the one kernel, where a cut copy and its transpose for each
    fold would hold about half a gigabyte apiece on the Artsat survey.
    """

    predicted = np.full(len(data.observed), np.nan)
    settled = 0
    for fold in np.unique(folds):
        keep = folds != fold
        result = fit(
            operator,
            data.observed,
            np.where(keep, data.sigma, _HELD_OUT_SIGMA),
            ground,
            settings,
            reference=reference,
            beta=beta * keep.sum() / len(keep),
            max_iterations=settings.inversion_fold_max_iterations,
        )
        predicted[~keep] = operator.matvec(result.model)[~keep]
        settled += int(result.settled)
    return predicted, settled


def _scores(observed, predicted, sigma, counting) -> dict:
    error = np.asarray(observed) - np.asarray(predicted)
    return {
        "records": int(len(error)),
        "mean_error": float(np.mean(error)),
        "rms_error": survey_lines.rms(error),
        "rms_error_relative_to_mean": survey_lines.rms(error) / float(np.mean(observed)),
        "rms_standardised_by_fit_sigma": survey_lines.rms(error / np.asarray(sigma)),
        "rms_standardised_by_counting_sigma": survey_lines.rms(error / np.asarray(counting)),
    }


def paired_bootstrap(
    observed: np.ndarray,
    first: np.ndarray,
    second: np.ndarray,
    lines,
    *,
    samples: int,
    seed: int,
) -> dict:
    """``RMS(first) - RMS(second)`` on the same held-out readings, with lines resampled.

    Readings along a line share their errors (the footprint, the flight's level), so whole
    lines are drawn with replacement, both predictions scored on the same draw. The difference
    is in percent of the drawn readings' mean. The first is ``better`` where the 90% interval
    lies below zero, ``worse`` where it lies above, and otherwise ``indistinguishable``.
    """

    observed = np.asarray(observed, dtype=float)
    labels, groups = np.unique(np.asarray(lines).astype(str), return_inverse=True)
    first_squares = np.bincount(groups, weights=(observed - first) ** 2, minlength=len(labels))
    second_squares = np.bincount(groups, weights=(observed - second) ** 2, minlength=len(labels))
    totals = np.bincount(groups, weights=observed, minlength=len(labels))
    counts = np.bincount(groups, minlength=len(labels))

    def difference(picked: np.ndarray) -> float:
        number = counts[picked].sum()
        return float(
            100
            * (
                math.sqrt(first_squares[picked].sum() / number)
                - math.sqrt(second_squares[picked].sum() / number)
            )
            / (totals[picked].sum() / number)
        )

    rng = np.random.default_rng(seed)
    draws = np.array(
        [difference(rng.integers(0, len(labels), len(labels))) for _ in range(samples)]
    )
    low, high = np.percentile(draws, [5, 95]) if len(draws) else (np.nan, np.nan)
    verdict = (
        "better"
        if high < 0
        else "worse"
        if low > 0
        else "indistinguishable"
        if len(draws)
        else None
    )
    return {
        "difference_pct_of_mean": difference(np.arange(len(labels))),
        "median": float(np.median(draws)) if len(draws) else None,
        "interval_90": [float(low), float(high)] if len(draws) else None,
        "lines": len(labels),
        "samples": int(samples),
        "verdict": verdict,
    }


def block_overlap(frame: pd.DataFrame, coverage) -> dict:
    """How many readings of each block lie inside another block's reach: there a fold's fit of
    one block also uses the other's readings, which the kriging of its own block does not."""

    x, y = frame.x.to_numpy(dtype=float), frame.y.to_numpy(dtype=float)
    blocks = frame.block_id.astype(str).to_numpy()
    out = {}
    for block in np.unique(blocks):
        mine = blocks == block
        inside = {
            str(row.block_id): int(shapely.contains_xy(row.geometry, x[mine], y[mine]).sum())
            for row in coverage.itertuples()
            if str(row.block_id) != block
        }
        out[str(block)] = {
            "readings": int(mine.sum()),
            "inside_reach_of": {name: count for name, count in inside.items() if count},
        }
    return out


#: What every fold fit shares with the full fit: they come from all lines, as the kriging's
#: variogram does, so neither is scored on a fold it never saw.
SHARED_BY_FOLDS = (
    "beta, the reference model, the consecutive excess and the flight level offsets come from "
    "all lines and are shared by every fold fit, as the Stage 2 variogram is by every kriged fold"
)


def kriging_held_out(
    data: Readings,
    quantity: str,
    folds: np.ndarray,
    grids: gridding.Grids,
) -> np.ndarray:
    """The Stage 2 kriging's prediction of each reading, its fold left out, as flown.

    Each block is kriged from its own records with its fitted model, as the grids were. The
    height-normalised prediction is divided by the reading's height factor and so returned on
    the flown scale of ``data.observed`` (both carry the same level). NaN for readings of blocks
    that were not gridded.
    """

    column = gridding.GRIDDED[quantity][0]
    factor_column = QUANTITIES[quantity][4]
    frame = data.frame
    predicted = np.full(len(frame), np.nan)
    for block_id, record in grids.blocks.items():
        entry = record.get("quantities", {}).get(quantity, {}) if record.get("gridded") else {}
        model = entry.get("model")
        if not model:
            continue
        chosen = (frame.block_id == block_id).to_numpy()
        part = frame[chosen]
        errors = gridding.block_errors(part, column)
        groups = folds[chosen][errors.usable]
        if len(errors.values) < 3 or len(np.unique(groups)) < 2:
            continue
        table = geostatistics.cross_validate(
            errors.records[["x", "y"]].to_numpy(dtype=float),
            errors.values,
            geostatistics.CovarianceModel(
                "spherical", model["sill"], model["range_m"], model["nugget"]
            ),
            groups=groups,
            error_variance=errors.random_variance,
        )
        index = np.flatnonzero(chosen)[errors.usable]
        predicted[index] = table.predicted.to_numpy(dtype=float) / errors.records[
            factor_column
        ].to_numpy(dtype=float)
    return predicted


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


def take_off_spots(
    records: pd.DataFrame,
    quantity: str,
    settings: RadiometricSettings,
    variance_floors: dict[str, dict[str, float]] | None,
    *,
    on_ground_m: float = 0.8,
) -> pd.DataFrame:
    """On-ground readings at take-off and landing spots, merged into sites.

    A spot is a run of at least three positioned on-ground records of one recording, as the
    climbs are found (``height.climbs``). Its value is their mean in concentration units, with
    its flight's level factor where the levelling applied one, as the airborne readings take
    it (``readings``), and its sigma their random counting error (the floor is shared with the
    airborne readings and cancels against the fitted ground). Spots are joined into sites by
    complete linkage, so no two spots of a site lie more than ``_SITE_RADIUS_M`` apart; a site
    is the inverse-variance mean of its visits, which it lists with their positions.
    """

    column, sigma_column, nuclide, level, _factor, _unit = QUANTITIES[quantity]
    scale = UNIT_FACTORS[settings.unit_factors][nuclide] if nuclide else 1.0
    floors = {
        segment: float(entry.get(column, 0.0)) for segment, entry in (variance_floors or {}).items()
    }
    offset_column = f"level_offset_{level}"
    spots = []
    for recording, group in records.groupby("recording", sort=False):
        group = group.sort_values("centre_time_ms")
        on_ground = (
            (group.clearance_m.to_numpy(dtype=float) < on_ground_m)
            & np.isfinite(group.x.to_numpy(dtype=float))
            & np.isfinite(group[column].to_numpy(dtype=float))
        )
        index = np.flatnonzero(on_ground)
        for run in np.split(index, np.flatnonzero(np.diff(index) > 1) + 1):
            if len(run) < 3:
                continue
            part = group.iloc[run]
            floor = floors.get(str(part.segment.iloc[0]), 0.0) if nuclide else 0.0
            random_variance = np.maximum(part[sigma_column].to_numpy(dtype=float) ** 2 - floor, 0)
            offset = (
                float(np.nan_to_num(np.nanmedian(part[offset_column].to_numpy(dtype=float))))
                if offset_column in part and np.isfinite(part[offset_column]).any()
                else 0.0
            )
            # eU's level offsets are additive and never applied, as for the airborne readings.
            gain = 1.0 if level == "eu" else math.exp(offset)
            spots.append(
                {
                    "recording": str(recording),
                    "x": float(np.median(part.x)),
                    "y": float(np.median(part.y)),
                    "records": len(run),
                    "value": float(part[column].mean()) / scale * gain,
                    "sigma": float(np.sqrt(random_variance.sum()) / len(run)) / scale * gain,
                }
            )
    table = pd.DataFrame(spots)
    if table.empty:
        return table
    from scipy.cluster.hierarchy import fcluster, linkage

    table["site"] = (
        fcluster(linkage(table[["x", "y"]].to_numpy(), "complete"), _SITE_RADIUS_M, "distance")
        if len(table) > 1
        else 1
    )
    rows = []
    for site, part in table.groupby("site"):
        weights = 1.0 / np.maximum(part.sigma.to_numpy(), 1e-12) ** 2
        rows.append(
            {
                "site": int(cast(int, site)),
                "x": float(np.average(part.x, weights=weights)),
                "y": float(np.average(part.y, weights=weights)),
                "visits": len(part),
                "records": int(part.records.sum()),
                "value": float(np.average(part.value, weights=weights)),
                "sigma": float(1.0 / np.sqrt(weights.sum())),
                "visit_values": [float(value) for value in part.value],
                "visit_positions": [
                    [float(x), float(y)] for x, y in zip(part.x, part.y, strict=True)
                ],
            }
        )
    return pd.DataFrame(rows)


def _grid_sample(ground: terrain_kernel.Surface, grid: np.ndarray, x, y) -> np.ndarray:
    """A north-up grid at points, bilinear, NaN where any neighbour is missing."""

    from scipy import ndimage

    frame = ground.frame
    column = (np.asarray(x, dtype=float) - frame.west) / frame.cell_m - 0.5
    row = (frame.north - np.asarray(y, dtype=float)) / frame.cell_m - 0.5
    return ndimage.map_coordinates(grid, [row, column], order=1, mode="constant", cval=np.nan)


#: Fewest climbs at other sites from which a site's pad-to-surroundings centre and spread are
#: taken.
_SPOT_MIN_CLIMBS = 5


def compare_spots(
    spots: pd.DataFrame,
    ground: terrain_kernel.Surface,
    estimate: np.ndarray,
    sigma: np.ndarray | None,
    published: np.ndarray,
    pads: list[dict] | None,
) -> dict:
    """The take-off sites against a ground surface there (acceptance 3).

    The pad reading sees the few metres of pad under the drone; the ground at the site is the
    ground around it, at the surface's resolution. The climbs over the pads measure how the two
    differ, ``ln(surroundings / pad)`` per climb (``pads``, from ``calibrate_attenuation`` at
    the applied attenuation). A site is judged against the climbs at the other sites (those
    whose pads lie more than ``_SITE_RADIUS_M`` from every visit of the site), so its own
    climbs do not set the band it is judged in: it agrees when ``ln(pad / surface)`` lies
    within ``_SPOT_Z`` times the root sum of squares of their spread and the two relative
    sigmas of their median. ``sigma`` is the surface's own uncertainty (none for a surface
    without one). Sites inside the published reach are judged; the others are listed. The
    count of sites within the same band about zero is reported beside it.
    """

    climbs = pd.DataFrame(pads or [])
    if spots.empty or len(climbs) < _SPOT_MIN_CLIMBS + 1:
        return {"judged": 0, "passed": None, "reason": "no take-off spot or too few climbs"}
    model = _grid_sample(ground, estimate, spots.x, spots.y)
    model_sigma = (
        _grid_sample(ground, sigma, spots.x, spots.y) if sigma is not None else np.zeros(len(spots))
    )
    inside = _grid_sample(ground, published.astype(float), spots.x, spots.y) > 0.5
    pad_x, pad_y = climbs.x.to_numpy(dtype=float), climbs.y.to_numpy(dtype=float)
    pad_ln = climbs.ln_surroundings_over_pad.to_numpy(dtype=float)
    values, sigmas = spots.value.to_numpy(dtype=float), spots.sigma.to_numpy(dtype=float)
    x, y = spots.x.to_numpy(dtype=float), spots.y.to_numpy(dtype=float)
    sites, visits_of = spots.site.to_numpy(dtype=int), spots.visits.to_numpy(dtype=int)
    rows, judged = [], []
    for index, positions in enumerate(spots.visit_positions):
        visits = np.asarray(positions, dtype=float).reshape(-1, 2)
        near = np.min(
            np.hypot(pad_x[:, None] - visits[None, :, 0], pad_y[:, None] - visits[None, :, 1]),
            axis=1,
        )
        others = pad_ln[near > _SITE_RADIUS_M]
        value, fitted = float(values[index]), float(model[index])
        own_sigma = float(model_sigma[index]) if np.isfinite(model_sigma[index]) else 0.0
        usable = (
            value > 0 and np.isfinite(fitted) and fitted > 0 and len(others) >= _SPOT_MIN_CLIMBS
        )
        centre = -float(np.median(others)) if usable else None
        spread_ln = float(np.std(others, ddof=1)) if usable else None
        log_ratio = math.log(value / fitted) if usable else None
        spread = (
            math.sqrt(spread_ln**2 + (sigmas[index] / value) ** 2 + (own_sigma / fitted) ** 2)
            if usable and spread_ln is not None
            else None
        )
        agrees = (
            bool(abs(log_ratio - centre) <= _SPOT_Z * spread)
            if log_ratio is not None and centre is not None and spread
            else None
        )
        about_zero = (
            bool(abs(log_ratio) <= _SPOT_Z * spread) if log_ratio is not None and spread else None
        )
        rows.append(
            {
                "site": int(sites[index]),
                "x": float(x[index]),
                "y": float(y[index]),
                "visits": int(visits_of[index]),
                "pad_value": value,
                "pad_sigma": float(sigmas[index]),
                "model_value": fitted if np.isfinite(fitted) else None,
                "model_sigma": own_sigma if np.isfinite(model_sigma[index]) else None,
                "ratio_pad_over_model": value / fitted if usable else None,
                "other_climbs": int(len(others)),
                "expected_ln_pad_over_model": centre,
                "allowed_ln": _SPOT_Z * spread if spread else None,
                "inside_reach": bool(inside[index]),
                "agrees": agrees,
                "agrees_about_one": about_zero,
            }
        )
        if inside[index] and agrees is not None:
            judged.append(rows[-1])
    agreeing = sum(1 for row in judged if row["agrees"])
    ratios = [row["ratio_pad_over_model"] for row in judged]
    return {
        "judged": len(judged),
        "agreeing": agreeing,
        "passed": bool(len(judged) >= 3 and agreeing >= _SPOT_PASS_SHARE * len(judged))
        if judged
        else None,
        "agreeing_about_one": sum(1 for row in judged if row["agrees_about_one"]),
        "rule": f"ln(pad / model) within {_SPOT_Z:g} x sqrt(spread^2 + relative sigmas^2) of the "
        "median ln(pad / surroundings) of the climbs at the other sites (more than "
        f"{_SITE_RADIUS_M:g} m from each of the site's visits, at least {_SPOT_MIN_CLIMBS}), "
        f"at {_SPOT_PASS_SHARE:.0%} of the sites inside the reach (at least three)",
        "climbs": int(len(climbs)),
        "climbs_spread_ln": float(np.std(pad_ln, ddof=1)),
        "climbs_median_ratio_pad_over_surroundings": float(np.exp(-np.median(pad_ln))),
        "median_ratio_pad_over_model": float(np.median(ratios)) if ratios else None,
        "sites": rows,
    }


def _published(grids: gridding.Grids, frame) -> np.ndarray:
    """Cells inside the Stage 2 grids' reach (already clipped to the licence)."""

    x, y = frame.centres()
    if grids.coverage.empty:
        return np.zeros(x.shape, dtype=bool)
    return shapely.contains_xy(grids.coverage.union_all(), x, y)


def _stage2_on(grids: gridding.Grids, quantity: str, frame) -> np.ndarray:
    """The Stage 2 estimate at each inversion cell centre: the 20 m cell holding it."""

    x, y = frame.centres()
    source = grids.frame
    column = np.floor((x - source.west) / source.cell_m).astype(int)
    row = np.floor((source.north - y) / source.cell_m).astype(int)
    inside = (column >= 0) & (column < source.columns) & (row >= 0) & (row < source.rows)
    out = np.full(x.shape, np.nan)
    estimate = grids.layers.get(quantity, {}).get("estimate")
    if estimate is not None:
        out[inside] = estimate[row[inside], column[inside]]
    return out


def _terrain_effect_summary(effect, elevation, frame, published) -> dict:
    from scipy import stats

    from mining_pipeline.core.terrain.dem import local_relief

    position = np.ma.filled(
        local_relief(elevation, int(round(_TPI_HALF_WIDTH_M / frame.cell_m))), np.nan
    ).astype(float)
    usable = published & np.isfinite(effect) & np.isfinite(position)
    if not usable.any():
        return {}
    values, relief = effect[usable], position[usable]
    valley, ridge = relief < -_TPI_THRESHOLD_M, relief > _TPI_THRESHOLD_M
    return {
        "percentiles_5_25_50_75_95": [float(v) for v in np.percentile(values, [5, 25, 50, 75, 95])],
        "valley_median": float(np.median(values[valley])) if valley.any() else None,
        "ridge_median": float(np.median(values[ridge])) if ridge.any() else None,
        "valley_cells": int(valley.sum()),
        "ridge_cells": int(ridge.sum()),
        "spearman_with_topographic_position": float(stats.spearmanr(values, relief).statistic),
        "topographic_position": f"elevation less the mean over {2 * _TPI_HALF_WIDTH_M:g} m "
        f"squares; valleys below -{_TPI_THRESHOLD_M:g} m, ridges above +{_TPI_THRESHOLD_M:g} m",
    }


@dataclass
class InversionResult:
    frame: object
    #: Quantity -> layer (``LAYERS``) -> north-up array over ``frame``, NaN outside the reach.
    layers: dict[str, dict[str, np.ndarray]]
    report: dict
    seconds: dict[str, float] = field(default_factory=dict)


def pass_attenuation(
    records: pd.DataFrame,
    terrain: terrain_kernel.Surface,
    elevation: pd.Series,
    reference_density: float,
    settings: RadiometricSettings,
) -> dict[str, dict]:
    """The effective attenuation of K-40, Th-232 and the total count from the repeated passes.

    The readings are those the height response is measured on (``height.qualifying_cells``):
    accepted readings of ground cells crossed on several passes at different heights. Each is
    placed as the inversion places its readings (``track_positions`` at ``elevation``) over
    ``terrain``, whose frame must reach a kernel radius beyond them, and its kernel row sum is
    computed at every ``terrain_kernel.PASS_MU_GRID`` value in one kernel build; the attenuation
    is fitted with each cell's level free (``terrain_kernel.fit_cell_attenuation``). These are
    the readings the inversion fits, flown at the survey's heights, as IAEA-TECDOC-1363 takes
    height coefficients from flights over a test line; the climbs over the take-off pads are
    reported beside them as a check.
    """

    accepted = records[records.accepted.astype(bool)]
    out = {}
    for quantity, column in _CLIMB_FITS.items():
        cells = height.qualifying_cells(
            accepted,
            column,
            cell_m=settings.height_cell_m,
            min_records=settings.height_cell_min_records,
            min_passes=settings.height_cell_min_passes,
            min_spread_m=settings.height_cell_min_spread_m,
        )
        x, y, z = track_positions(cells, records, elevation)
        density = cells.air_density_kg_m3.to_numpy(dtype=float) / reference_density
        usable = np.all(np.isfinite(np.stack((x, y, z))), axis=(0, 2)) & np.isfinite(density)
        cells, x, y, z, density = cells[usable], x[usable], y[usable], z[usable], density[usable]
        if cells.cell.nunique() < 3:
            out[quantity] = {"mu_per_m": None, "cells": int(cells.cell.nunique())}
            continue
        around = replace(
            terrain,
            active=terrain_kernel.cells_within(
                terrain.frame, x.ravel(), y.ravel(), settings.inversion_kernel_radius_m
            ),
        )
        built = terrain_kernel.kernel(
            around,
            x,
            y,
            z,
            mu_per_m=terrain_kernel.PASS_MU_GRID,
            density_ratio=density,
            radius_m=settings.inversion_kernel_radius_m,
            calibration_height_m=settings.inversion_calibration_height_m,
            occlusion_tolerance_m=settings.inversion_occlusion_tolerance_m,
        )
        sums = np.column_stack(
            [np.asarray(matrix.sum(axis=1)).ravel() for matrix in built.matrices]
        )
        del built
        fitted = terrain_kernel.fit_cell_attenuation(
            sums,
            np.log(cells[column].to_numpy(dtype=float)),
            cells.cell.to_numpy(),
            samples=settings.bootstrap_samples,
            seed=settings.seed,
        )
        fitted["exponential_equivalent_at_reference_per_m"] = terrain_kernel.exponential_equivalent(
            settings.reference_clearance_m,
            fitted["mu_per_m"],
            radius_m=settings.inversion_kernel_radius_m,
        )
        out[quantity] = fitted
    return out


def _attenuation(
    passes: dict[str, dict],
    climb_records: pd.DataFrame,
    reference_density: float,
    settings: RadiometricSettings,
    responses: dict | None,
) -> dict[str, dict]:
    """Each quantity's applied attenuation: the repeated passes', else the climbs'.

    U-238 is interpolated between K-40 and Th-232, as its height coefficient is. The climbs
    are fitted as an independent check and give each pad's difference from its surroundings at
    the applied attenuation.
    """

    radius = settings.inversion_kernel_radius_m

    def climbs(column: str, levels_at: float | None) -> dict:
        return terrain_kernel.calibrate_attenuation(
            climb_records,
            column,
            window_m=settings.climb_window_m,
            reference_density=reference_density,
            radius_m=radius,
            calibration_height_m=settings.inversion_calibration_height_m,
            reference_clearance_m=settings.reference_clearance_m,
            samples=settings.bootstrap_samples,
            seed=settings.seed,
            levels_at=levels_at,
        )

    out: dict[str, dict] = {}
    for quantity, column in _CLIMB_FITS.items():
        fitted = passes.get(quantity, {})
        if fitted.get("mu_per_m"):
            entry = {
                "mu_per_m": fitted["mu_per_m"],
                "interval": fitted["interval"],
                "basis": "repeated passes over the same ground cells, through the terrain kernel",
            }
        else:
            check = climbs(column, None)
            entry = {
                "mu_per_m": check.get("mu_per_m"),
                "interval": check.get("interval", [None, None]),
                "basis": "climbs over the take-off pads: too few repeated passes",
            }
        entry["passes"] = fitted
        entry["climbs"] = climbs(column, entry["mu_per_m"])
        out[quantity] = entry
    k, th = out["k_pct"], out["eth_ppm"]
    if k.get("mu_per_m") and th.get("mu_per_m"):

        def between(first, second):
            return U_FROM_K_WEIGHT * first + (1 - U_FROM_K_WEIGHT) * second

        mu = between(k["mu_per_m"], th["mu_per_m"])
        out["eu_ppm"] = {
            "mu_per_m": mu,
            "interval": [between(a, b) for a, b in zip(k["interval"], th["interval"], strict=True)]
            if None not in k["interval"] and None not in th["interval"]
            else [None, None],
            "basis": "interpolated between K-40 and Th-232 by narrow-beam air attenuation, as "
            "the height coefficient is; the onboard U-238 is too noisy to calibrate alone",
            "climbs": climbs("u238_bq_kg", mu),
        }
    responses = responses or {}
    for quantity, entry in out.items():
        nuclide = QUANTITIES[quantity][2]
        mu = entry.get("mu_per_m")
        if mu:
            entry["mu_stp_per_m"] = mu * height.STP_DENSITY / reference_density
            entry["reference_air_density_kg_m3"] = reference_density
            entry["kernel_radius_m"] = radius
            entry["exponential_equivalent_at_reference_per_m"] = (
                terrain_kernel.exponential_equivalent(
                    settings.reference_clearance_m, mu, radius_m=radius
                )
            )
            entry["relative_response_at_reference"] = float(
                terrain_kernel.relative_response(
                    settings.reference_clearance_m,
                    mu,
                    radius_m=radius,
                    calibration_height_m=settings.inversion_calibration_height_m,
                )
            )
        entry["pad_to_surroundings"] = entry["climbs"].get("pad_to_surroundings")
        if nuclide is not None and nuclide in terrain_kernel.NARROW_BEAM_CM2_G:
            # Unscattered photons alone, at any radius: the fitted coefficients hold the
            # scattered photons that still reach the detector within the kernel's radius.
            entry["narrow_beam_mu_per_m"] = (
                terrain_kernel.NARROW_BEAM_CM2_G[nuclide] * reference_density / 10.0
            )
        fitted = responses.get(nuclide or "tc")
        if fitted is not None:
            entry["height_py_exponential_per_m"] = {
                "passes": fitted.mu_per_m,
                "passes_interval": list(fitted.mu_interval),
                "climbs": fitted.climb_mu_per_m,
                "climbs_interval": list(fitted.climb_mu_interval),
            }
    return out


def invert_survey(
    records: pd.DataFrame,
    grids: gridding.Grids,
    settings: RadiometricSettings,
    *,
    dem_path: Path,
    epsg: int,
    reference_density: float,
    variance_floors: dict[str, dict[str, float]] | None = None,
    responses: dict | None = None,
    log: Callable[[str], None] | None = None,
    compare_kriging: bool = True,
    levelling: dict | None = None,
) -> InversionResult:
    """Invert every quantity in ``inversion_quantities`` over the registered terrain.

    ``records`` are the levelled records with line, role and block; ``grids`` the Stage 2 grids,
    whose reach bounds the published cells and whose estimates are the before layer.
    ``levelling`` is the levelling report, whose flight-level errors the level sigma carries;
    without it they count as not identifiable.
    ``compare_kriging`` re-runs the Stage 2 kriging on the held-out folds, which holds a few
    square matrices of a block's record count (about 4 GiB for 9,000 records); without it the
    folds score the inversions alone and no fold verdict is given.
    """

    say = log or (lambda message: None)
    clock = {"start": time.perf_counter()}
    rows = records[
        records.accepted.astype(bool)
        & records.line_id.notna()
        & np.isfinite(records.x)
        & np.isfinite(records.y)
    ]
    if rows.empty:
        raise ValueError("no accepted line readings to invert")
    radius = settings.inversion_kernel_radius_m
    # The frame reaches a kernel radius beyond every accepted reading, not only the line
    # readings, so the repeated passes off the lines see their whole ground.
    accepted = records[
        records.accepted.astype(bool) & np.isfinite(records.x) & np.isfinite(records.y)
    ]
    frame = terrain_kernel.frame_around(
        accepted.x, accepted.y, settings.inversion_cell_m, radius + settings.inversion_cell_m
    )
    elevation = terrain_kernel.elevation_on_frame(dem_path, frame, epsg)
    terrain = terrain_kernel.surface(frame, elevation, np.ones(elevation.shape, dtype=bool))
    heights = detector_elevation(records, terrain, settings, rows.index)
    positions = track_positions(rows, records, heights.elevation)
    placed = np.all(np.isfinite(np.stack(positions)), axis=(0, 2))
    if not placed.any():
        raise ValueError("no accepted line reading has a detector elevation")
    rows = rows[placed]
    positions = tuple(values[placed] for values in positions)
    active = terrain_kernel.cells_within(frame, rows.x, rows.y, radius)
    ground = terrain_kernel.surface(frame, elevation, active)
    level = terrain_kernel.flat_surface(frame, active)
    published = _published(grids, frame) & active
    blocks = (
        gridding.cell_owners(grids.coverage, *frame.centres())
        if not grids.coverage.empty
        else np.full((frame.rows, frame.columns), "", dtype=object)
    )
    climb_records = height.climbs(records, radius_m=settings.climb_radius_m)
    passes = pass_attenuation(records, terrain, heights.elevation, reference_density, settings)
    attenuation = _attenuation(passes, climb_records, reference_density, settings, responses)
    del terrain
    clock["calibration"] = time.perf_counter() - clock["start"]
    say(f"inversion: {ground.cells} cells, {len(rows)} readings")
    layers: dict[str, dict[str, np.ndarray]] = {}
    quantities: dict[str, dict] = {}
    rng = np.random.default_rng(settings.seed)
    published_numbers = ground.number[published]
    probe_cells = np.zeros(ground.cells, dtype=bool)
    probe_cells[published_numbers] = True
    check_cells = (
        rng.choice(
            published_numbers,
            min(settings.inversion_probe_checks, len(published_numbers)),
            replace=False,
        )
        if len(published_numbers)
        else np.array([], dtype=np.int64)
    )
    for quantity in settings.inversion_quantities:
        mu = attenuation.get(quantity, {}).get("mu_per_m")
        if not mu:
            quantities[quantity] = {"inverted": False, "reason": "no attenuation calibration"}
            continue
        started = time.perf_counter()
        data = readings(rows, quantity, settings, variance_floors)
        frame_rows = data.frame
        x, y, z = (values[rows.index.get_indexer(frame_rows.index)] for values in positions)
        ratio = frame_rows.air_density_kg_m3.to_numpy(dtype=float) / reference_density
        # The attenuation's 5% and 95% values are built with it, for the fits that carry its
        # uncertainty into the model.
        interval = [value for value in attenuation[quantity].get("interval") or () if value]
        sides = interval if len(interval) == 2 else []
        terrain = terrain_kernel.kernel(
            ground,
            x,
            y,
            z,
            mu_per_m=[mu, *sides],
            density_ratio=ratio,
            radius_m=radius,
            calibration_height_m=settings.inversion_calibration_height_m,
            occlusion_tolerance_m=settings.inversion_occlusion_tolerance_m,
        )
        flat = terrain_kernel.kernel(
            level,
            x,
            y,
            z - ground.sample(x, y),
            mu_per_m=mu,
            density_ratio=ratio,
            radius_m=radius,
            calibration_height_m=settings.inversion_calibration_height_m,
            occlusion=False,
        )
        matrix, flat_matrix = terrain.matrices[0], flat.matrices[0]
        side_matrices = list(terrain.matrices[1:])
        kernel_shares = {
            "hidden_pair_share": terrain.hidden_share,
            "hidden_weight_share_median_p99_max": [
                float(v) for v in np.percentile(terrain.hidden_weight_share, [50, 99, 100])
            ],
            "facing_away_share": terrain.facing_away_share,
        }
        sums = np.asarray(matrix.sum(axis=1)).ravel()
        reference = float(np.median(data.observed / sums))
        say(f"inversion: {quantity} terrain fit")
        terrain_operator, flat_operator = Operator(matrix), Operator(flat_matrix)
        terrain_fit = fit(
            terrain_operator, data.observed, data.sigma, ground, settings, reference=reference
        )
        say(f"inversion: {quantity} flat-earth fit")
        flat_fit = fit(
            flat_operator, data.observed, data.sigma, level, settings, reference=reference
        )
        relative_change = np.full(ground.cells, np.nan)
        side_settled = []
        if side_matrices:
            say(f"inversion: {quantity} fits at the attenuation's 5% and 95%")
            side_models = []
            for side in side_matrices:
                side_fit = fit(
                    Operator(side),
                    data.observed,
                    data.sigma,
                    ground,
                    settings,
                    reference=reference,
                    beta=terrain_fit.beta,
                    start=terrain_fit.model,
                )
                side_models.append(side_fit.model)
                side_settled.append(side_fit.settled)
            # The 5-95% interval spans 2 x 1.645 sigma of a normal estimate.
            with np.errstate(divide="ignore", invalid="ignore"):
                relative_change = np.abs(side_models[1] - side_models[0]) / (
                    2 * height._Z90 * np.abs(terrain_fit.model)
                )
            del side_models
        del side_matrices, terrain
        say(f"inversion: {quantity} posterior")
        flight_levels = level_errors(data, quantity, levelling)
        spread = posterior(
            terrain_operator,
            data.sigma,
            data.floor,
            terrain_fit,
            ground,
            settings,
            probe_cells=probe_cells,
            check_cells=check_cells,
            level=flight_levels if isinstance(flight_levels, LevelErrors) else None,
            predictive_readings=predictive_sample(frame_rows, settings),
        )
        uncertainty, uncertainty_report = sigma_layers(
            ground, spread, relative_change, terrain_fit.model, blocks, published
        )
        estimate = ground.to_grid(terrain_fit.model)
        flat_estimate = ground.to_grid(flat_fit.model)
        relative = terrain_kernel.relative_response(
            settings.reference_clearance_m,
            mu,
            radius_m=radius,
            calibration_height_m=settings.inversion_calibration_height_m,
        )
        before = _stage2_on(grids, quantity, frame) / float(relative)
        with np.errstate(divide="ignore", invalid="ignore"):
            effect = np.where(flat_estimate > 0, estimate / flat_estimate, np.nan)
            before_after = np.where(before > 0, estimate / before, np.nan)
        full = {
            "estimate": estimate,
            **uncertainty,
            "resolution": ground.to_grid(spread.resolution),
            "flat_estimate": flat_estimate,
            "terrain_effect": effect,
            "before_after": before_after,
        }
        validation: dict = {}
        if settings.inversion_folds >= 2:
            say(f"inversion: {quantity} held-out folds")
            folds = line_folds(
                frame_rows.line_id.to_numpy(), settings.inversion_folds, settings.seed
            )
            held_terrain, settled_terrain = held_out(
                terrain_operator,
                data,
                folds,
                ground,
                settings,
                reference=reference,
                beta=terrain_fit.beta,
            )
            held_flat, settled_flat = held_out(
                flat_operator, data, folds, level, settings, reference=reference, beta=flat_fit.beta
            )
            kriged = (
                kriging_held_out(data, quantity, folds, grids)
                if compare_kriging
                else np.full(len(data.observed), np.nan)
            )
            validation["folds"] = {
                "folds": settings.inversion_folds,
                "lines": int(frame_rows.line_id.nunique()),
                "settled_fits": {"terrain": settled_terrain, "flat": settled_flat},
                "fold_iteration_cap": settings.inversion_fold_max_iterations,
                "kriging_compared": compare_kriging,
                "shared": SHARED_BY_FOLDS,
            }
            if not grids.coverage.empty:
                validation["block_overlap"] = block_overlap(frame_rows, grids.coverage)
            validation["coverage"] = predictive_coverage(
                data.observed - held_terrain,
                data,
                spread.predictive,
                frame_rows.block_id.to_numpy(),
            )
            for block_id in sorted(frame_rows.block_id.dropna().unique()):
                chosen = (frame_rows.block_id == block_id).to_numpy() & (
                    np.isfinite(kriged) if compare_kriging else True
                )
                if chosen.sum() < 10:
                    continue
                entry: dict = {
                    method: _scores(
                        data.observed[chosen],
                        predicted[chosen],
                        data.sigma[chosen],
                        data.counting[chosen],
                    )
                    for method, predicted in (
                        ("terrain_inversion", held_terrain),
                        ("flat_inversion", held_flat),
                        *((("stage2_kriging", kriged),) if compare_kriging else ()),
                    )
                }
                entry["passed"] = None
                if compare_kriging:
                    entry["terrain_minus_kriging"] = paired_bootstrap(
                        data.observed[chosen],
                        held_terrain[chosen],
                        kriged[chosen],
                        frame_rows.line_id.to_numpy()[chosen],
                        samples=settings.bootstrap_samples,
                        seed=settings.seed,
                    )
                    entry["passed"] = entry["terrain_minus_kriging"]["verdict"] != "worse"
                validation.setdefault("blocks", {})[str(block_id)] = entry
        spots = take_off_spots(records, quantity, settings, variance_floors)
        pads = attenuation[quantity].get("climbs", {}).get("pads")
        # The flat-earth and Stage 2 surfaces face the same rule, so a pass shows what the
        # rule can tell apart.
        spot_check = {
            surface: compare_spots(spots, ground, values, own_sigma, published, pads)
            for surface, values, own_sigma in (
                ("terrain", estimate, full["anomaly_sigma"]),
                ("flat_earth", flat_estimate, None),
                ("stage2_before", before, None),
            )
        }
        layers[quantity] = {
            name: np.where(published, values, np.nan) for name, values in full.items()
        }
        relative_floor = np.median(data.floor / np.abs(data.observed))
        quantities[quantity] = {
            "inverted": True,
            "unit": QUANTITIES[quantity][5],
            "data": {
                "records": len(data.observed),
                "median_value_as_flown": float(np.median(data.observed)),
                "median_relative_counting_sigma": float(
                    np.median(data.counting / np.abs(data.observed))
                ),
                "median_relative_fit_sigma": float(np.median(data.sigma / np.abs(data.observed))),
                "consecutive_excess": data.excess,
                "median_relative_floor_sigma": float(relative_floor),
            },
            "attenuation_mu_per_m": mu,
            "attenuation_uncertainty": {
                "mu_5_95_per_m": sides or None,
                "side_fits_settled": side_settled,
                "median_relative_model_change_in_reach": float(
                    np.nanmedian(ground.to_grid(relative_change)[published])
                )
                if np.isfinite(ground.to_grid(relative_change)[published]).any()
                else None,
                "basis": "fits at the attenuation's 5% and 95% values with beta fixed at the "
                "main fit's; each cell's sigma is their difference over 2 x 1.645",
            },
            "reference_model": reference,
            "kernel": {
                "terrain_nonzeros": int(matrix.nnz),
                "flat_nonzeros": int(flat_matrix.nnz),
                **kernel_shares,
                "median_row_sum": float(np.median(sums)),
                "flat_relative_response_at_reference": float(relative),
            },
            "terrain_fit": terrain_fit.summary(),
            "flat_fit": flat_fit.summary(),
            "posterior": spread.report,
            "uncertainty": {
                **uncertainty_report,
                "level_basis": flight_levels
                if isinstance(flight_levels, str)
                else flight_levels.basis,
            },
            "medians_in_reach": {
                name: float(np.nanmedian(values[published]))
                if np.isfinite(values[published]).any()
                else None
                for name, values in full.items()
            },
            "terrain_effect": _terrain_effect_summary(effect, elevation, frame, published),
            "before_after": {
                "percentiles_5_50_95": [
                    float(v) for v in np.nanpercentile(before_after[published], [5, 50, 95])
                ]
                if np.isfinite(before_after[published]).any()
                else None,
                "conversion": "the Stage 2 grid (levelled, at the reference clearance) divided by "
                "the calibrated flat-ground kernel's response at that clearance relative to the "
                f"calibration height ({float(relative):.3f}), sampled at each inversion cell from "
                "the Stage 2 cell holding its centre",
            },
            "leave_lines_out": validation,
            "take_off_spots": spot_check,
            "seconds": time.perf_counter() - started,
        }
        say(f"inversion: {quantity} done in {time.perf_counter() - started:.0f} s")
    clock["total"] = time.perf_counter() - clock["start"]
    report = {
        "frame": {
            "west": frame.west,
            "north": frame.north,
            "cell_m": frame.cell_m,
            "columns": frame.columns,
            "rows": frame.rows,
            "epsg": epsg,
            "model_cells": ground.cells,
            "published_cells": int(published.sum()),
        },
        "kernel": {
            "radius_m": radius,
            "calibration_height_m": settings.inversion_calibration_height_m,
            "subcell_rule": f"facets within {terrain_kernel._SUBCELL_FACTOR:g} cell widths of "
            f"the detector averaged over up to {terrain_kernel._SUBCELL_MAX} x "
            f"{terrain_kernel._SUBCELL_MAX} points",
            "occlusion_tolerance_m": settings.inversion_occlusion_tolerance_m,
            "positions": "three a reading, where the spectra it sums were taken: its centre and "
            "its speed times one second either side along its heading",
            "detector_elevation": heights.report,
            "readings_without_detector_elevation": int(np.count_nonzero(~placed)),
            "flat_earth_height": "each position's detector elevation less the terrain under it",
        },
        "attenuation": attenuation,
        "quantities": quantities,
        "acceptance": acceptance(quantities),
        "limitations": list(LIMITATIONS),
        "seconds": clock,
    }
    return InversionResult(frame, layers, report, clock)


LIMITATIONS = (
    "Ground values are in the onboard calibration's units (a detector 80 cm above flat ground), "
    "which are unverified for this unit: they are relative.",
    "Gamma rays come from the top 30-50 cm, so the model is a surface; it says nothing of depth.",
    "The terrain is the 30 m registered model: relief and gullies finer than it are not modelled, "
    "and its errors under the detector move the modelled clearance.",
    "The attenuation is an effective coefficient fitted on the climbs over the take-off pads, so "
    "scattered photons are folded into it; spectral shape changes with height are not modelled.",
    "The sigmas are linearised about the fit with the zero bound ignored. The posterior sigma "
    "holds the readings' noise and the regulariser read as a prior (the expected smoothing "
    "error); the anomaly sigma adds the flights' level errors and the part of the attenuation's "
    "uncertainty that differs between places, and the total sigma the shared counting floor "
    "and the block's shared attenuation scale.",
    "No background, cosmic or radon correction; eU is radon-uncorrected and context only.",
)


def acceptance(quantities: dict[str, dict]) -> dict:
    """The acceptance results the inversion itself measures, per quantity."""

    inverted = {name: entry for name, entry in quantities.items() if entry.get("inverted")}
    return {
        "synthetic_tests": "tests/test_radiometrics_inversion.py, run with the repository's "
        "tests rather than by the operation",
        "leave_lines_out_rule": "per block, the terrain inversion's RMS error on the held-out "
        "flown readings is not worse than the Stage 2 kriging's on the same folds and readings, "
        "both carried to the flown scale: the 90% interval of their difference, with lines "
        "resampled, does not lie wholly above zero",
        "leave_lines_out": {
            name: {
                block: record["passed"]
                for block, record in entry.get("leave_lines_out", {}).get("blocks", {}).items()
            }
            for name, entry in inverted.items()
        },
        "take_off_spots_rule": _spot_rule(inverted),
        "take_off_spots": {
            name: {
                surface: record.get("passed")
                for surface, record in entry.get("take_off_spots", {}).items()
            }
            for name, entry in inverted.items()
        },
    }


def _spot_rule(inverted: dict[str, dict]) -> str | None:
    for entry in inverted.values():
        rule = entry.get("take_off_spots", {}).get("terrain", {}).get("rule")
        if rule:
            return rule
    return None
