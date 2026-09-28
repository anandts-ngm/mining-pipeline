"""Bind a verified drone imagery refresh for final packaging."""

from pathlib import Path

from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.engine.storage.results_preservation import drone_package_source
from mining_pipeline.phases.base import PhaseResult, RunContext


def preserved_drone_sources(
    ctx: RunContext,
    root: Path,
    phase_dirs: dict[str, Path],
    phase_artifacts: dict[str, tuple[RunOutputArtifact, ...]],
    result: PhaseResult,
) -> tuple[dict[Path, Path], str]:
    configured = ctx.config.phase99_drone_results_root
    if configured is None:
        return {}, ""
    if "05" not in phase_dirs:
        raise ValueError("preserved drone imagery requires a bound Phase 05 terrain run")
    source_id = ctx.source_phase_run_ids.get("05", ctx.run_id)
    source, artifacts, aliases, view = drone_package_source(
        configured, source_id, phase_dirs["05"], phase_artifacts["05"]
    )
    phase_dirs["05"], phase_artifacts["05"] = source, artifacts
    provenance = root / "09_Final_Report_Package" / "Preserved_Drone_View_v01.json"
    provenance.parent.mkdir(parents=True, exist_ok=True)
    provenance.write_text(view.model_dump_json(indent=2) + "\n", encoding="utf-8")
    result.add_output(provenance)
    return aliases, f"Drone imagery and terrain packaged from verified results view {view.view_id}."


def raw_inputs_by_phase(phase_ids: set[str]) -> dict[str, str]:
    """The registered raw-input numbers behind each producing phase, for metadata lineage.

    The guide asks each packaged file to link back to raw inputs No.1-78. Per-file lineage does
    not exist - a phase's products draw on its whole input set - so the honest statement is the
    producing phase's registered numbers, and campaign-acquired phases say so explicitly.
    """

    from functools import cache

    from mining_pipeline.engine.phase_registry import phase_spec

    lineage: dict[str, str] = {}

    @cache
    def numbers_for(phase_id: str) -> frozenset[int]:
        spec = phase_spec(phase_id)
        direct = set(spec.load_class().input_numbers)
        predecessors = (spec.required_predecessors | spec.optional_predecessors) & phase_ids
        for predecessor in predecessors:
            direct.update(numbers_for(predecessor))
        return frozenset(direct)

    for phase_id in sorted(phase_ids):
        if phase_id == "99":
            lineage[phase_id] = "derived package control from sealed phase products"
            continue
        try:
            numbers = sorted(numbers_for(phase_id))
        except (ValueError, RuntimeError, TypeError, ImportError):
            continue
        if numbers:
            lineage[phase_id] = "raw inputs " + ", ".join(str(number) for number in numbers)
    return lineage
