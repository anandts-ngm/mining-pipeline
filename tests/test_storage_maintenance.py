from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.engine.publication.results_view import (
    ResultsFile,
    ResultsPhase,
    ResultsViewManifest,
)
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceExecutionMode,
    EvidenceLifecycleState,
    EvidenceManifest,
    EvidenceOrigin,
    EvidenceRecord,
    EvidenceRole,
    EvidenceSourceKind,
)
from mining_pipeline.engine.storage.run_storage import CURRENT_VIEW_FILENAME, ProjectExecutionLock
from mining_pipeline.engine.storage.storage_maintenance import (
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


def _results(results: Path, run_id: str) -> None:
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


def _imagery_refresh(tmp_path: Path, *, archive_location: str):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.engine.publication.results_imagery import install_refresh, prepare_refresh
    from mining_pipeline.products import qgis_project

    runs, current, results = _storage(tmp_path)
    terrain = _manifest(runs, "terrain")
    _manifest(runs, "unrelated")
    phase = terrain / "phases/05"

    def image(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            count=4,
            width=8,
            height=8,
            dtype="uint8",
            crs="EPSG:32649",
            transform=from_origin(685000, 5453000, 1, 1),
            photometric="RGB",
            alpha="YES",
        ) as raster:
            raster.write(np.full((4, 8, 8), 255, dtype="uint8"))
        return path

    ortho = image(phase / "data/Test_Drone_Orthomosaic_EPSG32649_v01.tif")
    image(phase / "data/DTM.tif")
    qgis_project.write_layered_qgz(
        phase / "projects/Test_Drone_3D_Field_Project.qgz",
        epsg=32649,
        title="Original terrain and imagery",
        layers=[
            qgis_project.QgzLayer("Drone DTM", "../data/DTM.tif", "Raster", provider="gdal"),
            qgis_project.QgzLayer(
                "Orthomosaic", "../data/" + ortho.name, "Raster", provider="gdal"
            ),
        ],
        terrain_layer_name="Drone DTM",
    )
    source_files = tuple(sorted(path for path in phase.rglob("*") if path.is_file()))
    manifest_path = terrain / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    manifest["selected_phases"] = ["05"]
    manifest["phases"][0].update(
        phase_id="05",
        sealed_files=[
            {
                "path": path.relative_to(terrain).as_posix(),
                "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
            }
            for path in source_files
        ],
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    latest = results / "latest"
    shutil.copytree(phase, latest / "05_drone_lidar")
    delivered = tuple(
        ResultsFile(
            phase_id="05",
            origin="pipeline-output",
            source_run_id="terrain",
            path="05_drone_lidar/" + path.relative_to(phase).as_posix(),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            source_path="terrain/" + path.relative_to(terrain).as_posix(),
            source_sha256=sha256_file(path),
            source_size_bytes=path.stat().st_size,
        )
        for path in source_files
    )
    original = ResultsViewManifest.create(
        project_name="Test",
        source_run_id="terrain",
        source_run_manifest_sha256=sha256_file(manifest_path),
        source_finished_at=datetime(2026, 8, 21, tzinfo=UTC),
        phases=(
            ResultsPhase(
                phase_id="05",
                source_run_id="terrain",
                execution_mode=ExecutionMode.AUTOMATED,
                gate_status="go",
                gate_provisional=False,
                human_review_or_qaqc_pending=False,
                output_count=len(delivered),
            ),
        ),
        files=delivered,
    )
    (latest / "run-summary.json").write_text(original.model_dump_json(), encoding="utf8")
    if archive_location == "external":
        archive = tmp_path / "refresh"
    elif archive_location == "nested":
        archive = _manifest(runs, "archive-owner") / "refresh"
    elif archive_location == "staging":
        archive = _manifest(runs, "archive-owner") / "staging/refresh"
    else:
        archive = runs / "refresh"
    stage = prepare_refresh(
        latest, archive, {"L": image(tmp_path / "preview.tif")}, target_epsg=32649
    )
    install_refresh(latest, stage)
    return runs, current, results, archive


@pytest.mark.parametrize("archive_location", ["inside", "external", "nested"])
def test_valid_producer_imagery_refresh_preserves_exact_sources_and_allows_gc_plan(
    tmp_path,
    archive_location,
):
    from mining_pipeline.engine.storage.results_preservation import drone_view

    runs, current, results, archive = _imagery_refresh(tmp_path, archive_location=archive_location)
    manifest, refreshed_records = drone_view(results / "latest", "terrain")
    assert manifest.format_version == "1.4.0"
    assert any(record.origin == "imagery-refresh" for record in refreshed_records)
    before = {path: sha256_file(path) for path in tmp_path.rglob("*") if path.is_file()}

    audit = audit_storage(runs, current, results)

    assert audit.protection_complete, audit.warnings
    expected = {"terrain"}
    if archive_location == "nested":
        expected.add("archive-owner")
    assert set(audit.protected_run_ids) == expected
    plan = plan_storage_gc(audit)
    assert tuple(target.target_id for target in plan.targets) == ("run:unrelated",)
    if archive_location == "nested":
        owner = archive.parent
        referenced = {item.path for item in audit.protected_artifacts if item.run_id == owner.name}
        assert referenced == {
            (archive / "new_files" / record.path).relative_to(owner).as_posix()
            for record in refreshed_records
            if record.origin == "imagery-refresh"
        }
    assert {path: sha256_file(path) for path in before} == before


def test_refresh_archive_in_staging_is_not_a_gc_target(tmp_path):
    runs, current, results, archive = _imagery_refresh(tmp_path, archive_location="staging")
    unrelated_staging = runs / "unrelated/staging/leftover.bin"
    unrelated_staging.write_bytes(b"unreferenced staging")
    before = {path: sha256_file(path) for path in archive.rglob("*") if path.is_file()}

    audit = audit_storage(runs, current, results)
    assert audit.protection_complete, audit.warnings
    assert "archive-owner" in audit.protected_run_ids
    assert any(
        item.run_id == "archive-owner" and item.path.startswith("staging/refresh/new_files/")
        for item in audit.protected_artifacts
    )
    plan = plan_storage_gc(audit, include_orphan_runs=False)

    assert {target.target_id for target in plan.targets} == {"staging:unrelated"}
    assert {path: sha256_file(path) for path in before} == before


def test_apply_rechecks_new_refresh_reference_inside_staging(tmp_path):
    runs, current, results, archive = _imagery_refresh(tmp_path, archive_location="staging")
    latest = results / "latest"
    refreshed = tmp_path / "refreshed-view"
    latest.rename(refreshed)
    shutil.copytree(archive / "previous_results", latest)
    plan = plan_storage_gc(audit_storage(runs, current, results), include_orphan_runs=False)
    assert {target.target_id for target in plan.targets} == {"staging:archive-owner"}
    before = {path: sha256_file(path) for path in archive.rglob("*") if path.is_file()}
    latest.rename(tmp_path / "original-view")
    refreshed.rename(latest)

    with pytest.raises(StorageMaintenanceError, match="now referenced"):
        apply_storage_gc(plan, target_ids={"staging:archive-owner"}, apply=True)

    assert archive.is_dir()
    assert {path: sha256_file(path) for path in before} == before


def _staging_results_reference(results, run, *, source_path):
    source = run / source_path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"referenced observation")
    _results(results, run.name)
    _bind_results_source(results, run, source_path=source_path)
    return source


def _bind_results_source(results, run, *, source_path):
    source = run / source_path
    summary = results / "latest/run-summary.json"
    manifest = ResultsViewManifest.model_validate_json(summary.read_text(encoding="utf8"))
    record = manifest.files[0].model_copy(
        update={
            "source_path": run.name + "/" + source_path,
            "source_sha256": sha256_file(source),
            "source_size_bytes": source.stat().st_size,
        }
    )
    values = manifest.model_dump(mode="python", exclude={"view_id"})
    values["files"] = (record,)
    summary.write_text(ResultsViewManifest.create(**values).model_dump_json(), encoding="utf8")


@pytest.mark.parametrize("source_path", ["staging/observed.bin", "StAgInG/subdir/observed.bin"])
def test_existing_results_reference_protects_staging_with_windows_component_semantics(
    tmp_path,
    source_path,
):
    runs, current, results = _storage(tmp_path)
    retained = _manifest(runs, "retained")
    source = _staging_results_reference(results, retained, source_path=source_path)
    audit = audit_storage(runs, current, results)
    assert audit.protection_complete, audit.warnings
    assert any(item.path == source_path for item in audit.protected_artifacts)

    plan = plan_storage_gc(audit)

    assert plan.targets == ()
    assert source.read_bytes() == b"referenced observation"


def test_apply_rechecks_new_existing_results_reference_inside_staging(tmp_path):
    runs, current, results = _storage(tmp_path)
    retained = _manifest(runs, "retained")
    source = retained / "staging/observed.bin"
    source.write_bytes(b"referenced observation")
    _results(results, retained.name)
    plan = plan_storage_gc(audit_storage(runs, current, results))
    assert {target.target_id for target in plan.targets} == {"staging:retained"}
    _bind_results_source(results, retained, source_path="StAgInG/observed.bin")
    audit = audit_storage(runs, current, results)
    assert audit.protection_complete, audit.warnings
    assert any(item.path == "StAgInG/observed.bin" for item in audit.protected_artifacts)
    assert (retained / "staging").resolve().is_relative_to(tmp_path.resolve())

    with pytest.raises(StorageMaintenanceError, match="now referenced"):
        apply_storage_gc(plan, target_ids={"staging:retained"}, apply=True)

    assert source.read_bytes() == b"referenced observation"


def test_reference_to_staging_sibling_does_not_prevent_unrelated_cleanup(tmp_path):
    runs, current, results = _storage(tmp_path)
    retained = _manifest(runs, "retained")
    source = _staging_results_reference(
        results, retained, source_path="staging-backup/observed.bin"
    )
    leftover = retained / "staging/leftover.bin"
    leftover.write_bytes(b"unreferenced staging")
    plan = plan_storage_gc(audit_storage(runs, current, results))
    assert {target.target_id for target in plan.targets} == {"staging:retained"}
    assert (retained / "staging").resolve().is_relative_to(tmp_path.resolve())

    result = apply_storage_gc(plan, target_ids={"staging:retained"}, apply=True)

    assert result.deleted_target_ids == ("staging:retained",)
    assert not leftover.exists()
    assert source.read_bytes() == b"referenced observation"


def test_external_archive_basename_does_not_protect_an_unrelated_owned_run(tmp_path):
    runs, current, results, _archive = _imagery_refresh(tmp_path, archive_location="external")
    _manifest(runs, "refresh")

    audit = audit_storage(runs, current, results)

    assert audit.protection_complete, audit.warnings
    assert audit.protected_run_ids == ("terrain",)
    assert {target.target_id for target in plan_storage_gc(audit).targets} == {
        "run:refresh",
        "run:unrelated",
    }


def _rewrite_refreshed_inventory(results, archive, content):
    inventory = Path("05_drone_lidar/reports/Drone_Preview_Refresh.json")
    for root in [results / "latest", archive / "new_files"]:
        (root / inventory).write_text(content, encoding="utf8")
    summary = results / "latest/run-summary.json"
    manifest = ResultsViewManifest.model_validate_json(summary.read_text(encoding="utf8"))
    source = archive / "new_files" / inventory
    records = tuple(
        record.model_copy(
            update={
                "sha256": sha256_file(source),
                "source_sha256": sha256_file(source),
                "size_bytes": source.stat().st_size,
                "source_size_bytes": source.stat().st_size,
            }
        )
        if record.path == inventory.as_posix()
        else record
        for record in manifest.files
    )
    values = manifest.model_dump(mode="python", exclude={"view_id"})
    values["files"] = records
    summary.write_text(ResultsViewManifest.create(**values).model_dump_json(), encoding="utf8")


@pytest.mark.parametrize(
    "corruption",
    [
        "source_bytes",
        "delivered_bytes",
        "source_prefix",
        "path_traversal",
        "absolute_source",
        "missing_inventory",
        "origin",
        "missing_archive",
        "relative_archive",
        "different_archive",
        "previous_view",
        "duplicate_metadata",
    ],
)
def test_invalid_imagery_refresh_bindings_fail_closed_without_deletion(tmp_path, corruption):
    runs, current, results, archive = _imagery_refresh(tmp_path, archive_location="external")
    summary = results / "latest/run-summary.json"
    manifest = ResultsViewManifest.model_validate_json(summary.read_text(encoding="utf8"))
    refreshed = next(
        record
        for record in manifest.files
        if record.origin == "imagery-refresh" and record.path.endswith(".tif")
    )
    inventory_file = results / "latest/05_drone_lidar/reports/Drone_Preview_Refresh.json"
    if corruption in {"source_bytes", "delivered_bytes"}:
        target = (
            archive / "new_files" if corruption == "source_bytes" else results / "latest"
        ) / refreshed.path
        replacement = bytearray(target.read_bytes())
        replacement[-1] ^= 1
        target.write_bytes(replacement)
    elif corruption == "missing_inventory":
        assert inventory_file.is_relative_to(tmp_path)
        inventory_file.unlink()
    elif corruption in {"source_prefix", "path_traversal", "absolute_source", "origin"}:
        payload = json.loads(summary.read_text(encoding="utf8"))
        record = next(record for record in payload["files"] if record["path"] == refreshed.path)
        if corruption == "source_prefix":
            record["source_path"] = "unrelated/new_files/" + record["path"]
            values = manifest.model_dump(mode="python", exclude={"view_id"})
            values["files"] = tuple(
                ResultsFile.model_validate(record) for record in payload["files"]
            )
            payload = ResultsViewManifest.create(**values).model_dump(mode="json")
        elif corruption == "path_traversal":
            record["source_path"] = "refresh/../unrelated/" + record["path"]
        elif corruption == "absolute_source":
            record["source_path"] = str(tmp_path / record["path"])
        else:
            record["origin"] = "pipeline-output"
        summary.write_text(json.dumps(payload), encoding="utf8")
    else:
        inventory = json.loads(inventory_file.read_text(encoding="utf8"))
        if corruption == "missing_archive":
            inventory["archive_root"] = str(tmp_path / "missing")
        elif corruption == "relative_archive":
            inventory["archive_root"] = "refresh"
        elif corruption == "different_archive":
            inventory["archive_root"] = str(_manifest(runs, "refresh"))
        elif corruption == "previous_view":
            inventory["previous_view_id"] = "a" * 64
        content = json.dumps(inventory)
        if corruption == "duplicate_metadata":
            content = content[:-1] + ',"archive_root":' + json.dumps(str(archive)) + "}"
        _rewrite_refreshed_inventory(results, archive, content)
    retained = {path: sha256_file(path) for path in runs.rglob("*") if path.is_file()}

    audit = audit_storage(runs, current, results)

    assert not audit.protection_complete
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)
    assert {path: sha256_file(path) for path in retained} == retained
    assert (runs / "terrain").is_dir() and (runs / "unrelated").is_dir()


