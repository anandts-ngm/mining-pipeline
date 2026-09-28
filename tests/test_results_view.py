"""Curated operator results assembled from exact sealed run outputs."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.core.spatial.vrt_mosaic import build_vrt_mosaic
from mining_pipeline.engine.publication.results_upload import upload_results_view
from mining_pipeline.engine.publication.results_view import (
    RESULTS_SUMMARY_NAME,
    ResultsViewError,
    ResultsViewManifest,
    _include_pipeline_result,
    materialize_results_view,
    select_results_run,
    verify_results_view,
)
from mining_pipeline.engine.storage.run_storage import RUN_LAYOUT_VERSION
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.qgis_project import read_qgz_layers


def test_phase99_operator_results_exclude_bulk_payload_and_archive() -> None:
    assert _include_pipeline_result(
        "99",
        "02_GIS_GPKG_QGIS_QField/Master_GeoPackage/Project_Final_Exploration_Master_v01.gpkg",
    )
    assert _include_pipeline_result(
        "99", "09_Final_Report_Package/Project_Final_Executive_Summary_v01.docx"
    )
    assert not _include_pipeline_result(
        "99", "04_Drone_LiDAR_Orthomosaic_PointCloud/Drone_Orthomosaic_v01.tif"
    )
    assert _include_pipeline_result(
        "99", "04_Drone_LiDAR_Orthomosaic_PointCloud/Project_Drone_DTM_EPSG32647_v01.tif"
    )
    assert not _include_pipeline_result(
        "99", "09_Final_Report_Package/Project_99_Final_Deliverables_v01.zip"
    )
    assert _include_pipeline_result("05", "04_Drone_LiDAR/Drone_Orthomosaic_v01.tif")


def test_results_view_curates_declared_outputs_and_is_idempotent(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(
        config,
        register,
        only=["00", "01"],
        dry_run=False,
    )
    run_dir = config.runs_root / run.run_id
    (run_dir / "unrelated-scratch.tmp").write_text("omit me", encoding="utf-8")
    results_base = config.base_dir / "operator-results"
    result = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=results_base,
        run_id=run.run_id,
        view_path="areas/buduunkhad",
    )

    assert result.created is True
    assert result.root == results_base.resolve() / "areas" / "buduunkhad"
    assert result.manifest.format_version == "1.3.0"
    assert [phase.phase_id for phase in result.manifest.phases] == ["00", "01"]
    assert {item.source_run_id for item in result.manifest.files} == {run.run_id}
    assert {path.name for path in result.root.iterdir()} == {
        "00_inventory",
        "01_master_gis",
        RESULTS_SUMMARY_NAME,
    }
    assert not any("Working" in part for path in result.root.rglob("*") for part in path.parts)
    assert not any(path.name == "unrelated-scratch.tmp" for path in result.root.rglob("*"))
    assert {
        path.parent.name
        for path in result.root.rglob("*")
        if path.is_file() and path.name != RESULTS_SUMMARY_NAME
    } <= {"data", "projects", "reports", "latest"}

    for qgz in result.root.rglob("*.qgz"):
        for layer in read_qgz_layers(qgz):
            datasource = Path(layer["datasource"].partition("|")[0])
            assert (qgz.parent / datasource).resolve(strict=True).is_file()

    (result.root / "desktop.ini").write_text("viewer sidecar", encoding="utf-8")
    repeated = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=results_base,
        run_id=run.run_id,
        view_path="areas/buduunkhad",
    )
    assert repeated.created is False
    assert repeated.manifest == result.manifest

    for legacy_version in ("1.1.0", "1.2.0"):
        legacy_identity = repeated.manifest.model_dump(
            mode="python",
            exclude={"view_id", "storage_path"},
        )
        legacy_identity["format_version"] = legacy_version
        legacy = ResultsViewManifest.create(**legacy_identity)
        legacy_data = legacy.model_dump(mode="json")
        for item in legacy_data["files"]:
            item.pop("source_run_id")
        (result.root / RESULTS_SUMMARY_NAME).write_text(
            json.dumps(legacy_data, indent=2) + "\n",
            encoding="utf-8",
        )
        verified_legacy = verify_results_view(result.root)
        assert verified_legacy.view_id == legacy.view_id
        assert all(item.source_run_id is None for item in verified_legacy.files)


def test_results_upload_updates_when_windows_keeps_destination_root_open(
    raw_archive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    config, register, _raw = raw_archive
    external = tmp_path / "external"

    first_run = run_pipeline(config, register, only=["00"], dry_run=False)
    first = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=tmp_path / "results-first",
        run_id=first_run.run_id,
    )
    initial = upload_results_view(first.root, external)

    second_run = run_pipeline(config, register, only=["00"], dry_run=False)
    second = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=tmp_path / "results-second",
        run_id=second_run.run_id,
    )
    original_replace = os.replace

    def replace(source: Path, target: Path) -> None:
        if Path(source) == initial.destination:
            raise PermissionError("destination directory has an open Windows handle")
        original_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)
    updated = upload_results_view(second.root, external)

    assert updated.created
    assert updated.manifest == second.manifest
    assert verify_results_view(updated.destination) == second.manifest
    assert not list(external.glob(".b-*"))


def test_v3_results_curate_successful_prefix_but_legacy_failed_run_is_rejected(
    raw_archive,
    monkeypatch,
):
    from mining_pipeline.core.qaqc import Decision, new_report
    from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit

    config, register, _raw = raw_archive

    def failed_qaqc(self, ctx):  # noqa: ARG001
        report = new_report("01", "Data audit")
        report.add("Synthetic later-phase failure", "Must pass", decision=Decision.FAIL)
        return report

    monkeypatch.setattr(Phase01DataAudit, "qaqc", failed_qaqc)
    run = run_pipeline(config, register, only=["00", "01"], dry_run=False)

    assert run.manifest_format_version == "3.0.0"
    assert run.error
    result = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "partial-v3-results",
        run_id=run.run_id,
    )

    assert [phase.phase_id for phase in result.manifest.phases] == ["00"]
    assert {item.phase_id for item in result.manifest.files} == {"00"}
    assert {item.source_run_id for item in result.manifest.files} == {run.run_id}

    manifest_path = config.runs_root / run.run_id / "run_manifest.json"
    legacy = json.loads(manifest_path.read_text(encoding="utf-8"))
    legacy["manifest_format_version"] = "2.0.0"
    manifest_path.write_text(json.dumps(legacy, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(ResultsViewError, match="not a complete run-isolated execution"):
        materialize_results_view(
            project_name=config.project.name,
            raw_root=config.raw_root,
            output_root=config.output_root,
            runs_root=config.runs_root,
            results_root=config.base_dir / "partial-v2-results",
            run_id=run.run_id,
        )


def test_results_view_curates_and_uploads_phase06_to_phase08_outputs(tmp_path):
    run_id = "results-phases-06-08"
    runs_root = tmp_path / "runs"
    artifacts: dict[str, tuple[str, bytes]] = {
        "06": ("recon_observations.gpkg", b"phase 06 geospatial output"),
        "07": ("rock_sample_register.xlsx", b"phase 07 sampling output"),
        "08": ("orientation_decision.json", b'{"phase": "08"}\n'),
    }
    phases: list[dict[str, object]] = []
    for phase_id, (name, content) in artifacts.items():
        output = runs_root / run_id / "phases" / phase_id / "09_Handover_Package" / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)
        artifact = RunOutputArtifact(
            path=output.relative_to(runs_root / run_id).as_posix(),
            sha256=sha256_file(output),
            size_bytes=output.stat().st_size,
        )
        sealed = artifact.model_dump(mode="json")
        phases.append(
            {
                "phase_id": phase_id,
                "name": f"Phase {phase_id}",
                "mode": "build",
                "status": "ok",
                "outputs": [artifact.path],
                "output_artifacts": [sealed],
                "sealed_files": [sealed],
                "qaqc_passed": True,
                "qaqc_pending": False,
                "pending_human_review_or_qaqc_count": 0,
                "gate": {
                    "status": "go",
                    "reason": "test fixture",
                    "overridden": False,
                    "provisional": False,
                },
                "error": "",
            }
        )

    run_manifest = {
        "manifest_format_version": "2.0.0",
        "run_layout_version": RUN_LAYOUT_VERSION,
        "run_id": run_id,
        "started_at": datetime(2026, 8, 21, 9, 0, tzinfo=UTC).isoformat(),
        "finished_at": datetime(2026, 8, 21, 9, 1, tzinfo=UTC).isoformat(),
        "dry_run": False,
        "override": False,
        "selected_phases": ["06", "07", "08"],
        "stopped_at": "",
        "error": "",
        "warnings": [],
        "execution_identity": {},
        "phases": phases,
    }
    manifest_path = runs_root / run_id / "run_manifest.json"
    manifest_path.write_text(json.dumps(run_manifest, indent=2) + "\n", encoding="utf-8")

    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    result = materialize_results_view(
        project_name="Buduunkhad",
        raw_root=raw_root,
        output_root=tmp_path / "current",
        runs_root=runs_root,
        results_root=tmp_path / "operator-results",
        run_id=run_id,
    )

    assert [phase.phase_id for phase in result.manifest.phases] == ["06", "07", "08"]
    assert {record.path for record in result.manifest.files} == {
        "06_recon_pxrf/data/recon_observations.gpkg",
        "07_rock_chip_sampling/reports/rock_sample_register.xlsx",
        "08_orientation_geochem/reports/orientation_decision.json",
    }
    assert verify_results_view(result.root) == result.manifest

    uploaded = upload_results_view(result.root, tmp_path / "external-results")
    assert uploaded.created is True
    assert uploaded.manifest == result.manifest
    assert verify_results_view(uploaded.destination) == result.manifest


def test_results_view_recovers_legacy_sealed_vrt_and_rebases_it(tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    run_id = "results-portable-vrt"
    runs_root = tmp_path / "runs"
    phase_root = runs_root / run_id / "phases" / "05" / "03_Raster_Products"
    phase_root.mkdir(parents=True)
    mosaic = phase_root / "BUD_Drone_Orthomosaic_EPSG32647_v01.tif"
    with rasterio.open(
        mosaic,
        "w",
        driver="GTiff",
        width=8,
        height=8,
        count=1,
        dtype="uint8",
        crs="EPSG:32647",
        transform=from_origin(314000, 5096000, 0.1, 0.1),
    ) as target:
        target.write(np.arange(64, dtype="uint8").reshape(8, 8), 1)
    vrt = phase_root / "BUD_Drone_Orthomosaic_Portable_0p10m_EPSG32647_v01.vrt"
    assert build_vrt_mosaic((mosaic,), vrt) is not None

    artifacts = []
    for path in (mosaic, vrt):
        artifact = RunOutputArtifact(
            path=path.relative_to(runs_root / run_id).as_posix(),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
        )
        artifacts.append(artifact.model_dump(mode="json"))
    phase = {
        "phase_id": "05",
        "name": "Phase 05",
        "mode": "orchestrate",
        "status": "ok",
        "outputs": [item["path"] for item in artifacts],
        # Historical runs sealed VRT files without classifying them as output artifacts.
        "output_artifacts": [artifacts[0]],
        "sealed_files": artifacts,
        "qaqc_passed": True,
        "qaqc_pending": False,
        "pending_human_review_or_qaqc_count": 0,
        "gate": {
            "status": "go",
            "reason": "test fixture",
            "overridden": False,
            "provisional": False,
        },
        "error": "",
    }
    manifest = {
        "manifest_format_version": "2.0.0",
        "run_layout_version": RUN_LAYOUT_VERSION,
        "run_id": run_id,
        "started_at": datetime(2026, 8, 21, 9, 0, tzinfo=UTC).isoformat(),
        "finished_at": datetime(2026, 8, 21, 9, 1, tzinfo=UTC).isoformat(),
        "dry_run": False,
        "override": False,
        "selected_phases": ["05"],
        "stopped_at": "",
        "error": "",
        "warnings": [],
        "execution_identity": {},
        "phases": [phase],
    }
    (runs_root / run_id / "run_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    result = materialize_results_view(
        project_name="Buduunkhad",
        raw_root=raw_root,
        output_root=tmp_path / "current",
        runs_root=runs_root,
        results_root=tmp_path / "operator-results",
        run_id=run_id,
    )

    delivered_vrt = next(result.root.rglob("*.vrt"))
    delivered_tif = next(result.root.rglob("*.tif"))
    vrt_record = next(item for item in result.manifest.files if item.path.endswith(".vrt"))
    assert vrt_record.transformation == "vrt-rebase-v1"
    source_run = runs_root / run_id
    source_run.rename(tmp_path / "source-run-removed")

    with rasterio.open(delivered_vrt) as opened:
        assert opened.read(1).shape == (8, 8)
    assert delivered_tif.is_file()
    assert str(source_run) not in delivered_vrt.read_text(encoding="utf-8")
    assert verify_results_view(result.root) == result.manifest
    uploaded = upload_results_view(result.root, tmp_path / "external-results")
    uploaded_vrt = next(uploaded.destination.rglob("*.vrt"))
    with rasterio.open(uploaded_vrt) as opened:
        assert opened.read(1).shape == (8, 8)


def test_results_view_detects_mutation_of_existing_view(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)

    def materialize():
        return materialize_results_view(
            project_name=config.project.name,
            raw_root=config.raw_root,
            output_root=config.output_root,
            runs_root=config.runs_root,
            results_root=config.base_dir / "operator-results",
            run_id=run.run_id,
        )

    result = materialize()
    changed = next(
        result.root / record.path
        for record in result.manifest.files
        if record.transformation is None
    )
    changed.write_bytes(changed.read_bytes() + b"changed")

    with pytest.raises(ResultsViewError, match="curated result changed"):
        materialize()


def test_results_root_overlap_is_rejected_before_creation(raw_archive):
    config, _register, raw = raw_archive
    config.runs_root.mkdir(parents=True, exist_ok=True)
    unsafe = raw / "results"

    with pytest.raises(ResultsViewError, match="must not overlap"):
        materialize_results_view(
            project_name=config.project.name,
            raw_root=raw,
            output_root=config.output_root,
            runs_root=config.runs_root,
            results_root=unsafe,
            run_id="019fb1c0-742b-7eb6-bd4a-105cb840e9bd",
        )
    assert not unsafe.exists()


def test_delivery_location_is_not_part_of_the_sealed_view_identity():
    """``view_id`` answers "is this the same view", not "where does it live".

    The same curated bytes delivered to a local mirror and to Drive are one view; the
    destination is not part of what it is. Folding ``storage_path`` into the sealed identity
    also silently invalidated every manifest written before nested areas existed, because their
    view_id was computed without the field — every delivered tree stopped verifying at once.
    """

    from datetime import UTC, datetime

    from mining_pipeline.engine.publication.results_view import ResultsViewManifest

    source_run_id = "019feeba-06af-702d-96e9-c83522a1d9f7"
    common = {
        "project_name": "Nergui Undur",
        "source_run_id": source_run_id,
        "source_run_manifest_sha256": "a" * 64,
        "source_finished_at": datetime(2026, 8, 11, 9, 0, tzinfo=UTC),
        "phases": (
            {
                "phase_id": "05",
                "source_run_id": source_run_id,
                "execution_mode": "automated",
                "gate_status": "go",
                "gate_provisional": False,
                "human_review_or_qaqc_pending": False,
                "output_count": 1,
            },
        ),
        "files": (
            {
                "phase_id": "05",
                "origin": "pipeline-output",
                "source_run_id": source_run_id,
                "path": "05_drone_lidar/data/x.tif",
                "sha256": "b" * 64,
                "size_bytes": 1,
                "source_path": f"{source_run_id}/05/x.tif",
                "source_sha256": "b" * 64,
                "source_size_bytes": 1,
                "transformation": None,
            },
        ),
    }

    without = ResultsViewManifest.create(**common)
    nested = ResultsViewManifest.create(**common, storage_path="nergui_undur/sant")
    licence = ResultsViewManifest.create(**common, storage_path="buduunkhad")

    assert without.storage_path is None
    assert nested.storage_path == "nergui_undur/sant"
    # Same content, three destinations, one identity.
    assert without.view_id == nested.view_id == licence.view_id

    changed = without.model_dump(mode="json")
    changed_run_id = "019feeba-06af-702d-96e9-c83522a1d9f8"
    changed["phases"][0]["source_run_id"] = changed_run_id
    changed["files"][0]["source_run_id"] = changed_run_id
    changed["files"][0]["source_path"] = changed["files"][0]["source_path"].replace(
        source_run_id, changed_run_id
    )
    with pytest.raises(ValueError, match="results view identity is invalid"):
        ResultsViewManifest.model_validate(changed)

    absent_phase = without.model_dump(mode="json")
    absent_phase["files"][0]["phase_id"] = "03"
    with pytest.raises(ValueError, match="phase absent from the phase inventory"):
        ResultsViewManifest.model_validate(absent_phase)

    # And a manifest written before the field existed still validates against its own seal.
    legacy = without.model_dump(mode="json")
    legacy.pop("storage_path", None)
    assert ResultsViewManifest.model_validate(legacy).view_id == without.view_id


def test_compatibility_root_paths_alias_onto_the_curated_copy(tmp_path):
    """A cross-phase datasource must not fail the whole results view.

    Phase 02's workspace opens on the Phase 01 licence boundary, and the Phase 03 and 04 projects
    carry Phase 02 support layers. Those references are written relative to the output root, where
    the phase ran; curation keys the same products by their run-directory path. The rebase found
    the file, missed it in the mapping, and raised "no curated copy" - which takes down the whole
    view rather than one layer. A real 00-04 run failed at exactly this point.
    """

    from mining_pipeline.core.datasets import paths
    from mining_pipeline.engine.publication.results_view import (
        _compatibility_root_aliases,
        _PlannedResult,
    )

    runs_root = tmp_path / "runs"
    output_root = tmp_path / "current"
    staging = tmp_path / "staging"
    relative = Path("05_KMZ_KML_to_GPKG") / "boundary.gpkg"

    sealed = runs_root / "run-1" / "phases" / "01" / relative
    sealed.parent.mkdir(parents=True)
    sealed.write_bytes(b"sealed")
    twin = output_root / paths.PHASE_DIRS["01"] / relative
    twin.parent.mkdir(parents=True)
    twin.write_bytes(b"sealed")

    destination = staging / "01_master_gis" / "data" / "boundary.gpkg"
    plan = _PlannedResult(
        source=sealed.resolve(),
        destination=destination,
        phase_id="01",
        source_run_id="run-1",
        source_path=str(relative),
        origin="pipeline-output",
    )
    targets = {sealed.resolve(): destination}

    aliases = _compatibility_root_aliases(
        [plan], runs_root=runs_root, output_root=output_root, source_targets=targets
    )
    assert aliases == {twin.resolve(): destination}

    # No twin on disk is not an alias; the rebase must still fail loudly for a genuinely
    # uncurated datasource rather than silently resolving to something else.
    twin.unlink()
    assert (
        _compatibility_root_aliases(
            [plan], runs_root=runs_root, output_root=output_root, source_targets=targets
        )
        == {}
    )


def test_results_phase_resolution_includes_transitive_predecessors(tmp_path, monkeypatch):
    from mining_pipeline.core.execution_policy import ExecutionMode
    from mining_pipeline.engine.publication import results_view
    from mining_pipeline.engine.storage.run_storage import ResolvedSourcePhase, SourcePhaseBinding

    def binding(phase_id: str, source_run_id: str, digit: str) -> SourcePhaseBinding:
        return SourcePhaseBinding(
            phase_id=phase_id,
            source_run_id=source_run_id,
            source_manifest_sha256=digit * 64,
            source_phase_sha256=digit * 64,
        )

    phase10 = binding("10", "run-root", "a")
    phase03 = binding("03", "run-middle", "b")
    phase01 = binding("01", "run-base", "c")
    phases = {
        ("10", "run-root"): phase10,
        ("03", "run-middle"): phase03,
        ("01", "run-base"): phase01,
    }

    def resolved(item: SourcePhaseBinding) -> ResolvedSourcePhase:
        return ResolvedSourcePhase(
            binding=item,
            phase_dir=tmp_path / item.source_run_id / item.phase_id,
            output_artifacts=(),
            sealed_files=(),
            gate_status="go",
            gate_provisional=False,
            execution_mode=ExecutionMode.AUTOMATED,
        )

    monkeypatch.setattr(
        results_view,
        "resolve_source_phase",
        lambda _root, phase_id, source_run_id, **_kwargs: resolved(
            phases[(phase_id, source_run_id)]
        ),
    )
    manifests = {
        "run-middle": {
            "phases": [{"phase_id": "03", "status": "ok", "output_artifacts": [{}]}],
            "source_phases": [phase01.model_dump(mode="json")],
        },
        "run-base": {
            "phases": [{"phase_id": "01", "status": "ok", "output_artifacts": [{}]}],
            "source_phases": [],
        },
    }
    monkeypatch.setattr(
        results_view,
        "_load_run_manifest",
        lambda path, **_kwargs: manifests[path.parent.name],
    )

    closure = results_view._resolve_results_phase_closure(
        tmp_path,
        run_id="run-root",
        run_manifest={"source_phases": [phase03.model_dump(mode="json")]},
        completed=("10",),
    )

    assert [phase.binding.phase_id for phase in closure] == ["01", "03", "10"]


def test_terminal_binding_outranks_incidental_phase_from_another_predecessor(tmp_path, monkeypatch):
    from mining_pipeline.engine.publication import results_view
    from mining_pipeline.engine.storage.run_storage import SourcePhaseBinding

    def binding(phase_id: str, source_run_id: str, digit: str) -> SourcePhaseBinding:
        return SourcePhaseBinding(
            phase_id=phase_id,
            source_run_id=source_run_id,
            source_manifest_sha256=digit * 64,
            source_phase_sha256=digit * 64,
        )

    phase02 = binding("02", "older-support-run", "a")
    phase03 = binding("03", "newer-geology-run", "b")

    def phase(phase_id: str) -> dict[str, object]:
        return {"phase_id": phase_id, "status": "ok", "output_artifacts": [{}]}

    manifests = {
        "older-support-run": {
            "phases": [phase("02"), phase("03")],
            "source_phases": [],
        },
        "newer-geology-run": {
            "phases": [phase("03")],
            "source_phases": [],
        },
    }
    monkeypatch.setattr(
        results_view,
        "_load_run_manifest",
        lambda path, **_kwargs: manifests[path.parent.name],
    )

    sources = results_view._declared_results_phase_sources(
        tmp_path,
        run_id="terminal-run",
        run_manifest={
            "source_phases": [
                phase02.model_dump(mode="json"),
                phase03.model_dump(mode="json"),
            ]
        },
        root_completed=("99",),
    )

    assert {item.phase_id: item.source_run_id for item in sources}["03"] == "newer-geology-run"


def test_results_run_selection_keeps_finalized_chain_over_newer_partial_run(tmp_path, monkeypatch):
    from mining_pipeline.engine.publication import results_view

    runs_root = tmp_path / "runs"
    finalized_id = "finalized-run"
    partial_id = "newer-partial-run"
    for run_id in (finalized_id, partial_id):
        (runs_root / run_id).mkdir(parents=True)
        (runs_root / run_id / "run_manifest.json").write_text("{}", encoding="utf-8")

    def phase(phase_id: str) -> dict[str, object]:
        return {"phase_id": phase_id, "status": "ok", "output_artifacts": [{}]}

    manifests = {
        finalized_id: {
            "finished_at": "2026-08-27T10:00:00+08:00",
            "phases": [phase(item) for item in results_view.RESULTS_REQUIRED_SPINE],
            "source_phases": [],
        },
        partial_id: {
            "finished_at": "2026-08-28T10:00:00+08:00",
            "phases": [phase(item) for item in ("00", "01", "03", "04")],
            "source_phases": [],
        },
    }
    monkeypatch.setattr(
        results_view,
        "_load_run_manifest",
        lambda path, **_kwargs: manifests[path.parent.name],
    )

    selected = select_results_run(runs_root, preferred_run_id=partial_id)

    assert selected.run_id == finalized_id
    assert selected.full_chain is True


def test_results_run_selection_uses_strongest_partial_chain_when_no_final_exists(
    tmp_path, monkeypatch
):
    from mining_pipeline.engine.publication import results_view

    runs_root = tmp_path / "runs"
    shallow_id = "newer-shallow-run"
    deeper_id = "older-deeper-run"
    for run_id in (shallow_id, deeper_id):
        (runs_root / run_id).mkdir(parents=True)
        (runs_root / run_id / "run_manifest.json").write_text("{}", encoding="utf-8")

    def phase(phase_id: str) -> dict[str, object]:
        return {"phase_id": phase_id, "status": "ok", "output_artifacts": [{}]}

    manifests = {
        shallow_id: {
            "finished_at": "2026-08-28T10:00:00+08:00",
            "phases": [phase("00")],
            "source_phases": [],
        },
        deeper_id: {
            "finished_at": "2026-08-27T10:00:00+08:00",
            "phases": [phase(item) for item in ("00", "01", "03", "04")],
            "source_phases": [],
        },
    }
    monkeypatch.setattr(
        results_view,
        "_load_run_manifest",
        lambda path, **_kwargs: manifests[path.parent.name],
    )

    selected = select_results_run(runs_root, preferred_run_id=shallow_id)

    assert selected.run_id == deeper_id
    assert selected.full_chain is False


def test_aliases_never_displace_a_directly_curated_source(tmp_path):
    """The sealed run copy stays authoritative; an alias only adds a second key for it."""

    from mining_pipeline.core.datasets import paths
    from mining_pipeline.engine.publication.results_view import (
        _compatibility_root_aliases,
        _PlannedResult,
    )

    runs_root = tmp_path / "runs"
    output_root = tmp_path / "current"
    relative = Path("data.gpkg")
    sealed = runs_root / "run-1" / "phases" / "02" / relative
    sealed.parent.mkdir(parents=True)
    sealed.write_bytes(b"x")
    twin = output_root / paths.PHASE_DIRS["02"] / relative
    twin.parent.mkdir(parents=True)
    twin.write_bytes(b"x")

    own = tmp_path / "staging" / "own.gpkg"
    plan = _PlannedResult(
        source=sealed.resolve(),
        destination=own,
        phase_id="02",
        source_run_id="run-1",
        source_path=str(relative),
        origin="pipeline-output",
    )
    # The twin is already curated in its own right: it must keep its own destination.
    existing = tmp_path / "staging" / "already-curated.gpkg"
    targets = {sealed.resolve(): own, twin.resolve(): existing}

    aliases = _compatibility_root_aliases(
        [plan], runs_root=runs_root, output_root=output_root, source_targets=targets
    )
    assert aliases == {}
