"""Verified transfer of curated results to a synced external folder."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from mining_pipeline.core.datasets import directory_transaction
from mining_pipeline.engine.publication import results_upload as results_upload_module
from mining_pipeline.engine.publication.results_upload import (
    RESULTS_UPLOAD_DIRECTORY_NAME,
    ResultsUploadError,
    upload_results_view,
)
from mining_pipeline.engine.publication.results_view import materialize_results_view
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.qgis_project import read_qgz_layers


def _create_directory_symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"operating system cannot create the required symlink: {exc}")


def test_upload_results_is_complete_portable_and_idempotent(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00", "01"], dry_run=False)
    curated = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )
    upload_root = config.base_dir / "drive-upload"

    first = upload_results_view(curated.root, upload_root)
    (first.destination / "desktop.ini").write_text("Drive shell metadata", encoding="utf-8")
    (first.destination / "01_master_gis" / "desktop.ini").write_text(
        "Drive shell metadata",
        encoding="utf-8",
    )
    repeated = upload_results_view(curated.root, upload_root)

    assert first.created is True
    assert repeated.created is False
    assert repeated.destination == first.destination
    assert repeated.manifest == first.manifest
    assert first.destination.name == RESULTS_UPLOAD_DIRECTORY_NAME
    assert [path.name for path in upload_root.iterdir() if path.is_dir()] == [
        RESULTS_UPLOAD_DIRECTORY_NAME
    ]
    destination_root = first.destination.resolve()
    for qgz in first.destination.rglob("*.qgz"):
        for layer in read_qgz_layers(qgz):
            datasource = Path(layer["datasource"].partition("|")[0])
            resolved = (qgz.parent / datasource).resolve(strict=True)
            resolved.relative_to(destination_root)


@pytest.mark.parametrize("failed_move", [1, 2, 3])
def test_locked_upload_preserves_originals_when_backup_move_fails(
    tmp_path, monkeypatch, failed_move
):
    destination, staging = tmp_path / "destination", tmp_path / "staging"
    destination.mkdir()
    staging.mkdir()
    expected = {f"{i}.txt": f"original {i}" for i in range(3)}
    for name, value in expected.items():
        (destination / name).write_text(value)
    original = Path.rename
    calls = 0

    def fail_move(path, target):
        nonlocal calls
        if path.parent == destination:
            calls += 1
            if calls == failed_move:
                raise PermissionError("backup move failed")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", fail_move)
    monkeypatch.setattr(results_upload_module, "_verify_uploaded", lambda *args: None)
    with pytest.raises(PermissionError, match="backup move failed"):
        results_upload_module._replace_locked_root(
            staging, destination, Mock(spec=results_upload_module.ResultsViewManifest)
        )
    assert {p.name: p.read_text() for p in destination.iterdir()} == expected


def test_upload_results_rejects_changed_existing_destination(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)
    curated = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )
    uploaded = upload_results_view(curated.root, config.base_dir / "drive-upload")
    changed = next(
        uploaded.destination / record.path
        for record in uploaded.manifest.files
        if record.transformation is None
    )
    changed.write_bytes(changed.read_bytes() + b"changed")

    with pytest.raises(ResultsUploadError, match="uploaded result changed"):
        upload_results_view(curated.root, config.base_dir / "drive-upload")


def test_upload_results_replaces_the_single_current_directory(raw_archive):
    config, register, _raw = raw_archive
    first_run = run_pipeline(config, register, only=["00"], dry_run=False)
    first = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results-first",
        run_id=first_run.run_id,
    )
    upload_root = config.base_dir / "drive-upload"
    first_upload = upload_results_view(first.root, upload_root)

    second_run = run_pipeline(config, register, only=["00"], dry_run=False)
    second = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results-second",
        run_id=second_run.run_id,
    )
    second_upload = upload_results_view(second.root, upload_root)

    assert second_upload.created is True
    assert second_upload.destination == first_upload.destination
    assert second_upload.manifest == second.manifest
    assert second_upload.manifest != first_upload.manifest
    assert [path.name for path in upload_root.iterdir() if path.is_dir()] == [
        RESULTS_UPLOAD_DIRECTORY_NAME
    ]


def test_upload_results_restores_previous_directory_when_replacement_fails(
    raw_archive,
    monkeypatch,
):
    config, register, _raw = raw_archive
    first_run = run_pipeline(config, register, only=["00"], dry_run=False)
    first = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results-first",
        run_id=first_run.run_id,
    )
    upload_root = config.base_dir / "drive-upload"
    original = upload_results_view(first.root, upload_root)
    second_run = run_pipeline(config, register, only=["00"], dry_run=False)
    second = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results-second",
        run_id=second_run.run_id,
    )
    real_replace = directory_transaction.os.replace

    def fail_install(source, destination):
        if Path(source).name.startswith(".u-") and Path(destination).name == "Buduunkhad":
            raise OSError("synthetic install failure")
        return real_replace(source, destination)

    monkeypatch.setattr(directory_transaction.os, "replace", fail_install)
    with pytest.raises(ResultsUploadError, match="synthetic install failure"):
        upload_results_view(second.root, upload_root)

    restored = upload_results_view(first.root, upload_root)
    assert restored.created is False
    assert restored.destination == original.destination
    assert restored.manifest == original.manifest
    assert not any(path.name.startswith((".u-", ".b-")) for path in upload_root.iterdir())


def test_upload_results_rejects_protected_destination(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)
    curated = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )

    with pytest.raises(ResultsUploadError, match="must not overlap"):
        upload_results_view(
            curated.root,
            config.raw_root,
            protected_roots=(config.raw_root,),
        )
    nested_destination = curated.root / "unexpected-upload"
    with pytest.raises(ResultsUploadError, match="must not overlap"):
        upload_results_view(curated.root, nested_destination)
    assert not nested_destination.exists()


def test_upload_results_rejects_symlinked_external_roots(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)
    curated = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )
    external = config.base_dir / "external"
    external.mkdir()
    upload_link = config.base_dir / "upload-link"
    protected_link = config.base_dir / "protected-link"
    _create_directory_symlink_or_skip(upload_link, external)
    _create_directory_symlink_or_skip(protected_link, config.raw_root)

    with pytest.raises(ResultsUploadError, match="upload root must not use a symlink"):
        upload_results_view(curated.root, upload_link)
    with pytest.raises(ResultsUploadError, match="protected root must not use a symlink"):
        upload_results_view(
            curated.root,
            external,
            protected_roots=(protected_link,),
        )


def test_upload_results_namespaces_another_exploration_area(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)
    curated = materialize_results_view(
        project_name="Nergui Undur",
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )

    uploaded = upload_results_view(curated.root, config.base_dir / "multi-project-results")

    assert uploaded.destination.name == "Nergui Undur"
    assert uploaded.manifest.project_name == "Nergui Undur"


def test_verified_local_mirror_can_feed_the_drive_copy(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)
    curated = materialize_results_view(
        project_name=config.project.name,
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )
    mirrored = upload_results_view(curated.root, config.base_dir / "local-results")
    (mirrored.destination / "desktop.ini").write_text("Windows shell metadata", encoding="utf-8")

    uploaded = upload_results_view(mirrored.destination, config.base_dir / "drive-results")

    assert uploaded.manifest == mirrored.manifest
    assert uploaded.destination.name == config.project.name


def test_upload_results_rejects_unsafe_project_directory_name(raw_archive):
    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00"], dry_run=False)
    curated = materialize_results_view(
        project_name="../another-project",
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )

    upload_root = config.base_dir / "multi-project-results"
    with pytest.raises(ResultsUploadError, match="safe directory name"):
        upload_results_view(curated.root, upload_root)
    assert not upload_root.exists()


def test_reader_written_sidecars_do_not_fail_verification(raw_archive):
    """Opening the results must not break them.

    The curated view is both the verified copy and the copy a geologist opens, and opening it
    writes to it: GDAL caches raster statistics beside a raster as ``<name>.aux.xml`` the first
    time QGIS renders it. Failing the integrity check because someone looked at the data would
    make the check something to route around.
    """

    config, register, _raw = raw_archive
    run = run_pipeline(config, register, only=["00", "01"], dry_run=False)
    curated = materialize_results_view(
        project_name=config.project.name,
        storage_path=str(config.storage_path),
        raw_root=config.raw_root,
        output_root=config.output_root,
        runs_root=config.runs_root,
        results_root=config.base_dir / "results",
        run_id=run.run_id,
    )
    upload_root = config.base_dir / "drive-upload"
    first = upload_results_view(curated.root, upload_root)

    # QGIS renders a delivered raster; GDAL writes its statistics cache alongside it.
    delivered = next(first.destination.rglob("*.gpkg"), None) or next(
        path for path in first.destination.rglob("*") if path.is_file()
    )
    delivered.with_suffix(delivered.suffix + ".aux.xml").write_text(
        "<PAMDataset></PAMDataset>", encoding="utf-8"
    )

    # Re-uploading the same view still verifies rather than reporting a changed inventory.
    again = upload_results_view(curated.root, upload_root)
    assert again.destination == first.destination


def test_a_declared_output_is_never_excused_as_a_sidecar(tmp_path):
    """The exemption applies only to files the manifest never declared."""

    from mining_pipeline.engine.publication.results_upload import _is_reader_artifact

    assert _is_reader_artifact(Path("x/Drone_DTM.tif.aux.xml"))
    assert _is_reader_artifact(Path("x/desktop.ini"))
    assert not _is_reader_artifact(Path("x/Drone_DTM.tif"))
    assert not _is_reader_artifact(Path("x/report.docx"))
