"""Tests for the deliverable publish step (core.publish)."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from mining_pipeline.core.datasets.publication_manifest import (
    AGGREGATION_NOTICE,
    PUBLICATION_MANIFEST_FORMAT_VERSION,
    CompatibilityRunManifest,
    PublicationManifest,
    PublicationProjectReference,
    PublishedOutput,
    PublishedPhase,
    publication_id_for,
    publication_status_for,
)
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.engine.publication.publish import (
    PublishError,
    _package_file_claims,
    backup_raw_archive,
    collect_deliverables,
    latest_gate_per_phase,
    load_publication_manifest,
    publish,
    verify_publication_package,
)


def _recompute_publication_id(data: dict[str, object]) -> None:
    phases = tuple(PublishedPhase.model_validate(value) for value in data["phases"])  # ty: ignore[not-iterable]
    project = PublicationProjectReference.model_validate(data["project"])
    compatibility = CompatibilityRunManifest.model_validate(data["compatibility_run_manifest"])
    data["publication_id"] = publication_id_for(
        project=project,
        package_version=str(data["package_version"]),
        git_commit_sha=data["git_commit_sha"] if isinstance(data["git_commit_sha"], str) else None,
        phases=phases,
        package_status=data["package_status"],  # ty: ignore[invalid-argument-type]
        compatibility_run_manifest=compatibility,
        superseded_publication_id=(
            data["superseded_publication_id"]
            if isinstance(data["superseded_publication_id"], str)
            else None
        ),
        manifest_format_version=str(data["manifest_format_version"]),
    )


def _tamper_manifest(
    package: Path, mutate: Callable[[dict[str, object]], None], *, recompute_id: bool = True
) -> None:
    path = package / "publication_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    if recompute_id:
        _recompute_publication_id(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _create_symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"operating system cannot create the required symlink: {exc}")


def _contract_phase(
    phase_id: str,
    *,
    published_path: str | None = None,
    source_path: str | None = None,
    legacy: bool = False,
) -> PublishedPhase:
    run_id = f"run-{phase_id}"
    return PublishedPhase(
        phase_id=phase_id,
        source_run_id=run_id,
        source_started_at="2026-01-01T00:00:00+00:00",
        source_finished_at="2026-01-01T00:01:00+00:00",
        source_run_manifest_path=f"source_run_manifests/{run_id}/run_manifest.json",
        source_run_manifest_sha256=phase_id[0] * 64,
        execution_status="ok",
        gate_state="go",
        gate_provisional=False,
        human_review_or_qaqc_pending=False,
        pending_human_review_or_qaqc_count=0,
        execution_mode=(
            ExecutionMode.LEGACY_COMPARATOR if phase_id == "04" else ExecutionMode.AUTHORITATIVE
        ),
        authorization_ids=(),
        source_binding_mode="LEGACY_PATH_ONLY" if legacy else "SHA256_BOUND",
        outputs=(
            PublishedOutput(
                path=published_path or f"Phase{phase_id}/shared.csv",
                sha256="a" * 64,
                size_bytes=7,
                source_path=source_path or f"{phase_id}_Anything/shared.csv",
                source_sha256=None if legacy else "a" * 64,
                source_size_bytes=None if legacy else 7,
            ),
        ),
    )


def test_published_phase_rejects_duplicate_paths_inside_one_phase() -> None:
    phase = _contract_phase("01")
    with pytest.raises(ValueError, match="duplicate output paths"):
        PublishedPhase.model_validate(
            phase.model_dump() | {"outputs": [phase.outputs[0], phase.outputs[0]]}
        )


@pytest.mark.parametrize(
    "published_path",
    ["Phase02/evidence.gpkg", "shared/evidence.gpkg", "Phase010/evidence.gpkg"],
)
def test_published_phase_rejects_wrong_or_misleading_package_directory(
    published_path: str,
) -> None:
    with pytest.raises(ValueError, match="published output path does not belong to Phase01"):
        _contract_phase("01", published_path=published_path)


@pytest.mark.parametrize("legacy", [False, True])
def test_published_phase_rejects_source_path_owned_by_another_phase(legacy: bool) -> None:
    with pytest.raises(ValueError, match="source output path does not belong to Phase02"):
        _contract_phase(
            "02",
            source_path="01_Phase_1_Data_Audit/shared.csv",
            legacy=legacy,
        )


@pytest.mark.parametrize("phase_id", [*(f"{value:02d}" for value in range(12)), "99"])
def test_published_phase_accepts_all_registered_phase_path_conventions(phase_id: str) -> None:
    phase = _contract_phase(phase_id)
    assert phase.outputs[0].path == f"Phase{phase_id}/shared.csv"
    assert phase.outputs[0].source_path == f"{phase_id}_Anything/shared.csv"


def test_only_completed_execution_modes_can_produce_approved_package_status() -> None:
    for mode in (
        ExecutionMode.SCAFFOLD,
        ExecutionMode.SUPPORT_EVIDENCE,
        ExecutionMode.LEGACY_COMPARATOR,
    ):
        phase = _contract_phase("04").model_copy(
            update={"execution_mode": mode, "gate_state": "APPROVED"}
        )
        assert publication_status_for((phase,)) == "PROVISIONAL"

    authoritative = _contract_phase("00").model_copy(
        update={"execution_mode": ExecutionMode.AUTHORITATIVE, "gate_state": "APPROVED"}
    )
    assert publication_status_for((authoritative,)) == "APPROVED"
    automated = authoritative.model_copy(update={"execution_mode": ExecutionMode.AUTOMATED})
    assert publication_status_for((automated,)) == "APPROVED"


def test_publication_manifest_v1_1_remains_readable_with_historical_status_semantics() -> None:
    phase = _contract_phase("04").model_copy(update={"gate_state": "APPROVED"})
    project = PublicationProjectReference(
        configuration_reference="config/areas/buduunkhad.json",
        configuration_sha256="f" * 64,
    )
    compatibility = CompatibilityRunManifest(
        run_id=phase.source_run_id,
        path="run_manifest.json",
        sha256=phase.source_run_manifest_sha256,
    )
    historical_status = publication_status_for((phase,), enforce_execution_modes=False)
    identity = publication_id_for(
        project=project,
        package_version="0.8.1",
        git_commit_sha=None,
        phases=(phase,),
        package_status=historical_status,
        compatibility_run_manifest=compatibility,
        superseded_publication_id=None,
        manifest_format_version="1.1.0",
    )
    phase_data = phase.model_dump(mode="json", exclude={"execution_mode", "authorization_ids"})
    manifest = PublicationManifest.model_validate(
        {
            "manifest_format_version": "1.1.0",
            "project": project.model_dump(mode="json"),
            "package_version": "0.8.1",
            "git_commit_sha": None,
            "published_at": "2026-01-01T00:00:00+00:00",
            "publication_id": identity,
            "included_phase_ids": ["04"],
            "phases": [phase_data],
            "package_status": historical_status,
            "compatibility_run_manifest": compatibility.model_dump(mode="json"),
            "aggregation_notice": AGGREGATION_NOTICE,
            "superseded_publication_id": None,
        }
    )

    assert manifest.manifest_format_version == "1.1.0"
    assert manifest.phases[0].execution_mode is ExecutionMode.LEGACY_COMPARATOR
    assert manifest.package_status == "APPROVED"


def test_manifest_rejects_identical_bytes_claimed_at_one_path_by_two_phases() -> None:
    phase01 = _contract_phase("01")
    phase02 = _contract_phase("02")
    duplicate_output = phase02.outputs[0].model_copy(update={"path": phase01.outputs[0].path})
    tampered_phase02 = phase02.model_copy(update={"outputs": (duplicate_output,)})
    phases = (phase01, tampered_phase02)
    compatibility = CompatibilityRunManifest(
        run_id=phase01.source_run_id,
        path="run_manifest.json",
        sha256=phase01.source_run_manifest_sha256,
    )
    status = publication_status_for(phases)
    project = PublicationProjectReference(
        configuration_reference="config/areas/buduunkhad.json",
        configuration_sha256="f" * 64,
    )
    recomputed_id = publication_id_for(
        project=project,
        package_version="0.8.1",
        git_commit_sha=None,
        phases=phases,
        package_status=status,
        compatibility_run_manifest=compatibility,
        superseded_publication_id=None,
    )
    data = {
        "manifest_format_version": PUBLICATION_MANIFEST_FORMAT_VERSION,
        "project": project,
        "package_version": "0.8.1",
        "git_commit_sha": None,
        "published_at": "2026-01-01T00:00:00+00:00",
        "publication_id": recomputed_id,
        "included_phase_ids": ("01", "02"),
        "phases": tuple(phase.model_dump() for phase in phases),
        "package_status": status,
        "compatibility_run_manifest": compatibility,
        "aggregation_notice": AGGREGATION_NOTICE,
        "superseded_publication_id": None,
    }

    assert phase01.outputs[0].sha256 == tampered_phase02.outputs[0].sha256
    assert phase01.outputs[0].size_bytes == tampered_phase02.outputs[0].size_bytes
    with pytest.raises(ValueError, match="publication output paths must be globally unique"):
        PublicationManifest.model_validate(data)


def test_verifier_claim_inventory_rejects_collision_before_allowlisting() -> None:
    phase = _contract_phase("01")
    compatibility = CompatibilityRunManifest(
        run_id=phase.source_run_id,
        path="run_manifest.json",
        sha256=phase.source_run_manifest_sha256,
    )
    project = PublicationProjectReference(
        configuration_reference="config/areas/buduunkhad.json",
        configuration_sha256="f" * 64,
    )
    status = publication_status_for((phase,))
    manifest = PublicationManifest(
        manifest_format_version=PUBLICATION_MANIFEST_FORMAT_VERSION,
        project=project,
        package_version="0.8.1",
        git_commit_sha=None,
        published_at=datetime(2026, 1, 1, tzinfo=UTC),
        publication_id=publication_id_for(
            project=project,
            package_version="0.8.1",
            git_commit_sha=None,
            phases=(phase,),
            package_status=status,
            compatibility_run_manifest=compatibility,
            superseded_publication_id=None,
        ),
        included_phase_ids=("01",),
        phases=(phase,),
        package_status=status,
        compatibility_run_manifest=compatibility,
        aggregation_notice=AGGREGATION_NOTICE,
    )
    colliding_output = phase.outputs[0].model_copy(update={"path": phase.source_run_manifest_path})
    colliding_phase = phase.model_copy(update={"outputs": (colliding_output,)})
    malformed = manifest.model_copy(update={"phases": (colliding_phase,)})

    with pytest.raises(PublishError, match="publication package path has conflicting claims"):
        _package_file_claims(malformed)


def _write_register(path: Path, rows: list[tuple[str, str, bytes]]) -> None:
    """rows = [(filename, relative_path, content)] -> a SHA-256 checksum register CSV."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["filename", "relative_path", "sha256", "size_bytes"])
        for name, rel, content in rows:
            w.writerow([name, rel, hashlib.sha256(content).hexdigest(), len(content)])


