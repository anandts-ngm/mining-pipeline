"""A scope's base scalar and MVI fits and its depth-of-investigation pair, fitted side by side.

The three are independent: neither base fit starts from or refers to the other, and the pair
fits smooth models of its own to the same readings within the same bounds. The pair's own two
fits are not independent (the second's reference is the 90th percentile of the first's model,
and it starts from that model at its trade-off), so the pair is one job.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any

import numpy as np

from mining_pipeline.core import resource_budget
from mining_pipeline.core.magnetics import fit_workers
from mining_pipeline.core.magnetics.depth_of_investigation import estimate_scalar_doi
from mining_pipeline.core.magnetics.model_quality import held_at_bounds
from mining_pipeline.core.magnetics.posterior import PosteriorHook, scalar_fields, vector_fields
from mining_pipeline.core.magnetics.solvers import _scalar_inversion, _vector_inversion
from mining_pipeline.core.parallel_fits import solve_side_by_side

#: The order the jobs run in one after another.
ONE_AFTER_ANOTHER = ("scalar", "pair", "mvi")
#: The order they start in side by side, longest first, so that with fewer workers than jobs
#: the shortest waits.
LONGEST_FIRST = ("mvi", "pair", "scalar")


def fit(mesh, active, prepared, settings, *, options, core, footprint, depth, vector: bool):
    """The base fits and the pair, each the same fit as it is alone, the schedule they ran on
    and the most private memory a process held that made them.

    Returns ``{"scalar": ..., "pair": ..., "mvi": ...}`` (no ``mvi`` without ``vector``), the
    schedule (``fit_workers.schedule``) and that memory in bytes, which the ensemble's members,
    fits of the same kinds on the same mesh, are taken to need (``fit_workers.MEASURED``).
    ``options`` are the scalar fit's bounds, reference and starting model; ``core`` is the
    assessed core, ``footprint`` and ``depth`` the surveyed outline and core depth the pair is
    judged over.
    """

    jobs = [
        kind
        for kind in ONE_AFTER_ANOTHER
        if (kind != "mvi" or vector) and (kind != "pair" or settings.reference_pair_requested)
    ]
    posterior = {"off": (), "scalar": ("scalar",), "both": ("scalar", "mvi")}[
        settings.inversion_posterior_sd
    ]
    schedule = fit_workers.schedule(
        settings,
        len(jobs),
        worker_bytes=lambda: fit_workers.estimated_bytes(
            mesh, active, prepared, settings, jobs, posterior=posterior
        ),
        memory_basis=fit_workers.ESTIMATED,
    )
    if schedule["workers"] > 1:
        jobs.sort(key=LONGEST_FIRST.index)
    in_worker = fit_workers.worker_settings(settings, schedule)
    solved = solve_side_by_side(
        _solve,
        [(kind, in_worker) for kind in jobs],
        schedule["workers"],
        threads=schedule["threads_per_worker"],
        blas_threads=settings.inversion_blas_threads,
        shared=(mesh, active, prepared, options, core, footprint, depth),
    )
    fitted = {kind: result for kind, (result, _peak) in zip(jobs, solved, strict=True)}
    if "pair" not in fitted:
        fitted["pair"] = _pair(mesh, active, prepared, settings, options, footprint, depth)
    peak = max((peak for _result, peak in solved), default=0)
    schedule.update(fits=jobs, peak_private_memory_gib=peak / 2**30)
    return fitted, schedule, peak


def _solve(shared, payload):
    """One job's result and the most private memory its process has held, read when the job
    ends: a worker's own, or this process's where the jobs run one after another."""

    mesh, active, prepared, options, core, footprint, depth = shared
    kind, settings = payload
    if kind == "pair":
        result = _pair(mesh, active, prepared, settings, options, footprint, depth)
    elif kind == "scalar":
        result = _scalar(mesh, active, prepared, settings, options, core)
    else:
        result = _vector(mesh, active, prepared, settings, core)
    return result, resource_budget.private_memory_bytes(peak=True)


def _scalar(mesh, active, prepared, settings, options, core) -> dict[str, Any]:
    """The scalar susceptibility fit with its posterior where the settings ask for one."""

    diagnostics: dict[str, object] = {}
    lower, upper = options["lower"], options["upper"]
    hook = (
        PosteriorHook(
            mesh,
            active,
            settings,
            held_of=lambda values: held_at_bounds(values, lower, upper),
            population=core,
        )
        if settings.inversion_posterior_sd != "off"
        else None
    )
    model, predicted, sensitivity = _scalar_inversion(
        mesh,
        active,
        prepared,
        diagnostics=diagnostics,
        settings=settings,
        on_fitted=hook,
        **options,
    )
    posterior_fields, posterior = (
        scalar_fields(hook, core, float(np.max(upper) - np.min(lower)))
        if hook is not None and hook.estimate is not None
        else ({}, None)
    )
    return {
        "model": model,
        "predicted": predicted,
        "sensitivity": sensitivity,
        "diagnostics": diagnostics,
        "posterior_fields": posterior_fields,
        "posterior": posterior,
    }


def _vector(mesh, active, prepared, settings, core) -> dict[str, Any]:
    """The MVI fit with its posterior where the settings ask for one."""

    diagnostics: dict[str, object] = {}
    ceiling = float(settings.inversion_mvi_amplitude_upper_si)
    # Only a smooth Cartesian model is fitted in the components the posterior is estimated in;
    # bounded in each, a cell is held where its largest component is.
    hook = (
        PosteriorHook(
            mesh,
            active,
            settings,
            held_of=lambda values: held_at_bounds(np.abs(values).max(axis=1), 0.0, ceiling),
            population=core,
            components=3,
        )
        if settings.inversion_posterior_sd == "both"
        else None
    )
    model, predicted, sensitivity = _vector_inversion(
        mesh, active, prepared, diagnostics=diagnostics, settings=settings, on_fitted=hook
    )
    posterior_fields, posterior = {}, None
    if hook is not None and hook.estimate is not None:
        posterior_fields, posterior = vector_fields(hook, model, core, ceiling)
    elif hook is not None:
        posterior = {
            "status": "NOT_ESTIMATED",
            "reason": "the model is the sparse spherical stage's, whose lp-norm objective in "
            "amplitude and angles has no Gaussian posterior here",
        }
    return {
        "model": model,
        "predicted": predicted,
        "sensitivity": sensitivity,
        "diagnostics": diagnostics,
        "posterior_fields": posterior_fields,
        "posterior": posterior,
    }


def _pair(mesh, active, prepared, settings, options, footprint, depth):
    """The reference-model pair's fields and record (``estimate_scalar_doi``)."""

    started = perf_counter()
    fields, record = estimate_scalar_doi(
        mesh,
        active,
        prepared,
        settings=settings,
        lower=options["lower"],
        upper=options["upper"],
        footprint=footprint,
        core_depth_m=depth,
    )
    if settings.reference_pair_requested:
        record["elapsed_seconds"] = perf_counter() - started
    return fields, record
