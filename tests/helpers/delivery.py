"""Shared synthetic fixtures for delivery tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Point

from mining_pipeline.core.datasets.paths import logical_path
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.input_snapshot import InputCandidate
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import run_pipeline
from mining_pipeline.products.qgis_project import QgzLayer, write_layered_qgz
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.rasters import write_raster as _write_test_raster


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
        id = "06"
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
    manifest = run_pipeline(config, register, only=["06"], run_id="science", dry_run=False)
    assert not manifest.error, manifest.error
    assert any(
        entry.resolved_path is not None
        and logical_path(Path(entry.resolved_path)) == source.resolve()
        for snapshot in manifest.input_snapshots
        for entry in snapshot.entries
    ), manifest.input_snapshots
    return config, source, values, RunLayout(config.runs_root, manifest.run_id)