def test_backup_raw_archive_copies_and_verifies(tmp_path):
    raw = tmp_path / "raw"
    (raw / "grpA").mkdir(parents=True)
    (raw / "grpA" / "a.tif").write_bytes(b"AAAA")
    (raw / "readme.txt").write_bytes(b"notes")
    reg = tmp_path / "SHA-256_Checksum_Register.csv"
    _write_register(reg, [("a.tif", "grpA/a.tif", b"AAAA"), ("readme.txt", "readme.txt", b"notes")])

    res = backup_raw_archive(raw, reg, tmp_path / "drive", "v01")

    assert res.dest == tmp_path / "drive" / "Raw_Archive_Backup_v01"
    assert res.files == 2 and res.verified == 2
    assert not res.missing and not res.mismatched
    assert (res.dest / "0_Raw_Data" / "grpA" / "a.tif").read_bytes() == b"AAAA"
    assert (res.dest / "SHA-256_Checksum_Register.csv").exists()  # register carried to root
    assert (res.dest / "README.md").exists()


def test_backup_raw_archive_detects_mismatch(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.bin").write_bytes(b"REAL")
    reg = tmp_path / "reg.csv"
    _write_register(reg, [("a.bin", "a.bin", b"WRONG")])  # register hash won't match the file
    with pytest.raises(PublishError):
        backup_raw_archive(raw, reg, tmp_path / "drive", "v01")
    assert not (tmp_path / "drive" / "Raw_Archive_Backup_v01" / "README.md").exists()


@pytest.mark.parametrize(
    "fault", ["empty", "omitted", "duplicate", "bad-header", "bad-size", "truncated-row"]
)
def test_backup_requires_an_exact_complete_checksum_inventory(tmp_path, fault):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.bin").write_bytes(b"A")
    (raw / "b.bin").write_bytes(b"B")
    rows = [("a.bin", "a.bin", b"A"), ("b.bin", "b.bin", b"B")]
    if fault == "empty":
        rows = []
    elif fault == "omitted":
        rows = rows[:1]
    elif fault == "duplicate":
        rows.append(rows[0])
    register = tmp_path / "checksums.csv"
    _write_register(register, rows)
    if fault == "bad-header":
        register.write_text("incorrect,header\n", encoding="utf8")
    if fault == "bad-size":
        register.write_text(
            register.read_text(encoding="utf8").replace(",1\n", ",100\n"), encoding="utf8"
        )
    if fault == "truncated-row":
        register.write_text(
            "filename,relative_path,sha256,size_bytes\na.bin,a.bin\n", encoding="utf8"
        )
    with pytest.raises(PublishError, match="checksum|inventory|verification"):
        backup_raw_archive(raw, register, tmp_path / "backups", "bad")


def test_failed_backup_replacement_preserves_the_verified_snapshot(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.bin").write_bytes(b"original")
    register = tmp_path / "checksums.csv"
    _write_register(register, [("a.bin", "a.bin", b"original")])
    first = backup_raw_archive(raw, register, tmp_path / "backups", "snapshot")
    (raw / "a.bin").write_bytes(b"damaged source")
    with pytest.raises(PublishError):
        backup_raw_archive(raw, register, tmp_path / "backups", "snapshot", overwrite=True)
    assert (first.dest / "0_Raw_Data" / "a.bin").read_bytes() == b"original"


def test_backup_raw_archive_refuses_existing_label(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.bin").write_bytes(b"X")
    reg = tmp_path / "reg.csv"
    _write_register(reg, [("a.bin", "a.bin", b"X")])
    backup_raw_archive(raw, reg, tmp_path / "drive", "v01")
    with pytest.raises(PublishError):  # non-empty label dir must not be silently clobbered
        backup_raw_archive(raw, reg, tmp_path / "drive", "v01")
    # overwrite=True is allowed
    res = backup_raw_archive(raw, reg, tmp_path / "drive", "v01", overwrite=True)
    assert res.verified == 1


def test_backup_rejects_overlap_without_writing_into_raw_archive(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "sample.csv").write_bytes(b"observation")
    register = tmp_path / "checksums.csv"
    _write_register(register, [("sample.csv", "sample.csv", b"observation")])
    with pytest.raises(PublishError, match="overlap"):
        backup_raw_archive(raw, register, raw / "nested" / "backups", "snapshot")
    assert {item.name for item in raw.iterdir()} == {"sample.csv"}


def test_backup_accepts_explicit_desktop_metadata_exclusion(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.bin").write_bytes(b"original")
    (raw / "desktop.ini").write_bytes(b"metadata")
    register = tmp_path / "checksums.csv"
    _write_register(
        register, [("a.bin", "a.bin", b"original"), ("desktop.ini", "desktop.ini", b"metadata")]
    )
    result = backup_raw_archive(raw, register, tmp_path / "backups", "snapshot")
    assert result.verified == 1
    assert (result.dest / "0_Raw_Data" / "a.bin").read_bytes() == b"original"
    assert not (result.dest / "0_Raw_Data" / "desktop.ini").exists()


def _make_output(root: Path) -> None:
    """A minimal output tree: deliverables + a raw working copy that must be excluded."""
    arch = root / "00_Raw_Files_Archive"
    arch.mkdir(parents=True)
    (arch / "SHA-256_Checksum_Register.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (arch / "XV-023222_Buduunkhad_Inventory.xlsx").write_bytes(b"PK\x03\x04stub")
    # raw working copies live in evidence-group folders -> excluded
    wc = arch / "07_Basemap_Sentinel2_ASTER"
    wc.mkdir()
    (wc / "big_raster.tif").write_bytes(b"\x00" * 4096)
    (wc / "meta.txt").write_text("x", encoding="utf-8")  # non-deliverable suffix
    # phase 01 deliverable
    gpkg_dir = root / "01_Phase_1_Data_Audit_and_Master_GIS_Setup" / "06_Master_GeoPackage_Schema"
    gpkg_dir.mkdir(parents=True)
    (gpkg_dir / "XV-023222_Buduunkhad_Master_GIS_Database.gpkg").write_bytes(b"SQLite format 3\x00")
    # phase 02 derived COG (in a processing folder, not a working-copy dir) -> published
    p02 = root / "02_Phase_2_Remote_Sensing_Preprocessing" / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS"
    deriv = p02 / "04_Terrain_Derivatives"
    deriv.mkdir(parents=True)
    (deriv / "XV023222_Buduunkhad_DEM_Hillshade_EPSG32647_v01.tif").write_bytes(b"II*\x00cog")
    # phase 03 evidence GPKG -> published, grouped under Phase03/
    p03 = (
        root
        / "03_Phase_3_Geological_Metallogenic_and_CMCS_Synthesis"
        / "09_Geological_Evidence_Layers_GPKG"
    )
    p03.mkdir(parents=True)
    (p03 / "XV023222_Buduunkhad_Geological_Evidence_Layers_v01.gpkg").write_bytes(
        b"SQLite format 3\x00"
    )


def _bind_publication_outputs(
    runs_root: Path,
    output_root: Path,
    *,
    phase_runs: dict[str, str] | None = None,
    provisional: set[str] | None = None,
    pending: set[str] | None = None,
    gate_states: dict[str, str] | None = None,
    legacy: bool = False,
) -> None:
    grouped: dict[str, list[Path]] = {}
    for path in collect_deliverables(output_root):
        top = path.relative_to(output_root).parts[0]
        grouped.setdefault(top[:2], []).append(path)
    by_run: dict[str, list[dict[str, object]]] = {}
    for phase_id, paths in grouped.items():
        run_id = (phase_runs or {}).get(phase_id, "20260101T000000")
        phase: dict[str, object] = {
            "phase_id": phase_id,
            "status": "ok",
            "outputs": [str(path.resolve()) for path in sorted(paths)],
            "qaqc_passed": True,
            "qaqc_pending": phase_id in (pending or set()),
            "pending_human_review_or_qaqc_count": (1 if phase_id in (pending or set()) else 0),
            "gate": {
                "status": (gate_states or {}).get(phase_id, "go"),
                "provisional": phase_id in (provisional or set()),
            },
        }
        if not legacy:
            phase["output_artifacts"] = [
                {
                    "path": path.relative_to(output_root).as_posix(),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "size_bytes": path.stat().st_size,
                }
                for path in sorted(paths)
            ]
        by_run.setdefault(run_id, []).append(phase)
    for run_id, phases in by_run.items():
        directory = runs_root / run_id
        directory.mkdir(parents=True)
        (directory / "run_manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "finished_at": "2026-01-01T00:01:00+00:00",
                    "dry_run": False,
                    "phases": sorted(phases, key=lambda phase: str(phase["phase_id"])),
                },
                indent=2,
            ),
            encoding="utf-8",
        )


def test_collect_excludes_working_copies(tmp_path):
    _make_output(tmp_path)
    names = {p.name for p in collect_deliverables(tmp_path)}
    assert "XV-023222_Buduunkhad_Master_GIS_Database.gpkg" in names
    assert "SHA-256_Checksum_Register.csv" in names
    assert "XV-023222_Buduunkhad_Inventory.xlsx" in names
    assert "big_raster.tif" not in names  # raw working copy excluded
    assert "meta.txt" not in names  # non-deliverable extension excluded
    assert "XV023222_Buduunkhad_DEM_Hillshade_EPSG32647_v01.tif" in names  # derived COG included
    assert "XV023222_Buduunkhad_Geological_Evidence_Layers_v01.gpkg" in names  # phase 03 included


def test_publish_copies_versioned_with_index(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    _make_output(out)
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "drive", "v0.1.0", runs_root=runs)

    assert result.dest.exists() and result.dest.name.endswith("v0.1.0")
    assert (result.dest / "INDEX.md").exists()
    assert (result.dest / "publication_manifest.json").exists()
    assert result.skipped_working_copies >= 1

    copied = {p.name for p in result.dest.rglob("*") if p.is_file()}
    assert "XV-023222_Buduunkhad_Master_GIS_Database.gpkg" in copied
    assert "XV023222_Buduunkhad_DEM_Hillshade_EPSG32647_v01.tif" in copied  # derived COG published
    assert "big_raster.tif" not in copied  # never publish raw working copies

    # deliverables are grouped by two-digit phase prefix into PhaseNN/ (short, reader-friendly)
    assert (result.dest / "Phase01" / "XV-023222_Buduunkhad_Master_GIS_Database.gpkg").exists()
    assert (
        result.dest / "Phase02" / "XV023222_Buduunkhad_DEM_Hillshade_EPSG32647_v01.tif"
    ).exists()
    assert (
        result.dest / "Phase03" / "XV023222_Buduunkhad_Geological_Evidence_Layers_v01.gpkg"
    ).exists()


def test_publish_flattens_qgz_datasources(tmp_path):
    """The published .qgz must resolve its layers in the flat PhaseNN/ layout."""
    from mining_pipeline.products.qgis_project import QgzLayer, read_qgz_layers, write_layered_qgz

    out = tmp_path / "out"
    (out / "01_Phase_1_Data_Audit_and_Master_GIS_Setup" / "08_Master_QGIS_Project_Setup").mkdir(
        parents=True
    )
    qgz = (
        out
        / "01_Phase_1_Data_Audit_and_Master_GIS_Setup"
        / "08_Master_QGIS_Project_Setup"
        / "XV-023222_Buduunkhad_Master_QGIS_Project.qgz"
    )
    boundary = qgz.parent.parent / "05_KMZ_KML_to_GPKG" / "boundary.gpkg"
    boundary.parent.mkdir(parents=True)
    boundary.write_bytes(b"boundary dataset")
    write_layered_qgz(
        qgz,
        epsg=32647,
        title="T",
        layers=[
            QgzLayer(
                name="license_boundary",
                source="../05_KMZ_KML_to_GPKG/boundary.gpkg|layername=license_boundary",
                geometry="MultiPolygon",
            )
        ],
    )
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "drive", "vTEST", runs_root=runs)
    published = next(p for p in result.files if p.suffix == ".qgz")
    entries = read_qgz_layers(published)
    assert entries[0]["datasource"] == "./boundary.gpkg|layername=license_boundary"
    recorded = next(
        output
        for output in load_publication_manifest(result.dest).phases[0].outputs
        if output.path.endswith(".qgz")
    )
    assert recorded.source_sha256 == hashlib.sha256(qgz.read_bytes()).hexdigest()
    assert recorded.sha256 == hashlib.sha256(published.read_bytes()).hexdigest()
    assert recorded.source_sha256 != recorded.sha256
    assert recorded.transformation_id == "qgz-flat-datasource-rewrite-v2"


@pytest.mark.parametrize("cross_phase", [False, True])
def test_published_qgis_layers_resolve_to_selected_artifacts(tmp_path, cross_phase):
    from mining_pipeline.core.datasets.paths import PHASE_DIRS
    from mining_pipeline.products.qgis_project import QgzLayer, read_qgz_layers, write_layered_qgz

    out = tmp_path / "out"
    qgz = out / PHASE_DIRS["03"] / "project" / "interpretation.qgz"
    source_phase = "02" if cross_phase else "03"
    data = out / PHASE_DIRS[source_phase] / "support" / "evidence.gpkg"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"selected evidence")
    qgz.parent.mkdir(parents=True)
    write_layered_qgz(
        qgz,
        epsg=32647,
        title="Cross-phase evidence",
        layers=[
            QgzLayer(
                name="evidence", source=f"{data.as_posix()}|layername=evidence", geometry="Polygon"
            )
        ],
    )
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "drive", "mapped", runs_root=runs)
    published = next(p for p in result.files if p.suffix == ".qgz")
    datasource = read_qgz_layers(published)[0]["datasource"]
    path_part, suffix = datasource.split("|", 1)
    assert suffix == "layername=evidence"
    assert (
        published.parent / path_part
    ).resolve() == result.dest / f"Phase{source_phase}" / data.name
    assert (published.parent / path_part).read_bytes() == data.read_bytes()


