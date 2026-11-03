"""Phase 05 adopts the drone photogrammetry pipeline's terrain delivery and processes nothing."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.datasets.files import adopt_file
from mining_pipeline.core.execution_policy import ExecutionMode, resolve_execution_policy
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.terrain import dpp_delivery
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase05_drone_lidar import Phase05DroneLidar, Phase05Error
from tests.helpers.rasters import write_raster

EPSG = 32647


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _frame(geometries, epsg=EPSG, **columns):
    frame = gpd.GeoDataFrame({**columns, "geometry": geometries}).set_crs(epsg=epsg)
    assert frame is not None
    return frame


def _delivery(
    root: Path,
    *,
    epsg: int = EPSG,
    blocks=("B01", "B02"),
    checks=(("terrain", "pass"),),
    schema_version: int = 1,
) -> Path:
    """A terrain delivery as DPP writes it: products first, the manifest last."""

    root.mkdir(parents=True)
    products = {}
    rows, columns = np.mgrid[:8, :8]
    for key in dpp_delivery.RASTER_KEYS:
        path = (
            root / ("stack" if key not in {"dtm", "dsm", "object_height"} else ".") / f"{key}.tif"
        )
        path.parent.mkdir(exist_ok=True)
        write_raster(
            path,
            (1000.0 + rows + columns).astype("float32"),
            crs=f"EPSG:{epsg}",
            transform=from_origin(314_000, 5_096_000, 0.5, 0.5),
            units="m",
        )
        products[key] = path
    footprint = box(314_000, 5_095_996, 314_004, 5_096_000)
    coverage = root / "coverage.gpkg"
    _frame([footprint], epsg, block_id=["B01"]).to_file(
        coverage, layer="drone_block_coverage", driver="GPKG"
    )
    drainage = root / "drainage.gpkg"
    _frame([LineString([(314_000, 5_095_998), (314_004, 5_095_998)])], epsg).to_file(
        drainage, layer="drone_drainage_line", driver="GPKG"
    )
    interpretation = root / "interpretation.gpkg"
    _frame([footprint], epsg).to_file(interpretation, layer="drone_block_coverage", driver="GPKG")
    _frame([LineString([(314_000, 5_096_000), (314_004, 5_095_996)])], epsg).to_file(
        interpretation, layer="structure_interpretation_line", driver="GPKG"
    )
    _frame([Point(314_002, 5_095_998)], epsg).to_file(
        interpretation, layer="field_observation_point", driver="GPKG"
    )
    products.update(drainage=drainage, interpretation=interpretation, coverage=coverage)
    layers = {
        "interpretation": {"structure_interpretation_line": 1, "field_observation_point": 1},
        "drainage": {"drone_drainage_line": 1},
        "coverage": {"drone_block_coverage": 1},
    }
    frame = {
        "horizontal_name": f"EPSG:{epsg}",
        "horizontal_epsg": epsg,
        "vertical_name": "EGM2008 height",
        "vertical_epsg": 3855,
        "height_type": "orthometric",
        "wkt": "",
    }
    manifest = {
        "schema_version": schema_version,
        "kind": "dpp.terrain",
        "pipeline_version": "1.34.0",
        "created_utc": "2026-10-15T00:00:00Z",
        "source_root": "D:/exports",
        "fingerprint": "f" * 64,
        "recipe": {},
        "parameters": {"resolution_m": 0.5},
        "crs": frame,
        "grid": {"left": 314_000, "top": 5_096_000, "width": 8, "height": 8, "resolution_m": 0.5},
        "blocks": [
            {
                "block_id": block,
                "sensor": "L3",
                "cloud": f"{block}/cloud_merged.laz",
                "cloud_bytes": 1,
                "cloud_mtime_ns": 1,
                "las_version": "1.4",
                "point_format": 6,
                "frame": frame,
                "lattice": {"left": 0, "top": 0, "width": 1, "height": 1, "resolution_m": 0.5},
                "points": 100,
                "header_points": 100,
                "noise_or_withheld": 0,
                "ground": 90,
                "outside": 0,
                "classes": {"2": 90, "1": 10},
                "ground_fraction": 0.9,
                "classification": "classified",
                "terrain_cells": 32,
                "surface_cells": 32,
                "plane_cells": 30,
                "spikes": 0,
                "ground_noise_m": 0.03,
                "footprint_wkt": footprint.wkt,
                "area_ha": 0.0016,
                "outputs": {},
                "output_hashes": {},
                "fingerprint": "b" * 64,
            }
            for block in blocks
        ],
        "products": {
            key: {
                "path": path.relative_to(root).as_posix(),
                "kind": "vector" if path.suffix == ".gpkg" else "raster",
                "description": key,
                "sha256": _sha256(path),
                "bytes": path.stat().st_size,
                "layers": layers.get(key, {}),
            }
            for key, path in products.items()
        },
        "checks": [{"name": name, "status": status, "note": ""} for name, status in checks],
        "data_gaps": [],
        "method": [],
        "notes": [],
    }
    (root / dpp_delivery.MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _run(project, monkeypatch, delivery: Path, **survey):
    config, register, _work = project
    monkeypatch.setenv("MINING_PIPELINE_PHASE05_SOURCE_ROOT", str(delivery))
    # The fixture project expects Buduunkhad's 79 blocks; these deliveries hold two.
    survey.setdefault("expected_block_count", None)
    for key, value in survey.items():
        setattr(config.phase05_survey, key, value)
    phase = Phase05DroneLidar()
    ctx = RunContext(config=config, register=register, run_id="phase05-adoption")
    phase.prepare(ctx)
    result = phase.run(ctx)
    report = phase.qaqc(ctx)
    return phase, ctx, result, report


def test_a_verified_delivery_is_linked_into_the_run_unchanged(project, monkeypatch):
    _config, _register, work = project
    delivery = _delivery(work / "dpp-terrain")
    before = {path: _sha256(path) for path in delivery.rglob("*") if path.is_file()}

    phase, ctx, result, report = _run(project, monkeypatch, delivery)

    assert result.status == "ok"
    names = {path.name for path in result.outputs}
    for token in (
        "Drone_DTM_EPSG",
        "Drone_DSM_EPSG",
        "Drone_Object_Height_EPSG",
        "Drone_DTM_Hillshade_000deg",
        "Drone_DTM_Hillshade_315deg",
        "Drone_DTM_SlopeDeg",
        "Drone_DTM_LRM_50m",
        "Drone_Structure_Outcrop_Interpretation",
        "Drone_Block_Coverage",
        "Drone_Drainage",
        "Drone_Terrain_Adoption",
    ):
        assert any(token in name for name in names), token
    dtm = next(path for path in result.outputs if "_Drone_DTM_EPSG" in path.name)
    assert dtm.samefile(delivery / "dtm.tif") or _sha256(dtm) == _sha256(delivery / "dtm.tif")
    assert {path: _sha256(path) for path in before} == before
    failed = [item.item for item in report.items if item.decision is Decision.FAIL]
    assert failed == []
    decisions = {item.item: item.decision for item in report.items}
    assert decisions["Drone imagery"] is Decision.NA
    assert decisions["Interpretation drafts"] is Decision.PASS
    assert phase.gate(report, ctx).can_advance
    record = json.loads(
        next(path for path in result.outputs if path.suffix == ".json").read_text(encoding="utf-8")
    )
    assert record["status"] == "pass"
    assert record["products"]["dtm"]["placement"] in {"hardlink", "copy"}
    assert result.facts["structure_candidates"] == 1


def test_a_product_that_differs_from_its_manifest_is_not_adopted(project, monkeypatch):
    _config, _register, work = project
    delivery = _delivery(work / "dpp-terrain")
    slope = delivery / "stack" / "slope.tif"
    slope.write_bytes(slope.read_bytes() + b"changed")

    _phase, _ctx, result, report = _run(project, monkeypatch, delivery)

    assert not any("SlopeDeg" in path.name for path in result.outputs)
    decisions = {item.item: item for item in report.items}
    assert decisions["Product integrity"].decision is Decision.FAIL
    assert "slope" in decisions["Product integrity"].note
    assert decisions["Terrain product set"].decision is Decision.FAIL


def test_a_delivery_in_another_horizontal_system_is_refused(project, monkeypatch):
    _config, _register, work = project
    delivery = _delivery(work / "dpp-terrain", epsg=32648)
    with pytest.raises(Phase05Error, match="does not reproject"):
        _run(project, monkeypatch, delivery)


def test_a_newer_manifest_schema_is_refused(project, monkeypatch):
    _config, _register, work = project
    delivery = _delivery(work / "dpp-terrain", schema_version=2)
    with pytest.raises(dpp_delivery.DeliveryError, match="adopted deliberately"):
        _run(project, monkeypatch, delivery)


def test_a_folder_without_a_manifest_is_not_a_delivery(project, monkeypatch):
    _config, _register, work = project
    folder = work / "dji-terra-exports"
    folder.mkdir()
    with pytest.raises(dpp_delivery.DeliveryError, match="terrain_manifest.json"):
        _run(project, monkeypatch, folder)


def test_a_block_of_another_zone_fails_the_gate(project, monkeypatch):
    _config, _register, work = project
    delivery = _delivery(work / "dpp-terrain", blocks=("N09", "N10"))

    phase, ctx, _result, report = _run(
        project, monkeypatch, delivery, block_pattern=r"^N(\d+)$", block_range=(10, 24)
    )

    blocks = next(item for item in report.items if item.item == "Project blocks")
    assert blocks.decision is Decision.FAIL
    assert "N09 is outside blocks 10-24" in blocks.note
    assert not phase.gate(report, ctx).can_advance


def test_producer_review_is_carried_as_pending(project, monkeypatch):
    _config, _register, work = project
    delivery = _delivery(work / "dpp-terrain", checks=(("terrain", "pass"), ("drainage", "review")))

    _phase, _ctx, _result, report = _run(project, monkeypatch, delivery)

    check = next(item for item in report.items if item.item == "Drone terrain delivery")
    assert check.decision is Decision.PENDING
    assert "drainage: review" in check.note


def test_configured_imagery_is_adopted_in_the_project_system(project, monkeypatch):
    config, _register, work = project
    imagery = work / "dpp-imagery" / "_visual_mosaic.tif"
    imagery.parent.mkdir()
    write_raster(
        imagery,
        np.full((3, 4, 4), 120, dtype="uint8"),
        crs=f"EPSG:{EPSG}",
        transform=from_origin(314_000, 5_096_000, 0.5, 0.5),
    )
    config.paths.phase05_imagery = imagery
    delivery = _delivery(work / "dpp-terrain")

    _phase, _ctx, result, report = _run(project, monkeypatch, delivery)

    assert any("Drone_Orthomosaic" in path.name for path in result.outputs)
    check = next(item for item in report.items if item.item == "Drone imagery")
    assert check.decision is Decision.PASS


def test_phase05_declares_every_publishable_file_it_writes(project, monkeypatch):
    from mining_pipeline.core.datasets.run_artifacts import is_publishable_relative

    _config, _register, work = project
    _phase, ctx, result, _report = _run(project, monkeypatch, _delivery(work / "dpp-terrain"))

    root = ctx.phase_dir("05").resolve()
    declared = {path.resolve().relative_to(root).as_posix() for path in result.outputs}
    written = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and is_publishable_relative(path.relative_to(root))
    }
    assert not (written - declared), f"written but never declared: {sorted(written - declared)}"


def test_adoption_never_writes_to_the_source(tmp_path):
    source = tmp_path / "source.tif"
    source.write_bytes(b"product")
    destination = tmp_path / "run" / "adopted.tif"
    placement = adopt_file(source, destination)
    assert placement in {"hardlink", "copy"}
    assert destination.read_bytes() == b"product"
    destination.unlink()
    assert source.read_bytes() == b"product"
    assert os.path.exists(source)


def test_phase05_is_an_automated_real_execution_mode():
    binding = resolve_execution_policy(["05"], dry_run=False)
    assert binding.phase_modes[0].execution_mode is ExecutionMode.AUTOMATED
