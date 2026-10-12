"""Stand-ins for run contexts and literal pipeline phases."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.phases.base import Phase


def fake_context(
    phase_root: Path | None = None,
    *,
    run_id: str = "test",
    prefix: str = "Observed",
    dry_run: bool = False,
    data_name: bool = False,
    **config: Any,
) -> Any:
    """A duck-typed run context for calling a phase's own methods without a pipeline run.

    Every phase directory resolves to ``phase_root``. The configuration carries only the
    attributes given here, so a phase that reads anything else fails loudly instead of silently
    picking up a project default.
    """

    settings = {
        "register_prefix": prefix,
        "data_prefix": prefix,
        "target_epsg": 32649,
        "project": SimpleNamespace(project_code="EX", name=prefix, license_code="Test"),
        **config,
    }
    context = SimpleNamespace(run_id=run_id, dry_run=dry_run, config=SimpleNamespace(**settings))
    if phase_root is not None:
        context.phase_dir = lambda _phase: phase_root
    if data_name:
        context.data_name = lambda description, *, ext, **_kwargs: f"{prefix}_{description}.{ext}"
    return context


def passing_report(phase: Phase, item: str = "Literal fixture", detail: str = "Known output."):
    report = new_report(phase.id, phase.name)
    report.add(item, detail, decision=Decision.PASS)
    return report


class LiteralPhase(Phase):
    """A build phase with known outputs and an accepting QA/QC report; subclasses define ``run``."""

    mode = "build"
    consumes_raw_archive = False

    def qaqc(self, ctx):
        return passing_report(self)


def use_literal_phases(monkeypatch, *phases: Phase) -> None:
    """Replace the registered phases sharing an id with ``phases``, leaving the rest in place."""

    import mining_pipeline.pipeline as pipeline_module

    original = pipeline_module.build_registry
    replacements = {phase.id: phase for phase in phases}
    monkeypatch.setattr(
        pipeline_module,
        "build_registry",
        lambda ids: [replacements.get(phase.id, phase) for phase in original(ids)],
    )