def test_publish_rejects_qgis_layer_missing_from_package(tmp_path):
    from mining_pipeline.core.datasets.paths import PHASE_DIRS
    from mining_pipeline.products.qgis_project import QgzLayer, write_layered_qgz

    out = tmp_path / "out"
    qgz = out / PHASE_DIRS["03"] / "project.qgz"
    qgz.parent.mkdir(parents=True)
    write_layered_qgz(
        qgz,
        epsg=32647,
        title="Missing layer",
        layers=[
            QgzLayer(name="missing", source="./missing.gpkg|layername=boundary", geometry="Polygon")
        ],
    )
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    with pytest.raises(PublishError, match="datasource.*published|published.*datasource"):
        publish(out, tmp_path / "drive", "missing", runs_root=runs)


def test_publish_preserves_explicit_remote_qgis_basemap(tmp_path):
    from mining_pipeline.core.datasets.paths import PHASE_DIRS
    from mining_pipeline.products.qgis_project import QgzLayer, read_qgz_layers, write_layered_qgz

    out = tmp_path / "out"
    qgz = out / PHASE_DIRS["10"] / "project.qgz"
    qgz.parent.mkdir(parents=True)
    uri = "type=xyz&zmin=0&zmax=19&url=https://example.invalid/{z}/{x}/{y}.png"
    write_layered_qgz(
        qgz,
        epsg=32649,
        title="Configured remote basemap",
        layers=[QgzLayer(name="basemap", source=uri, provider="wms", geometry="Raster")],
    )
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "drive", "remote", runs_root=runs)
    published = next(p for p in result.files if p.suffix == ".qgz")
    assert read_qgz_layers(published)[0]["datasource"] == uri


