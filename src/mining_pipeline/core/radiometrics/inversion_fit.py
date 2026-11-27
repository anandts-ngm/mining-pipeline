"""The terrain-aware inversion's fit: a bounded, regularised least-squares fit with SimPEG.

The model is one value per 2-D cell, at least zero (``ProjectedGNCG`` with a lower bound),
regularised by second differences along both axes as Minty & Brodie (2016) do, plus a weak pull
towards the survey's median ground value that matters only where no reading constrains a cell
(``inversion_smallness_length_m``). The trade-off is chosen by the discrepancy principle: beta is
cooled from an eigenvalue estimate until the misfit reaches the number of data, and then searched
with converged fits until a converged fit sits at that misfit. Held-out folds leave whole lines
out and refit at the full fit's beta per datum.
"""

from __future__ import annotations

import gc
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

import numba
import numpy as np
from scipy import sparse

from mining_pipeline.core.radiometrics import terrain_kernel
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.inversion_readings import (
    Readings,
)

_prange = cast(Callable[[int], range], numba.prange)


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
