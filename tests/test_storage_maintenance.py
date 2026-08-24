from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.evidence_manifest import (
    EvidenceExecutionMode,
    EvidenceLifecycleState,
    EvidenceManifest,
    EvidenceOrigin,
    EvidenceRecord,
    EvidenceRole,
    EvidenceSourceKind,
)
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.core.results_view import ResultsFile, ResultsPhase, ResultsViewManifest
from mining_pipeline.core.run_artifacts import sha256_file
from mining_pipeline.core.run_storage import CURRENT_VIEW_FILENAME, ProjectExecutionLock
from mining_pipeline.core.storage_maintenance import (
    StorageMaintenanceError,
    apply_storage_gc,
    audit_storage,
    plan_storage_gc,
)


def _manifest(
    runs: Path,
    run_id: str,
    *,
    source: tuple[str, str] | None = None,
    error: str = "",
    finished: bool = True,
) -> Path:
    run = runs / run_id
    (run / "phases" / "00").mkdir(parents=True)
    (run / "staging").mkdir()
    artifact = run / "phases" / "00" / "inventory.json"
    artifact.write_text(f'{{"run":"{run_id}"}}', encoding="utf-8")
    source_phases = []
    if source is not None:
        source_manifest = runs / source[0] / "run_manifest.json"
        source_data = json.loads(source_manifest.read_text(encoding="utf-8"))
        source_phase = next(item for item in source_data["phases"] if item["phase_id"] == source[1])
        source_phases.append(
            {
                "source_run_id": source[0],
                "phase_id": source[1],
                "source_manifest_sha256": sha256_file(source_manifest),
                "source_phase_sha256": hashlib.sha256(
                    json.dumps(
                        source_phase,
                        separators=(",", ":"),
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest(),
            }
        )
    data = {
        "manifest_format_version": "2.1.0",
        "run_layout_version": "run-isolated-v1",
        "run_id": run_id,
        "started_at": "2026-08-21T00:00:00+00:00",
        "finished_at": "2026-08-21T00:00:00+00:00" if finished else "",
        "dry_run": False,
        "error": error,
        "selected_phases": ["00"],
        "source_phases": source_phases,
        "phases": [
            {
                "phase_id": "00",
                "status": "error" if error else "ok",
                "error": error,
                "sealed_files": [
                    {
                        "path": "phases/00/inventory.json",
                        "sha256": "a" * 64,
                        "size_bytes": artifact.stat().st_size,
                    }
                ],
            }
        ],
    }
    path = run / "run_manifest.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return run


def _current(current: Path, run_id: str) -> None:
    current.mkdir()
    (current / "00_inventory").mkdir()
    (current / "00_inventory" / "inventory.json").write_text("current", encoding="utf-8")
    run_manifest = json.loads(
        (current.parent / "runs" / run_id / "run_manifest.json").read_text(encoding="utf-8")
    )
    sealed = run_manifest["phases"][0]["sealed_files"]
    inventory_sha256 = hashlib.sha256(
        json.dumps(sealed, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()
    (current / CURRENT_VIEW_FILENAME).write_text(
        json.dumps(
            {
                "format_version": "1.0.0",
                "phases": {
                    "00": {
                        "run_id": run_id,
                        "artifact_inventory_sha256": inventory_sha256,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def _results(results: Path, run_id: str, *, review_run_id: str | None = None) -> None:
    latest = results / "latest"
    latest.mkdir(parents=True)
    (latest / "delivered.bin").write_bytes(b"result")
    source = results.parent / "runs" / run_id / "phases" / "00" / "inventory.json"
    delivered = latest / "delivered.bin"
    record = ResultsFile(
        phase_id="00",
        origin="pipeline-output",
        source_run_id=run_id,
        path="delivered.bin",
        sha256=sha256_file(delivered),
        size_bytes=delivered.stat().st_size,
        source_path=f"{run_id}/phases/00/inventory.json",
        source_sha256=sha256_file(source),
        source_size_bytes=source.stat().st_size,
    )
    records = [record]
    review_package_ids: tuple[str, ...] = ()
    if review_run_id is not None:
        review_source = results.parent / "runs" / review_run_id / "phases" / "00" / "inventory.json"
        review_delivered = latest / "ai-review.json"
        review_delivered.write_bytes(review_source.read_bytes())
        records.append(
            ResultsFile(
                phase_id="00",
                origin="review-package",
                source_run_id=review_run_id,
                path="ai-review.json",
                sha256=sha256_file(review_delivered),
                size_bytes=review_delivered.stat().st_size,
                source_path=f"{review_run_id}/phases/00/inventory.json",
                source_sha256=sha256_file(review_source),
                source_size_bytes=review_source.stat().st_size,
            )
        )
        review_package_ids = ("c" * 64,)
    phase = ResultsPhase(
        phase_id="00",
        source_run_id=run_id,
        execution_mode=ExecutionMode.AUTOMATED,
        gate_status="go",
        gate_provisional=False,
        human_review_or_qaqc_pending=False,
        output_count=len(records),
    )
    manifest = ResultsViewManifest.create(
        project_name="test",
        source_run_id=run_id,
        source_run_manifest_sha256=sha256_file(
            results.parent / "runs" / run_id / "run_manifest.json"
        ),
        source_finished_at=datetime(2026, 8, 21, tzinfo=UTC),
        phases=(phase,),
        files=tuple(sorted(records, key=lambda item: item.path)),
        review_package_ids=review_package_ids,
    )
    (latest / "run-summary.json").write_text(
        manifest.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )


def _storage(tmp_path: Path) -> tuple[Path, Path, Path]:
    runs = tmp_path / "runs"
    current = tmp_path / "current"
    results = tmp_path / "results"
    runs.mkdir()
    return runs, current, results


def _evidence(evidence_root: Path, run_id: str) -> Path:
    record = EvidenceRecord(
        evidence_id=f"evidence-{run_id}",
        source_kind=EvidenceSourceKind.PIPELINE_RUN,
        source_run_id=run_id,
        source_authority_path="run_manifest.json",
        source_authority_sha256="a" * 64,
        artifact_path="phases/00/inventory.json",
        artifact_sha256="b" * 64,
        artifact_size_bytes=1,
        layer_name="geology",
        target_layer_name="geology_units_200k_polygon",
        evidence_role=EvidenceRole.GEOLOGY,
        origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
        lifecycle_state=EvidenceLifecycleState.SEALED_SUPPORT_EVIDENCE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
    )
    manifest = EvidenceManifest.create(records=(record,))
    package = evidence_root / manifest.manifest_id
    package.mkdir(parents=True)
    path = package / "evidence_manifest.json"
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def test_audit_reports_usage_references_orphans_and_staging(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    upstream = _manifest(runs, "upstream")
    retained = _manifest(runs, "retained", source=("upstream", "00"))
    orphan = _manifest(runs, "orphan")
    partial = _manifest(runs, "partial", error="failed")
    (retained / "staging" / "leftover.bin").write_bytes(b"staged")
    (partial / "staging" / "partial.bin").write_bytes(b"recoverable")
    _current(current, "retained")
    _results(results, "retained")

    audit = audit_storage(runs, current, results)

    assert audit.protection_complete
    assert audit.protected_run_ids == ("retained", "upstream")
    assert {entry.run_id for entry in audit.orphan_runs} == {"orphan", "partial"}
    assert {entry.run_id for entry in audit.incomplete_staging} == {"partial", "retained"}
    assert audit.runs_usage.size_bytes > 0
    assert audit.current_usage.size_bytes > 0
    assert audit.results_usage.size_bytes > 0
    assert any(
        item.run_id == "upstream" and item.path == "phases/00" for item in audit.protected_artifacts
    )
    assert any(
        item.run_id == "retained" and item.path == "phases/00/inventory.json"
        for item in audit.protected_artifacts
    )
    assert upstream.is_dir() and orphan.is_dir()


def test_results_view_protects_ai_review_artifact_under_exact_ai_run(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    pipeline_run = "pipeline-run"
    ai_run = "ai-run"
    _manifest(runs, pipeline_run)
    _manifest(runs, ai_run)
    _results(results, pipeline_run, review_run_id=ai_run)

    audit = audit_storage(runs, current, results)
    plan = plan_storage_gc(audit)

    assert audit.protection_complete
    assert audit.protected_run_ids == (ai_run, pipeline_run)
    assert any(
        item.run_id == ai_run and item.path == "phases/00/inventory.json"
        for item in audit.protected_artifacts
    )
    assert not plan.targets


def test_audit_recognizes_engine_metadata_at_runs_root(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    for name in (
        ".input-hash-cache.sqlite3",
        ".input-hash-cache.sqlite3-shm",
        ".input-hash-cache.sqlite3-wal",
    ):
        (runs / name).write_bytes(b"engine metadata")

    audit = audit_storage(runs, current, results)

    assert audit.unmanaged_entries == ()


def test_evidence_authority_protects_source_runs_even_without_catalog(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    source = _manifest(runs, "evidence-source")
    orphan = _manifest(runs, "orphan")
    evidence_root = tmp_path / "evidence-authority"
    _evidence(evidence_root, "evidence-source")

    audit = audit_storage(runs, current, results, evidence_root)
    plan = plan_storage_gc(audit)

    assert audit.protection_complete
    assert audit.protected_run_ids == ("evidence-source",)
    assert {item.target_id for item in plan.targets} == {"run:orphan"}
    assert any(
        item.run_id == "evidence-source" and item.path == "run_manifest.json"
        for item in audit.protected_artifacts
    )
    assert source.is_dir() and orphan.is_dir()


def test_corrupt_evidence_manifest_blocks_cleanup_planning(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    _manifest(runs, "candidate")
    evidence_root = tmp_path / "evidence-authority"
    path = _evidence(evidence_root, "candidate")
    path.write_text("{not-json", encoding="utf-8")

    audit = audit_storage(runs, current, results, evidence_root)

    assert not audit.protection_complete
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)


def test_current_view_artifact_identity_mismatch_blocks_cleanup(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    _manifest(runs, "retained")
    _current(current, "retained")
    path = current / CURRENT_VIEW_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    data["phases"]["00"]["artifact_inventory_sha256"] = "f" * 64
    path.write_text(json.dumps(data), encoding="utf-8")

    audit = audit_storage(runs, current, results)

    assert not audit.protection_complete
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)


def test_changed_source_manifest_invalidates_run_binding_for_cleanup(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    source = _manifest(runs, "source")
    _manifest(runs, "consumer", source=("source", "00"))
    manifest_path = source / "run_manifest.json"
    manifest_path.write_text(manifest_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    audit = audit_storage(runs, current, results)

    assert not audit.protection_complete
    assert any("source binding" in warning for warning in audit.warnings)
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)


def test_results_sealed_identity_mismatch_blocks_cleanup(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    _manifest(runs, "retained")
    _results(results, "retained")
    summary = results / "latest" / "run-summary.json"
    data = json.loads(summary.read_text(encoding="utf-8"))
    data["source_run_id"] = "different-valid-run"
    summary.write_text(json.dumps(data), encoding="utf-8")

    audit = audit_storage(runs, current, results)

    assert not audit.protection_complete
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)


def test_plan_and_default_apply_are_non_mutating(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    retained = _manifest(runs, "retained")
    orphan = _manifest(runs, "orphan")
    (retained / "staging" / "leftover.bin").write_bytes(b"staged")
    _current(current, "retained")
    _results(results, "retained")

    plan = plan_storage_gc(audit_storage(runs, current, results))

    assert {target.target_id for target in plan.targets} == {
        "run:orphan",
        "staging:retained",
    }
    preview = apply_storage_gc(plan, target_ids={"run:orphan"})
    assert not preview.apply_requested
    assert preview.deleted_target_ids == ()
    assert preview.planned_reclaim_bytes > 0
    assert orphan.is_dir()
    assert (retained / "staging" / "leftover.bin").is_file()


def test_apply_removes_only_explicit_validated_target(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    _manifest(runs, "retained")
    selected = _manifest(runs, "selected")
    preserved = _manifest(runs, "preserved")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "source.bin").write_bytes(b"raw")
    _current(current, "retained")
    _results(results, "retained")
    plan = plan_storage_gc(audit_storage(runs, current, results))

    result = apply_storage_gc(plan, target_ids={"run:selected"}, apply=True)

    assert result.deleted_target_ids == ("run:selected",)
    assert result.reclaimed_bytes > 0
    assert not selected.exists()
    assert preserved.is_dir()
    assert current.is_dir() and results.is_dir()
    assert (raw / "source.bin").read_bytes() == b"raw"


def test_apply_fails_if_target_becomes_referenced(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    candidate = _manifest(runs, "candidate")
    plan = plan_storage_gc(audit_storage(runs, current, results))
    _current(current, "candidate")

    with pytest.raises(StorageMaintenanceError, match="now referenced"):
        apply_storage_gc(plan, target_ids={"run:candidate"}, apply=True)

    assert candidate.is_dir()


def test_apply_fails_if_target_changes_after_planning(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    candidate = _manifest(runs, "candidate")
    plan = plan_storage_gc(audit_storage(runs, current, results))
    (candidate / "new.bin").write_bytes(b"changed")

    with pytest.raises(StorageMaintenanceError, match="changed after planning"):
        apply_storage_gc(plan, target_ids={"run:candidate"}, apply=True)

    assert candidate.is_dir()


def test_recoverable_staging_requires_explicit_plan_option(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    failed = _manifest(runs, "failed", error="failed")
    (failed / "staging" / "work.bin").write_bytes(b"recoverable")
    audit = audit_storage(runs, current, results)

    without_runs = plan_storage_gc(audit, include_orphan_runs=False)
    opted_in = plan_storage_gc(
        audit,
        include_orphan_runs=False,
        include_recoverable_staging=True,
    )

    assert without_runs.targets == ()
    assert tuple(target.target_id for target in opted_in.targets) == ("staging:failed",)
    assert (failed / "staging" / "work.bin").is_file()


def test_unreferenced_invalid_run_is_an_explicit_cleanup_target(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    invalid = runs / "invalid-run"
    (invalid / "logs").mkdir(parents=True)
    (invalid / "logs" / "run.log").write_bytes(b"")

    audit = audit_storage(runs, current, results)
    plan = plan_storage_gc(audit)

    assert audit.protection_complete
    assert any("no recognized owned manifest" in warning for warning in audit.warnings)
    assert {target.target_id for target in plan.targets} == {"run:invalid-run"}
    result = apply_storage_gc(plan, target_ids={"run:invalid-run"}, apply=True)
    assert result.deleted_target_ids == ("run:invalid-run",)
    assert not invalid.exists()


def test_malformed_protection_record_blocks_cleanup_planning(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    _manifest(runs, "candidate")
    current.mkdir()
    (current / CURRENT_VIEW_FILENAME).write_text("{not-json", encoding="utf-8")

    audit = audit_storage(runs, current, results)

    assert not audit.protection_complete
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)


def test_apply_refuses_to_race_an_active_pipeline(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    candidate = _manifest(runs, "candidate")
    plan = plan_storage_gc(audit_storage(runs, current, results))

    with (
        ProjectExecutionLock(runs, "active-run"),
        pytest.raises(StorageMaintenanceError, match="execution lock is active"),
    ):
        apply_storage_gc(plan, target_ids={"run:candidate"}, apply=True)

    assert candidate.is_dir()


def test_overlapping_roots_are_never_a_cleanup_scope(tmp_path: Path) -> None:
    runs = tmp_path / "storage"
    runs.mkdir()

    with pytest.raises(StorageMaintenanceError, match="roots overlap"):
        audit_storage(runs, runs / "current", tmp_path / "results")