def test_publish_refuses_existing_nonempty_label(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    _make_output(out)
    drive = tmp_path / "drive"
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    publish(out, drive, "v1", runs_root=runs)
    # re-publishing the same label would silently merge/overwrite -> must refuse
    with pytest.raises(PublishError):
        publish(out, drive, "v1", runs_root=runs)


def _write_manifest(runs_root, run_id, dry_run, phases, *, finished_at=None):
    d = runs_root / run_id
    d.mkdir(parents=True)
    completion = (
        finished_at or datetime.strptime(run_id, "%Y%m%dT%H%M%S").replace(tzinfo=UTC).isoformat()
    )
    (d / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "finished_at": completion,
                "dry_run": dry_run,
                "phases": [
                    {"phase_id": pid, "gate": {"status": st, "provisional": prov}}
                    for pid, st, prov in phases
                ],
            }
        ),
        encoding="utf-8",
    )


def test_latest_gate_per_phase_ignores_dry_and_takes_most_recent(tmp_path):
    runs = tmp_path / "runs"
    # ascending timestamps: an early real run, then a dry run, then a newer real run for 02/03
    _write_manifest(runs, "20260101T000000", False, [("00", "go", False), ("01", "go", False)])
    _write_manifest(runs, "20260102T000000", True, [("02", "go", False)])  # dry -> ignored
    _write_manifest(runs, "20260103T000000", False, [("02", "go", True), ("03", "go", True)])

    gates = latest_gate_per_phase(runs)
    assert set(gates) == {"00", "01", "02", "03"}
    assert gates["00"]["status"] == "go" and not gates["00"]["provisional"]
    assert gates["02"]["provisional"] is True  # from the real run, not the dry one
    assert gates["02"]["run_id"] == "20260103T000000"


def test_latest_gate_helper_uses_recorded_time_not_custom_run_id_order(tmp_path):
    runs = tmp_path / "runs"
    _write_manifest(
        runs,
        "zzz-older",
        False,
        [("04", "blocked", True)],
        finished_at="2026-01-01T00:00:00+00:00",
    )
    _write_manifest(
        runs,
        "aaa-newer",
        False,
        [("04", "go", False)],
        finished_at="2026-02-01T00:00:00+00:00",
    )

    assert latest_gate_per_phase(runs)["04"]["run_id"] == "aaa-newer"


def test_publish_detects_name_collision(tmp_path):
    out = tmp_path / "out"
    # two distinct files under the same phase prefix with the same basename -> flatten collision
    (out / "01_a").mkdir(parents=True)
    (out / "01_a" / "dup.gpkg").write_bytes(b"SQLite format 3\x00a")
    (out / "01_b").mkdir(parents=True)
    (out / "01_b" / "dup.gpkg").write_bytes(b"SQLite format 3\x00b")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    with pytest.raises(PublishError):
        publish(out, tmp_path / "drive", "v1", runs_root=runs)


