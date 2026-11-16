"""Bounded DC/IP solvers with consistent residuals and explicit numerical outcomes."""

from __future__ import annotations

import gc
import logging
from dataclasses import dataclass
from functools import partial
from typing import Any

import numpy as np

from mining_pipeline.core.reference_doi import trade_off_at_target


@dataclass(frozen=True)
class FitResult:
    model: np.ndarray
    predicted: np.ndarray
    sensitivity: np.ndarray
    metadata: dict[str, Any]


def fit_metrics(observed, predicted, uncertainty, *, iterations, limit, settings):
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
        else "FIT_TARGET_REACHED"
        if fit
        else "ITERATION_LIMIT"
        if iterations >= limit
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
    target. That iterate has taken one step at its trade-off and has not settled, and settled
    at the same trade-off it fits well under the target: the first models of the Nudengiin Khar
    lines ended anywhere from 0.12 to 1.0 of theirs, ten of them after one iteration. The fit
    kept is the one converged at the trade-off whose converged misfit is the target
    (``reference_doi.trade_off_at_target``, the search the reference-model pairs are built by),
    which raises the trade-off of a fit already under its target as readily as it lowers it.
    Its record (``trade_off``) lists the search and says whether it reached the target.

    A fit that cannot reach its target would go on halving until the model is held by the data
    alone, fitting noise the error model does not allow for and pushing cells to their bounds.
    One that ends above its target on the flat arm of its L-curve (``l_curve_turned``: its
    misfit fell and has stopped falling while its model norm still grows) takes its trade-off
    at the curve's corner instead (``l_curve_corner``; Hansen 1992, Farquharson and Oldenburg
    2004) and is fitted again there, from the model it held at the corner, until its objective
    settles. Its record says so. A fit cut short while its misfit is still falling keeps its
    last model and is recorded as stopped at the limit, since more iterations, not a smoother
    model, would serve it.
    """

    from simpeg import directives, inverse_problem, inversion, optimization

    from mining_pipeline.core.magnetics.regularization import (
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
        if float(problem.phi_d) > target:
            chosen = (
                _at_corner(again, cooling, target)
                if l_curve_turned(cooling.phi_d, cooling.phi_m)
                else None
            )
        elif float(misfit(np.clip(reference, lower, upper))) <= target:
            # However large the trade-off, the fit then stays under its target: the cooled fit,
            # a step from the reference, stands.
            chosen, unreachable = None, REFERENCE_FITS
        else:
            chosen = _landed(again, cooling, model, target)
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


def _landed(again, cooling, model, target: float) -> FitResult | None:
    """The fit converged at the trade-off that puts it at its target misfit, searched from the
    cooled fit that has just crossed the target; ``None`` where no converged fit could be
    judged, when the cooled fit stands."""

    def converge(trial, start):
        fit = again(beta=trial, initial=start)
        return fit, fit.metadata["phi_d"], fit.model, not fit.metadata["iteration_limit_reached"]

    trade_off, fit, search = trade_off_at_target(
        converge, cooling.beta[-1], model, target_phi=target
    )
    if fit is None:
        return None
    fit.metadata["trade_off"] = {
        "rule": "landed_at_target",
        **search,
        "beta": trade_off,
        "cooled_normalised_rms": float(np.sqrt(cooling.phi_d[-1] / target)),
        "cooled": cooling.record(),
    }
    return fit


def _at_corner(again, cooling, target: float) -> FitResult | None:
    """The fit settled at the corner of a cooling path that stopped falling above its target,
    started from the model the path held there; ``None`` where the path shows no corner."""

    corner = l_curve_corner(cooling.beta, cooling.phi_d, cooling.phi_m)
    if corner is None:
        return None
    index, trade_off = corner
    settled = again(beta=trade_off, initial=cooling.models[index].astype(float))
    settled.metadata["trade_off"] = {
        "rule": "l_curve_corner",
        "reason": (
            f"the misfit stopped falling above its target after {len(cooling.beta)} cooling "
            f"iterations (phi_d {cooling.phi_d[-1]:.4g} against {target:g})"
        ),
        "corner_iteration": index + 1,
        "beta": trade_off,
        "cooled": cooling.record(),
    }
    return settled


#: The L-curve's slope, |d log misfit / d log model norm| over a fit's last iterations, below
#: which its misfit has stopped paying for its model: each halving of the trade-off buys less
#: than a tenth of the relative misfit it costs in model norm.
FLAT_SLOPE = 0.1
FLAT_ITERATIONS = 3
#: The slope a path must have shown, over some ``FLAT_ITERATIONS`` steps before its flat end,
#: to have turned a corner. Judgement: on the four Nudengiin Khar joint models of 11 November
#: 2026 the falling arm ran at 0.9 to 3.3 and the flat arm under 0.1. A fit whose trade-off is
#: still too large for its data to move the model also shows a flat path, its model norm
#: growing from nothing while its misfit has yet to fall, and that fit has turned no corner.
STEEP_SLOPE = 0.5
#: The least distance, in the plane of log10 model norm and log10 misfit, between two iterates
#: the corner is measured on. Judgement: about 5 % in either quantity. Once the trade-off no
#: longer holds the model, successive iterates coincide to four digits, and the curvature of
#: three nearly coincident points is unbounded (Hansen, Jensen and Rodriguez 2007 prune such
#: points before they look for the corner).
MINIMUM_STEP = 0.02


def _slopes(phi_d, phi_m) -> np.ndarray:
    """The L-curve's slope over every ``FLAT_ITERATIONS`` consecutive steps of a path: how much
    the log misfit fell for each unit the log model norm rose, NaN where the norm did not
    rise or a value is not positive."""

    d, m = np.asarray(phi_d, dtype=float), np.asarray(phi_m, dtype=float)
    if len(d) <= FLAT_ITERATIONS:
        return np.empty(0)
    with np.errstate(divide="ignore", invalid="ignore"):
        fall = np.log(d[:-FLAT_ITERATIONS]) - np.log(d[FLAT_ITERATIONS:])
        rise = np.log(m[FLAT_ITERATIONS:]) - np.log(m[:-FLAT_ITERATIONS])
        return np.where(np.isfinite(fall) & np.isfinite(rise) & (rise > 0), fall / rise, np.nan)


def l_curve_flat(phi_d, phi_m) -> bool:
    """Whether a cooling fit ended on a flat stretch of its L-curve: over its last
    ``FLAT_ITERATIONS`` steps its log misfit fell less than ``FLAT_SLOPE`` times as much as its
    log model norm rose."""

    slopes = _slopes(phi_d, phi_m)
    return bool(len(slopes) and np.isfinite(slopes[-1]) and slopes[-1] < FLAT_SLOPE)


def l_curve_turned(phi_d, phi_m) -> bool:
    """Whether a cooling fit ended on the flat arm past the corner of its L-curve: flat at its
    end (``l_curve_flat``) after a stretch that fell at ``STEEP_SLOPE`` or more."""

    slopes = _slopes(phi_d, phi_m)
    earlier = slopes[:-1][np.isfinite(slopes[:-1])]
    return l_curve_flat(phi_d, phi_m) and bool(len(earlier) and earlier.max() >= STEEP_SLOPE)


def l_curve_corner(betas, phi_d, phi_m) -> tuple[int, float] | None:
    """The iteration at the corner of a cooling fit's L-curve and its trade-off: the point where
    the curve of log misfit against log model norm turns most sharply from falling to flat (the
    greatest signed Menger curvature of a point with its neighbours), over iterates at least
    ``MINIMUM_STEP`` apart. ``None`` where fewer than three such iterates remain or the path
    never turns that way."""

    points = [
        (index, float(np.log10(m)), float(np.log10(d)), float(b))
        for index, (b, d, m) in enumerate(zip(betas, phi_d, phi_m, strict=False))
        if b > 0 and d > 0 and m > 0 and np.isfinite(b) and np.isfinite(d) and np.isfinite(m)
    ]
    apart = points[:1]
    for point in points[1:]:
        if np.hypot(point[1] - apart[-1][1], point[2] - apart[-1][2]) >= MINIMUM_STEP:
            apart.append(point)
    best, best_curvature = None, 0.0
    for (_i0, x0, y0, _b0), (i1, x1, y1, b1), (_i2, x2, y2, _b2) in zip(
        apart, apart[1:], apart[2:], strict=False
    ):
        sides = (np.hypot(x1 - x0, y1 - y0), np.hypot(x2 - x1, y2 - y1), np.hypot(x2 - x0, y2 - y0))
        # Positive where the path turns anticlockwise: from the arm on which the misfit falls
        # to the one on which only the model norm grows. The turn the other way, where a fit
        # leaves a trade-off too large to move its model, is no corner to stop at.
        turn = (x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)
        curvature = 2.0 * turn / (sides[0] * sides[1] * sides[2])
        if curvature > best_curvature:
            best, best_curvature = (i1, b1), curvature
    return best
