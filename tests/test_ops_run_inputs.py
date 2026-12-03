"""Delivery inputs inside the runs root resolve by run ID to a verified sealed phase."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.storage.run_storage import RunLayout, RunStorageError
from mining_pipeline.engine.workflows.operations import resolve_operation
from tests.helpers.runs import LITERAL_WORKFLOW, register_literal_operation
from tests.helpers.terrain_operation import terrain_operation


@pytest.fixture(autouse=True)
def _literal_operation(monkeypatch):
    register_literal_operation(monkeypatch)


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
    operation = resolve_operation(LITERAL_WORKFLOW, path)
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


def test_a_run_of_another_work_root_is_verified_against_its_own_manifest(project):
    import shutil

    cfg, register, work = project
    layout = _sealed_terrain_run(cfg, work)
    # The same sealed run, kept under a runs root this project does not use.
    other = RunLayout(work / "other-work-root" / "runs", layout.run_id)
    shutil.copytree(layout.run_dir, other.run_dir)
    folder = other.sealed_phase("02") / "scientific"

    operation = _bound(cfg, register, work, str(folder))
    record = operation.sealed_run_inputs["terrain_run"]
    assert record["runs_root"] == other.runs_root.resolve().as_posix()
    assert record["run_id"] == layout.run_id and record["phase_id"] == "02"
    assert operation.path("terrain_run") == folder.resolve()

    # A folder that only holds a manifest beside its files is a delivery, not a run.
    delivery = work / "delivery"
    shutil.copytree(folder, delivery)
    (delivery / "run_manifest.json").write_text("{}")
    assert "terrain_run" not in _bound(cfg, register, work, str(delivery)).sealed_run_inputs

    product = next(folder.rglob("*.tif"))
    product.write_bytes(product.read_bytes() + b"changed")
    with pytest.raises(RunStorageError, match="changed"):
        _bound(cfg, register, work, str(folder))


def test_a_list_of_run_folders_binds_one_record_per_folder(project):
    cfg, register, work = project
    first = _sealed_terrain_run(cfg, work, "sealed-terrain-a")
    second = _sealed_terrain_run(cfg, work, "sealed-terrain-b")
    external = work / "external-delivery"
    external.mkdir()
    path = work / "consumer.json"
    path.write_text(
        json.dumps(
            {
                "source_spec": "ip_package.json",
                "inputs": {"ip_runs": [first.run_id, str(external), second.run_id]},
            }
        )
    )
    (work / "ip_package.json").write_text(json.dumps({"project": "P", "epsg": 32649}))
    operation = resolve_operation("ip.package", path)
    operation.bind_context(cfg, register)

    records = operation.sealed_run_inputs["ip_runs"]
    assert isinstance(records, list)
    assert [record and record["run_id"] for record in records] == [
        first.run_id,
        None,
        second.run_id,
    ]
    assert operation.paths("ip_runs") == [
        (first.sealed_phase("02") / "scientific").resolve(),
        external.resolve(),
        (second.sealed_phase("02") / "scientific").resolve(),
    ]


def test_tampered_or_unsealed_run_folders_are_rejected(project):
    cfg, register, work = project
    layout = _sealed_terrain_run(cfg, work)
    with pytest.raises(ValueError, match="sealed phase"):
        _bound(cfg, register, work, str(layout.run_dir / "logs"))
    product = next((layout.sealed_phase("02") / "scientific").rglob("*.tif"))
    product.write_bytes(product.read_bytes() + b"changed")
    with pytest.raises(RunStorageError, match="changed"):
        _bound(cfg, register, work, layout.run_id)
