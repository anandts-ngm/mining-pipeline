from __future__ import annotations

import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.spatial import vrt_mosaic
from mining_pipeline.engine.publication import results_imagery
from mining_pipeline.engine.publication.results_view import (
    ResultsFile,
    ResultsPhase,
    ResultsViewManifest,
    verify_results_view,
)
from mining_pipeline.products import qgis_project

RUN = "01a084f6-0ae5-77c5-808a-d3464b7b7c4d"


def test_preserved_drone_source_rejects_wrong_terrain_and_changed_bytes(tmp_path):
    from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
    from mining_pipeline.engine.publication.results_view import ResultsViewError
    from mining_pipeline.engine.storage.results_preservation import drone_package_source

    original_root = tmp_path / "original"
    original = _fixture(original_root)
    phase_root = original_root / "05_drone_lidar"
    artifacts = tuple(
        RunOutputArtifact(
            path="phases/05/" + Path(file.path).relative_to("05_drone_lidar").as_posix(),
            sha256=file.sha256,
            size_bytes=file.size_bytes,
        )
        for file in original.files
    )
    sources = {"L": _image(tmp_path / "preview.tif", resolution=0.5)}
    stage = results_imagery.prepare_refresh(
        original_root, tmp_path / "refresh", sources, target_epsg=32647
    )
    directory, admitted, aliases, manifest = drone_package_source(stage, RUN, phase_root, artifacts)
    assert directory == stage / "05_drone_lidar"
    assert len(admitted) == len(manifest.files)
    original_vrt = next(phase_root.rglob("*.vrt"))
    assert "0p50m" in aliases[original_vrt].name
    with pytest.raises(ResultsViewError, match="terrain run"):
        drone_package_source(stage, "another-run", phase_root, artifacts)
    next(directory.rglob("*.tif")).write_bytes(b"changed")
    with pytest.raises(ResultsViewError, match="changed"):
        drone_package_source(stage, RUN, phase_root, artifacts)


def test_recuration_keeps_verified_preview_refresh(tmp_path):
    import shutil

    from mining_pipeline.engine.publication.results_view import materialize_results_view
    from mining_pipeline.engine.storage.run_storage import RUN_LAYOUT_VERSION

    fixture = tmp_path / "fixture"
    _fixture(fixture)
    runs = tmp_path / "runs"
    run = runs / RUN
    phase = run / "phases/05"
    shutil.copytree(fixture / "05_drone_lidar", phase)
    artifacts = [
        {
            "path": path.relative_to(run).as_posix(),
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
        }
        for path in phase.rglob("*")
        if path.is_file()
    ]
    document = {
        "manifest_format_version": "2.0.0",
        "run_layout_version": RUN_LAYOUT_VERSION,
        "run_id": RUN,
        "started_at": "2026-09-14T00:00:00Z",
        "finished_at": "2026-09-14T00:01:00Z",
        "dry_run": False,
        "override": False,
        "selected_phases": ["05"],
        "stopped_at": "",
        "error": "",
        "warnings": [],
        "execution_identity": {},
        "phases": [
            {
                "phase_id": "05",
                "name": "Drone",
                "mode": "orchestrate",
                "status": "ok",
                "outputs": [item["path"] for item in artifacts],
                "output_artifacts": artifacts,
                "sealed_files": artifacts,
                "qaqc_passed": True,
                "qaqc_pending": False,
                "pending_human_review_or_qaqc_count": 0,
                "error": "",
                "gate": {
                    "status": "go",
                    "reason": "fixture",
                    "overridden": False,
                    "provisional": False,
                },
            }
        ],
    }
    (run / "run_manifest.json").write_text(json.dumps(document))
    raw = tmp_path / "raw"
    raw.mkdir()

    def curate():
        return materialize_results_view(
            project_name="Test",
            raw_root=raw,
            output_root=tmp_path / "current",
            runs_root=runs,
            results_root=tmp_path / "delivery",
            run_id=RUN,
        )

    initial = curate()
    sources = {
        "L": _image(tmp_path / "L.tif", resolution=0.5),
        "P1": _image(tmp_path / "P1.tif", resolution=0.2),
    }
    staged = results_imagery.prepare_refresh(
        initial.root, tmp_path / "refresh", sources, target_epsg=32647
    )
    results_imagery.install_refresh(initial.root, staged)
    before = verify_results_view(initial.root)
    repeated = curate()
    assert repeated.manifest.files == before.files
    assert any("Portable_0p50m" in item.path for item in repeated.manifest.files)
    assert not any("Portable_0p10m" in item.path for item in repeated.manifest.files)


def _image(path: Path, *, resolution: float = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    values = np.full((4, 64, 64), 180, dtype="uint8")
    values[3] = 255
    values[3, :10, :10] = 0
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        count=4,
        width=64,
        height=64,
        dtype="uint8",
        crs="EPSG:32647",
        transform=from_origin(314000, 5096000, resolution, resolution),
        photometric="RGB",
        alpha="YES",
    ) as dst:
        dst.write(values)
    return path