def test_refresh_cannot_be_rebound_to_another_terrain_producer(tmp_path):
    runs, current, results, archive = _imagery_refresh(tmp_path, archive_location="external")
    summary = results / "latest/run-summary.json"
    manifest = ResultsViewManifest.model_validate_json(summary.read_text(encoding="utf8"))
    values = manifest.model_dump(mode="python", exclude={"view_id"})
    values["source_run_manifest_sha256"] = sha256_file(runs / "unrelated/run_manifest.json")
    summary.write_text(ResultsViewManifest.create(**values).model_dump_json(), encoding="utf8")

    audit = audit_storage(runs, current, results)

    assert not audit.protection_complete
    assert any("source manifest identity" in issue for issue in audit.warnings)
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)
    assert archive.is_dir()


@pytest.mark.parametrize("junction_kind", ["archive", "ancestor"])
def test_refresh_archive_reparse_blocks_gc_without_following_the_target(tmp_path, junction_kind):
    import subprocess

    if not hasattr(os.path, "isjunction"):
        pytest.skip("Windows junction challenge")
    runs, current, results, archive = _imagery_refresh(tmp_path, archive_location="external")
    junction = tmp_path / "archive-junction"
    target = archive if junction_kind == "archive" else archive.parent
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junction), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    try:
        inventory = results / "latest/05_drone_lidar/reports/Drone_Preview_Refresh.json"
        data = json.loads(inventory.read_text(encoding="utf8"))
        data["archive_root"] = str(
            junction if junction_kind == "archive" else junction / archive.name
        )
        _rewrite_refreshed_inventory(results, archive, json.dumps(data))

        audit = audit_storage(runs, current, results)

        assert not audit.protection_complete
        assert any("archive root is unsafe" in issue for issue in audit.warnings)
        with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
            plan_storage_gc(audit)
        assert archive.is_dir()
    finally:
        assert junction.is_relative_to(tmp_path) and junction.is_junction()
        junction.rmdir()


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


def test_unowned_directory_is_not_a_cleanup_target(tmp_path: Path) -> None:
    runs, current, results = _storage(tmp_path)
    invalid = runs / "invalid-run"
    (invalid / "logs").mkdir(parents=True)
    (invalid / "logs" / "run.log").write_bytes(b"")

    audit = audit_storage(runs, current, results)
    plan = plan_storage_gc(audit)

    assert audit.protection_complete
    assert any("no recognized owned manifest" in warning for warning in audit.warnings)
    assert plan.targets == ()
    with pytest.raises(StorageMaintenanceError, match="exact subset"):
        apply_storage_gc(plan, target_ids={"run:invalid-run"}, apply=True)
    assert invalid.exists()


def test_malformed_owned_manifest_blocks_cleanup_of_possible_dependencies(tmp_path):
    runs, current, results = _storage(tmp_path)
    _manifest(runs, "source")
    consumer = _manifest(runs, "consumer", source=("source", "00"))
    (consumer / "run_manifest.json").write_text("{broken", encoding="utf8")
    audit = audit_storage(runs, current, results)
    assert not audit.protection_complete
    with pytest.raises(StorageMaintenanceError, match="references are incomplete"):
        plan_storage_gc(audit)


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
