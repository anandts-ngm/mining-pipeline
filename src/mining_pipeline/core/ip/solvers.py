"""Bounded DC/IP solvers with consistent residuals and explicit numerical outcomes."""

from __future__ import annotations

import gc
import logging
from dataclasses import dataclass
from typing import Any

import numpy as np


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

    A cooling fit halves its trade-off every iteration until its misfit reaches the target. One
    that cannot reach it would go on halving until the model is held by the data alone, fitting
    noise the error model does not allow for and pushing cells to their bounds. A fit that ends
    at ``max_iterations`` above its target on the flat arm of its L-curve (``l_curve_flat``: its
    misfit no longer falls as its model norm grows) takes its trade-off at the curve's corner
    instead (the point of greatest curvature of its misfit against its model norm, both
    logarithmic, over the iterations it ran; Hansen 1992, Farquharson and Oldenburg 2004) and is
    fitted again at that trade-off until its objective settles. Its record says so
    (``trade_off``). A fit that reaches its target is unchanged, and so is one cut short while
    its misfit is still falling: it keeps its last model and is recorded as stopped at the limit,
    since more iterations, not a smoother model, would serve it.
    """

    from simpeg import (
        directives,
        inverse_problem,
        inversion,
        optimization,
        regularization,
    )

    from mining_pipeline.core.magnetics.regularization import ObjectiveSettled, TargetMisfitIRLS
    from mining_pipeline.core.simpeg_runtime import (
        cache_constant_derivatives,
        without_evaluation_gc,
    )

    from .misfit import HuberDataMisfit, L2DataMisfit

    # Fits on one simulation run back to back. A finished fit's problem graph is cyclic, so only
    # a collection frees its optimizer, regularization and misfit arrays; SimPEG's own collection
    # at each evaluation is switched off below.
    gc.collect()
    reference = np.asarray(reference, dtype=float)
    cls = HuberDataMisfit if settings.data_loss == "huber" else L2DataMisfit
    kwargs = {"threshold": settings.huber_threshold} if settings.data_loss == "huber" else {}
    misfit = cls(data=observed, simulation=simulation, **kwargs)
    reg_kwargs = {
        "active_cells": active,
        "reference_model": reference,
        "alpha_s": settings.regularization_alpha_s,
    }
    for axis, length in zip("xyz"[: mesh.dim], settings.regularization_lengths, strict=True):
        reg_kwargs[f"alpha_{axis}"] = float(length) ** 2
    reg = cache_constant_derivatives(
        regularization.Sparse(mesh, norms=list(settings.sparse_norms), **reg_kwargs)
        if sparse
        else regularization.WeightedLeastSquares(mesh, **reg_kwargs)
    )
    lower, upper = (
        (np.log(settings.conductivity_min), np.log(settings.conductivity_max))
        if kind == "dc"
        else (0.0, settings.eta_upper)
    )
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
    schedule = (
        [TargetMisfitIRLS(max_irls_iterations=10, f_min_change=1e-3, chifact_target=1.0)]
        if sparse
        else [ObjectiveSettled()]
        if beta is not None
        else [
            directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
            directives.TargetMisfit(chifact=1.0),
        ]
    )
    runner = inversion.BaseInversion(
        problem,
        directiveList=[
            *(
                [
                    directives.UpdateSensitivityWeights(
                        every_iteration=kind == "dc", threshold_value=0.05
                    )
                ]
                if sensitivity_weighting
                else []
            ),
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
    cooled = beta is None and not sparse
    path = {
        name: [float(v) for v in getattr(history, name, [])] for name in ("beta", "phi_d", "phi_m")
    }
    if (
        cooled
        and int(opt.iter) >= limit
        and float(problem.phi_d) > observed.nD
        and l_curve_flat(path["phi_d"], path["phi_m"])
    ):
        corner = l_curve_corner(path["beta"], path["phi_d"], path["phi_m"])
        if corner is not None:
            index, trade_off = corner
            settled = solve(
                simulation, observed, mesh, active, reference, settings, kind=kind,
                sensitivity_weighting=sensitivity_weighting, beta=trade_off,
            )  # fmt: skip
            settled.metadata["trade_off"] = {
                "rule": "l_curve_corner",
                "reason": (
                    f"the misfit did not reach its target in {limit} cooling iterations "
                    f"(phi_d {float(problem.phi_d):.4g} against {observed.nD})"
                ),
                "corner_iteration": index + 1,
                "beta": trade_off,
                "cooled": path,
            }
            return settled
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
                "rule": "fixed" if beta is not None else "irls" if sparse else "cooled_to_target"
            },
        }
    )
    return FitResult(model, predicted, sensitivity, metrics)


#: The L-curve's slope, |d log misfit / d log model norm| over a fit's last iterations, below
#: which its misfit has stopped paying for its model: each halving of the trade-off buys less
#: than a tenth of the relative misfit it costs in model norm.
FLAT_SLOPE = 0.1
FLAT_ITERATIONS = 3


def l_curve_flat(phi_d, phi_m) -> bool:
    """Whether a cooling fit ended on the flat arm of its L-curve: over its last
    ``FLAT_ITERATIONS`` steps its log misfit fell less than ``FLAT_SLOPE`` times as much as its
    log model norm rose."""

    d = np.asarray(phi_d, dtype=float)[-(FLAT_ITERATIONS + 1) :]
    m = np.asarray(phi_m, dtype=float)[-(FLAT_ITERATIONS + 1) :]
    if len(d) <= FLAT_ITERATIONS or not (np.all(d > 0) and np.all(m > 0)):
        return False
    rise = float(np.log(m[-1]) - np.log(m[0]))
    fall = float(np.log(d[0]) - np.log(d[-1]))
    return rise > 0 and fall < FLAT_SLOPE * rise


def l_curve_corner(betas, phi_d, phi_m) -> tuple[int, float] | None:
    """The iteration at the corner of a cooling fit's L-curve and its trade-off: the point of
    greatest curvature of log misfit against log model norm (the Menger curvature of each
    point with its neighbours), ``None`` with fewer than three usable iterations."""

    points = [
        (index, float(np.log10(m)), float(np.log10(d)), b)
        for index, (b, d, m) in enumerate(zip(betas, phi_d, phi_m, strict=False))
        if b > 0 and d > 0 and m > 0 and np.isfinite(b) and np.isfinite(d) and np.isfinite(m)
    ]
    if len(points) < 3:
        return None
    best, best_curvature = None, -1.0
    for (_i0, x0, y0, _b0), (i1, x1, y1, b1), (_i2, x2, y2, _b2) in zip(
        points, points[1:], points[2:], strict=False
    ):
        sides = (np.hypot(x1 - x0, y1 - y0), np.hypot(x2 - x1, y2 - y1), np.hypot(x2 - x0, y2 - y0))
        if min(sides) <= 0:
            continue
        area = abs((x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)) / 2.0
        curvature = 4.0 * area / (sides[0] * sides[1] * sides[2])
        if curvature > best_curvature:
            best, best_curvature = (i1, b1), curvature
    return best
