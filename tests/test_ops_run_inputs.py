"""Delivery inputs inside the runs root resolve by run ID to a verified sealed phase."""

from __future__ import annotations

import json

import numpy as np
import pytest
from rasterio.transform import from_origin
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.storage.run_storage import RunLayout, RunStorageError
from mining_pipeline.engine.workflows.operations import resolve_operation
from tests.helpers.rasters import write_raster as _write_test_raster


def _sealed_preview_run(cfg, work, run_id="sealed-previews"):
    source = work / "camera" / "overview.tif"
    source.parent.mkdir(exist_ok=True)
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
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--workflow",
            "terrain.previews",
            "--spec",
            str(spec),
            "--run-id",
            run_id,
        ],
    )
    assert result.exit_code == 0, result.output
    return RunLayout(cfg.runs_root, run_id)


def _bound(cfg, register, work, campaign):
    path = work / "consumer.json"
    path.write_text(json.dumps({"inputs": {"campaign": campaign}}))
    operation = resolve_operation("interpretation.target-table", path)
    operation.bind_context(cfg, register)
    return operation


def test_run_id_resolves_to_the_sealed_phase_and_is_recorded(project):
    cfg, register, work = project
    layout = _sealed_preview_run(cfg, work)

    by_id = _bound(cfg, register, work, layout.run_id)
    by_path = _bound(cfg, register, work, str(layout.sealed_phase("05") / "scientific"))

    expected = (layout.sealed_phase("05") / "scientific").resolve()
    assert by_id.path("campaign") == by_path.path("campaign") == expected
    record = by_id.sealed_run_inputs["campaign"]
    assert record["run_id"] == layout.run_id and record["phase_id"] == "05"
    assert record["workflow"] == "terrain.previews"


def test_tampered_or_unsealed_run_folders_are_rejected(project):
    cfg, register, work = project
    layout = _sealed_preview_run(cfg, work)
    with pytest.raises(ValueError, match="sealed phase"):
        _bound(cfg, register, work, str(layout.run_dir / "logs"))
    product = next((layout.sealed_phase("05") / "scientific").glob("*.tif"))
    product.write_bytes(product.read_bytes() + b"changed")
    with pytest.raises(RunStorageError, match="changed"):
        _bound(cfg, register, work, layout.run_id)
