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
        "interpretation": "Deterministic scenario range, not posterior uncertainty or a probability. Mesh, data selection and physical forward assumptions are fixed; each member recovers its own DC background before IP. DOI remains the baseline reference-model diagnostic.",
    }
    fields = {}
    if metadata["complete"]:
        for name in ("chargeability_mv_v", "resistivity_ohm_m"):
            values = np.stack([item[name] for item in models])
            for label, operation in (("min", np.min), ("max", np.max), ("median", np.median)):
                fields[f"{name}_ensemble_{label}"] = operation(values, axis=0)
    return fields, metadata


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
):
    from .inversion import solve_models

    models, records = [], []
    for noise in (0.75, 1.0, 1.5):
        for length in (0.5, 1.0, 2.0):
            scenario = replace(
                settings,
                sensitivity_ensemble=False,
                doi=False,
                sparse_ip=False,
                uncertainty_scale=settings.uncertainty_scale * noise,
                regularization_lengths=tuple(v * length for v in settings.regularization_lengths),
            )
            start = perf_counter()
            logging.getLogger(__name__).info(
                "IP ensemble member %d/9: error factor %.2f, regularization factor %.2f",
                len(records) + 1,
                noise,
                length,
            )
            fit = (
                baseline
                if noise == 1 and length == 1
                else solve_models(
                    mesh,
                    active,
                    survey,
                    ip_survey,
                    frame,
                    ip_frame,
                    scenario,
                    background_rho,
                    checkpoint_dir=checkpoint_dir,
                )
            )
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
                    "elapsed_seconds": perf_counter() - start,
                }
            )
            models.append(
                {
                    "resistivity_ohm_m": np.exp(-fit.dc.model),
                    "chargeability_mv_v": fit.ip.model * 1000,
                }
            )
    return summarize(models, records)
