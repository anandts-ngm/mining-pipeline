"""Whether a geologist has checked each geology log against the core.

A hole's log is declared in the drillhole database specification (``geology_log``), and its
``review`` says what the log is: ``checked`` (a geologist checked it against the core or its
photographs), ``unchecked`` (a transcription nobody has checked yet) or ``superseded`` (kept for
the record, replaced by a later log), with who checked it and when where known and the basis. A
log whose declaration names no review is ``unknown``, which is not the same as checked. The
database run writes every logged hole's status as ``Log_Review``; a run written before 16
December 2026 holds no such table, and every log it read is then ``unknown``.

Readers keep each status beside the evidence they take from the log, so an unchecked log stays
visible; whether such evidence may count is each reader's setting (the deposit check's
``checked_logs_only``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CHECKED",
    "REVIEW_COLUMNS",
    "REVIEW_TABLE",
    "STATES",
    "SUPERSEDED",
    "UNCHECKED",
    "UNKNOWN",
    "LogReview",
    "review_table",
    "statuses",
]

CHECKED, UNCHECKED, SUPERSEDED, UNKNOWN = "checked", "unchecked", "superseded", "unknown"
STATES = (CHECKED, UNCHECKED, SUPERSEDED, UNKNOWN)
#: The database run's table of each logged hole's review status.
REVIEW_TABLE = "Log_Review"
REVIEW_COLUMNS = ("hole_id", "file", "status", "reviewed_by", "reviewed_on", "basis")


class LogReview(BaseModel):
    """A geology log's declared review (``geology_log.review`` of a database hole)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["checked", "unchecked", "superseded"]
    by: str | None = None
    on: str | None = None
    basis: str = Field(min_length=1)


def review_table(holes: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """One row per declared hole with a geology log: its file, its review status (``unknown``
    where the declaration names none), who reviewed it, when and why."""

    rows = []
    for hole in holes:
        log = hole.get("geology_log")
        if not log:
            continue
        declared = log.get("review")
        review = LogReview.model_validate(declared) if declared is not None else None
        rows.append(
            {
                "hole_id": str(hole["hole_id"]),
                "file": str(log["path"]).replace("\\", "/").rsplit("/", 1)[-1],
                "status": review.status if review else UNKNOWN,
                "reviewed_by": review.by if review else None,
                "reviewed_on": review.on if review else None,
                "basis": review.basis if review else "the log's declaration names no review",
            }
        )
    return pd.DataFrame(rows, columns=list(REVIEW_COLUMNS))


def statuses(table: pd.DataFrame | None, holes: Iterable[str]) -> dict[str, str]:
    """Each of ``holes``' log review status from a run's ``Log_Review`` table; ``unknown`` for
    a hole the table does not list, and for every hole where the run wrote no table."""

    known: dict[str, str] = {}
    if table is not None and len(table):
        for hole, status in zip(table["hole_id"].astype(str), table["status"], strict=True):
            if status not in STATES:
                raise ValueError(f"{hole}: log review status {status!r} is not one of {STATES}")
            known[hole] = str(status)
    return {str(hole): known.get(str(hole), UNKNOWN) for hole in holes}