def test_single_phase_publication_has_bound_provenance(tmp_path, monkeypatch):
    out = tmp_path / "out"
    deliverable = out / "04_Phase_4" / "ranking.csv"
    deliverable.parent.mkdir(parents=True)
    deliverable.write_text("candidate,score\nA,75\n", encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    monkeypatch.setattr(
        "mining_pipeline.engine.publication.publish._git_commit_sha", lambda _root: "a" * 40
    )

    result = publish(
        out,
        tmp_path / "staging",
        "single",
        runs_root=runs,
        published_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    manifest = load_publication_manifest(result.dest)

    assert manifest.included_phase_ids == ("04",)
    assert manifest.phases[0].source_run_id == "20260101T000000"
    assert manifest.phases[0].outputs[0].path == "Phase04/ranking.csv"
    assert manifest.phases[0].source_binding_mode == "SHA256_BOUND"
    assert manifest.phases[0].outputs[0].source_sha256 == manifest.phases[0].outputs[0].sha256
    assert (
        manifest.phases[0].outputs[0].source_size_bytes == manifest.phases[0].outputs[0].size_bytes
    )
    assert manifest.package_status == "PROVISIONAL"  # automated GO is not approval
    assert verify_publication_package(result.dest) == manifest


def test_multi_phase_publication_keeps_distinct_source_runs(tmp_path):
    out = tmp_path / "out"
    for phase_id in ("01", "04"):
        path = out / f"{phase_id}_Phase" / f"phase{phase_id}.csv"
        path.parent.mkdir(parents=True)
        path.write_text(phase_id, encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(
        runs,
        out,
        phase_runs={"01": "20260101T010101", "04": "20260202T020202"},
    )

    result = publish(out, tmp_path / "staging", "multi", runs_root=runs)
    manifest = load_publication_manifest(result.dest)

    assert {phase.phase_id: phase.source_run_id for phase in manifest.phases} == {
        "01": "20260101T010101",
        "04": "20260202T020202",
    }
    assert len({phase.source_run_manifest_sha256 for phase in manifest.phases}) == 2
    index = (result.dest / "INDEX.md").read_text(encoding="utf-8")
    assert "does not make them one scientific execution or one approval event" in index
    assert "run 20260101T010101" in index and "run 20260202T020202" in index


def test_pending_or_provisional_phase_marks_package_nonapproved(tmp_path):
    out = tmp_path / "out"
    for phase_id in ("03", "04"):
        path = out / f"{phase_id}_Phase" / f"phase{phase_id}.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, provisional={"04"}, pending={"03"})

    result = publish(out, tmp_path / "staging", "pending", runs_root=runs)
    manifest = load_publication_manifest(result.dest)

    assert manifest.package_status == "HUMAN_REVIEW_PENDING"
    assert manifest.phases[0].pending_human_review_or_qaqc_count == 1
    index = (result.dest / "INDEX.md").read_text(encoding="utf-8")
    assert "**Package status:** HUMAN_REVIEW_PENDING" in index
    assert "human review / QA/QC pending" in index


def test_publish_fails_when_source_run_output_is_missing(tmp_path):
    out = tmp_path / "out"
    output = out / "02_Phase" / "derived.tif"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"II*\x00")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    output.unlink()

    with pytest.raises(PublishError, match="missing output"):
        publish(out, tmp_path / "staging", "missing", runs_root=runs)


def test_publication_verification_detects_output_tampering(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "evidence.gpkg"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"SQLite format 3\x00original")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "staging", "tamper", runs_root=runs)

    (result.dest / "Phase01" / "evidence.gpkg").write_bytes(b"changed")
    with pytest.raises(PublishError, match="missing or changed"):
        verify_publication_package(result.dest)


def test_git_metadata_unavailable_is_recorded_truthfully(tmp_path, monkeypatch):
    out = tmp_path / "out"
    output = out / "00_Phase" / "inventory.csv"
    output.parent.mkdir(parents=True)
    output.write_text("id\n1\n", encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    monkeypatch.setattr(
        "mining_pipeline.engine.publication.publish._git_commit_sha", lambda _root: None
    )

    result = publish(out, tmp_path / "staging", "unknown-git", runs_root=runs)

    assert load_publication_manifest(result.dest).git_commit_sha is None


def test_publication_id_is_stable_for_identical_identity_inputs(tmp_path, monkeypatch):
    out = tmp_path / "out"
    output = out / "03_Phase" / "evidence.csv"
    output.parent.mkdir(parents=True)
    output.write_text("feature_id\nA\n", encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    monkeypatch.setattr(
        "mining_pipeline.engine.publication.publish._git_commit_sha", lambda _root: "b" * 40
    )

    first = publish(
        out,
        tmp_path / "one",
        "same",
        runs_root=runs,
        published_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    second = publish(
        out,
        tmp_path / "two",
        "different-label",
        runs_root=runs,
        published_at=datetime(2026, 2, 2, tzinfo=UTC),
    )

    assert (
        load_publication_manifest(first.dest).publication_id
        == load_publication_manifest(second.dest).publication_id
    )


def test_publication_manifest_paths_are_relative_and_label_cannot_escape(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.gpkg"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"SQLite format 3\x00")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "staging", "relative", runs_root=runs)

    manifest = load_publication_manifest(result.dest)
    recorded_paths = [
        *(phase.source_run_manifest_path for phase in manifest.phases),
        *(output.path for phase in manifest.phases for output in phase.outputs),
    ]
    assert all(
        not Path(path).is_absolute() and ".." not in Path(path).parts for path in recorded_paths
    )
    with pytest.raises(PublishError, match="path-safe"):
        publish(out, tmp_path / "staging", "../escape", runs_root=runs)


def test_publication_manifest_leaks_no_paths_roots_or_credentials(tmp_path, monkeypatch):
    out = tmp_path / "machine" / "outputs"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_text("ok\n", encoding="utf-8")
    runs = tmp_path / "machine" / "runs"
    _bind_publication_outputs(runs, out)
    secrets = {
        "MINING_PIPELINE_RAW_ROOT": str(tmp_path / "private-raw"),
        "MINING_PIPELINE_SNAPSHOT_ROOT": str(tmp_path / "private-snapshot"),
        "OPENAI" + "_API_KEY": "synthetic-redacted-value",
        "AWS_SECRET" + "_ACCESS_KEY": "synthetic-redacted-aws-value",
    }
    for key, value in secrets.items():
        monkeypatch.setenv(key, value)

    result = publish(out, tmp_path / "staging", "clean", runs_root=runs)
    public_text = (result.dest / "publication_manifest.json").read_text(encoding="utf-8")
    public_text += (result.dest / "INDEX.md").read_text(encoding="utf-8")

    assert str(tmp_path) not in public_text
    assert all(value not in public_text for value in secrets.values())


def test_existing_run_manifest_is_copied_byte_for_byte(tmp_path):
    out = tmp_path / "out"
    output = out / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_text("score\n75\n", encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    source_manifest = next(runs.glob("*/run_manifest.json"))
    before = source_manifest.read_bytes()

    result = publish(out, tmp_path / "staging", "compat", runs_root=runs)
    manifest = load_publication_manifest(result.dest)

    assert source_manifest.read_bytes() == before
    assert (result.dest / "run_manifest.json").read_bytes() == before
    copied_source = result.dest / manifest.phases[0].source_run_manifest_path
    assert copied_source.read_bytes() == before


def test_explicit_superseded_publication_id_is_recorded(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_text("ok\n", encoding="utf-8")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    superseded = f"pub-{'c' * 32}"

    result = publish(
        out,
        tmp_path / "staging",
        "replacement",
        runs_root=runs,
        superseded_publication_id=superseded,
    )

    assert load_publication_manifest(result.dest).superseded_publication_id == superseded


def test_source_output_changed_after_run_is_rejected(tmp_path):
    out = tmp_path / "out"
    output = out / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"sealed")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    output.write_bytes(b"changed")

    with pytest.raises(PublishError, match="no SHA256-bound source run exactly matches"):
        publish(out, tmp_path / "staging", "changed-source", runs_root=runs)


def test_source_output_changed_during_copy_is_rejected(tmp_path, monkeypatch):
    out = tmp_path / "out"
    output = out / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"sealed")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    original_copy2 = shutil.copy2

    def copy_then_mutate(source, target, *args, **kwargs):
        copied = original_copy2(source, target, *args, **kwargs)
        if Path(source).resolve() == output.resolve():
            output.write_bytes(b"changed-during-copy")
        return copied

    monkeypatch.setattr("mining_pipeline.engine.publication.publish.shutil.copy2", copy_then_mutate)

    with pytest.raises(PublishError, match="source output changed while publishing"):
        publish(out, tmp_path / "staging", "copy-race", runs_root=runs)
    # Globbed rather than named: the folder carries the publishing area's register prefix, and the
    # assertion is that no area left a manifest behind, not that one particular area did not.
    assert not list(
        (tmp_path / "staging").glob("*Deliverables_copy-race/publication_manifest.json")
    )


def test_incorrect_source_artifact_size_is_rejected(tmp_path):
    out = tmp_path / "out"
    output = out / "02_Phase" / "derived.tif"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"II*\x00payload")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    path = next(runs.glob("*/run_manifest.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["phases"][0]["output_artifacts"][0]["size_bytes"] += 1
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    with pytest.raises(PublishError, match="no SHA256-bound source run exactly matches"):
        publish(out, tmp_path / "staging", "wrong-size", runs_root=runs)


def test_sha256_source_selection_ignores_nonchronological_run_ids(tmp_path):
    out = tmp_path / "out"
    output = out / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"current")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, phase_runs={"04": "aaa-current"})
    output.write_bytes(b"stale")
    _bind_publication_outputs(runs, out, phase_runs={"04": "zzz-stale"})
    output.write_bytes(b"current")

    result = publish(out, tmp_path / "staging", "content-selected", runs_root=runs)

    assert load_publication_manifest(result.dest).phases[0].source_run_id == "aaa-current"


def test_sha256_artifact_paths_remain_portable_when_output_root_moves(tmp_path):
    original = tmp_path / "original-output"
    output = original / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"ranking")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, original)
    moved = tmp_path / "moved-output"
    original.rename(moved)

    result = publish(moved, tmp_path / "staging", "moved", runs_root=runs)

    manifest = verify_publication_package(result.dest)
    assert manifest.phases[0].source_binding_mode == "SHA256_BOUND"
    assert manifest.phases[0].outputs[0].source_path == "04_Phase/ranking.csv"


def test_ambiguous_matching_runs_require_explicit_selector(tmp_path):
    out = tmp_path / "out"
    output = out / "03_Phase" / "evidence.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"same")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, phase_runs={"03": "run-a"})
    _bind_publication_outputs(runs, out, phase_runs={"03": "run-b"})

    with pytest.raises(PublishError, match="matches multiple source runs"):
        publish(out, tmp_path / "staging-one", "ambiguous", runs_root=runs)

    result = publish(
        out,
        tmp_path / "staging-two",
        "selected",
        runs_root=runs,
        source_runs={"03": "run-b"},
    )
    assert load_publication_manifest(result.dest).phases[0].source_run_id == "run-b"


def test_internal_run_id_must_match_directory_name(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, phase_runs={"01": "actual-run"})
    manifest_path = runs / "actual-run" / "run_manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["run_id"] = "claimed-run"
    manifest_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    with pytest.raises(PublishError, match="does not match its directory"):
        publish(out, tmp_path / "staging", "mismatch", runs_root=runs)


def test_legacy_manifest_is_path_only_and_can_never_be_approved(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"legacy")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, legacy=True, gate_states={"01": "APPROVED"})

    result = publish(out, tmp_path / "staging", "legacy", runs_root=runs)
    manifest = load_publication_manifest(result.dest)

    assert manifest.phases[0].source_binding_mode == "LEGACY_PATH_ONLY"
    assert manifest.phases[0].outputs[0].source_sha256 is None
    assert manifest.package_status == "PROVISIONAL"
    index = (result.dest / "INDEX.md").read_text(encoding="utf-8")
    assert "**Integrity limitation:**" in index
    assert "cannot be APPROVED" in index


def test_legacy_manifest_may_omit_historical_runner_qaqc_inventory(tmp_path):
    out = tmp_path / "out"
    phase_dir = out / "01_Phase"
    phase_dir.mkdir(parents=True)
    (phase_dir / "master.csv").write_bytes(b"legacy")
    (phase_dir / "BUD_Phase01_QAQC_Log.xlsx").write_bytes(b"legacy-qaqc")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, legacy=True)
    source_manifest = next(runs.glob("*/run_manifest.json"))
    data = json.loads(source_manifest.read_text(encoding="utf-8"))
    data["phases"][0]["outputs"] = [
        value for value in data["phases"][0]["outputs"] if not value.endswith("_QAQC_Log.xlsx")
    ]
    source_manifest.write_text(json.dumps(data, indent=2), encoding="utf-8")

    result = publish(out, tmp_path / "staging", "old-runner", runs_root=runs)

    manifest = verify_publication_package(result.dest)
    assert manifest.phases[0].source_binding_mode == "LEGACY_PATH_ONLY"
    assert {output.path for output in manifest.phases[0].outputs} == {
        "Phase01/BUD_Phase01_QAQC_Log.xlsx",
        "Phase01/master.csv",
    }


