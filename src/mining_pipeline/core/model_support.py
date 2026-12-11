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

__all__ = [
    "BOUND_RELATIVE_TOLERANCE",
    "DECISION_ELIGIBLE",
    "DIAGNOSTIC_ONLY",
    "FIT_TARGET_REACHED",
    "ModelSupport",
    "doi_supported_fraction",
    "held_by_bound",
]

FIT_TARGET_REACHED = "FIT_TARGET_REACHED"
#: How far from an inversion bound a value may lie and still be held by it, as a fraction of the
#: bound's own value, for every method's fits (``held_by_bound``). The solver projects a cell that
#: crosses a bound back onto it, so a held cell sits exactly at the bound; a cell it later
#: releases can stay just off it, as Sant ST-L2's member 03 shows, its conductor lying at
#: 1.009-1.04 times the 0.1 ohm m floor where the other members' conductor is exactly at it.
#: Five per cent takes such cells and is far smaller than any contrast a smooth model resolves.
BOUND_RELATIVE_TOLERANCE = 0.05
DECISION_ELIGIBLE = "eligible"
DIAGNOSTIC_ONLY = "diagnostic_only"

_UNQUALIFIED_FIT_STATUSES = frozenset(
    {
        "INVALID_NUMERICS",
        "ITERATION_LIMIT",
        "IRLS_CYCLE_LIMIT",
        "MISFIT_ABOVE_TARGET",
        "MISFIT_BELOW_TARGET",
        "FIT_REJECTED",
        "FIT_UNKNOWN",
        "UNRECORDED",
    }
)
_UNQUALIFIED_DOI_STATES = frozenset({"failed", "unrecorded", "unknown", "unavailable"})


def held_by_bound(values, bound, *, zero_tolerance: float = 0.0):
    """Which ``values`` lie within ``BOUND_RELATIVE_TOLERANCE`` of ``bound``, measured as a
    fraction of the bound. A bound of zero allows no relative tolerance, so there a value is held
    within ``zero_tolerance`` of it, in the values' unit. ``bound`` is one value or one per value
    (a magnetic fit's petrophysical constraints bound cells differently); an infinite bound, or
    a value that is not finite, holds nothing. Which bounds count (a floor of zero is the
    physical floor, not a limit the fit was given) is each method's own rule."""

    import numpy as np

    values = np.asarray(values, dtype=float)
    bound = np.broadcast_to(np.asarray(bound, dtype=float), values.shape)
    tolerance = np.where(bound == 0, zero_tolerance, BOUND_RELATIVE_TOLERANCE * np.abs(bound))
    return np.isfinite(bound) & np.isfinite(values) & (np.abs(values - bound) <= tolerance)


def doi_supported_fraction(indices, threshold: float) -> float:
    """Supported share of equal-volume cells, including unassessed cells in the denominator.

    DOI indices must lie in [0, 1]. Missing or invalid values cannot establish support; a body
    with no valid DOI values has an unknown fraction, rather than a measured zero. Callers
    select the cells belonging to the body before applying this common rule.
    """
    import numpy as np

    if not np.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("DOI threshold must be between zero and one")
    values = np.asarray(indices, dtype=float)
    valid = np.isfinite(values) & (values >= 0) & (values <= 1)
    if not valid.any():
        return float("nan")
    return float(np.count_nonzero(valid & (values <= threshold)) / values.size)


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