def _fixture(root: Path) -> ResultsViewManifest:
    phase = root / "05_drone_lidar"
    ortho = _image(phase / "data/Test_Drone_Orthomosaic_EPSG32647_v01.tif")
    terrain = _image(phase / "data/DTM.tif")
    vrt_mosaic.build_vrt_mosaic(
        (ortho,), ortho.with_name("Test_Drone_Orthomosaic_Portable_0p10m_EPSG32647_v01.vrt")
    )
    project = phase / "projects/Test_Drone_3D_Field_Project.qgz"
    qgis_project.write_layered_qgz(
        project,
        epsg=32647,
        title="Original 3D project",
        layers=[
            qgis_project.QgzLayer(
                "Drone DTM",
                "../data/DTM.tif",
                "Raster",
                provider="gdal",
                raster_style=qgis_project.rgb_style(),
            ),
            qgis_project.QgzLayer(
                "Drone orthomosaic",
                "../data/" + ortho.name,
                "Raster",
                provider="gdal",
                raster_style=qgis_project.rgb_style(),
            ),
        ],
        terrain_layer_name="Drone DTM",
        initial_extent=qgis_project.QgzExtent(314000, 5095936, 314064, 5096000),
    )
    files = tuple(
        ResultsFile(
            phase_id="05",
            origin="pipeline-output",
            source_run_id=RUN,
            path=p.relative_to(root).as_posix(),
            sha256=sha256_file(p),
            size_bytes=p.stat().st_size,
            source_path=f"{RUN}/phases/05/{p.name}",
            source_sha256=sha256_file(p),
            source_size_bytes=p.stat().st_size,
        )
        for p in sorted(root.rglob("*"))
        if p.is_file()
    )
    manifest = ResultsViewManifest.create(
        project_name="Test",
        source_run_id=RUN,
        source_run_manifest_sha256="a" * 64,
        source_finished_at="2026-09-14T00:00:00Z",
        phases=(
            ResultsPhase(
                phase_id="05",
                source_run_id=RUN,
                execution_mode="automated",
                gate_status="go",
                gate_provisional=False,
                human_review_or_qaqc_pending=False,
                output_count=len(files),
            ),
        ),
        files=files,
    )
    (root / "run-summary.json").write_text(manifest.model_dump_json(indent=2))
    assert terrain.is_file()
    return manifest


def _xml(path: Path):
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )


def test_refresh_preserves_terrain_3d_and_original_source_proofs(tmp_path):
    root = tmp_path / "results"
    original = _fixture(root)
    sources = {"L": _image(tmp_path / "L.tif"), "P1": _image(tmp_path / "P1.tif", resolution=0.2)}
    before_project = _xml(next(root.rglob("*.qgz")))
    archive = tmp_path / "refresh1"
    stage = results_imagery.prepare_refresh(root, archive, sources, target_epsg=32647)
    assert verify_results_view(root) == original
    staged = verify_results_view(stage)
    assert staged.format_version == "1.4.0"
    assert staged.source_run_id == original.source_run_id
    terrain = next(f for f in original.files if f.path.endswith("/DTM.tif"))
    assert terrain in staged.files
    after_project = _xml(next(stage.rglob("*.qgz")))
    assert ET.tostring(before_project.find("ElevationProperties")) == ET.tostring(
        after_project.find("ElevationProperties")
    )
    assert after_project.find(".//mapViewDocks3D/view/qgis3d/terrain").get(
        "layer"
    ) == before_project.find(".//mapViewDocks3D/view/qgis3d/terrain").get("layer")
    assert len(after_project.findall(".//projectlayers/maplayer")) == 3
    for file in staged.files:
        if file.origin == "imagery-refresh":
            assert file.source_run_id is None
            assert sha256_file(tmp_path / file.source_path) == file.sha256
    results_imagery.install_refresh(root, stage)
    assert verify_results_view(root) == staged
    assert verify_results_view(archive / "previous_results") == original
    assert sha256_file(root / terrain.path) == terrain.sha256
    assert json.loads((root / "05_drone_lidar/reports/Drone_Preview_Refresh.json").read_text())[
        "sources"
    ][0]["grid_and_mask_verified"]


def test_refresh_rejects_corrupt_preview_before_touching_results(tmp_path):
    root = tmp_path / "results"
    original = _fixture(root)
    with pytest.raises(Exception, match="missing"):
        results_imagery.prepare_refresh(
            root, tmp_path / "refresh", {"L": tmp_path / "missing.tif"}, target_epsg=32647
        )
    assert verify_results_view(root) == original


def test_refresh_provenance_cannot_claim_another_phase_execution(tmp_path):
    file = _fixture(tmp_path / "results").files[0]
    payload = file.model_dump()
    payload["origin"] = "imagery-refresh"
    with pytest.raises(ValueError, match="must not claim"):
        ResultsFile.model_validate(payload)
