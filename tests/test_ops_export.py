"""Exports name every gap: failed phases, missing inputs, retired reports and known gaps."""

from __future__ import annotations

import json

import numpy as np
from pypdf import PdfReader
from rasterio.transform import from_origin
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.engine.input_snapshot import (
    InputCandidate,
    InputHashCache,
    InputStatus,
    build_input_snapshot,
)
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.engine.storage.run_manifest import PhaseOutcome, RunManifest
from tests.helpers.rasters import write_raster as _write_test_raster


def test_run_gaps_name_failed_phases_unexecuted_selections_and_missing_inputs(tmp_path):
    with InputHashCache(tmp_path / "hashes.sqlite") as cache:
        snapshot = build_input_snapshot(
            "06",
            (
                InputCandidate(
                    "phase06_pxrf",
                    "D:/field/pxrf.xlsx",
                    status=InputStatus.MISSING,
                    reason="configured scientific input does not exist",
                ),
            ),
            cache=cache,
        )
    manifest = RunManifest(
        "gap-run",
        "2026-10-12T00:00:00+00:00",
        False,
        False,
        ["05", "06", "07"],
        phases=[
            PhaseOutcome("05", "Drone", "orchestrate", ExecutionMode.AUTOMATED, "ok"),
            PhaseOutcome(
                "06",
                "pXRF",
                "orchestrate",
                ExecutionMode.AUTOMATED,
                "error",
                error="ValueError: no calibrated readings",
            ),
        ],
        input_snapshots=[snapshot],
    )

    gaps = deliverables.run_gaps(manifest)

    assert any("Phase 06" in gap and "no calibrated readings" in gap for gap in gaps)
    assert any("Phase 07" in gap and "not executed" in gap for gap in gaps)
    assert any("D:/field/pxrf.xlsx" in gap and "missing" in gap for gap in gaps)
    assert not any("Phase 05" in gap for gap in gaps)


def test_export_lists_retired_reports_known_gaps_and_full_record_location(project, monkeypatch):
    from mining_pipeline.products import ortho_previews

    cfg, _register, work = project
    config_path = work / "config/areas/buduunkhad.json"
    document = json.loads(config_path.read_text(encoding="utf8"))
    document["known_gaps"] = ["KNOWNGAPX: no chain-of-custody record exists."]
    config_path.write_text(json.dumps(document), encoding="utf8")
    source = work / "camera" / "overview.tif"
    source.parent.mkdir()
    _write_test_raster(
        source,
        width=8,
        height=8,
        count=3,
        dtype="uint8",
        crs=f"EPSG:{cfg.target_epsg}",
        transform=from_origin(314000, 5096000, 0.5, 0.5),
        values=np.full((3, 8, 8), 120, dtype="uint8"),
    )
    original = ortho_previews.write_package

    def write_package(sources, output, **kwargs):
        paths = original(sources, output, **kwargs)
        (output / "Legacy_Summary.pdf").write_bytes(b"%PDF-1.4 retired summary")
        return paths

    monkeypatch.setattr(ortho_previews, "write_package", write_package)
    spec = work / "previews.json"
    spec.write_text(json.dumps({"inputs": {"sources": {"L": str(source)}}}))
    runner = CliRunner()
    config = ["--config", str(config_path)]
    result = runner.invoke(
        app,
        ["run", *config, "--workflow", "terrain.previews", "--spec", str(spec), "--run-id", "x1"],
    )
    assert result.exit_code == 0, result.output
    destination = work / "exported"
    result = runner.invoke(app, ["export", "x1", *config, "--destination", str(destination)])
    assert result.exit_code == 0, result.output

    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf8"))
    gaps = "\n".join(manifest["gaps"])
    assert "KNOWNGAPX" in gaps
    assert "Legacy_Summary.pdf" in gaps
    assert not any(
        row["path"].endswith(".pdf") and row["path"] != "report.pdf" for row in manifest["files"]
    )
    text = "\n".join(page.extract_text() for page in PdfReader(destination / "report.pdf").pages)
    assert "KNOWNGAPX" in text and "Legacy_Summary.pdf" in text


def test_export_verifies_the_run_record_once(project, monkeypatch):
    cfg, _register, work = project
    source = work / "camera" / "overview.tif"
    source.parent.mkdir()
    _write_test_raster(
        source,
        width=8,
        height=8,
        count=3,
        dtype="uint8",
        crs=f"EPSG:{cfg.target_epsg}",
        transform=from_origin(314000, 5096000, 0.5, 0.5),
        values=np.full((3, 8, 8), 120, dtype="uint8"),
    )
    spec = work / "previews.json"
    spec.write_text(json.dumps({"inputs": {"sources": {"L": str(source)}}}))
    config = ["--config", str(work / "config/areas/buduunkhad.json")]
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["run", *config, "--workflow", "terrain.previews", "--spec", str(spec), "--run-id", "x2"],
    )
    assert result.exit_code == 0, result.output
    calls = []
    original = deliverables.load_run_manifest

    def counted(layout, **kwargs):
        if kwargs.get("verify", True):
            calls.append(layout.run_id)
        return original(layout, **kwargs)

    monkeypatch.setattr(deliverables, "load_run_manifest", counted)
    deliverables.export_run(cfg, "x2", work / "exported")
    assert calls == ["x2"]
