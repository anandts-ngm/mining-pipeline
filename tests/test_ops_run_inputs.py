"""Delivery inputs inside the runs root resolve by run ID to a verified sealed phase."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.storage.run_storage import RunLayout, RunStorageError
from mining_pipeline.engine.workflows.operations import resolve_operation
from tests.helpers.terrain_operation import terrain_operation


def _sealed_terrain_run(cfg, work, run_id="sealed-terrain"):
    spec = terrain_operation(work, cfg.target_epsg)
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--workflow",
            "terrain.process",
            "--spec",
            str(spec),
            "--run-id",
            run_id,
        ],
    )
    assert result.exit_code == 0, result.output
    return RunLayout(cfg.runs_root, run_id)


def _bound(cfg, register, work, terrain_run):
    path = work / "consumer.json"
    path.write_text(json.dumps({"inputs": {"terrain_run": terrain_run}}))
    operation = resolve_operation("remote-sensing.review", path)
    operation.bind_context(cfg, register)
    return operation


def test_run_id_resolves_to_the_sealed_phase_and_is_recorded(project):
    cfg, register, work = project
    layout = _sealed_terrain_run(cfg, work)

    by_id = _bound(cfg, register, work, layout.run_id)
    by_path = _bound(cfg, register, work, str(layout.sealed_phase("02") / "scientific"))

    expected = (layout.sealed_phase("02") / "scientific").resolve()
    assert by_id.path("terrain_run") == by_path.path("terrain_run") == expected
    record = by_id.sealed_run_inputs["terrain_run"]
    assert record["run_id"] == layout.run_id and record["phase_id"] == "02"
    assert record["workflow"] == "terrain.process"


def test_tampered_or_unsealed_run_folders_are_rejected(project):
    cfg, register, work = project
    layout = _sealed_terrain_run(cfg, work)
    with pytest.raises(ValueError, match="sealed phase"):
        _bound(cfg, register, work, str(layout.run_dir / "logs"))
    product = next((layout.sealed_phase("02") / "scientific").rglob("*.tif"))
    product.write_bytes(product.read_bytes() + b"changed")
    with pytest.raises(RunStorageError, match="changed"):
        _bound(cfg, register, work, layout.run_id)
