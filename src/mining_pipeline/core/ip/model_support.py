"""Whether an electrical inversion may support a decision, judged from its own record.

An inversion that missed its fit target, or whose depth-of-investigation pair could not be
computed, still yields a model worth looking at: the anomaly may be real, and the model is how
anyone finds out why the fit failed. What it cannot do is stand behind a drill or sampling
decision. Targets are therefore still extracted and drawn, and every decision product reads this
state to decide whether it may use them.

A DOI that was switched off in the settings is a configuration choice rather than a failure. Its
targets stay usable, and say that their depth support was not assessed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass

__all__ = [
    "DECISION_ELIGIBLE",
    "DIAGNOSTIC_ONLY",
    "FIT_TARGET_REACHED",
    "ModelSupport",
    "electrical_model_support",
]

FIT_TARGET_REACHED = "FIT_TARGET_REACHED"
DECISION_ELIGIBLE = "eligible"
DIAGNOSTIC_ONLY = "diagnostic_only"


@dataclass(frozen=True)
class ModelSupport:
    """The fit and DOI state of one electrical model, and the decision use it allows."""

    fit_status: str
    doi_state: str
    decision_use: str
    decision_basis: str

    @property
    def eligible(self) -> bool:
        return self.decision_use == DECISION_ELIGIBLE

    def fields(self) -> dict[str, str]:
        return asdict(self)


_DOI_BASIS = {
    "computed": "IP DOI computed.",
    "disabled": "DOI was disabled in the settings, so depth support was not assessed.",
    "resistivity_only": (
        "the record predates the separate IP DOI, so only a resistivity DOI was computed."
    ),
}


def electrical_model_support(metadata: Mapping) -> ModelSupport:
    """Read the decision state from a 2.5-D line's or the 3-D scope's inversion metadata."""

    fits = {name: _status(metadata.get(key)) for name, key in (("DC", "dc"), ("IP", "ip"))}
    doi_state, doi_reason = _doi_state(metadata)
    problems = [
        f"{name} fit {status}"
        for name, (status, _derived) in fits.items()
        if status != FIT_TARGET_REACHED
    ]
    if doi_state == "failed":
        problems.append(
            "IP DOI was requested but is unusable" + (f" ({doi_reason})" if doi_reason else "")
        )
    elif doi_state == "unrecorded":
        problems.append("the inversion record has no depth-of-investigation entry")
    fit_status = "; ".join(
        f"{name} {status}" + (" (derived from the recorded misfit and target)" if derived else "")
        for name, (status, derived) in fits.items()
    )
    if problems:
        return ModelSupport(
            fit_status=fit_status,
            doi_state=doi_state,
            decision_use=DIAGNOSTIC_ONLY,
            decision_basis="; ".join(problems) + ". Drawn for diagnosis, not for decisions.",
        )
    return ModelSupport(
        fit_status=fit_status,
        doi_state=doi_state,
        decision_use=DECISION_ELIGIBLE,
        decision_basis=f"DC and IP fits reached their target; {_DOI_BASIS[doi_state]}",
    )


def _status(record) -> tuple[str, bool]:
    """The recorded fit status, or one derived from a recorded misfit; and whether derived."""

    if not isinstance(record, Mapping):
        return "UNRECORDED", False
    if record.get("status"):
        return str(record["status"]), False
    try:
        phi, target = float(record["phi_d"]), float(record["target_phi_d"])
    except (KeyError, TypeError, ValueError):
        return "UNRECORDED", False
    if not (math.isfinite(phi) and math.isfinite(target) and target > 0):
        return "UNRECORDED", False
    # Records written before statuses existed still hold the misfit and the target the
    # inversion was cooling towards, so the comparison is the record's own criterion.
    return (FIT_TARGET_REACHED if phi <= target else "MISFIT_ABOVE_TARGET"), True


def _doi_state(metadata: Mapping) -> tuple[str, str]:
    record = metadata.get("depth_of_investigation")
    if not isinstance(record, Mapping):
        return "unrecorded", ""
    ip = record.get("ip")
    if not isinstance(ip, Mapping):
        # Records from before the separate conditional IP DOI hold one resistivity DOI.
        return ("resistivity_only", "") if record.get("method") else ("unrecorded", "")
    if ip.get("usable") is True:
        return "computed", ""
    settings = metadata.get("settings")
    requested = settings.get("doi") if isinstance(settings, Mapping) else None
    if requested is False or ip.get("method") == "not computed":
        return "disabled", ""
    return "failed", str(ip.get("reason") or _reference_failure(ip.get("runs")))


def _reference_failure(runs) -> str:
    """Why a reference pair was refused when the record gives no reason of its own."""

    if not isinstance(runs, Mapping) or not runs:
        return ""
    failed = [
        f"{name} reference {run.get('status')}"
        for name, run in runs.items()
        if isinstance(run, Mapping) and run.get("status") != FIT_TARGET_REACHED
    ]
    # Both references fitting but disagreeing in misfit is the pair's other refusal condition.
    return ", ".join(failed) if failed else "the two reference fits disagree in misfit"
