"""Numerical fit checks and decision support that preserves source campaign exclusions."""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignStatus
from mining_pipeline.core.magnetics.decision_acceptance import (
    FLOWN_ACCEPTABLE_CHECKS,
    accepted_provisional_use,
)
from mining_pipeline.core.model_support import (
    DECISION_ELIGIBLE,
    DIAGNOSTIC_ONLY,
    FIT_TARGET_REACHED,
    ModelSupport,
    held_by_bound,
)

#: The normalised misfit a model must reach to count as fitting its assigned uncertainties.
MAXIMUM_NRMS = 1.2

#: A value within this many SI of a ceiling at zero is held at it, where a relative tolerance
#: is none: 1e-6 SI in a 25 m cell 15 m below a walker gives about 0.04 nT, far under any
#: reading's noise.
ZERO_BOUND_TOLERANCE_SI = 1e-6
#: The model fields marking the cells a fit held at a limit it was given (``held_at_bounds``):
#: 1 where held, 0 elsewhere. Such a cell is set by the limit, not by the readings, so the
#: shells and their percentiles leave it out, and a view contouring the model again reads which
#: cells to leave out here, as it does the DC/IP models' ``*_at_bound`` fields. Each is keyed
#: in ``HELD_FIELDS`` by the model fields it marks (the MVI amplitude in either unit).
SUSCEPTIBILITY_AT_BOUND = "susceptibility_at_bound"
#: The model field marking the cells of a model's core, 1 inside and 0 outside: the ground under
#: the scope's readings inside its area, within the core depth (``assessment_region``). The
#: rest of the mesh is padding the fit needs and no reading constrains, so bodies, percentiles
#: and targets are drawn inside the core alone, as they are for a joint DC/IP model, which
#: writes the same field.
IN_CORE = "in_core"
AMPLITUDE_AT_BOUND = "magnetization_amplitude_at_bound"
HELD_FIELDS = {
    "susceptibility_si": SUSCEPTIBILITY_AT_BOUND,
    "magnetization_amplitude_si": AMPLITUDE_AT_BOUND,
    "magnetization_amplitude_a_per_m": AMPLITUDE_AT_BOUND,
}


def held_cells(arrays: Mapping[str, np.ndarray], field: str) -> np.ndarray | None:
    """The cells of the model field ``field`` that its fit held at a bound, or ``None`` where the
    model marks none: a field no fit bounds, an ensemble member, or a model written before the
    fits marked them (11 November 2026)."""

    name = HELD_FIELDS.get(field)
    if name is None or name not in arrays:
        return None
    return np.asarray(arrays[name], dtype=float) == 1


def held_at_bounds(values, lower, upper) -> np.ndarray:
    """The cells a fit held at a limit it was given: within ``BOUND_RELATIVE_TOLERANCE`` of a
    ceiling, or of a floor that lies above zero (``core.model_support.held_by_bound``). ``lower`` and ``upper`` are one value or one
    per cell (petrophysical constraints bound cells differently). Such a value is set by the
    limit, not by the readings.

    A value at a floor of zero is not held. Under a positivity bound zero is the physical floor
    (Li & Oldenburg 1996 impose it "to maintain physical realizability"), it is what ground no
    more magnetic than the survey's background reads, and the readings put it there: in the six
    Nudengiin Khar models of 12 November 2026 a cell 50-100 m deep was two to four times as
    likely to sit at zero under a reading below the datum as under one above it. The DC/IP rule
    is the same: a chargeability floor counts only where it lies above zero
    (``ip.model_support``). Nor is a cell held whose two bounds coincide: a measured value pins
    it (``constraints``), and it is the best-known cell of the model.
    """

    values = np.asarray(values, dtype=float)
    lower = np.broadcast_to(np.asarray(lower, dtype=float), values.shape)
    upper = np.broadcast_to(np.asarray(upper, dtype=float), values.shape)
    held = held_by_bound(values, upper, zero_tolerance=ZERO_BOUND_TOLERANCE_SI)
    held |= (lower > 0) & held_by_bound(values, lower)
    return held & ~(np.isfinite(lower) & (lower == upper))


