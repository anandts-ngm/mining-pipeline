"""Seal verification stays proportional to what a run or export actually binds."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceOrigin,
    EvidenceRole,
)
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.execution_policy import ExecutionPolicyError
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceAuthorityResolver,
    register_pipeline_evidence,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import run_pipeline


class LiteralDeliverable(Phase):
    """Reads only the bound Phase 01 directory and writes one known table."""

    id = "99"
    name = "Literal downstream fixture"
    mode = "build"
    consumes_raw_archive = False

    def run(self, ctx):
        names = sorted(path.name for path in ctx.phase_dir("01").rglob("*.gpkg"))
        output = ctx.phase_dir(self.id) / "bound_inputs.csv"
        output.write_text("file\n" + "\n".join(names) + "\n", encoding="utf-8")
        return PhaseResult(self.id, outputs=[output])

    def qaqc(self, ctx):
        report = new_report(self.id, self.name)
        report.add("Literal fixture", "Independent known output.", decision=Decision.PASS)
        return report


def _use_literal_phases(monkeypatch, *phases: Phase) -> None:
    import mining_pipeline.pipeline as pipeline_module

    original = pipeline_module.build_registry
    replacements = {phase.id: phase for phase in phases}
    monkeypatch.setattr(
        pipeline_module,
        "build_registry",
        lambda ids: [replacements.get(phase.id, phase) for phase in original(ids)],
    )


def _count_seal_verifications(monkeypatch) -> Counter[tuple[str, str]]:
    """Count every request to verify a sealed phase, keyed by (run, phase)."""

    import mining_pipeline.engine.storage.run_storage as storage_module

    counts: Counter[tuple[str, str]] = Counter()
    original = storage_module.verify_sealed_artifacts

    def counting(layout, artifacts, *args, **kwargs):
        artifacts = tuple(artifacts)
        for phase_id in {Path(item.path).parts[1] for item in artifacts}:
            counts[(layout.run_id, phase_id)] += 1
        return original(layout, artifacts, *args, **kwargs)

    for name, module in tuple(sys.modules.items()):
        if (
            name.startswith("mining_pipeline")
            and getattr(module, "verify_sealed_artifacts", None) is original
        ):
            monkeypatch.setattr(module, "verify_sealed_artifacts", counting)
    return counts


def _boundary_artifact(manifest, phase_id: str = "01") -> str:
    phase = next(item for item in manifest.phases if item.phase_id == phase_id)
    return next(
        item.path
        for item in phase.output_artifacts
        if "LicenseBoundary" in item.path and item.path.endswith(".gpkg")
    )


def _register_boundary(config, manifest, phase_id: str = "01"):
    return register_pipeline_evidence(
        runs_root=config.runs_root,
        evidence_root=config.evidence_root,
        target_epsg=config.target_epsg,
        source_run_id=manifest.run_id,
        artifact_path=_boundary_artifact(manifest, phase_id),
        layer_name="license_boundary",
        evidence_role=EvidenceRole.ALTERATION_SUPPORT,
        origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
        registered_by="lifecycle-test",
        registration_reason="Synthetic support layer for evidence discovery tests.",
    )


def _resolver(config) -> EvidenceAuthorityResolver:
    return EvidenceAuthorityResolver(
        runs_root=config.runs_root,
        evidence_root=config.evidence_root,
        target_epsg=config.target_epsg,
    )


def test_bound_predecessor_verification_is_bounded_through_run_and_export(raw_archive, monkeypatch):
    from mining_pipeline.engine.publication.deliverables import export_run

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    assert not source.error
    _use_literal_phases(monkeypatch, LiteralDeliverable())
    counts = _count_seal_verifications(monkeypatch)

    dependent = run_pipeline(config, register, only=["99"], input_phase_runs={"01": source.run_id})

    assert not dependent.error, dependent.error
    # The unbound sibling is never hashed. The bound phase is checked when it is bound and
    # again before and after the dependent phase executes, which is what detects drift.
    assert counts[(source.run_id, "00")] == 0
    assert counts[(source.run_id, "01")] <= 3

    counts.clear()
    export_run(config, dependent.run_id, config.base_dir / "delivery")

    assert counts[(source.run_id, "00")] <= 3
    assert counts[(source.run_id, "01")] <= 3
    assert counts[(dependent.run_id, "99")] <= 3


def test_drift_in_an_unbound_sibling_phase_does_not_hide_evidence(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    evidence = _register_boundary(config, source)
    working_copy = config.runs_root / source.run_id / source.phases[0].sealed_files[0].path
    working_copy.write_bytes(working_copy.read_bytes() + b"drift in Phase 00 only")

    resolver = _resolver(config)

    assert resolver.discover_eligible(["03"]) == (evidence.manifest_id,)
    assert [item.manifest_id for item in resolver.resolve_selected((evidence.manifest_id,))] == [
        evidence.manifest_id
    ]


def test_skipped_catalogue_entries_are_reported_on_the_run(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    evidence = _register_boundary(config, source)
    artifact = config.runs_root / source.run_id / _boundary_artifact(source)
    artifact.write_bytes(artifact.read_bytes() + b"changed after registration")

    planned = run_pipeline(config, register, only=["03"], dry_run=True)

    assert planned.evidence_manifests == []
    assert any(
        evidence.manifest_id in warning and "skipped" in warning for warning in planned.warnings
    )


def test_policy_contract_errors_surface_as_storage_errors(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"])
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_policy"]["policy_sha256"] = "f" * 64
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RunStorageError, match="execution-policy binding"):
        load_run_manifest(RunLayout(config.runs_root, source.run_id))


def test_policy_error_in_one_catalogue_entry_does_not_abort_discovery(raw_archive, monkeypatch):
    import mining_pipeline.engine.storage.run_manifest as manifest_module

    config, register, _raw = raw_archive
    first = run_pipeline(config, register, only=["00", "01"])
    kept = _register_boundary(config, first)
    second = run_pipeline(config, register, only=["01"], input_phase_runs={"00": first.run_id})
    _register_boundary(config, second)
    original = manifest_module.validate_execution_policy_binding

    def superseded_for_second(binding, selected, *, dry_run):
        if list(selected) == ["01"]:
            raise ExecutionPolicyError("synthetic superseded execution policy")
        return original(binding, selected, dry_run=dry_run)

    monkeypatch.setattr(manifest_module, "validate_execution_policy_binding", superseded_for_second)

    assert _resolver(config).discover_eligible(["03"]) == (kept.manifest_id,)