def test_explicit_null_artifact_inventory_cannot_downgrade_to_legacy(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"sealed")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    source_manifest = next(runs.glob("*/run_manifest.json"))
    data = json.loads(source_manifest.read_text(encoding="utf-8"))
    data["phases"][0]["output_artifacts"] = None
    source_manifest.write_text(json.dumps(data, indent=2), encoding="utf-8")

    with pytest.raises(PublishError, match="output_artifacts is invalid"):
        publish(out, tmp_path / "staging", "null-inventory", runs_root=runs)


def test_pending_count_tampering_fails_even_with_recomputed_publication_id(tmp_path):
    out = tmp_path / "out"
    output = out / "03_Phase" / "evidence.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"evidence")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, pending={"03"})
    result = publish(out, tmp_path / "staging", "pending-tamper", runs_root=runs)

    def mutate(data: dict[str, object]) -> None:
        data["phases"][0]["pending_human_review_or_qaqc_count"] = 9  # ty: ignore[not-subscriptable]

    _tamper_manifest(result.dest, mutate)
    with pytest.raises(PublishError, match="gate provenance mismatch"):
        verify_publication_package(result.dest)


def test_source_artifact_metadata_tampering_fails_with_recomputed_id(tmp_path):
    out = tmp_path / "out"
    output = out / "02_Phase" / "derived.tif"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"derived")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "staging", "artifact-tamper", runs_root=runs)
    manifest = load_publication_manifest(result.dest)
    source_copy = result.dest / manifest.phases[0].source_run_manifest_path
    source_data = json.loads(source_copy.read_text(encoding="utf-8"))
    source_data["phases"][0]["output_artifacts"][0]["sha256"] = "f" * 64
    changed_bytes = (json.dumps(source_data, indent=2) + "\n").encode()
    source_copy.write_bytes(changed_bytes)
    (result.dest / "run_manifest.json").write_bytes(changed_bytes)
    changed_hash = hashlib.sha256(changed_bytes).hexdigest()

    def mutate(data: dict[str, object]) -> None:
        data["phases"][0]["source_run_manifest_sha256"] = changed_hash  # ty: ignore[not-subscriptable]
        data["compatibility_run_manifest"]["sha256"] = changed_hash  # ty: ignore[invalid-assignment]

    _tamper_manifest(result.dest, mutate)
    with pytest.raises(PublishError, match="source artifact identity mismatch"):
        verify_publication_package(result.dest)


