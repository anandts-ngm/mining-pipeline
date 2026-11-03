"""Shared synthetic fixtures for delivery tests."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterable
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Point

from mining_pipeline.core.datasets import registers
from mining_pipeline.core.datasets.paths import logical_path
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.input_snapshot import InputCandidate
from mining_pipeline.engine.publication.deliverables import _raw_lineage
from mining_pipeline.engine.publication.source_lineage import (
    canonical_artifact_lineage,
    lineage_id,
    phase_input_lineage,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.qgis_project import QgzLayer, write_layered_qgz
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.strict_json import dump_json
from tests.helpers.rasters import write_raster as _write_test_raster


def _copied(source: Path, destination: Path, relative: str) -> dict[str, object]:
    target = destination / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return {"path": relative, "sha256": sha256_file(target), "size_bytes": target.stat().st_size}


def write_delivery(
    destination: Path,
    runs_root: Path,
    run_id: str,
    phase_id: str,
    names: Iterable[str],
    *,
    format_version: str = "1.2.0",
) -> Path:
    """Write a portable delivery of one sealed phase in the layout the pipeline's exports used.

    No command writes deliveries now; ``inspect --delivery`` still verifies the ones written
    before. This builds the same manifest (formats 1.0 to 1.2) from one sealed run, with its
    execution record, the Phase 00 register it sealed and the named phase files, so the reader
    can be tested.
    """

    layout = RunLayout(runs_root, run_id)
    manifest = load_run_manifest(layout)
    outcome = next(item for item in manifest.phases if item.phase_id == phase_id)
    record = f"provenance/{run_id}/run_manifest.json"
    files = [{**_copied(layout.manifest_path, destination, record), "role": "execution_record"}]
    origins: dict[str, list[dict[str, str]]] | None = None
    for item in manifest.phases:
        if item.phase_id != "00" or item.status != "ok":
            continue
        origins = {}
        for artifact in item.sealed_files:
            if not artifact.path.endswith(registers.INVENTORY_FILENAME_SUFFIX):
                continue
            relative = f"provenance/{run_id}/{artifact.path}"
            row = _copied(layout.run_dir / artifact.path, destination, relative)
            files.append(
                {
                    **row,
                    "role": "raw_source_register",
                    "source_run_id": run_id,
                    "source_path": artifact.path,
                }
            )
            for registered in registers.read_inventory_xlsx(destination / relative):
                if registered["raw_path"] and registered["checksum_sha256"]:
                    origins.setdefault(registered["checksum_sha256"], []).append(
                        {**registered, "source_run_id": run_id, "register_path": relative}
                    )
    identifier = lineage_id(run_id, phase_id)
    for name in names:
        artifact = next(item for item in outcome.sealed_files if Path(item.path).name == name)
        row = _copied(layout.run_dir / artifact.path, destination, f"data/{phase_id}/{name}")
        files.append(
            {
                **row,
                "phase_id": phase_id,
                "role": "scientific_payload",
                "source_path": artifact.path,
                "source_sha256": artifact.sha256,
                **_raw_lineage(artifact.sha256, origins),
                "input_lineage_id": identifier,
            }
        )
    document: dict[str, object] = {
        "format_version": format_version,
        "run_id": run_id,
        "source_phases": [
            {
                "phase_id": phase_id,
                "run_id": run_id,
                "source_manifest": record,
                "source_manifest_state": "finished" if manifest.finished_at else "in_progress",
                "source_manifest_sha256": sha256_file(layout.manifest_path),
                "source_phase_sha256": outcome.source_record_sha256,
                "execution_identity": manifest.execution_identity,
            }
        ],
        "phases": [outcome.as_dict()],
        "gaps": [],
        "files": files,
    }
    if format_version != "1.0.0":
        document["input_lineage"] = {
            identifier: phase_input_lineage(run_id, phase_id, {run_id: manifest}, origins)
        }
    if format_version == "1.2.0":
        document["artifact_source_lineage"] = canonical_artifact_lineage(
            destination, files, origins
        )
    (destination / "manifest.json").write_text(dump_json(document), encoding="utf8")
    return destination


@pytest.fixture
def scientific_run(project, monkeypatch):
    config, register, work = project
    source = work / "measured.tif"
    values = np.array([[10.0, 20.0], [30.0, -9999.0]], dtype="float32")
    _write_test_raster(
        source,
        width=2,
        height=2,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        nodata=-9999,
        transform=from_origin(500000, 5100000, 10, 10),
        values=values,
        indexes=1,
    )

    class ScientificPhase(Phase):
        id = "05"
        name = "Qualified scientific fixture"
        mode = "build"
        consumes_raw_archive = False
        custom_subfolders = []

        def input_candidates(self):
            return [InputCandidate("measured", str(source), source)]

        def run(self, ctx):
            root = ctx.phase_dir(self.id)
            gpkg = root / "observations.gpkg"
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                {
                    "source_record": [7],
                    "screening_ppm": [0.123456789],
                    "qualification": ["screening concentration; not interval grade"],
                },
                geometry=[Point(500005, 5099995)],
                crs=32649,
            ).to_file(gpkg, layer="observations", driver="GPKG")
            qgz = write_layered_qgz(
                root / "project.qgz",
                epsg=32649,
                title="Observations",
                layers=[
                    QgzLayer(
                        "Observations",
                        str(ctx.stable_output_path(gpkg)) + "|layername=observations",
                        "Point",
                    )
                ],
            )
            vrt = root / "measured.vrt"
            vrt.write_text(
                f"""<VRTDataset rasterXSize="2" rasterYSize="2">
