"""Scientific image outputs retain their byte identities through managed delivery."""

import hashlib
import io
import json
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    is_publishable_relative,
    reconcile_declared_output_artifacts,
    sha256_file,
)
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.engine.storage.run_manifest import resolve_source_phase
from mining_pipeline.engine.storage.run_storage import (
    RunLayout,
    seal_and_finalize_phase,
)


def _image_run(tmp_path, suffix):
    layout = RunLayout(tmp_path / "runs", "scientific-image-run")
    layout.initialize(resume=False)
    stage = layout.staging_phase("11")
    stage.mkdir()
    image = stage / ("contractor-section" + suffix)
    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", (3, 2), color=(12, 34, 56)).save(stream, format="PNG")
    payload = stream.getvalue()
    image.write_bytes(payload)
    final, outputs, sealed = seal_and_finalize_phase(layout, "11", [image])
    phase = {
        "phase_id": "11",
        "status": "ok",
        "error": "",
        "qaqc_passed": True,
        "qaqc_pending": False,
        "pending_human_review_or_qaqc_count": 0,
        "gate": {"status": "go", "overridden": False, "provisional": False},
        "outputs": [path.relative_to(layout.run_dir).as_posix() for path in final],
        "output_artifacts": [row.model_dump(mode="json") for row in outputs],
        "sealed_files": [row.model_dump(mode="json") for row in sealed],
    }
    manifest = {
        "manifest_format_version": "2.0.0",
        "run_layout_version": "run-isolated-v1",
        "run_id": layout.run_id,
        "execution_identity": {},
        "started_at": "2026-01-01T00:00:00+00:00",
        "finished_at": "2026-01-01T00:01:00+00:00",
        "dry_run": False,
        "error": "",
        "selected_phases": ["11"],
        "phases": [phase],
    }
    layout.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    return layout, final[0], payload, manifest


@pytest.mark.parametrize("suffix", [".jpg", ".JPEG", ".png"])
def test_public_image_seal_manifest_and_resolver_preserve_original_bytes(tmp_path, suffix):
    layout, image, payload, manifest = _image_run(tmp_path, suffix)
    before_manifest = layout.manifest_path.read_bytes()
    resolved = resolve_source_phase(layout.runs_root, "11", layout.run_id, require_advance=True)
    expected = {
        "path": "phases/11/contractor-section" + suffix,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }
    assert manifest["phases"][0]["output_artifacts"] == [expected]
    assert [row.model_dump(mode="json") for row in resolved.output_artifacts] == [expected]
    assert image.read_bytes() == payload
    assert layout.manifest_path.read_bytes() == before_manifest


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".PNG"])
def test_historical_declared_image_omission_resolves_without_rewriting_manifest(tmp_path, suffix):
    layout, image, payload, manifest = _image_run(tmp_path, suffix)
    manifest["phases"][0]["output_artifacts"] = []
    layout.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    before_manifest = layout.manifest_path.read_bytes()
    resolved = resolve_source_phase(layout.runs_root, "11", layout.run_id, require_advance=True)
    assert len(resolved.output_artifacts) == 1
    assert resolved.output_artifacts[0].sha256 == hashlib.sha256(payload).hexdigest()
    assert layout.manifest_path.read_bytes() == before_manifest
    assert image.read_bytes() == payload
    image.write_bytes(b"changed image")
    with pytest.raises(RunStorageError, match="changed"):
        resolve_source_phase(layout.runs_root, "11", layout.run_id, require_advance=True)


def test_image_recovery_requires_matching_sealed_identity_and_narrow_known_types():
    image = RunOutputArtifact(path="phases/11/section.jpg", sha256="a" * 64, size_bytes=1)
    altered = image.model_copy(update={"sha256": "b" * 64})
    unknown = image.model_copy(update={"path": "phases/11/section.exe"})
    for declared, outputs, sealed in (
        ([image.path], (), ()),
        ([image.path], (image,), (altered,)),
        ([unknown.path], (), (unknown,)),
        ([image.path, image.path], (), (image,)),
        ([image.path], (image,), (image, image)),
    ):
        with pytest.raises(ArtifactSealError, match="inconsistent"):
            reconcile_declared_output_artifacts(declared, outputs, sealed)


def test_working_copy_images_remain_inputs_and_undeclared_images_cannot_be_published(tmp_path):
    assert not is_publishable_relative(Path("00_Input_Working_Copy/source.jpg"))
    assert not is_publishable_relative(Path("08_Supplementary_Source_Documents/source.png"))
    assert not is_publishable_relative(Path("unrecognized.webp"))
    layout = RunLayout(tmp_path / "runs", "unrecorded-image-run")
    layout.initialize(resume=False)
    stage = layout.staging_phase("11")
    stage.mkdir()
    recorded = stage / "recorded.csv"
    recorded.write_text("quantity,unit\n1,m\n", encoding="utf8")
    (stage / "unrecorded.jpg").write_bytes(b"unrecorded scientific deliverable")
    with pytest.raises(RunStorageError, match="unrecorded"):
        seal_and_finalize_phase(layout, "11", [recorded])
    assert stage.is_dir() and not layout.sealed_phase("11").exists()


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".png"])
def test_export_recovers_historical_sealed_images_without_rewriting_the_source(
    tmp_path, project, suffix
):
    from mining_pipeline.engine.publication.deliverables import (
        DeliverablesError,
        export_run,
        verify_delivery,
    )

    config, _register, _base = project
    layout, image, payload, manifest = _image_run(config.runs_root.parent, suffix)
    manifest["phases"][0]["output_artifacts"] = []
    layout.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    original_manifest = layout.manifest_path.read_bytes()
    destination = export_run(config, layout.run_id, tmp_path / "delivery")
    document = verify_delivery(destination)
    record = next(row for row in document["files"] if row.get("phase_id") == "11")
    assert record["source_sha256"] == hashlib.sha256(payload).hexdigest()
    assert (destination / record["path"]).read_bytes() == payload
    assert image.read_bytes() == payload
    assert layout.manifest_path.read_bytes() == original_manifest
    (destination / record["path"]).write_bytes(b"changed delivered bytes")
    with pytest.raises(DeliverablesError, match="changed"):
        verify_delivery(destination)


def test_export_cannot_recover_an_image_without_its_historical_seal(tmp_path, project):
    from mining_pipeline.engine.publication.deliverables import export_run

    config, _register, _base = project
    layout, _image, _payload, manifest = _image_run(config.runs_root.parent, ".jpg")
    manifest["phases"][0]["output_artifacts"] = []
    manifest["phases"][0]["sealed_files"] = []
    layout.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    with pytest.raises(RunStorageError, match="inventory is inconsistent"):
        export_run(config, layout.run_id, tmp_path / "delivery")


@pytest.mark.parametrize("suffix", [".html", ".js", ".npz", ".ply", ".obj"])
def test_explicit_native_scientific_outputs_are_all_sealed(tmp_path, suffix):
    layout = RunLayout(tmp_path / "runs", "native-science")
    layout.initialize()
    stage = layout.staging_phase("11")
    stage.mkdir()
    native = stage / ("scientific" + suffix)
    native.write_bytes(b"native scientific payload")
    final, artifacts, sealed = seal_and_finalize_phase(layout, "11", [native])
    assert len(artifacts) == len(sealed) == 1
    assert artifacts[0].sha256 == sha256_file(final[0])