def test_output_symlink_escape_is_rejected(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    external = tmp_path / "outside.csv"
    external.write_bytes(b"outside")
    _create_symlink_or_skip(output, external)
    runs = tmp_path / "runs"
    runs.mkdir()

    with pytest.raises(PublishError, match="symlink"):
        publish(out, tmp_path / "staging", "output-link", runs_root=runs)


def test_source_run_manifest_symlink_escape_is_rejected(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    manifest_path = next(runs.glob("*/run_manifest.json"))
    external = tmp_path / "outside-manifest.json"
    external.write_bytes(manifest_path.read_bytes())
    manifest_path.unlink()
    _create_symlink_or_skip(manifest_path, external)

    with pytest.raises(PublishError, match="symlink"):
        publish(out, tmp_path / "staging", "manifest-link", runs_root=runs)


@pytest.mark.parametrize("inside_package", [False, True])
def test_verification_rejects_substituted_output_symlink(tmp_path, inside_package):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")
    if inside_package:
        (output.parent / "peer.csv").write_bytes(b"master")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "staging", "package-link", runs_root=runs)
    verify_publication_package(result.dest)
    published = result.dest / "Phase01" / "master.csv"
    external = (
        result.dest / "Phase01" / "peer.csv" if inside_package else tmp_path / "same-bytes.csv"
    )
    if not inside_package:
        external.write_bytes(published.read_bytes())
    published.unlink()
    _create_symlink_or_skip(published, external)

    with pytest.raises(PublishError, match="symlink|escapes its expected root"):
        verify_publication_package(result.dest)
    assert external.read_bytes() == b"master"
    assert published.is_symlink()


def test_index_change_and_unexpected_file_are_rejected(tmp_path):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    first = publish(out, tmp_path / "one", "index", runs_root=runs)
    (first.dest / "INDEX.md").write_text("misleading status", encoding="utf-8")
    with pytest.raises(PublishError, match="INDEX.md"):
        verify_publication_package(first.dest)

    second = publish(out, tmp_path / "two", "extra", runs_root=runs)
    (second.dest / "unrecorded-report.pdf").write_bytes(b"unrecorded")
    with pytest.raises(PublishError, match="unexpected file"):
        verify_publication_package(second.dest)


def test_compatibility_manifest_change_is_rejected(tmp_path):
    out = tmp_path / "out"
    output = out / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"ranking")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    result = publish(out, tmp_path / "staging", "compat-tamper", runs_root=runs)
    (result.dest / "run_manifest.json").write_text("{}", encoding="utf-8")

    with pytest.raises(PublishError, match="compatibility root"):
        verify_publication_package(result.dest)


def test_unrelated_dry_run_is_never_the_compatibility_manifest(tmp_path):
    out = tmp_path / "out"
    output = out / "04_Phase" / "ranking.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"ranking")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out, phase_runs={"04": "aaa-selected"})
    dry_dir = runs / "zzz-dry-run"
    dry_dir.mkdir(parents=True)
    (dry_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "zzz-dry-run",
                "started_at": "2026-07-17T10:00:00+00:00",
                "finished_at": "2026-07-17T10:01:00+00:00",
                "dry_run": True,
                "phases": [],
            }
        ),
        encoding="utf-8",
    )

    result = publish(out, tmp_path / "staging", "compat-source", runs_root=runs)
    manifest = load_publication_manifest(result.dest)
    assert manifest.compatibility_run_manifest.run_id == "aaa-selected"
    assert json.loads((result.dest / "run_manifest.json").read_text())["run_id"] == "aaa-selected"


def test_publication_roots_must_not_overlap(tmp_path):
    out = tmp_path / "workspace" / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")
    runs = tmp_path / "workspace" / "runs"
    _bind_publication_outputs(runs, out)

    with pytest.raises(PublishError, match="must not overlap"):
        publish(out, tmp_path / "workspace", "recursive", runs_root=runs)


def test_publication_identity_changes_for_every_recorded_identity_group(tmp_path, monkeypatch):
    out = tmp_path / "out"
    output = out / "01_Phase" / "master.csv"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"master")
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    monkeypatch.setattr(
        "mining_pipeline.engine.publication.publish._git_commit_sha", lambda _root: "a" * 40
    )
    result = publish(out, tmp_path / "staging", "identity", runs_root=runs)
    manifest = load_publication_manifest(result.dest)
    phase = manifest.phases[0]
    output_record = phase.outputs[0]

    variants = [
        {"project": manifest.project.model_copy(update={"configuration_sha256": "b" * 64})},
        {"package_version": "9.9.9"},
        {"git_commit_sha": "c" * 40},
        {
            "phases": (
                phase.model_copy(
                    update={
                        "outputs": (
                            output_record.model_copy(update={"source_path": "01_Phase/other.csv"}),
                        )
                    }
                ),
            )
        },
        {"phases": (phase.model_copy(update={"source_run_id": "different-run"}),)},
        {"phases": (phase.model_copy(update={"source_binding_mode": "LEGACY_PATH_ONLY"}),)},
        {"phases": (phase.model_copy(update={"gate_state": "different-gate"}),)},
        {
            "phases": (
                phase.model_copy(
                    update={
                        "outputs": (
                            output_record.model_copy(
                                update={
                                    "sha256": "1" * 64,
                                    "source_sha256": "1" * 64,
                                }
                            ),
                        )
                    }
                ),
            )
        },
        {
            "phases": (
                phase.model_copy(
                    update={
                        "outputs": (
                            output_record.model_copy(
                                update={"transformation_id": "qgz-flat-datasource-rewrite-v1"}
                            ),
                        )
                    }
                ),
            )
        },
        {
            "compatibility_run_manifest": manifest.compatibility_run_manifest.model_copy(
                update={"sha256": "d" * 64}
            )
        },
        {"superseded_publication_id": f"pub-{'e' * 32}"},
    ]
    for update in variants:
        changed = publication_id_for(
            project=update.get("project", manifest.project),  # ty: ignore[invalid-argument-type]
            package_version=update.get("package_version", manifest.package_version),  # ty: ignore[invalid-argument-type]
            git_commit_sha=update.get("git_commit_sha", manifest.git_commit_sha),  # ty: ignore[invalid-argument-type]
            phases=update.get("phases", manifest.phases),  # ty: ignore[invalid-argument-type]
            package_status=manifest.package_status,
            compatibility_run_manifest=update.get(  # ty: ignore[invalid-argument-type]
                "compatibility_run_manifest", manifest.compatibility_run_manifest
            ),
            superseded_publication_id=update.get(  # ty: ignore[invalid-argument-type]
                "superseded_publication_id", manifest.superseded_publication_id
            ),
        )
        assert changed != manifest.publication_id


def test_publish_accepts_current_pipeline_run_manifest_contract(raw_archive):
    from mining_pipeline.pipeline import run_pipeline

    config, register, _raw = raw_archive
    source_run = run_pipeline(config, register, only=["00"], dry_run=False)

    result = publish(
        config.output_root,
        config.base_dir / "publication-staging",
        "phase00",
        runs_root=config.runs_root,
        project_config_path=config.base_dir / "config" / "areas" / "buduunkhad.json",
        run_id=source_run.run_id,
    )

    manifest = verify_publication_package(result.dest)
    assert manifest.included_phase_ids == ("00",)
    assert manifest.phases[0].source_binding_mode == "SHA256_BOUND"
    assert any(
        output.source_path.endswith("_Phase00_QAQC_Log.xlsx")
        for output in manifest.phases[0].outputs
    )
    assert manifest.phases[0].human_review_or_qaqc_pending is True
    assert manifest.phases[0].execution_mode.value == "automated"
    assert manifest.package_status == "HUMAN_REVIEW_PENDING"


