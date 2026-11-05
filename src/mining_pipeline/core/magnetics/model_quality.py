"""Numerical fit checks and decision support that preserves source campaign exclusions."""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from mining_pipeline.core.magnetics.decision_acceptance import accepted_provisional_use
from mining_pipeline.core.model_support import (
    DECISION_ELIGIBLE,
    DIAGNOSTIC_ONLY,
    FIT_TARGET_REACHED,
    ModelSupport,
)

#: The normalised misfit a model must reach to count as fitting its assigned uncertainties.
MAXIMUM_NRMS = 1.2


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
    diagnostics: dict,
    observations: int,
    *,
    maximum_nrms: float = MAXIMUM_NRMS,
) -> bool:
    """Whether both fits of a reference pair fit their data without exhausting their budget.

    A fit cooled to the target misfit that exhausted its iterations never reached it, and a fit
    at a fixed trade-off that exhausted them never settled at the misfit that trade-off gives.
    """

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


def magnetic_model_support(metadata: Mapping, kind: str) -> ModelSupport:
    """Read a magnetic block's decision state for its ``scalar`` or ``mvi`` model.

    Each model's depth support is the DOI its record was judged against: the scalar model's
    reference-model pair where a usable one was run, else its sensitivity DOI; the MVI model's
    own sensitivity DOI. Records written before the sensitivity DOI existed assessed no MVI
    depth support, and like a DOI switched off in the settings that is a stated limit, not a
    failure.

    A ``PROVISIONAL_NON_SCORING`` or ``DATA_GAP`` source campaign keeps its models from
    decisions, except a provisional campaign its licence accepted for decision use
    (``provisional_decision_use`` in the record, see ``decision_acceptance``). Such a model is
    judged on its fit and DOI like any other, and its decision basis quotes the acceptance.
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
    campaign_status = metadata.get("campaign_status")
    acceptance = accepted_provisional_use(metadata)
    if campaign_status in ("PROVISIONAL_NON_SCORING", "DATA_GAP") and acceptance is None:
        problems.append(f"source campaign {campaign_status} excludes decision use")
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
    depth = (
        _computed_depth(metadata, kind)
        if doi_state == "computed"
        else {
            "disabled": "DOI was disabled in the settings, so depth support was not assessed.",
            "not_estimated": (
                "the scalar reference-model DOI does not establish vector-model resolution, so "
                "depth support was not assessed."
            ),
        }[doi_state]
    )
    return ModelSupport(
        fit_status=fit_status,
        doi_state=doi_state,
        decision_use=DECISION_ELIGIBLE,
        decision_basis=f"{label} fit reached its target; {depth}"
        + (
            " Campaign production readiness is unrecorded; this qualification describes numerical support only."
            if campaign_status is None
            else ""
        )
        + (
            f" The source campaign is {campaign_status} and was accepted for decision use on "
            f"{acceptance['accepted_on']}. {acceptance['basis']}"
            if acceptance is not None
            else ""
        ),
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


_BASIS_LABEL = {
    "reference_pair": "reference-model DOI (Oldenburg & Li)",
    "sensitivity": "sensitivity DOI",
}
_DOI_RECORD = {"scalar": "depth_of_investigation", "mvi": "mvi_depth_of_investigation"}


def magnetic_doi_basis(metadata: Mapping, kind: str) -> str | None:
    """Which DOI a magnetic model was judged against, or ``None`` when it has none.

    Records from before the sensitivity DOI name no basis; their only estimated DOI was the
    scalar reference-model pair.
    """

    record = metadata.get(_DOI_RECORD[kind])
    if not isinstance(record, Mapping) or record.get("status") != "ESTIMATED":
        return None
    basis = record.get("basis")
    if basis in _BASIS_LABEL:
        return str(basis)
    return "reference_pair" if kind == "scalar" else None


def _computed_depth(metadata: Mapping, kind: str) -> str:
    basis = magnetic_doi_basis(metadata, kind)
    text = f"judged against its {_BASIS_LABEL[str(basis)]}."
    pair = metadata.get(_DOI_RECORD[kind], {}).get("reference_pair")
    if kind == "scalar" and isinstance(pair, Mapping) and pair.get("reason"):
        text += f" The requested reference pair was not usable: {pair['reason']}"
    return text


def _magnetic_doi(metadata: Mapping, kind: str) -> tuple[str, str]:
    record = metadata.get(_DOI_RECORD[kind])
    if magnetic_doi_basis(metadata, kind) is not None:
        return "computed", ""
    if kind == "mvi":
        return "not_estimated", ""
    if not isinstance(record, Mapping):
        return "unrecorded", ""
    # A requested estimate that failed says why; one switched off in the settings does not.
    return ("failed", str(record["reason"])) if record.get("reason") else ("disabled", "")
