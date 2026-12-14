"""Bounded DC/IP solvers with consistent residuals and explicit numerical outcomes."""

from __future__ import annotations

import gc
import logging
from dataclasses import dataclass
from functools import partial
from typing import Any

import numpy as np

from mining_pipeline.core.trade_off import Settled, smoothest_at_target


@dataclass(frozen=True)
class FitResult:
    model: np.ndarray
    predicted: np.ndarray
    sensitivity: np.ndarray
    metadata: dict[str, Any]


def fit_metrics(observed, predicted, uncertainty, *, iterations, limit, settings):
    """A fit's misfit and status. A fit that spent its iteration budget is ``ITERATION_LIMIT``
    whatever its misfit, as a magnetic fit is (``magnetics.model_quality.fit_status``): a
    misfit within the tolerance does not show that the fit stopped changing, so only a fit that
    ended within its budget and within the tolerance is ``FIT_TARGET_REACHED``."""

    residual = (np.asarray(predicted) - np.asarray(observed)) / np.asarray(uncertainty)
    valid = (
        residual.size > 0 and np.isfinite(residual).all() and (np.asarray(uncertainty) > 0).all()
    )
    nrms = float(np.sqrt(np.mean(residual**2))) if valid else None
    c = settings.huber_threshold
    objective = (
        np.where(np.abs(residual) <= c, residual**2, 2 * c * np.abs(residual) - c**2)
        if settings.data_loss == "huber"
        else residual**2
    )
    phi = float(np.sum(objective)) if valid else None
    objective_nrms = float(np.sqrt(phi / residual.size)) if phi is not None else None
    fit = valid and objective_nrms is not None and objective_nrms <= settings.maximum_nrms
    status = (
        "INVALID_NUMERICS"
        if not valid
        else "ITERATION_LIMIT"
        if iterations >= limit
        else "FIT_TARGET_REACHED"
        if fit
        else "MISFIT_ABOVE_TARGET"
    )
    return {
        "status": status,
        "normalised_rms": nrms,
        "objective_normalised_rms": objective_nrms,
        "phi_d": phi,
        "target_phi_d": residual.size,
        "iterations": iterations,
        "iteration_limit_reached": iterations >= limit,
        "data_loss": settings.data_loss,
        "maximum_nrms": settings.maximum_nrms,
        "large_residuals": int((np.abs(residual) > 3).sum()),
    }


def smoothness_weights(mesh, settings) -> dict[str, float]:
    """The weight of the smoothness term along each of ``mesh``'s axes (``alpha_x`` ...).

    The smoothing length, the square root of a smoothness weight over the smallness weight,
    is ``regularization_length_cells`` of the mesh's smallest cells, times the axis's own
    factor in ``regularization_lengths``. SimPEG's ``length_scale_x`` counts it the same way,
    in the smallest cell edge, against a smallness weight of one; here it is taken against
    the settings' own smallness weight, so the length is the one stated whatever that weight.

    Counted in cells, the two terms weigh a contrast between neighbouring cells alike on every
    mesh: its smoothness term is the squared length in cells times its smallness term. With
    the length fixed at 10 m that was 0.64 on a 12.5 m section, 0.16 on a 25 m model and 0.04
    on a 50 m one, where the smoothness term hardly acted. In metres the length now differs
    from mesh to mesh, which is the intent: each mesh is smoothed at the scale it resolves.
    """

    cell = float(mesh.edge_lengths.min())
    return {
        f"alpha_{axis}": float(
            settings.regularization_alpha_s
            * (settings.regularization_length_cells * factor * cell) ** 2
        )
        for axis, factor in zip("xyz"[: mesh.dim], settings.regularization_lengths, strict=True)
    }


