"""Public commands, and verification of the portable deliveries the pipeline wrote before."""

from __future__ import annotations

import json
import shutil

import pytest
from typer.core import TyperGroup
from typer.main import get_command
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.run_artifacts import ArtifactSealError
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.engine.storage.run_storage import RunStorageError
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.delivery import scientific_run as scientific_run
from tests.helpers.delivery import write_delivery
from tests.helpers.runs import LiteralSuccessor, register_literal_phases

_SCENE_FILES = ("viewer.html", "overlay.js", "uncertainty.npz")


def test_public_commands_and_registered_scientific_capabilities():
    command = get_command(app)
    assert isinstance(command, TyperGroup)
    assert set(command.commands) == {"list", "validate", "run", "inspect", "satellite"}
    satellite = command.commands["satellite"]
    assert isinstance(satellite, TyperGroup)
    assert set(satellite.commands) == {"search", "specs"}
    result = CliRunner().invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    metadata = json.loads(result.output)
    assert [row["id"] for row in metadata["phases"]] == ["00", "02", "05", "06", "07", "09", "11"]
    operations = {row["id"] for row in metadata["workflows"]}
    pxrf = next(row for row in metadata["workflows"] if row["id"] == "pxrf.process")
    assert pxrf["input_keys"] == ["input_root"]
    assert pxrf["native_spec_required"] is True
    assert {
        "magnetics.process",
        "ip.process",
        "pxrf.process",
        "assays.process",
        "geochemistry.package",
        "drilling.calculate",
    } <= operations
    retired = {
        "drilling.core-photos",
        "drilling.depth",
        "interpretation.fractionation",
        "interpretation.sample-elements",
        "ip.report",
        "drilling.plan",
        "ip.plan",
        "magnetics.inversions",
        "magnetics.bodies",
        "magnetics.diagnostic",
        "magnetics.followup",
        "pxrf.refresh",
        "interpretation.prospect-ranking",
        "evidence.import-local-layer",
        "evidence.register-run-layer",
        "spatial.georeference-record",
    }
    assert not retired & operations


@pytest.mark.parametrize("format_version", ["1.0.0", "1.1.0", "1.2.0"])
def test_a_delivery_verifies_in_place_after_moving_and_through_inspect(
    scientific_run, tmp_path, format_version
):
    config, _source, _values, layout = scientific_run
    destination = write_delivery(
        tmp_path / "delivery",
        config.runs_root,
        layout.run_id,
        "05",
        _SCENE_FILES,
        format_version=format_version,
    )
    document = deliverables.verify_delivery(destination)
    assert document["format_version"] == format_version
    assert {row["path"] for row in document["files"]} >= {
        f"data/05/{name}" for name in _SCENE_FILES
    }
    moved = tmp_path / "moved"
    shutil.move(destination, moved)
    deliverables.verify_delivery(moved)
    result = CliRunner().invoke(app, ["inspect", "--delivery", str(moved)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["run_id"] == layout.run_id


def test_a_delivery_binds_its_raw_registers_and_may_record_a_removed_phase(
    raw_archive, monkeypatch, tmp_path
):
    config, register, _raw = raw_archive
    register_literal_phases(monkeypatch, LiteralSuccessor())
    run = run_pipeline(config, register, only=["00", "01"])
    assert not run.error, run.error

    destination = write_delivery(
        tmp_path / "delivery", config.runs_root, run.run_id, "01", ["archive_listing.csv"]
    )
    document = deliverables.verify_delivery(destination)

    roles = {row["role"] for row in document["files"]}
    assert {"execution_record", "raw_source_register", "scientific_payload"} <= roles
    assert document["source_phases"][0]["phase_id"] == "01"


def _tamper(destination, tamper):
    document_path = destination / "manifest.json"
    document = json.loads(document_path.read_text(encoding="utf8"))
    if tamper == "changed":
        (destination / "data/05/overlay.js").write_text("changed", encoding="utf8")
    elif tamper == "extra":
        (destination / "extra.js").write_text("unrecorded", encoding="utf8")
    elif tamper == "missing":
        (destination / "data/05/uncertainty.npz").unlink()
    elif tamper == "reference":
        (destination / "data/05/overlay.js").unlink()
        document["files"] = [
            row for row in document["files"] if row["path"] != "data/05/overlay.js"
        ]
    elif tamper == "record":
        document["source_phases"][0]["source_phase_sha256"] = "0" * 64
    elif tamper == "lineage":
        payload = next(row for row in document["files"] if row["role"] == "scientific_payload")
        payload["input_lineage_id"] = "another-run:05"
    document_path.write_text(json.dumps(document), encoding="utf8")


@pytest.mark.parametrize(
    "tamper", ["changed", "extra", "missing", "reference", "record", "lineage"]
)
def test_verification_rejects_a_changed_or_inconsistent_delivery(scientific_run, tmp_path, tamper):
    config, _source, _values, layout = scientific_run
    destination = write_delivery(
        tmp_path / "delivery", config.runs_root, layout.run_id, "05", _SCENE_FILES
    )
    deliverables.verify_delivery(destination)
    _tamper(destination, tamper)
    with pytest.raises(
        (deliverables.DeliverablesError, RunStorageError, ArtifactSealError, ValueError, OSError)
    ):
        deliverables.verify_delivery(destination)
    result = CliRunner().invoke(app, ["inspect", "--delivery", str(destination)])
    assert result.exit_code == 2