#: A fit that ran its sparse (IRLS) cycles out before their weights stopped changing; its model
#: depends on where the cycles happened to stop, whatever misfit it then reached.
IRLS_CYCLE_LIMIT = "IRLS_CYCLE_LIMIT"
#: A fit that settled well below its target misfit: it fitted noise as well as signal.
MISFIT_BELOW_TARGET = "MISFIT_BELOW_TARGET"


def fit_quality(
    observed,
    predicted,
    uncertainty,
    diagnostics,
    *,
    maximum_nrms: float = MAXIMUM_NRMS,
    minimum_nrms: float = 0.0,
    data_loss: str = "l2",
    huber_threshold: float = 1.5,
):
    """A fit's status and normalised misfit, judged as settled only inside its misfit band.

    The misfit judged is the one the fit minimised: under a Huber loss the objective's own
    normalised misfit (``objective_normalized_rmse``, as the DC/IP fits judge it), which a few
    large residuals raise only linearly; ``normalized_rmse`` is the plain one beside it. A fit
    is not settled when it spent its iterations (``ITERATION_LIMIT``), missed its target
    (``MISFIT_ABOVE_TARGET``), ran its IRLS cycles out (``IRLS_CYCLE_LIMIT``) or ended below
    ``minimum_nrms`` (``MISFIT_BELOW_TARGET``); only ``FIT_TARGET_REACHED`` is. ``stop_reason``
    says what ended it (``inversion_directives.stop_reason``).
    """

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
    residual = (observed - predicted) / uncertainty if valid else np.empty(0)
    nrms = float(np.sqrt(np.mean(residual**2))) if valid else None
    objective = nrms
    if valid and data_loss == "huber":
        size = np.abs(residual)
        loss = np.where(
            size <= huber_threshold, size**2, 2 * huber_threshold * size - huber_threshold**2
        )
        objective = float(np.sqrt(np.mean(loss)))
    limit = bool(diagnostics.get("iteration_limit_reached", False))
    reason = diagnostics.get("stop_reason")
    status = (
        "INVALID_NUMERICS"
        if not valid
        else "ITERATION_LIMIT"
        if limit
        else "MISFIT_ABOVE_TARGET"
        if objective is not None and objective > maximum_nrms
        else IRLS_CYCLE_LIMIT
        if reason == "irls_cycle_limit"
        else MISFIT_BELOW_TARGET
        if objective is not None and objective < minimum_nrms
        else "FIT_TARGET_REACHED"
    )
    return {
        "status": status,
        "normalized_rmse": nrms,
        "objective_normalized_rmse": objective,
        "data_loss": data_loss,
        "maximum_normalized_rmse": maximum_nrms,
        "minimum_normalized_rmse": minimum_nrms,
        "iteration_limit_reached": limit,
        "stop_reason": reason,
        "irls_cycles": diagnostics.get("irls_cycles"),
        "interpretation": "Data fit does not establish model uniqueness or geological accuracy.",
    }


#: The stages of a vector inversion that can make an MVI model, and what each is. The model's
#: file keeps its historical name, ``*_MVI_Sparse_Spherical_Model_v01.vtu``, whichever made it
#: (sealed runs are read by that name), so the file's ``mvi_stage`` and the scope record's
#: ``mvi_model_stage`` say which did.
MVI_STAGES = {
    "smooth_cartesian": "smooth Cartesian magnetisation vector cooled to the target misfit, least "
    "squares; no sparse spherical stage ran",
    "sparse_spherical": "sparse spherical magnetisation vector (IRLS cycles on amplitude and "
    "angles), started from the smooth Cartesian model",
}