def solve(
    simulation,
    observed,
    mesh,
    active,
    reference,
    settings,
    *,
    kind,
    initial=None,
    sparse=False,
    sensitivity_weighting=True,
    beta=None,
):
    """One DC or IP fit to the configured misfit target.

    ``sensitivity_weighting`` scales the regularisation by each cell's sensitivity; the
    depth-of-investigation reference pairs run without it (``inversion.solve_models``).
    ``beta`` fixes the trade-off instead of cooling it to the target misfit, and the fit runs
    until its objective stops changing.

    A cooling fit halves its trade-off every iteration until its misfit first falls to the
    target. Each iterate takes one step at its trade-off and none settles, so the path's misfit
    lags behind the trade-off and says little about where a settled fit meets the target: the
    first models of the Nudengiin Khar lines, settled at the trade-off their cooling stopped
    at, fitted anywhere from 0.12 to 1.0 of their target, and on Buduunkhad's BT-1B-04 the
    cooling ran on to a trade-off of 1e-19 although settled fits of BT-1B-06, on the same
    ground, met their target at 0.47. The cooling only finds a place to start; the fit kept is
    chosen among settled fits (``_smoothest_at_target``): the smoothest that meets the target,
    or the corner of the settled fits' L-curve where the target lies past it. Its record
    (``trade_off``) lists every settled fit and says which rule chose it.
    """

    from simpeg import directives, inverse_problem, inversion, optimization

    from mining_pipeline.core.inversion_directives import (
        CoolingPath,
        ObjectiveSettled,
        TargetMisfitIRLS,
    )
    from mining_pipeline.core.simpeg_runtime import without_evaluation_gc

    # Fits on one simulation run back to back. A finished fit's problem graph is cyclic, so only
    # a collection frees its optimizer, regularization and misfit arrays; SimPEG's own collection
    # at each evaluation is switched off below.
    gc.collect()
    reference = np.asarray(reference, dtype=float)
    misfit, reg = _objective(simulation, observed, mesh, active, reference, settings, sparse=sparse)
    lower, upper = _bounds(settings, kind)
    limit = settings.max_iterations * (2 if sparse else 1)
    opt = optimization.ProjectedGNCG(
        maxIter=limit,
        lower=lower,
        upper=upper,
        maxIterLS=30,
        cg_maxiter=settings.max_cg_iterations,
        cg_rtol=1e-4,
        tolG=1e-10,
        tolX=1e-12,
        tolF=1e-10,
        eps=1e-12,
    )
    problem = inverse_problem.BaseInvProblem(
        misfit, reg, opt, **({"beta": float(beta)} if beta is not None else {})
    )

    class IterationHistory(directives.SaveOutputEveryIteration):
        def endIter(self):
            super().endIter()
            logging.getLogger(__name__).info(
                "IP %s iteration %d/%d: objective NRMS %.4f",
                kind,
                opt.iter,
                limit,
                np.sqrt(problem.phi_d / observed.nD),
            )

    history = IterationHistory(on_disk=False)
    cooled = beta is None and not sparse
    unreachable = None
    cooling = CoolingPath(keep_models=True)
    schedule = (
        [TargetMisfitIRLS(max_irls_iterations=10, f_min_change=1e-3, chifact_target=1.0)]
        if sparse
        else [ObjectiveSettled()]
        if beta is not None
        else [
            cooling,
            directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
            directives.TargetMisfit(chifact=1.0),
        ]
    )
    runner = inversion.BaseInversion(
        problem,
        directiveList=[
            *([_sensitivity_weights(kind)] if sensitivity_weighting else []),
            *(
                [directives.BetaEstimate_ByEig(beta0_ratio=10.0, random_seed=0)]
                if beta is None
                else []
            ),
            *schedule,
            directives.UpdatePreconditioner(),
            history,
        ],
    )
    start = reference.copy() if initial is None else np.asarray(initial, dtype=float).copy()
    start = np.clip(start, lower, upper)
    # SimPEG initializes sensitivity weights before it evaluates the new fit's
    # fields. Reset model-dependent caches before those initialization directives.
    simulation.model = start
    with without_evaluation_gc():
        model = runner.run(start)
    if cooled:
        again = partial(
            solve, simulation, observed, mesh, active, reference, settings,
            kind=kind, sensitivity_weighting=sensitivity_weighting,
        )  # fmt: skip
        target = float(observed.nD)
        if (
            float(problem.phi_d) <= target
            and float(misfit(np.clip(reference, lower, upper))) <= target
        ):
            # However large the trade-off, the fit then stays under its target: the cooled fit,
            # a step from the reference, stands.
            chosen, unreachable = None, REFERENCE_FITS
        else:
            chosen = _smoothest_at_target(again, cooling, target)
        if chosen is not None:
            return chosen
    predicted = simulation.dpred(model)
    if hasattr(simulation, "getJtJdiag"):
        diagonal = simulation.getJtJdiag(model, W=misfit.W)
    else:
        jacobian = np.asarray(simulation.getJ(model))
        diagonal = np.einsum("ij,i,ij->j", jacobian, 1 / observed.standard_deviation**2, jacobian)
    sensitivity = np.sqrt(np.maximum(diagonal, 0.0))
    metrics = fit_metrics(
        observed.dobs,
        predicted,
        observed.standard_deviation,
        iterations=int(opt.iter),
        limit=limit,
        settings=settings,
    )
    metrics.update(
        {
            "linear_solver": simulation.solver.__name__,
            "history": {
                name: [float(v) for v in getattr(history, name, [])]
                for name in ("beta", "phi_d", "phi_m")
            },
            "regularisation": "Sparse IRLS" if sparse else "WeightedLeastSquares L2",
            "reference_min": float(reference.min()),
            "reference_max": float(reference.max()),
            "bounds": [float(lower), float(upper)],
            "beta": float(problem.beta),
            "trade_off": {
                "rule": "fixed" if beta is not None else "irls" if sparse else "cooled_to_target",
                **({"landing": unreachable} if unreachable else {}),
            },
        }
    )
    return FitResult(model, predicted, sensitivity, metrics)


