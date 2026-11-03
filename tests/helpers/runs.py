"""Stand-ins for run contexts and literal pipeline phases."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.phases.base import Phase, PhaseResult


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


#: Predecessor declarations (required, optional) for literal phases registered under ids the
#: registry no longer holds. No registered phase declares predecessors, so the lifecycle's
#: predecessor binding, resume and gate rules are exercised through phases registered with these.
LITERAL_PREDECESSORS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "01": (frozenset({"00"}), frozenset()),
    "03": (frozenset({"00", "01"}), frozenset({"02"})),
    "99": (frozenset(), frozenset({"01", "02", "03", "05", "06", "07", "09", "11"})),
}


class LiteralSuccessor(LiteralPhase):
    """Lists the sealed Phase 00 archive it is bound to, as a dependent phase would read it."""

    id = "01"
    name = "Literal successor"

    def run(self, ctx):
        archive = ctx.phase_dir("00")
        names = sorted(
            path.relative_to(archive).as_posix() for path in archive.rglob("*") if path.is_file()
        )
        output = ctx.phase_dir(self.id) / "archive_listing.csv"
        output.write_text("\n".join(["path", *names]) + "\n", encoding="utf-8")
        return PhaseResult(self.id, outputs=[output], facts={"listed": len(names)})


def register_literal_phases(monkeypatch, *phases: Phase) -> None:
    """Run ``phases`` in place of the registered phases sharing an id, registering the rest.

    A phase whose id the registry no longer holds is registered for the test with the
    predecessors ``LITERAL_PREDECESSORS`` declares for it. Its id must be one a run may record,
    which the execution policy covers.
    """

    import mining_pipeline.engine.phase_registry as registry
    import mining_pipeline.pipeline as pipeline_module
    from mining_pipeline.core.datasets.run_records import RECORDED_PHASE_IDS

    replacements = {phase.id: phase for phase in phases}
    specs = {spec.id: spec for spec in registry.PHASE_SPECS}
    for phase_id, phase in replacements.items():
        if phase_id not in specs:
            required, optional = LITERAL_PREDECESSORS[phase_id]
            specs[phase_id] = registry.PhaseSpec(
                phase_id,
                phase.name,
                phase.mode,
                "mining_pipeline.phases.base",
                "Phase",
                registry.PhaseImplementation.AUTOMATED,
                required_predecessors=required,
                optional_predecessors=optional,
            )
    ordered = tuple(sorted(specs.values(), key=lambda spec: RECORDED_PHASE_IDS.index(spec.id)))
    order = tuple(spec.id for spec in ordered)
    executable = tuple(spec.id for spec in ordered if spec.executable)
    for module in (registry, pipeline_module):
        monkeypatch.setattr(module, "PHASE_ORDER", order)
        monkeypatch.setattr(module, "EXECUTABLE_PHASES", executable)
    monkeypatch.setattr(registry, "PHASE_SPECS", ordered)
    monkeypatch.setattr(registry, "_SPECS_BY_ID", {spec.id: spec for spec in ordered})

    def build(phase_ids=None):
        wanted = set(executable if phase_ids is None else phase_ids)
        unknown = wanted - set(order)
        if unknown:
            raise ValueError(f"unknown phase id(s): {sorted(unknown)}")
        return [
            replacements[spec.id] if spec.id in replacements else spec.instantiate()
            for spec in ordered
            if spec.id in wanted
        ]

    monkeypatch.setattr(pipeline_module, "build_registry", build)