def mvi_stage(record: Mapping) -> str:
    """Which stage (:data:`MVI_STAGES`) made the MVI model of a vector fit's convergence
    record: the smooth Cartesian stage where the spherical stage says it did not run, else the
    sparse spherical stage, which every record from before the stage could be skipped ran."""

    spherical = record.get("spherical")
    if isinstance(spherical, Mapping) and spherical.get("ran") is False:
        return "smooth_cartesian"
    return "sparse_spherical"


#: How a scope's inversion metadata describes its vector fit (its ``mvi`` entry), by stage; a
#: record written before the metadata named the stage (``mvi_model_stage``) says it only here.
MVI_DESCRIPTIONS = {
    "smooth_cartesian": "Smooth Cartesian inversion cooled to the target misfit; no sparse "
    "spherical stage",
    "sparse_spherical": "Cartesian smooth start followed by sparse spherical inversion",
}


def recorded_mvi_stage(metadata: Mapping) -> str | None:
    """The stage (:data:`MVI_STAGES`) that made a scope's MVI model, as its inversion metadata
    records it: its ``mvi_model_stage``, else the stage its ``mvi`` description names, else
    ``None`` (not recorded). The model's file keeps one name whichever stage made it, so a
    reader that names the model says the stage from here (audit of 13cc647d, MAG-08)."""

    stage = metadata.get("mvi_model_stage")
    if stage in MVI_STAGES:
        return stage
    described = metadata.get("mvi")
    return next((key for key, text in MVI_DESCRIPTIONS.items() if described == text), None)


def mvi_model_stage(record: Mapping) -> Mapping:
    """The convergence record of the MVI stage that made the vector model, which its fit is
    judged on: the sparse spherical stage, or the smooth Cartesian stage where the spherical
    stage did not run because no sparse cycles were asked for (``solvers._vector_fit``). The
    oldest records hold the spherical stage's entries at their top level."""

    stage = record.get("cartesian") if mvi_stage(record) == "smooth_cartesian" else None
    if stage is None:
        stage = record.get("spherical", record)
    return stage if isinstance(stage, Mapping) else {}


def settings_fit_quality(settings, observed, predicted, uncertainty, diagnostics):
    """:func:`fit_quality` with the misfit band and data loss ``settings`` declare."""

    return fit_quality(
        observed,
        predicted,
        uncertainty,
        diagnostics,
        maximum_nrms=float(settings.inversion_maximum_nrms),
        minimum_nrms=float(settings.inversion_minimum_nrms),
        data_loss=settings.inversion_data_loss,
        huber_threshold=float(settings.inversion_huber_threshold),
    )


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
    decisions, except a provisional campaign its licence accepted for decision use: a walked
    block's by ``provisional_decision_use`` in its record, a flown block's by
    ``flown_decision_use`` where that names every production check the campaign failed and its
    incomplete tie-line network, and covers the days of every flight of the campaign (see
    ``decision_acceptance``). Such a model is judged on its fit and DOI like any other, and its
    decision basis quotes the acceptance, the flight days it covers and the failing checks.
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
    excluded = (CampaignStatus.PROVISIONAL_NON_SCORING, CampaignStatus.DATA_GAP)
    if campaign_status in excluded and acceptance is None:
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
        + ("" if acceptance is None else _accepted_sentence(campaign_status, acceptance)),
    )


def _accepted_sentence(campaign_status, acceptance: Mapping) -> str:
    """What a model's decision basis says of the acceptance that lets it support decisions."""

    accepted = [FLOWN_ACCEPTABLE_CHECKS[check] for check in acceptance.get("accepted_checks", ())]
    without = (
        ""
        if not accepted
        else " without "
        + (accepted[0] if len(accepted) == 1 else f"{', '.join(accepted[:-1])} or {accepted[-1]}")
    )
    flights = (
        f" for its flights of {acceptance['flights_from']} to {acceptance['flights_until']} (UTC)"
        if "flights_from" in acceptance
        else ""
    )
    return (
        f" The source campaign is {campaign_status} and was accepted for decision use on "
        f"{acceptance['accepted_on']}{flights}{without}. {acceptance['basis']}"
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
        run = mvi_model_stage(run)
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
