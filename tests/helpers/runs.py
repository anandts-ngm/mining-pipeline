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
from mining_pipeline.engine.workflows.operation_support import ScientificOperation
from mining_pipeline.engine.workflows.operations import OperationPhase

#: The test-only operation a literal run executes. It takes no native specification and binds
#: nothing from the project configuration, so its invocation may be empty; its run-folder
#: inputs let one literal run read another.
LITERAL_WORKFLOW = "test.literal"


class _LiteralOperation(ScientificOperation):
    @property
    def module(self) -> str:
        # A run's code identity is seeded from its adapter's module, which must lie inside the
        # package; a literal run has no adapter, so the operation runner's own module seeds it.
        return "mining_pipeline.engine.workflows.operations"


def _never_run(_operation: OperationPhase, _ctx: RunContext, _output: Path) -> None:
    raise AssertionError("a literal run's output is written by literal_operation's run")


LITERAL_OPERATION = _LiteralOperation(
    id=LITERAL_WORKFLOW,
    phase_id="02",
    run=_never_run,
    input_keys=("terrain_run", "satellite_run", "geology_run", "boundary"),
    run_folder_inputs=("terrain_run", "satellite_run", "geology_run"),
)


def register_literal_operation(monkeypatch, phase_id: str | None = None, **changes) -> None:
    """Make ``LITERAL_WORKFLOW`` a registered operation for this test, sealed under
    ``phase_id`` when given, as older runs recorded the retired phases, and with the other
    declarations ``changes`` makes."""

    registered = operations.operation_spec
    if phase_id is not None:
        changes["phase_id"] = phase_id
    literal = replace(LITERAL_OPERATION, **changes)

    def declared(workflow: str):
        return literal if workflow == LITERAL_WORKFLOW else registered(workflow)

    monkeypatch.setattr(operations, "operation_spec", declared)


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
    register_literal_operation(monkeypatch, phase_id)
    spec = work / f"{name}.json"
    spec.write_text(json.dumps({"inputs": inputs or {}}), encoding="utf-8")
    return spec


def write_literal_output_with_bindings(operation: OperationPhase, ctx: RunContext) -> PhaseResult:
    """The literal run that also records the run folders it bound, as an operation's facts do."""

    result = write_literal_output(operation, ctx)
    return replace(result, facts={"sealed_run_inputs": operation.sealed_run_inputs})


def run_under(monkeypatch, config_path: Path, work_root: Path, spec: Path, run_id: str):
    """Run the literal workflow with its runs under the work root ``work_root``, as a chain step
    runs; return its manifest and runs root."""

    from mining_pipeline.pipeline import load_project, run_pipeline

    with monkeypatch.context() as patch:
        patch.setenv("MINING_PIPELINE_WORK_ROOT", str(work_root))
        config, register = load_project(config_path)
        manifest = run_pipeline(
            config, register, workflow=LITERAL_WORKFLOW, spec=spec, run_id=run_id
        )
        return manifest, config.runs_root
