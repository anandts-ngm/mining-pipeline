"""Public commands, and verification of the portable deliveries the pipeline wrote before."""

from __future__ import annotations

import json
import shutil
from functools import partial

import pytest
from typer.core import TyperGroup
from typer.main import get_command
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets import registers
from mining_pipeline.core.datasets.run_artifacts import ArtifactSealError, sha256_file
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.engine.storage.run_storage import RunStorageError
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.delivery import scientific_run as scientific_run
from tests.helpers.delivery import write_delivery
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

_SCENE_FILES = ("viewer.html", "overlay.js", "uncertainty.npz")


def test_public_commands_and_registered_scientific_capabilities():
    command = get_command(app)
    assert isinstance(command, TyperGroup)
    assert set(command.commands) == {
        "list",
        "validate",
        "run",
        "inspect",
        "satellite",
        "chain",
        "runs",
        "site",
        "intake",
        "pipeline",
        "update",
    }
    satellite = command.commands["satellite"]
    assert isinstance(satellite, TyperGroup)
    assert set(satellite.commands) == {"search", "specs"}
    result = CliRunner().invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    metadata = json.loads(result.output)
    assert [row["id"] for row in metadata["phases"]] == ["02", "06", "07", "09", "11"]
    operations = {row["id"] for row in metadata["workflows"]}
    pxrf = next(row for row in metadata["workflows"] if row["id"] == "pxrf.process")
    assert pxrf["input_keys"] == ["input_root", "assay_run"]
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


@pytest.mark.licence_config
@pytest.mark.parametrize("format_version", ["1.0.0", "1.1.0", "1.2.0"])
def test_a_delivery_verifies_in_place_after_moving_and_through_inspect(
    scientific_run, tmp_path, format_version
):
    config, _source, _values, layout = scientific_run
    destination = write_delivery(
        tmp_path / "delivery",
        config.runs_root,
        layout.run_id,
        "02",
        _SCENE_FILES,
        format_version=format_version,
    )
    document = deliverables.verify_delivery(destination)
    assert document["format_version"] == format_version
    assert {row["path"] for row in document["files"]} >= {
        f"data/02/{name}" for name in _SCENE_FILES
    }
    moved = tmp_path / "moved"
    shutil.move(destination, moved)
    deliverables.verify_delivery(moved)
    result = CliRunner().invoke(app, ["inspect", "--delivery", str(moved)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["run_id"] == layout.run_id


def _archive_run(operation, ctx, *, boundary, register):
    """Seals what a Phase 00 run sealed: a master inventory of the raw originals it archived."""

    from openpyxl import Workbook

    root = ctx.phase_dir(operation.id)
    root.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Master Inventory"
    sheet.append(["no", "evidence_group", "raw_path", "checksum_sha256", "drive_file_id"])
    sheet.append([register.no, register.evidence_group, str(boundary), sha256_file(boundary), ""])
    inventory = root / f"Literal_1_{registers.INVENTORY_FILENAME_SUFFIX}"
    workbook.save(inventory)
    listing = root / "archive_listing.csv"
    listing.write_text("\n".join(["path", boundary.name, ""]), encoding="utf-8")
    return PhaseResult(operation.id, outputs=[inventory, listing])


def test_a_delivery_binds_its_raw_registers_and_may_record_a_removed_phase(
    raw_archive, monkeypatch, tmp_path
):
    config, register, raw_root = raw_archive
    record = next(item for item in register if item.no == config.boundary.input_no)
    boundary = raw_root / record.evidence_group / record.filename
    spec = literal_operation(
        monkeypatch,
        config.base_dir,
        partial(_archive_run, boundary=boundary, register=record),
        phase_id="00",
        inputs={"boundary": str(boundary)},
    )
    run = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    assert not run.error, run.error
    assert run.selected_phases == ["00"]

    destination = write_delivery(
        tmp_path / "delivery", config.runs_root, run.run_id, "00", ["archive_listing.csv"]
    )
    document = deliverables.verify_delivery(destination)

    roles = {row["role"] for row in document["files"]}
    assert {"execution_record", "raw_source_register", "scientific_payload"} <= roles
    assert document["source_phases"][0]["phase_id"] == "00"
    lineage = document["input_lineage"][f"{run.run_id}:00"]
    bound = next(item for item in lineage["inputs"] if "boundary" in item["source_keys"])
    assert bound["raw_origin_status"] == "registered_byte_identity"


def _tamper(destination, tamper):
    document_path = destination / "manifest.json"
    document = json.loads(document_path.read_text(encoding="utf8"))
    if tamper == "changed":
        (destination / "data/02/overlay.js").write_text("changed", encoding="utf8")
    elif tamper == "extra":
        (destination / "extra.js").write_text("unrecorded", encoding="utf8")
    elif tamper == "missing":
        (destination / "data/02/uncertainty.npz").unlink()
    elif tamper == "reference":
        (destination / "data/02/overlay.js").unlink()
        document["files"] = [
            row for row in document["files"] if row["path"] != "data/02/overlay.js"
        ]
    elif tamper == "record":
        document["source_phases"][0]["source_phase_sha256"] = "0" * 64
    elif tamper == "lineage":
        payload = next(row for row in document["files"] if row["role"] == "scientific_payload")
        payload["input_lineage_id"] = "another-run:02"
    document_path.write_text(json.dumps(document), encoding="utf8")


@pytest.mark.parametrize(
    "tamper", ["changed", "extra", "missing", "reference", "record", "lineage"]
)
def test_verification_rejects_a_changed_or_inconsistent_delivery(scientific_run, tmp_path, tamper):
    config, _source, _values, layout = scientific_run
    destination = write_delivery(
        tmp_path / "delivery", config.runs_root, layout.run_id, "02", _SCENE_FILES
    )
    deliverables.verify_delivery(destination)
    _tamper(destination, tamper)
    with pytest.raises(
        (deliverables.DeliverablesError, RunStorageError, ArtifactSealError, ValueError, OSError)
    ):
        deliverables.verify_delivery(destination)
    result = CliRunner().invoke(app, ["inspect", "--delivery", str(destination)])
    assert result.exit_code == 2