def _objective(simulation, observed, mesh, active, reference, settings, *, sparse=False):
    """The data misfit and regularisation of one DC or IP fit."""

    from simpeg import regularization

    from mining_pipeline.core.simpeg_runtime import cache_constant_derivatives

    from .misfit import HuberDataMisfit, L2DataMisfit

    cls = HuberDataMisfit if settings.data_loss == "huber" else L2DataMisfit
    kwargs = {"threshold": settings.huber_threshold} if settings.data_loss == "huber" else {}
    misfit = cls(data=observed, simulation=simulation, **kwargs)
    reg_kwargs = {
        "active_cells": active,
        "reference_model": np.asarray(reference, dtype=float),
        "alpha_s": settings.regularization_alpha_s,
        **smoothness_weights(mesh, settings),
    }
    reg = cache_constant_derivatives(
        regularization.Sparse(mesh, norms=list(settings.sparse_norms), **reg_kwargs)
        if sparse
        else regularization.WeightedLeastSquares(mesh, **reg_kwargs)
    )
    return misfit, reg


def _bounds(settings, kind) -> tuple[float, float]:
    """The bounds of the parameter a fit solves for: log conductivity (DC) or chargeability."""

    if kind == "dc":
        return float(np.log(settings.conductivity_min)), float(np.log(settings.conductivity_max))
    return 0.0, float(settings.eta_upper)


def _sensitivity_weights(kind):
    """The sensitivity weighting of a fit's regularisation. A DC fit's sensitivities change
    with its model, so its weights are renewed every iteration; an IP fit is linear in the
    chargeability and its weights are those of the conductivity it stands on."""

    from simpeg import directives

    return directives.UpdateSensitivityWeights(every_iteration=kind == "dc", threshold_value=0.05)


