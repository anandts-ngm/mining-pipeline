"""Whether an inversion model may support a decision, as carried by the targets drawn from it.

A model that missed its fit target, or whose requested depth of investigation could not be
computed, still yields bodies worth looking at: the anomaly may be real, and the model is how
anyone finds out why the fit failed. What it cannot do is stand behind a drill or sampling
decision. Each domain judges its own inversion record and states the result in this one form, so
every decision product can read it the same way.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

__all__ = ["DECISION_ELIGIBLE", "DIAGNOSTIC_ONLY", "FIT_TARGET_REACHED", "ModelSupport"]

FIT_TARGET_REACHED = "FIT_TARGET_REACHED"
DECISION_ELIGIBLE = "eligible"
DIAGNOSTIC_ONLY = "diagnostic_only"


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
