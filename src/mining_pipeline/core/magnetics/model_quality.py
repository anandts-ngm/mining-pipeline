"""Numerical fit checks independent of campaign readiness and geological interpretation."""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from mining_pipeline.core.model_support import (
    DECISION_ELIGIBLE,
    DIAGNOSTIC_ONLY,
    FIT_TARGET_REACHED,
    ModelSupport,
)

#: The normalised misfit a model must reach to count as fitting its assigned uncertainties.
MAXIMUM_NRMS = 1.2


def doi_support_mask(fractions, *, minimum_fraction: float = 0.5):
    """Select bodies with enough volume inside the recorded scalar-reference DOI."""
    if not np.isfinite(minimum_fraction) or not 0 <= minimum_fraction <= 1:
        raise ValueError("minimum DOI-supported fraction must be between zero and one")
    values = np.asarray(fractions, dtype=float)
    return np.isfinite(values) & (values >= minimum_fraction) & (values <= 1)


def fit_quality(
    observed, predicted, uncertainty, diagnostics, *, maximum_nrms: float = MAXIMUM_NRMS
):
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


def doi_pair_usable(
    diagnostics: dict, observations: int, *, maximum_nrms: float = MAXIMUM_NRMS
) -> bool:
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


_MODEL_LABEL = {"scalar": "scalar susceptibility", "mvi": "MVI"}


def body_model_support(metadata: Mapping, quantity: str) -> ModelSupport:
    """Classify a body using the inversion record for its physical quantity."""

    if quantity in {"susceptibility", "mvi_amplitude"}:
        return magnetic_model_support(metadata, "mvi" if quantity == "mvi_amplitude" else "scalar")
    if quantity in {"chargeability", "resistivity"}:
        from mining_pipeline.core.ip.model_support import electrical_model_support

        return electrical_model_support(metadata)
    return ModelSupport.from_fields({})


def magnetic_model_support(metadata: Mapping, kind: str) -> ModelSupport:
    """Read a magnetic block's decision state for its ``scalar`` or ``mvi`` model.

    The scalar depth of investigation comes from a pair of smooth scalar inversions. It does not
    establish a vector model's resolution, so the MVI's depth support is never assessed; like a
    DOI switched off in the settings that is a stated limit, not a failure.
    """

    label = _MODEL_LABEL[kind]
    status, derived = _magnetic_fit(metadata, kind)
    doi_state, reason = _magnetic_doi(metadata, kind)
    problems = [f"{label} fit {status}"] if status != FIT_TARGET_REACHED else []
    if doi_state == "failed":
        problems.append(
            "its DOI was requested but is unusable" + (f" ({reason})" if reason else "")
        )
    elif doi_state == "unrecorded":
        problems.append("the inversion record has no depth-of-investigation entry")
    fit_status = f"{label} {status}" + (
        " (derived from the recorded misfit and iteration count)" if derived else ""
    )
    if problems:
        return ModelSupport(
            fit_status=fit_status,
            doi_state=doi_state,
            decision_use=DIAGNOSTIC_ONLY,
            decision_basis="; ".join(problems) + ". Drawn for diagnosis, not for decisions.",
        )
    depth = {
        "computed": "scalar DOI computed.",
        "disabled": "DOI was disabled in the settings, so depth support was not assessed.",
        "not_estimated": (
            "the scalar reference-model DOI does not establish vector-model resolution, so "
            "depth support was not assessed."
        ),
    }[doi_state]
    return ModelSupport(
        fit_status=fit_status,
        doi_state=doi_state,
        decision_use=DECISION_ELIGIBLE,
        decision_basis=f"{label} fit reached its target; {depth}",
    )


def _magnetic_fit(metadata: Mapping, kind: str) -> tuple[str, bool]:
    """The recorded fit status, or the one :func:`fit_quality` gives the recorded misfit."""

    quality = metadata.get("model_quality")
    record = quality.get(kind) if isinstance(quality, Mapping) else None
    if isinstance(record, Mapping) and record.get("status"):
        return str(record["status"]), False
    fit = metadata.get("fit")
    recorded = fit.get(f"{kind}_normalized_rmse") if isinstance(fit, Mapping) else None
    if not isinstance(recorded, int | float) or not math.isfinite(recorded):
        return "UNRECORDED", False
    nrms = float(recorded)
    convergence = metadata.get("convergence")
    run = convergence.get(kind) if isinstance(convergence, Mapping) else None
    if kind == "mvi" and isinstance(run, Mapping):
        run = run.get("spherical", run)
    limit = isinstance(run, Mapping) and bool(run.get("iteration_limit_reached", False))
    # Records written before statuses existed hold the misfit and the stopping state, which are
    # everything fit_quality judges a model on.
    if limit:
        return "ITERATION_LIMIT", True
    return ("MISFIT_ABOVE_TARGET" if nrms > MAXIMUM_NRMS else FIT_TARGET_REACHED), True


def _magnetic_doi(metadata: Mapping, kind: str) -> tuple[str, str]:
    if kind == "mvi":
        return "not_estimated", ""
    record = metadata.get("depth_of_investigation")
    if not isinstance(record, Mapping):
        return "unrecorded", ""
    if record.get("status") == "ESTIMATED":
        return "computed", ""
    # A requested estimate that failed says why; one switched off in the settings does not.
    return ("failed", str(record["reason"])) if record.get("reason") else ("disabled", "")