def posterior(
    simulation,
    observed,
    mesh,
    active,
    reference,
    settings,
    fit: FitResult,
    *,
    kind: str,
    population=None,
):
    """The linearised posterior of a smooth, sensitivity-weighted ``fit`` at its final model
    (``core/linearised_posterior.py``), with the Hessian it minimised: its misfit and
    regularisation rebuilt as ``solve`` builds them, the sensitivity weights set at the final
    model as the fit's last iteration left them, and its recorded trade-off.

    The cells the fit held at a bound it was given (``model_support.at_bound``: either
    resistivity bound, a chargeability floor above zero, the chargeability ceiling) are fixed
    and have no standard deviation. Returns the estimate, on the scale the fit solves for:
    natural log conductivity for DC, chargeability in V/V for IP.
    """

    from simpeg import inverse_problem, inversion, optimization

    from mining_pipeline.core.linearised_posterior import (
        MEMORY_SHARE,
        PosteriorSettings,
        posterior_spread,
        simpeg_normal_operator,
    )
    from mining_pipeline.core.resource_budget import available_memory_bytes

    from .linear_solver import select_solver
    from .model_support import at_bound

    model = np.asarray(fit.model, dtype=float)
    misfit, reg = _objective(simulation, observed, mesh, active, reference, settings)
    lower, upper = _bounds(settings, kind)
    problem = inverse_problem.BaseInvProblem(
        misfit,
        reg,
        optimization.ProjectedGNCG(lower=lower, upper=upper),
        beta=float(fit.metadata["beta"]),
    )
    weights = _sensitivity_weights(kind)
    inversion.BaseInversion(problem, directiveList=[weights])
    simulation.model = model
    problem.model = model
    weights.initialize()
    operator = simpeg_normal_operator(problem, model)
    # The bounds as ``model_support.member_bounds`` reads them from the fit's record: both
    # resistivity bounds, and a chargeability floor only where it lies above zero.
    if kind == "dc":
        held = at_bound(1.0 / np.exp(model), (np.exp(-upper), np.exp(-lower)))
    else:
        limits = (lower, upper) if lower > 0 else (upper,)
        held = at_bound(model * 1000.0, tuple(limit * 1000.0 for limit in limits))
    return posterior_spread(
        operator,
        mesh.cell_centers[active],
        mesh.h_gridded[active].min(axis=0),
        held=held,
        population=population,
        settings=PosteriorSettings(
            max_rank=settings.posterior_max_rank,
            period_cells=settings.posterior_period_cells,
            check_cells=settings.posterior_check_cells,
        ),
        solver=select_solver(settings.linear_solver, dimension=mesh.dim),
        memory_bytes=MEMORY_SHARE * available_memory_bytes(),
    )


#: Why a cooled fit under its target was not converged at the target.
REFERENCE_FITS = (
    "the reference model already fits the readings within their uncertainty, so no trade-off "
    "puts the fit at its target"
)


def _smoothest_at_target(again, cooling, target: float) -> FitResult | None:
    """The fit a cooled fit is replaced by: chosen among fits settled at fixed trade-offs,
    searched from the smooth side from the cooling's first trade-off and the model its first
    iterate held (``core/trade_off.py``). ``None`` where no settled fit could be judged, when
    the cooled fit stands."""

    def settle(beta: float, initial) -> Settled:
        fit = again(beta=beta, initial=initial)
        phi_m = (fit.metadata.get("history") or {}).get("phi_m") or [float("nan")]
        return Settled(
            beta=float(beta),
            phi_d=float(fit.metadata["phi_d"]),
            phi_m=float(phi_m[-1]),
            settled=not fit.metadata.get("iteration_limit_reached", False),
            fit=fit,
            model=fit.model,
        )

    choice = smoothest_at_target(
        settle, float(cooling.beta[0]), cooling.models[0].astype(float), target
    )
    if choice is None:
        return None
    chosen, record = choice
    chosen.fit.metadata["trade_off"] = {
        **record,
        "cooled_normalised_rms": float(np.sqrt(cooling.phi_d[-1] / target)),
        "cooled": cooling.record(),
    }
    return chosen.fit
