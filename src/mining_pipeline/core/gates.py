"""Scientific QA/QC failures block advance; incomplete evidence stays qualified."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from mining_pipeline.core.qaqc import Decision, QAQCReport


class GateStatus(StrEnum):
    GO = "go"
    NO_GO = "no-go"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class GateDecision:
    """Outcome of a phase's decision gate."""

    phase_id: str
    status: GateStatus
    reason: str
    overridden: bool = False
    #: Supported processing completed while some evidence remains unverified.
    provisional: bool = False

    @property
    def can_advance(self) -> bool:
        """May the runner advance to the next phase?"""
        return self.status is GateStatus.GO

    def as_row(self) -> dict[str, object]:
        return {
            "phase_id": self.phase_id,
            "status": self.status.value,
            "reason": self.reason,
            "overridden": self.overridden,
            "provisional": self.provisional,
        }


def evaluate_gate(
    qaqc: QAQCReport,
    *,
    condition: str = "",
) -> GateDecision:
    """Derive a :class:`GateDecision` from a QA/QC report.

    - any failed item                 -> BLOCKED
    - items present, none failed       -> GO (``provisional`` if any item is PENDING)
    - no items recorded                -> BLOCKED (nothing was checked)
    """
    if qaqc.has_failures:
        failed = [i.item for i in qaqc.items if i.decision.value == "Fail"]
        reason = f"QA/QC failures: {', '.join(failed)}"
        return GateDecision(qaqc.phase_id, GateStatus.BLOCKED, reason)

    if not qaqc.items:
        reason = "No QA/QC items recorded; nothing verified."
        return GateDecision(qaqc.phase_id, GateStatus.BLOCKED, reason)

    pending = [i.item for i in qaqc.items if i.decision is Decision.PENDING]
    if pending:
        base = condition or "All automated QA/QC checks passed"
        reason = f"{base}; {len(pending)} item(s) remain PENDING verification."
        return GateDecision(qaqc.phase_id, GateStatus.GO, reason, provisional=True)

    reason = condition or "All QA/QC checks passed."
    return GateDecision(qaqc.phase_id, GateStatus.GO, reason)
