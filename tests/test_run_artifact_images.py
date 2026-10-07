"""Scientific image outputs retain their byte identities through managed delivery."""

import hashlib
import json
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    is_publishable_relative,
    reconcile_declared_output_artifacts,
)
from mining_pipeline.engine.storage.run_storage import (
    RunLayout,
    RunStorageError,
    resolve_source_phase,
    seal_and_finalize_phase,
)


def _image_run(tmp_path, suffix):
    layout = RunLayout(tmp_path / "runs", "scientific-image-run")
    layout.initialize(resume=False)
    stage = layout.staging_phase("11")
    stage.mkdir()
    image = stage / ("contractor-section" + suffix)
    payload = b"literal captured contractor image bytes"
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


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".png", ".vrt"])
def test_publication_recovers_historical_sealed_outputs_and_verifies_copied_source(
    tmp_path, project, suffix
):
    from mining_pipeline.engine.publication.publish import (
        PublishError,
        publish,
        verify_publication_package,
    )

    config, _register, _base = project
    layout, image, payload, manifest = _image_run(tmp_path, suffix)
    manifest["phases"][0]["output_artifacts"] = []
    layout.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    original_manifest = layout.manifest_path.read_bytes()
    output_root = tmp_path / "current-outputs"
    output_root.mkdir()
    result = publish(
        output_root,
        tmp_path / "publication",
        "scientific-images",
        runs_root=layout.runs_root,
        run_id=layout.run_id,
        project_config_path=config.base_dir / "config/areas/buduunkhad.json",
    )
    publication = verify_publication_package(result.dest)
    assert publication.included_phase_ids == ("11",)
    assert publication.phases[0].source_binding_mode == "SHA256_BOUND"
    published = publication.phases[0].outputs[0]
    assert published.source_sha256 == hashlib.sha256(payload).hexdigest()
    assert (result.dest / published.path).read_bytes() == payload
    assert image.read_bytes() == payload
    assert layout.manifest_path.read_bytes() == original_manifest
    (result.dest / published.path).write_bytes(b"changed delivered bytes")
    with pytest.raises(PublishError, match="changed|mismatch"):
        verify_publication_package(result.dest)


def test_publication_cannot_recover_image_without_its_historical_seal(tmp_path, project):
    from mining_pipeline.engine.publication.publish import PublishError, publish

    config, _register, _base = project
    layout, _image, _payload, manifest = _image_run(tmp_path, ".jpg")
    manifest["phases"][0]["output_artifacts"] = []
    manifest["phases"][0]["sealed_files"] = []
    layout.manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    output_root = tmp_path / "current-outputs"
    output_root.mkdir()
    with pytest.raises(PublishError, match="output_artifacts is invalid"):
        publish(
            output_root,
            tmp_path / "publication",
            "unsealed-image",
            runs_root=layout.runs_root,
            run_id=layout.run_id,
            project_config_path=config.base_dir / "config/areas/buduunkhad.json",
        )
