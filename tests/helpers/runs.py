"""Literal operation runs, for testing the run lifecycle on known outputs."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.run_context import PhaseResult, RunContext
from mining_pipeline.engine.workflows import operations
from mining_pipeline.engine.workflows.operations import OperationPhase

#: The registered operation a literal run stands in for. It takes no native specification and
#: binds nothing from the project configuration, so its invocation may be empty.
LITERAL_WORKFLOW = "remote-sensing.review"


def passing_report(phase: Any, item: str = "Literal fixture", detail: str = "Known output."):
    report = QAQCReport(phase.id, phase.name)
    report.add(item, detail, decision=Decision.PASS)
    return report


def write_literal_output(operation: OperationPhase, ctx: RunContext) -> PhaseResult:
    """The default literal run: one known CSV in the operation's staging folder."""

    output = ctx.phase_dir(operation.id) / "literal.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("quantity,unit\n1.5,m\n", encoding="utf-8")
    return PhaseResult(operation.id, outputs=[output])


def literal_operation(
    monkeypatch,
    work: Path,
    run: Callable[[OperationPhase, RunContext], PhaseResult] = write_literal_output,
    *,
    qaqc: Callable[[OperationPhase, RunContext], QAQCReport] | None = None,
    phase_id: str | None = None,
    inputs: dict[str, object] | None = None,
    name: str = "literal-operation",
) -> Path:
    """Make ``LITERAL_WORKFLOW`` run ``run`` and judge it by ``qaqc``; return its invocation.

    The runner's identity, staging, QA/QC, sealing and resume rules then act on known outputs.
    ``qaqc`` defaults to one passing item. ``phase_id`` seals the run under another phase id, as
    older runs recorded the retired phases. ``inputs`` become the invocation's declared inputs
    (``boundary`` and the run-folder inputs) and so enter its input snapshot.
    """

    monkeypatch.setattr(OperationPhase, "run", run)
    monkeypatch.setattr(OperationPhase, "qaqc", qaqc or (lambda self, _ctx: passing_report(self)))
    if phase_id is not None:
        registered = operations.operation_spec

        def declared(workflow: str):
            operation = registered(workflow)
            return (
                replace(operation, phase_id=phase_id) if workflow == LITERAL_WORKFLOW else operation
            )

        monkeypatch.setattr(operations, "operation_spec", declared)
    spec = work / f"{name}.json"
    spec.write_text(json.dumps({"inputs": inputs or {}}), encoding="utf-8")
    return spec
