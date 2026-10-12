"""Restored scene, QGIS, pXRF refresh, IP report and georeference operations."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import cast

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial.georeference import load_georeference_record
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext
from tests.helpers.rasters import write_raster as _write_test_raster


def _operation(work, identifier, document, cfg, register):
    path = work / f"{identifier}.json"
    path.write_text(json.dumps(document), encoding="utf8")
    operation = resolve_operation(identifier, path)
    operation.bind_context(cfg, register)
    return operation


def _context(cfg, register, operation, run_id="restored"):
    return RunContext(cfg, register, run_id, run_isolated=True, active_phase_id=operation.id)


def _targets(work, epsg):
    path = work / "targets.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"rank": [1, 2], "rationale": ["Cu in rock chips", "Magnetic edge"]},
        geometry=[Point(314000, 5096000), Point(314200, 5096100)],
        crs=f"EPSG:{epsg}",
    ).to_file(path, layer="rock_chip_target", driver="GPKG")
    return path


def _preview_drape(work, epsg):
    import numpy as np
    from PIL import Image
    from rasterio.transform import from_origin

    previews, masters = work / "previews", work / "masters"
    previews.mkdir()
    masters.mkdir()
    Image.new("RGB", (10, 10), (150, 90, 40)).save(previews / "B01_preview.jpg")
    _write_test_raster(
        masters / "B01_ORTHO_MASTER.tif",
        width=10,
        height=10,
        count=3,
        dtype="uint8",
        crs=f"EPSG:{epsg}",
        transform=from_origin(313900, 5096200, 50, 50),
        values=np.full((3, 10, 10), 100, dtype="uint8"),
    )
    return previews, masters


def test_scene_operation_writes_page_and_records_terrain_limitation(project):
    cfg, register, work = project
    targets = _targets(work, cfg.target_epsg)
    previews, masters = _preview_drape(work, cfg.target_epsg)
    operation = _operation(
        work,
        "interpretation.scene",
        {
            "inputs": {
                "targets": str(targets),
                "previews": str(previews),
                "masters": str(masters),
                "boundary": None,
            }
        },
        cfg,
        register,
    )
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    output = ctx.phase_dir(operation.id) / "scientific"
    assert list(output.glob("*.html"))
    facts = result.facts["result"]
    assert facts["overlays"] == ["Rock-chip targets"]
    assert any("flat sheet" in item for item in facts["limitations"])
    assert operation.qaqc(ctx).passed


def test_qgis_operation_references_declared_layers_and_records_omissions(project):
    from mining_pipeline.products.qgis_project import read_qgz_layers

    cfg, register, work = project
    targets = _targets(work, cfg.target_epsg)
    operation = _operation(
        work, "interpretation.qgis", {"inputs": {"targets": str(targets)}}, cfg, register
    )
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    project_path = next((ctx.phase_dir(operation.id) / "scientific").glob("*.qgz"))
    sources = [layer["datasource"] for layer in read_qgz_layers(project_path)]
    assert any("targets.gpkg" in source for source in sources)
    facts = result.facts["result"]
    assert facts["layers"] and "Sample element points" not in facts["layers"]
    assert facts["limitations"]
    assert operation.qaqc(ctx).passed


def test_georeference_record_operation_measures_residuals_with_actor(project):
    cfg, register, work = project
    source, derivative = work / "scan.tif", work / "scan_georef.tif"
    source.write_bytes(b"scanned map")
    derivative.write_bytes(b"georeferenced map")
    parameters = {
        "source_id": "regional-geology-1987-200k",
        "proposed_source_crs": "EPSG:4284",
        "source_crs_evidence": ["printed graticule"],
        "transformation": "first-order polynomial",
        "resampling": "bilinear",
        "gcps": [
            {
                "gcp_id": f"G{index}",
                "source_pixel_x": 10.0 * index,
                "source_pixel_y": 20.0,
                "target_x": 300000.0 + index,
                "target_y": 5100000.0,
                "residual_x_metres": dx,
                "residual_y_metres": dy,
                "evidence_source": "graticule intersection",
            }
            for index, (dx, dy) in enumerate(((3.0, 4.0), (6.0, 8.0)), 1)
        ],
        "spatial_distribution_findings": ["Two GCPs on one edge only."],
        "limitations": ["Two GCPs cannot constrain rotation error."],
        "actor": "Automated validation (no human review)",
    }
    operation = _operation(
        work,
        "spatial.georeference-record",
        {
            "inputs": {"source": str(source), "derivative": str(derivative)},
            "parameters": parameters,
        },
        cfg,
        register,
    )
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    record = load_georeference_record(
        ctx.phase_dir("01") / "scientific/regional-geology-1987-200k_Georeference_Record.json"
    )
    assert record.recorded_by == "Automated validation (no human review)"
    assert record.residual_summary is not None
    assert record.residual_summary.rmse_metres == pytest.approx(math.sqrt((25 + 100) / 2))
    assert record.derivative.sha256 == sha256_file(derivative)
    assert result.facts["result"]["status"] == "measured"
    assert operation.qaqc(ctx).passed
    parameters.pop("actor")
    with pytest.raises(ValueError, match="actor"):
        _operation(
            work,
            "spatial.georeference-record",
            {"inputs": {"source": str(source)}, "parameters": parameters},
            cfg,
            register,
        )


def test_ip_report_rebuilds_from_saved_results_without_inversion(project, monkeypatch):
    from mining_pipeline.core.ip import campaign, survey, workflow
    from mining_pipeline.products import ip

    cfg, register, work = project
    previous = work / "ip-delivery"
    (previous / ".ip_cache").mkdir(parents=True)
    (previous / ".ip_cache" / "checkpoint.npz").write_bytes(b"numerical checkpoint")
    (previous / f"{cfg.data_prefix}_IP_Support.gpkg").write_bytes(b"support")
    before = {path: path.read_bytes() for path in previous.rglob("*") if path.is_file()}
    monkeypatch.setattr(campaign, "process", lambda *_a, **_k: pytest.fail("re-inverted"))
    monkeypatch.setattr(survey, "load_ip_support", lambda directory, prefix: "support")
    monkeypatch.setattr(workflow, "load_ip_inversion", lambda directory, prefix: "sections")

    def write_delivery(output, *, prefix, support, sections, **_kwargs):
        assert (support, sections) == ("support", "sections")
        assert not (output / ".ip_cache").exists()
        path = output / f"{prefix}_IP_Sections.png"
        path.write_bytes(b"rendered")
        return [path]

    def write_run_inventory(output, prefix):
        path = output / f"{prefix}_IP_Run.json"
        status = {"L1": {"dc": "FIT_TARGET_REACHED", "ip": "ITERATION_LIMIT"}}
        path.write_text(json.dumps({"fit_status": status}))
        return path

    monkeypatch.setattr(ip, "write_delivery", write_delivery)
    monkeypatch.setattr(campaign, "write_run_inventory", write_run_inventory)
    operation = _operation(
        work, "ip.report", {"inputs": {"previous_delivery": str(previous)}}, cfg, register
    )
    bound = {candidate.path for candidate in operation.input_candidates()}
    assert previous / f"{cfg.data_prefix}_IP_Support.gpkg" in bound
    assert previous / ".ip_cache" / "checkpoint.npz" not in bound
    ctx = _context(cfg, register, operation)
    result = operation.run(ctx)

    assert result.facts["result"]["fit_status"]["L1"]["ip"] == "ITERATION_LIMIT"
    assert result.facts["written_outputs"] == 2
    decisions = {item.item: item for item in operation.qaqc(ctx).items}
    assert decisions["Domain result qualification"].decision is Decision.PENDING
    assert decisions["Required operation output: *_IP_Run.json"].decision is Decision.PASS
    assert {path: path.read_bytes() for path in previous.rglob("*") if path.is_file()} == before


def _pxrf_delivery(work, epsg):
    from mining_pipeline.products import qgis_project
    from mining_pipeline.products.scene_assets import write_scene_document

    previous = work / "delivery"
    previous.mkdir()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["collar"]}, geometry=[Point(600000, 5400000)], crs=f"EPSG:{epsg}"
    ).to_file(previous / "context.gpkg", layer="context", driver="GPKG")
    qgis_project.write_layered_qgz(
        previous / "Project.qgz",
        epsg=epsg,
        title="Delivery",
        layers=[
            qgis_project.QgzLayer(
                name="Context", source="./context.gpkg|layername=context", geometry="Point"
            )
        ],
    )
    write_scene_document(
        previous / "Scene.html",
        {
            "epsg": epsg,
            "origin": [600000, 5400000, 0],
            "bounds": {
                "emin": 599000,
                "emax": 601000,
                "nmin": 5399000,
                "nmax": 5401000,
                "zmin": -100,
                "zmax": 100,
            },
            "bodies": [],
            "overlays": [{"name": "Kept overlay", "rings": []}],
        },
    )
    return previous


def test_pxrf_refresh_updates_a_copy_and_never_the_previous_delivery(project):
    from tests.helpers.pxrf_campaign import spec_for

    cfg, _register, work = project
    config_path = work / "config/areas/buduunkhad.json"
    document = json.loads(config_path.read_text(encoding="utf8"))
    document["crs"]["target_epsg"] = 32649
    document["crs"]["target_name"] = "WGS 84 / UTM Zone 49N"
    config_path.write_text(json.dumps(document), encoding="utf8")
    inputs = work / "pxrf-inputs"
    inputs.mkdir()
    campaign = work / "campaign.json"
    campaign.write_text(spec_for(inputs).model_dump_json(), encoding="utf8")
    previous = _pxrf_delivery(work, 32649)
    before = {path: path.read_bytes() for path in previous.rglob("*") if path.is_file()}
    layout = work / "refresh.json"
    layout.write_text(
        json.dumps(
            {
                "product_directory": "pXRF_Campaign",
                "scenes": ["Scene.html"],
                "qgis_projects": ["Project.qgz"],
            }
        )
    )
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps(
            {
                "source_spec": str(campaign),
                "inputs": {"previous_delivery": str(previous), "delivery_spec": str(layout)},
            }
        )
    )
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(config_path),
            "--workflow",
            "pxrf.refresh",
            "--spec",
            str(invocation),
            "--run-id",
            "pxrf-refresh",
        ],
    )

    assert result.exit_code == 0, result.output
    run = RunLayout(cfg.runs_root, "pxrf-refresh")
    phase = load_run_manifest(run).phases[0]
    assert phase.status == "ok"
    output = run.sealed_phase("06") / "scientific"
    assert (output / "pXRF_Campaign" / "pXRF_samples.csv").is_file()
    assert len(pd.read_csv(output / "pXRF_Campaign" / "pXRF_samples.csv")) == 2
    scene = (output / "Scene.html").read_text(encoding="utf8")
    assert "Kept overlay" in scene and "pxrf_campaign" in scene
    facts = cast(dict, phase.facts["result"])
    assert facts["projects"]["Project.qgz"]
    assert {path: path.read_bytes() for path in previous.rglob("*") if path.is_file()} == before
    assert Path(facts["previous_delivery"]) == previous.resolve()
