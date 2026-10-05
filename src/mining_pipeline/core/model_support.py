"""Whether an inversion model may support a decision, as carried by the targets drawn from it.

A model that missed its fit target, or whose requested depth of investigation could not be
computed, still yields bodies worth looking at: the anomaly may be real, and the model is how
anyone finds out why the fit failed. What it cannot do is stand behind a drill or sampling
decision. Each domain judges its own inversion record and states the result in this one form, so
every decision product can read it the same way.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Self

__all__ = ["DECISION_ELIGIBLE", "DIAGNOSTIC_ONLY", "FIT_TARGET_REACHED", "ModelSupport"]

FIT_TARGET_REACHED = "FIT_TARGET_REACHED"
DECISION_ELIGIBLE = "eligible"
DIAGNOSTIC_ONLY = "diagnostic_only"

_UNQUALIFIED_FIT_STATUSES = frozenset(
    {
        "INVALID_NUMERICS",
        "ITERATION_LIMIT",
        "MISFIT_ABOVE_TARGET",
        "FIT_REJECTED",
        "FIT_UNKNOWN",
        "UNRECORDED",
    }
)
_UNQUALIFIED_DOI_STATES = frozenset({"failed", "unrecorded", "unknown", "unavailable"})


@dataclass(frozen=True)
class ModelSupport:
    """The fit and DOI state of one model, and the decision use it allows."""

    fit_status: str
    doi_state: str
    decision_use: str
    decision_basis: str

    @property
    def eligible(self) -> bool:
        return self.decision_use == DECISION_ELIGIBLE

    def fields(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_fields(cls, record: Mapping[str, object]) -> Self:
        fields = {
            name: record.get(name)
            for name in ("fit_status", "doi_state", "decision_use", "decision_basis")
        }
        if not all(isinstance(value, str) and value.strip() for value in fields.values()):
            return cls(
                fit_status="UNRECORDED",
                doi_state="unrecorded",
                decision_use=DIAGNOSTIC_ONLY,
                decision_basis="Complete model qualification is unrecorded; inspection only.",
            )
        if fields["decision_use"] not in (DECISION_ELIGIBLE, DIAGNOSTIC_ONLY):
            return cls(
                fit_status=str(fields["fit_status"]),
                doi_state=str(fields["doi_state"]),
                decision_use=DIAGNOSTIC_ONLY,
                decision_basis="Recorded decision-use state is unknown; inspection only.",
            )
        recorded = {name: str(value) for name, value in fields.items()}
        if recorded["decision_use"] == DECISION_ELIGIBLE:
            # Domain labels and derivation notes vary; only explicit failure or unknown
            # statuses contradict eligibility, rather than imposing one status grammar.
            fit_tokens = set(re.findall(r"\b[A-Z][A-Z_]*\b", recorded["fit_status"].upper()))
            unqualified_fit = sorted(fit_tokens & _UNQUALIFIED_FIT_STATUSES)
            conflicts = []
            if unqualified_fit:
                conflicts.append("fit " + ", ".join(unqualified_fit))
            if recorded["doi_state"].strip().casefold() in _UNQUALIFIED_DOI_STATES:
                conflicts.append("DOI " + recorded["doi_state"])
            if conflicts:
                recorded["decision_use"] = DIAGNOSTIC_ONLY
                recorded["decision_basis"] += (
                    " Qualification conflict: eligible decision use contradicts recorded "
                    + "; ".join(conflicts)
                    + ". Inspection only."
                )
        return cls(**recorded)
