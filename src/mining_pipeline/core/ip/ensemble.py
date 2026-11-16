"""Nine deterministic DC/IP sensitivity scenarios on a common physical mesh."""

import logging
from dataclasses import asdict, replace
from time import perf_counter

import numpy as np


def summarize(models, records):
    accepted = [r["accepted"] for r in records]
    metadata = {
        "method": "3 x 3 error-scale and regularization-length sensitivity experiment",
        "members": records,
        "accepted_members": sum(accepted),
        "total_members": len(records),
        "complete": len(records) == 9 and all(accepted),
        "interpretation": "Deterministic scenario range, not posterior uncertainty or a probability. Mesh, data selection and physical forward assumptions are fixed; each member recovers its own DC background before IP.",
        "depth_of_investigation": "No member runs a reference-model pair. Each accepted member keeps its own DC and IP sensitivity DOI (sensitivity_doi_{dc,ip}_index_member_NN), because its Jacobian depends on the conductivity it recovered; the reference-model DOI describes the base model only.",
    }
    fields = {}
    if metadata["complete"]:
        for name in ("chargeability_mv_v", "resistivity_ohm_m"):
            values = np.stack([item[name] for item in models])
            for label, operation in (("min", np.min), ("max", np.max), ("median", np.median)):
                fields[f"{name}_ensemble_{label}"] = operation(values, axis=0)
    # Every accepted member is kept whole, so downstream uncertainty can be propagated through
    # complete models instead of cell-wise extremes that no single model shares.
    for number, (item, record) in enumerate(zip(models, records, strict=True), start=1):
        record["member_field_suffix"] = f"member_{number:02d}" if record["accepted"] else None
        if record["accepted"]:
            for name, values in item.items():
                if values is not None:
                    fields[f"{name}_member_{number:02d}"] = values
    return fields, metadata


_SINGLE_THREAD = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMBA_NUM_THREADS")


def _solve_member(arguments):
    from .inversion import solve_models

    (
        mesh,
        active,
        survey,
        ip_survey,
        frame,
        ip_frame,
        scenario,
        background_rho,
        checkpoint_dir,
        doi_geometry,
        forward,
        (number, noise, length),
    ) = arguments
    logging.getLogger(__name__).info(
        "IP ensemble member %d/9: error factor %.2f, regularization factor %.2f",
        number,
        noise,
        length,
    )
    start = perf_counter()
    fit = solve_models(
        mesh,
        active,
        survey,
        ip_survey,
        frame,
        ip_frame,
        scenario,
        background_rho,
        checkpoint_dir=checkpoint_dir,
        doi_geometry=doi_geometry,
        forward=forward,
    )
    return fit, perf_counter() - start


def solve_side_by_side(solve, payloads, workers: int) -> list:
    """``solve(payload)`` for every payload, in payload order, up to ``workers`` at once.

    The fits handed here are independent, so solving them side by side changes nothing but the
    wall time. Each worker process is held to one thread: several workers each starting a full
    thread pool would oversubscribe the cores they share. The limit is set in this process's
    environment while the workers start, which is where they read it, and taken back after.

    A process that is itself such a worker solves one after another: the cores are already
    shared out among its siblings (a line inverted beside other lines runs its ensemble's
    members this way).
    """

    import multiprocessing

    if workers <= 1 or len(payloads) <= 1 or multiprocessing.parent_process() is not None:
        return [solve(payload) for payload in payloads]
    import os
    from concurrent.futures import ProcessPoolExecutor

    saved = {name: os.environ.get(name) for name in _SINGLE_THREAD}
    os.environ.update(dict.fromkeys(_SINGLE_THREAD, "1"))
    try:
        with ProcessPoolExecutor(max_workers=min(workers, len(payloads))) as pool:
            return list(pool.map(solve, payloads))
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _solve_members(payloads, workers: int):
    """Each member's fit and elapsed seconds, in payload order."""

    return solve_side_by_side(_solve_member, payloads, workers)


def run(
    mesh,
    active,
    survey,
    ip_survey,
    frame,
    ip_frame,
    settings,
    background_rho,
    *,
    baseline,
    checkpoint_dir,
    doi_geometry=None,
    forward=None,
):
    members = []
    for noise in (0.75, 1.0, 1.5):
        for length in (0.5, 1.0, 2.0):
            scenario = replace(
                settings,
                sensitivity_ensemble=False,
                doi_method="sensitivity",
                sparse_ip=False,
                posterior_sd=False,
                uncertainty_scale=settings.uncertainty_scale * noise,
                regularization_lengths=tuple(v * length for v in settings.regularization_lengths),
            )
            members.append((noise, length, scenario))
    payloads = [
        (
            mesh,
            active,
            survey,
            ip_survey,
            frame,
            ip_frame,
            scenario,
            background_rho,
            checkpoint_dir,
            doi_geometry,
            forward,
            (number, noise, length),
        )
        for number, (noise, length, scenario) in enumerate(members, start=1)
        if not (noise == 1 and length == 1)
    ]
    solved = iter(_solve_members(payloads, settings.ensemble_workers))
    models, records = [], []
    for noise, length, scenario in members:
        fit, elapsed = (baseline, 0.0) if noise == 1 and length == 1 else next(solved)
        accepted = all(
            result.metadata["status"] == "FIT_TARGET_REACHED" for result in (fit.dc, fit.ip)
        )
        accepted &= np.isfinite(fit.dc.model).all() and np.isfinite(fit.ip.model).all()
        records.append(
            {
                "error_scale_factor": noise,
                "regularization_length_factor": length,
                "accepted": bool(accepted),
                "settings": asdict(scenario),
                "dc_fit": fit.dc.metadata,
                "ip_fit": fit.ip.metadata,
                "computational_resources": fit.resources,
                "elapsed_seconds": elapsed,
            }
        )
        models.append(
            {
                "resistivity_ohm_m": np.exp(-fit.dc.model),
                "chargeability_mv_v": fit.ip.model * 1000,
                "sensitivity_doi_dc_index": fit.dc_sensitivity_doi,
                "sensitivity_doi_ip_index": fit.ip_sensitivity_doi,
            }
        )
    return summarize(models, records)