<SRS>EPSG:32649</SRS><GeoTransform>500000,10,0,5100000,0,-10</GeoTransform>
<VRTRasterBand dataType="Float32" band="1"><NoDataValue>-9999</NoDataValue>
<SimpleSource><SourceFilename relativeToVRT="0">{source.as_posix()}</SourceFilename>
<SourceBand>1</SourceBand><SrcRect xOff="0" yOff="0" xSize="2" ySize="2"/>
<DstRect xOff="0" yOff="0" xSize="2" ySize="2"/></SimpleSource>
</VRTRasterBand></VRTDataset>""",
                encoding="utf8",
            )
            payload = json.dumps(
                [{"cls": "source", "pts": [[500005, 5099995]], "attributes": {"source_record": 7}}]
            )
            payload_hash = hashlib.sha256(payload.encode()).hexdigest()
            asset = root / "overlay.js"
            arguments = json.dumps([payload_hash, payload])[1:-1]
            asset.write_bytes(f"window.SceneAssets.receive({arguments});\n".encode())
            scene = {
                "epsg": 32649,
                "origin": [500000, 5100000, 0],
                "bodies": [],
                "drillholes": [],
                "geology": [],
                "boundary": [],
                "surfaces": [],
                "overlays": [
                    {
                        "name": "Observed support",
                        "qualification": "diagnostic only",
                        "rings": {
                            "scene_asset": {
                                "kind": "vector_rings",
                                "path": asset.name,
                                "sha256": sha256_file(asset),
                                "payload_sha256": payload_hash,
                            }
                        },
                    }
                ],
            }
            html = root / "viewer.html"
            html.write_text(render_scene_html(scene), encoding="utf8")
            numerical = root / "uncertainty.npz"
            np.savez(numerical, screening_ppm=np.array([0.123456789]))
            return PhaseResult(
                self.id,
                outputs=[gpkg, qgz, vrt, asset, html, numerical],
                facts={
                    "quantity": {"value": 0.123456789, "unit": "ppm"},
                    "qualification": "Screening concentration; not interval grade",
                    "source_record": 7,
                },
            )

        def qaqc(self, ctx):
            report = new_report(self.id, self.name)
            report.add(
                "Input support",
                "Real raster and surveyed point are retained",
                decision=Decision.PASS,
            )
            return report

    monkeypatch.setattr("mining_pipeline.pipeline.build_registry", lambda *_: [ScientificPhase()])
    manifest = run_pipeline(config, register, only=["05"], run_id="science", dry_run=False)
    assert not manifest.error, manifest.error
    assert any(
        entry.resolved_path is not None
        and logical_path(Path(entry.resolved_path)) == source.resolve()
        for snapshot in manifest.input_snapshots
        for entry in snapshot.entries
    ), manifest.input_snapshots
    return config, source, values, RunLayout(config.runs_root, manifest.run_id)
