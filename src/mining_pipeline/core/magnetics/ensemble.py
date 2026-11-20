"""Scalar/vector inversion sensitivity with fixed acquisition and mesh."""

from dataclasses import replace
from time import perf_counter
from typing import Any

import numpy as np

from mining_pipeline.core.parallel_fits import solve_side_by_side

from .model_quality import mvi_model_stage, settings_fit_quality
from .smoothing import scaled
from .solvers import _scalar_inversion, _vector_inversion

#: Each member's data-error and smoothing-length factors; the middle member is the base fit.
SCENARIOS = tuple((noise, length) for noise in (0.75, 1.0, 1.5) for length in (0.5, 1.0, 2.0))
BASE = (1.0, 1.0)


def run(mesh, active, prepared, settings, *, scalar, vector, baseline_quality, scalar_options):
    kinds = ("scalar",) if vector is None else ("scalar", "mvi")
    fits = [
        (noise, length, kind)
        for noise, length in SCENARIOS
        if (noise, length) != BASE
        for kind in kinds
    ]
    schedule = _schedule(settings, len(fits))
    # The vector fits take longest, so they start first and the scalar fits fill in beside them.
    order = sorted(fits, key=lambda fit: fit[2] != "mvi")
    solved = solve_side_by_side(
        _solve,
        [(kind, noise, _member(settings, length, schedule)) for noise, length, kind in order],
        schedule["workers"],
        threads=schedule["threads_per_worker"],
        shared=(mesh, active, prepared, scalar_options),
    )
    fitted = dict(zip(order, solved, strict=True))
    results: dict[str, list] = {kind: [] for kind in kinds}
    records: list[dict[str, Any]] = []
    for noise, length in SCENARIOS:
        quality, elapsed = {}, 0.0
        for kind in kinds:
            if (noise, length) == BASE:
                model = scalar if kind == "scalar" else vector
                quality[kind] = baseline_quality[kind]
            else:
                model, quality[kind], seconds = fitted[(noise, length, kind)]
                elapsed += seconds
            if not np.isfinite(model).all():
                quality[kind] = dict(quality[kind], status="NONFINITE_MODEL")
            results[kind].append(model)
        records.append(
            {
                "error_scale_factor": noise,
                "regularization_length_factor": length,
                "fit": quality,
                "elapsed_seconds": elapsed,
            }
        )
    fields = {}
    status = {}
    for kind, models in results.items():
        accepted = [r["fit"][kind]["status"] == "FIT_TARGET_REACHED" for r in records]
        status[kind] = {
            "accepted_members": sum(accepted),
            "total_members": len(records),
            "complete": all(accepted),
        }
        values = np.stack(models)
        if kind == "mvi":
            values = np.linalg.norm(values, axis=2)
        quantity = "susceptibility_si" if kind == "scalar" else "magnetization_amplitude_si"
        kept: dict[str, np.ndarray] = {}
        if all(accepted):
            kept = {
                f"{quantity}_ensemble_{label}": op(values, axis=0)
                for label, op in (("min", np.min), ("max", np.max), ("median", np.median))
            }
        # Every accepted member is kept whole so uncertainty can be propagated through complete
        # models; cell-wise extremes combine cells from different models.
        for number, (model_values, ok) in enumerate(zip(values, accepted, strict=True), start=1):
            if ok:
                kept[f"{quantity}_member_{number:02d}"] = model_values
        status[kind]["member_fields"] = [
            f"{quantity}_member_{number:02d}" for number, ok in enumerate(accepted, start=1) if ok
        ]
        if kept:
            fields[kind] = kept
    return fields, {
        "members": records,
        "outcomes": status,
        "schedule": schedule,
        "interpretation": "Nine deterministic error-scale/regularization-length scenarios; not posterior uncertainty. Mesh, acquisition and forward physics fixed.",
        # The forward operator is linear and a member scales every uncertainty by one factor,
        # which the normalised index cancels, so no member needs its own DOI field.
        "depth_of_investigation": "Members are judged against the sensitivity DOI "
        "(sensitivity_doi_index), which is the same for every member as for the base model; "
        "the reference-model pair describes the base model only.",
    }


def _member(settings, length, schedule):
    member = replace(scaled(settings, length), inversion_sensitivity_ensemble=False)
    if schedule["workers"] > 1:
        member = replace(member, inversion_numba_threads=schedule["threads_per_worker"])
    return member


def _solve(shared, payload):
    """One member's fit of one kind: its model, its fit quality and the seconds it took."""

    mesh, active, prepared, scalar_options = shared
    kind, noise, member = payload
    start = perf_counter()
    observations = dict(prepared, uncertainty=prepared["uncertainty"] * noise)
    diagnostics: dict = {}
    if kind == "scalar":
        model, predicted, _ = _scalar_inversion(
            mesh, active, observations, settings=member, diagnostics=diagnostics, **scalar_options
        )
        stage = diagnostics
    else:
        model, predicted, _ = _vector_inversion(
            mesh, active, observations, settings=member, diagnostics=diagnostics
        )
        stage = mvi_model_stage(diagnostics)
    quality = settings_fit_quality(
        member, observations["observed"], predicted, observations["uncertainty"], stage
    )
    return model, quality, perf_counter() - start


def _schedule(settings, fits: int) -> dict[str, Any]:
    """How many members are fitted at once (``inversion_ensemble_workers``), with how many
    threads each.

    A worker holds the mesh, the readings and one fit; this process holds those and the base
    models besides, so its own memory is taken as each worker's, and workers are started only
    within 60 % of the memory available (``resource_budget.memory_limited_workers``). The threads
    one fit would take alone (``inversion_numba_threads``, else Numba's current count) are shared
    out among the workers, so the cores are not oversubscribed.
    """

    import numba

    from mining_pipeline.core.resource_budget import (
        available_memory_bytes,
        memory_limited_workers,
        process_memory_bytes,
    )

    requested = settings.inversion_ensemble_workers
    threads = settings.inversion_numba_threads or numba.get_num_threads()
    record: dict[str, Any] = {
        "workers_requested": requested,
        "workers": 1,
        "threads_per_worker": threads,
    }
    if requested <= 1 or fits <= 1:
        return record
    per_worker, available = process_memory_bytes(), available_memory_bytes()
    try:
        workers = memory_limited_workers(min(requested, fits), per_worker, available=available)
    except MemoryError:
        workers = 1
    record.update(
        workers=workers,
        threads_per_worker=max(1, threads // workers) if workers > 1 else threads,
        memory_per_worker_gib=per_worker / 2**30,
        available_memory_gib=available / 2**30,
        basis="each worker taken to need this process's memory; workers within 60 % of the "
        "memory available, each with its share of the threads one fit would take",
    )
    return record
