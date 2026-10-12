import json

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.scene_viewer import _local_reference, open_scene


def _sealed_scene(project, monkeypatch, *, epsg=32649):
    config, register, work = project
    payload = {
        "epsg": epsg,
        "origin": [685524, 5452380, 1500],
        "drillholes": [
            {
                "id": "DDH-01",
                "kind": "proposed",
                "e": 685524,
                "n": 5452380,
                "z": 1500,
                "e1": 685524,
                "n1": 5452380,
                "z1": 1400,
                "depth_m": 100,
                "path_basis": "Straight design",
            }
        ],
    }

    class ScenePhase(Phase):
        id = "06"
        name = "Projected scene fixture"
        mode = "build"
        consumes_raw_archive = False
        custom_subfolders = []

        def run(self, ctx):
            scene = ctx.phase_dir(self.id) / "planned scene.json"
            scene.write_text(json.dumps(payload), encoding="utf8")
            return PhaseResult(self.id, outputs=[scene])

        def qaqc(self, ctx):
            report = new_report(self.id, self.name)
            report.add("Scene fixture", "Recorded design retained", decision=Decision.PASS)
            return report

    monkeypatch.setattr("mining_pipeline.pipeline.build_registry", lambda *_: [ScenePhase()])
    manifest = run_pipeline(config, register, only=["06"], run_id="scene", dry_run=False)
    assert not manifest.error, manifest.error
    layout = RunLayout(config.runs_root, manifest.run_id)
    return config, work / "config/areas/buduunkhad.json", layout


def test_cli_renders_a_supported_sealed_projected_drill_scene(project, monkeypatch, tmp_path):
    _config, config_path, layout = _sealed_scene(project, monkeypatch)
    before = {path: sha256_file(path) for path in layout.run_dir.rglob("*") if path.is_file()}
    image = tmp_path / "nested" / "view.png"
    result = CliRunner().invoke(
        app,
        [
            "inspect",
            layout.run_id,
            "--config",
            str(config_path),
            "--artifact",
            "phases/06/planned scene.json",
            "--viewer",
            "native",
            "--snapshot",
            str(image),
        ],
    )
    assert result.exit_code == 0, result.output
    from PIL import Image

    with Image.open(image) as rendered:
        assert rendered.getbbox() is not None
        colours = rendered.convert("RGB").getcolors(rendered.width * rendered.height)
        assert colours is not None
        assert len(colours) > 2, (
            "Native renderer must produce visible scene geometry, not an empty image"
        )
    assert before == {path: sha256_file(path) for path in before}
    load_run_manifest(layout)


@pytest.mark.parametrize(
    "value", ["https://example.org/x.json", "file:///x.json", "x.json?x=1", "x.json#data"]
)
def test_native_reference_rejects_external_or_ambiguous_urls(tmp_path, value):
    with pytest.raises(ValueError, match="local file"):
        _local_reference(tmp_path, value)


def test_native_reference_preserves_windows_and_portable_unicode_paths(tmp_path):
    assert (
        _local_reference(tmp_path, "folder%20name/%D0%BA%D0%B5%D1%80%D0%BD.json")
        == tmp_path / "folder name" / "керн.json"
    )
    assert _local_reference(tmp_path, str(tmp_path / "absolute.json")) == tmp_path / "absolute.json"


def test_cli_rejects_unknown_crs_as_a_clear_failure(project, monkeypatch, tmp_path):
    _config, config_path, layout = _sealed_scene(project, monkeypatch, epsg=None)
    image = tmp_path / "view.png"
    result = CliRunner().invoke(
        app,
        [
            "inspect",
            layout.run_id,
            "--config",
            str(config_path),
            "--artifact",
            "phases/06/planned scene.json",
            "--viewer",
            "native",
            "--snapshot",
            str(image),
        ],
    )
    assert result.exit_code == 2
    assert "declared EPSG CRS" in result.output
    assert not image.exists()
    assert not result.exception or isinstance(result.exception, SystemExit)


@pytest.mark.parametrize("storage", ["raw_root", "runs_root"])
def test_inspection_snapshot_cannot_edit_source_or_run_storage(project, monkeypatch, storage):
    config, config_path, layout = _sealed_scene(project, monkeypatch)
    image = getattr(config, storage) / "snapshot.png"
    monkeypatch.setattr(
        "mining_pipeline.products.scene_viewer.open_scene",
        lambda *_a, **_k: pytest.fail("Protected snapshot reached the renderer"),
    )
    result = CliRunner().invoke(
        app,
        [
            "inspect",
            layout.run_id,
            "--config",
            str(config_path),
            "--artifact",
            "phases/06/planned scene.json",
            "--viewer",
            "native",
            "--snapshot",
            str(image),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "snapshot destination overlaps raw or run storage" in result.output
    assert not image.exists()
    load_run_manifest(layout)


@pytest.mark.parametrize(
    "selectors",
    [[], ["--artifact", "phases/06/planned scene.json"], ["--viewer", "native"]],
)
def test_inspection_snapshot_requires_native_artifact_selectors(tmp_path, selectors):
    result = CliRunner().invoke(
        app, ["inspect", "scene", *selectors, "--snapshot", str(tmp_path / "view.png")]
    )
    assert result.exit_code == 2, result.output
    assert "--snapshot requires --viewer native and --artifact" in result.output


def test_local_scene_does_not_invent_missing_native_exports(tmp_path):
    scene = tmp_path / "local.json"
    scene.write_text(json.dumps({"coordinate_mode": "local_hole", "drillholes": []}))
    with pytest.raises(ValueError, match="explicit native_drill_export"):
        open_scene(scene, snapshot=tmp_path / "view.png")
