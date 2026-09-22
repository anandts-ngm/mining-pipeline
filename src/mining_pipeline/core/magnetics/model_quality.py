"""Numerical fit checks independent of campaign readiness and geological interpretation."""

from __future__ import annotations

import numpy as np


def doi_support_mask(fractions, *, minimum_fraction: float = 0.5):
    """Select bodies with enough volume inside the recorded scalar-reference DOI."""
    if not np.isfinite(minimum_fraction) or not 0 <= minimum_fraction <= 1:
        raise ValueError("minimum DOI-supported fraction must be between zero and one")
    values = np.asarray(fractions, dtype=float)
    return np.isfinite(values) & (values >= minimum_fraction) & (values <= 1)


def fit_quality(observed, predicted, uncertainty, diagnostics, *, maximum_nrms: float = 1.2):
    observed, predicted, uncertainty = (
        np.asarray(values, dtype=float) for values in (observed, predicted, uncertainty)
    )
    valid = (
        observed.shape == predicted.shape == uncertainty.shape
        and observed.size > 0
        and np.isfinite(observed).all()
        and np.isfinite(predicted).all()
        and np.isfinite(uncertainty).all()
        and (uncertainty > 0).all()
    )
    nrms = float(np.sqrt(np.mean(((observed - predicted) / uncertainty) ** 2))) if valid else None
    limit = bool(diagnostics.get("iteration_limit_reached", False))
    status = (
        "INVALID_NUMERICS"
        if not valid
        else "ITERATION_LIMIT"
        if limit
        else "MISFIT_ABOVE_TARGET"
        if nrms is not None and nrms > maximum_nrms
        else "FIT_TARGET_REACHED"
    )
    return {
        "status": status,
        "normalized_rmse": nrms,
        "maximum_normalized_rmse": maximum_nrms,
        "iteration_limit_reached": limit,
        "interpretation": "Data fit does not establish model uniqueness or geological accuracy.",
    }


def doi_pair_usable(diagnostics: dict, observations: int, *, maximum_nrms: float = 1.2) -> bool:
    if len(diagnostics) != 2 or observations < 1:
        return False
    for run in diagnostics.values():
        phi_d = run.get("phi_d")
        if (
            phi_d is None
            or not np.isfinite(phi_d)
            or phi_d < 0
            or np.sqrt(phi_d / observations) > maximum_nrms
            or run.get("iteration_limit_reached", True)
        ):
            return False
    return True
