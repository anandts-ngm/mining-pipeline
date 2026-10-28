"""The public run/export lifecycle preserves native science and portable references."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pypdf import PdfReader
from rasterio.transform import from_origin
from shapely.geometry import Point
from typer.core import TyperGroup
from typer.main import get_command
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.run_artifacts import ArtifactSealError, sha256_file
from mining_pipeline.core.datasets.scene_transport import read_scene_payload
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunStorageError
from mining_pipeline.products.qgis_project import read_qgz_layers
from tests.helpers.delivery import scientific_run as scientific_run


def test_public_commands_and_registered_scientific_capabilities():
    command = get_command(app)
    assert isinstance(command, TyperGroup)
    assert set(command.commands) == {
        "list",
        "validate",
        "normalize",
        "run",
        "inspect",
        "export",
        "satellite",
    }
    satellite = command.commands["satellite"]
    assert isinstance(satellite, TyperGroup)
    assert set(satellite.commands) == {"search", "specs"}
    result = CliRunner().invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    metadata = json.loads(result.output)
    operations = {row["id"] for row in metadata["workflows"]}
    pxrf = next(row for row in metadata["workflows"] if row["id"] == "pxrf.process")
    assert pxrf["input_keys"] == ["input_root"]
    assert pxrf["native_spec_required"] is True
    assert {
        "magnetics.process",
        "ip.process",
        "ip.report",
        "pxrf.process",
        "drilling.calculate",
        "drilling.depth",
    } <= operations
    retired = {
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
    }
    assert not retired & operations


def test_export_preserves_science_native_references_and_original_seals(scientific_run, tmp_path):
    config, source, values, layout = scientific_run
    before = {path: sha256_file(path) for path in layout.run_dir.rglob("*") if path.is_file()}
    original_source_hash = sha256_file(source)
    destination = deliverables.export_run(config, layout.run_id, tmp_path / "delivery")
    document = deliverables.verify_delivery(destination)
    assert len(list(destination.rglob("*.pdf"))) == 1
    assert not list(destination.rglob("*.docx"))
    assert "Screening concentration" in "\n".join(
        page.extract_text() for page in PdfReader(destination / "report.pdf").pages
    )
    assert {row["path"] for row in document["files"]} >= {
        "data/06/viewer.html",
        "data/06/overlay.js",
        "data/06/uncertainty.npz",
    }
    moved = tmp_path / "moved"
    shutil.move(destination, moved)
    deliverables.verify_delivery(moved)
    with rasterio.open(moved / "data/06/measured.vrt") as raster:
        np.testing.assert_array_equal(raster.read(1), values)
        assert raster.crs.to_epsg() == 32649
        assert raster.transform == from_origin(500000, 5100000, 10, 10)
    qgz = moved / "data/06/project.qgz"
    layers = read_qgz_layers(qgz)
    datasource = layers[0]["datasource"].partition("|")[0]
    assert not Path(datasource).is_absolute()
    observations = gpd.read_file(qgz.parent / datasource)
    assert observations.source_record.tolist() == [7]
    assert observations.screening_ppm.tolist() == [0.123456789]
    assert observations.geometry.iloc[0].equals(Point(500005, 5099995))
    assert (
        read_scene_payload(moved / "data/06/viewer.html")["overlays"][0]["qualification"]
        == "diagnostic only"
    )
    with np.load(moved / "data/06/uncertainty.npz") as numerical:
        np.testing.assert_array_equal(numerical["screening_ppm"], [0.123456789])
    assert before == {path: sha256_file(path) for path in before}
    assert sha256_file(source) == original_source_hash
    assert load_run_manifest(layout).run_id == layout.run_id


def test_export_failure_is_atomic_and_never_edits_source(scientific_run, tmp_path, monkeypatch):
    config, _source, _values, layout = scientific_run
    original = layout.manifest_path.read_bytes()
    destination = tmp_path / "delivery"

    def fail_report(*args, **kwargs):
        raise RuntimeError("report rendering failed")

    monkeypatch.setattr(deliverables, "write_run_report", fail_report)
    with pytest.raises(RuntimeError, match="report rendering failed"):
        deliverables.export_run(config, layout.run_id, destination)
    assert not destination.exists()
    assert not list(destination.parent.glob(".delivery-*"))
    assert layout.manifest_path.read_bytes() == original
    load_run_manifest(layout)


@pytest.mark.parametrize("tamper", ["source", "sealed", "delivery", "extra"])
def test_export_and_inspection_reject_changed_or_unrecorded_payloads(
    scientific_run, tmp_path, tamper
):
    config, source, _values, layout = scientific_run
    destination = tmp_path / "delivery"
    if tamper == "source":
        source.write_bytes(b"changed measured input")
    elif tamper == "sealed":
        (layout.sealed_phase("06") / "overlay.js").write_text("changed viewer", encoding="utf8")
    else:
        deliverables.export_run(config, layout.run_id, destination)
        (destination / ("extra.js" if tamper == "extra" else "data/06/overlay.js")).write_text(
            "changed", encoding="utf8"
        )
    with pytest.raises((DeliverablesError, RunStorageError, ArtifactSealError, OSError)):
        if tamper in {"source", "sealed"}:
            deliverables.export_run(config, layout.run_id, destination)
        else:
            deliverables.verify_delivery(destination)
    if tamper in {"source", "sealed"}:
        assert not destination.exists()


DeliverablesError = deliverables.DeliverablesError