def test_recomputed_publication_id_cannot_change_source_execution_mode(raw_archive):
    from mining_pipeline.pipeline import run_pipeline

    config, register, _raw = raw_archive
    source_run = run_pipeline(config, register, only=["00"], dry_run=False)
    result = publish(
        config.output_root,
        config.base_dir / "publication-mode-tamper",
        "phase00-mode-tamper",
        runs_root=config.runs_root,
        project_config_path=config.base_dir / "config" / "areas" / "buduunkhad.json",
        run_id=source_run.run_id,
    )

    def mutate(data: dict[str, object]) -> None:
        phases = data["phases"]
        assert isinstance(phases, list)
        assert isinstance(phases[0], dict)
        cast(dict[str, object], phases[0])["execution_mode"] = "support-evidence"

    _tamper_manifest(result.dest, mutate)
    with pytest.raises(
        PublishError, match="unreadable or invalid|execution-policy provenance mismatch"
    ):
        verify_publication_package(result.dest)


def test_publish_keeps_run_manifest_v2_0_compatibility(raw_archive):
    from mining_pipeline.pipeline import run_pipeline

    config, register, _raw = raw_archive
    source_run = run_pipeline(config, register, only=["00"], dry_run=False)
    source_manifest = config.runs_root / source_run.run_id / "run_manifest.json"
    data = json.loads(source_manifest.read_text(encoding="utf-8"))
    data["manifest_format_version"] = "2.0.0"
    data.pop("evidence_manifests", None)
    data.pop("source_phases", None)
    data.pop("execution_policy")
    data.pop("authorizations")
    data.pop("used_authorization_ids")
    for phase in data["phases"]:
        phase.pop("execution_mode")
        phase.pop("authorization_ids")
    source_manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    result = publish(
        config.output_root,
        config.base_dir / "publication-staging-v20",
        "phase00-v20",
        runs_root=config.runs_root,
        project_config_path=config.base_dir / "config" / "areas" / "buduunkhad.json",
        run_id=source_run.run_id,
    )

    manifest = verify_publication_package(result.dest)
    assert manifest.included_phase_ids == ("00",)
    assert manifest.phases[0].source_binding_mode == "SHA256_BOUND"


def test_run_isolated_publication_requires_one_exact_run(raw_archive):
    from mining_pipeline.pipeline import run_pipeline

    config, register, _raw = raw_archive
    run_pipeline(config, register, only=["00"], dry_run=False)

    with pytest.raises(PublishError, match="exact --run-id"):
        publish(
            config.output_root,
            config.base_dir / "publication-staging",
            "missing-run-id",
            runs_root=config.runs_root,
            project_config_path=config.base_dir / "config" / "areas" / "buduunkhad.json",
        )


def test_exact_run_publication_ignores_mutable_current_view_and_is_idempotent(raw_archive):
    from mining_pipeline.core.datasets.paths import phase_dir
    from mining_pipeline.pipeline import run_pipeline

    config, register, _raw = raw_archive
    source_run = run_pipeline(config, register, only=["00"], dry_run=False)
    source_artifact = source_run.phases[0].output_artifacts[0]
    run_file = config.runs_root / source_run.run_id / source_artifact.path
    relative_in_phase = Path(source_artifact.path).relative_to("phases", "00")
    current_file = phase_dir(config.output_root, "00") / relative_in_phase
    original = run_file.read_bytes()
    current_file.write_bytes(b"mutable compatibility view")

    kwargs = {
        "runs_root": config.runs_root,
        "project_config_path": config.base_dir / "config" / "areas" / "buduunkhad.json",
        "run_id": source_run.run_id,
    }
    first = publish(
        config.output_root,
        config.base_dir / "publication-staging",
        "exact-run",
        **kwargs,  # ty: ignore[invalid-argument-type]
    )
    first_manifest = verify_publication_package(first.dest)
    published = next(
        first.dest / output.path
        for output in first_manifest.phases[0].outputs
        if output.source_path == source_artifact.path
    )
    assert published.read_bytes() == original

    second = publish(
        config.output_root,
        config.base_dir / "publication-staging",
        "exact-run",
        **kwargs,  # ty: ignore[invalid-argument-type]
    )
    assert second.dest == first.dest
    assert load_publication_manifest(second.dest).publication_id == first_manifest.publication_id
    assert not list((config.base_dir / "publication-staging").glob(".p-*"))


def test_exact_run_publication_mutation_fails_without_partial_package(raw_archive):
    from mining_pipeline.pipeline import run_pipeline

    config, register, _raw = raw_archive
    source_run = run_pipeline(config, register, only=["00"], dry_run=False)
    artifact = source_run.phases[0].output_artifacts[0]
    source = config.runs_root / source_run.run_id / artifact.path
    source.write_bytes(source.read_bytes() + b"tampered")
    publish_root = config.base_dir / "publication-staging"

    with pytest.raises(PublishError, match="file seal is invalid"):
        publish(
            config.output_root,
            publish_root,
            "tampered-run",
            runs_root=config.runs_root,
            project_config_path=config.base_dir / "config" / "areas" / "buduunkhad.json",
            run_id=source_run.run_id,
        )

    assert not list(publish_root.glob("*Deliverables_tampered-run"))
    assert not list(publish_root.glob(".p-*"))


def test_package_version_authorities_are_synchronized():
    import tomllib

    from mining_pipeline import __version__

    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["version"] == __version__


def test_publish_cli_keeps_existing_options_and_adds_repeatable_source_run_selector():
    from click import unstyle
    from typer.testing import CliRunner

    from mining_pipeline.cli import app

    result = CliRunner().invoke(app, ["publish", "--help"])
    help_text = unstyle(result.stdout)

    assert result.exit_code == 0
    assert "--label" in help_text
    assert "--supersedes" in help_text
    assert "--source-run" in help_text
    assert "--run-id" in help_text


def test_publication_folder_is_named_for_the_publishing_area():
    """Two areas must not publish into one folder named after whichever came first.

    The name was the constant ``Buduunkhad_Deliverables_<label>`` regardless of who was
    publishing, so Sant's package would have landed inside a folder named for Buduunkhad. The
    register prefix is what every deliverable filename in the package already carries.
    """

    from mining_pipeline.engine.publication.publish import _deliverables_dir_name

    buduunkhad = _deliverables_dir_name(Path("config/areas/buduunkhad.json"), "r1")
    sant = _deliverables_dir_name(Path("config/areas/nergui_undur-sant.json"), "r1")

    assert buduunkhad == "XV-023222_Buduunkhad_Deliverables_r1"
    assert sant == "XV-023099_Nergui_Undur_Deliverables_r1"
    assert buduunkhad != sant
    # An unreadable configuration must not borrow some other area's identity.
    assert _deliverables_dir_name(Path("no/such/area.json"), "r1") == "Deliverables_r1"


def test_staging_and_install_agree_on_the_publication_folder(tmp_path, monkeypatch):
    """The installer looks for exactly the directory the assembler wrote.

    These are two call sites that have to produce one string. They were two literals; a rename
    that reached one and missed the other would leave publish unable to find its own staging.
    """

    from mining_pipeline.engine.publication import publish as publish_module

    seen: list[str] = []
    original = publish_module._deliverables_dir_name

    def recording(project_config_path: Path | None, label: str) -> str:
        name = original(project_config_path, label)
        seen.append(name)
        return name

    monkeypatch.setattr(publish_module, "_deliverables_dir_name", recording)
    out = tmp_path / "out"
    out.mkdir()
    _make_output(out)
    runs = tmp_path / "runs"
    _bind_publication_outputs(runs, out)
    publish(
        out,
        tmp_path / "publish",
        "agree",
        runs_root=runs,
        project_config_path=Path("config/areas/nergui_undur-sant.json"),
    )

    assert len(seen) >= 2, "both the install and the assembly should derive the name"
    assert len(set(seen)) == 1, f"call sites disagreed on the folder name: {sorted(set(seen))}"
    assert seen[0].startswith("XV-023099_Nergui_Undur_Deliverables_")
