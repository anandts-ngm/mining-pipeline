from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin

from mining_pipeline.config import PathsConfig
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.phases.phase05_drone_lidar import Phase05DroneLidar
from mining_pipeline.products import ortho_previews
from tests.helpers.rasters import write_raster as _write_test_raster


def _preview(path: Path, *, resolution: float = 0.5, epsg: int = 32647) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.full((4, 64, 64), 255, dtype="uint8")
    data[:3, 32:] = 0  # Valid black and white must both survive mask conversion.
    data[3, :16, :16] = 0
    _write_test_raster(
        path,
        width=64,
        height=64,
        count=4,
        dtype="uint8",
        crs=f"EPSG:{epsg}",
        transform=from_origin(314000, 5096000, resolution, resolution),
        photometric="RGB",
        alpha="YES",
        values=data,
        colorinterp=(ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha),
        tags={"destriped": "True", "note": "derived viewing overview"},
    )
    return path


def test_preview_package_keeps_camera_grids_masks_and_portability(tmp_path):
    sources = {
        "L": _preview(tmp_path / "producer" / "L_overview.tif"),
        "P1": _preview(tmp_path / "producer" / "P1_overview.tif", resolution=0.02),
    }
    output = tmp_path / "package"
    paths = ortho_previews.write_package(sources, output, target_epsg=32647, prefix="Test")
    assert len(paths) == 6
    records = json.loads(next(p for p in paths if p.suffix == ".json").read_text())["sources"]
    for record in records:
        with (
            rasterio.open(record["source"]) as src,
            rasterio.open(output / record["output"]) as dst,
        ):
            assert src.transform == dst.transform
            assert src.crs == dst.crs
            assert src.shape == dst.shape
            np.testing.assert_array_equal(src.dataset_mask(), dst.dataset_mask())
        assert record["source_tags"]["destriped"] == "True"
        assert len(record["source_sha256"]) == 64
    moved = tmp_path / "moved"
    shutil.move(str(output), str(moved))
    shutil.rmtree(tmp_path / "producer")
    for path in moved.glob("*.vrt"):
        with rasterio.open(path) as ds:
            assert ds.dataset_mask().any()
    project = next(moved.glob("*.qgz"))
    with zipfile.ZipFile(project) as archive:
        xml = ET.fromstring(archive.read(next(n for n in archive.namelist() if n.endswith(".qgs"))))
    layer_sources = [node.text for node in xml.findall(".//maplayer/datasource")]
    assert len(layer_sources) == 2
    assert all((moved / source).is_file() for source in layer_sources)


@pytest.mark.parametrize("problem", ["missing", "crs", "empty", "jpeg"])
def test_invalid_preview_does_not_silently_fall_back(tmp_path, problem):
    source = _preview(tmp_path / "overview.tif", epsg=32649 if problem == "crs" else 32647)
    if problem == "missing":
        source.unlink()
    elif problem == "empty":
        with rasterio.open(source, "r+") as ds:
            ds.write(np.zeros((64, 64), dtype="uint8"), 4)
    elif problem == "jpeg":
        from PIL import Image

        Image.new("RGB", (64, 64)).save(source, format="JPEG")
    with pytest.raises(drone_survey.Phase05DataError):
        ortho_previews.write_package(
            {"L": source}, tmp_path / "output", target_epsg=32647, prefix="Test"
        )
    assert not (tmp_path / "output").exists()


def test_preview_selection_avoids_master_reads_and_hashing(project, monkeypatch):
    cfg, register, work = project
    campaign = work / "campaign"
    master = campaign / "B1" / "dom.tif"
    master.parent.mkdir(parents=True)
    master.write_bytes(b"not a readable raster")
    preview = _preview(work / "producer" / "overview.tif")
    cfg.paths.phase05_ortho_preview_sources = {"L": preview}
    monkeypatch.setenv("MINING_PIPELINE_PHASE05_SOURCE_ROOT", str(campaign))
    candidates = phase_input_candidates(
        cfg, register, Phase05DroneLidar(), raw_index={}, dry_run=False
    )
    assert preview in {item.path for item in candidates}
    assert master not in {item.path for item in candidates}
    spec = drone_survey.SurveyLayoutSpec(ortho_preview_sources=(preview,))
    survey = drone_survey.inspect_survey(campaign, target_epsg=32647, survey=spec)
    assert survey.blocks[0].dom is None
    before = drone_survey.source_tree_identity(campaign, survey=spec)
    master.write_bytes(b"master changed but is not consumed")
    assert before == drone_survey.source_tree_identity(campaign, survey=spec)
    with rasterio.open(preview, "r+") as ds:
        ds.update_tags(updated="yes")
    assert before != drone_survey.source_tree_identity(campaign, survey=spec)


def test_conflicting_preview_and_master_selection_rejected(tmp_path):
    with pytest.raises(ValueError, match="not both"):
        PathsConfig(
            raw_root=tmp_path,
            output_root=tmp_path,
            runs_root=tmp_path,
            phase05_processed_ortho_root=tmp_path,
            phase05_ortho_preview_sources={"L": tmp_path / "overview.tif"},
        )


def test_processed_ortho_discovery_matches_consumer_case_and_expansion(project, monkeypatch):
    cfg, register, work = project
    campaign = work / "campaign"
    (campaign / "B1").mkdir(parents=True)
    processed = work / "photogrammetry"
    master = _preview(processed / "B1" / "runs" / "run1" / "master" / "b1_ORTHO_MASTER.TIF")
    metadata = master.parent / "QA.JSON"
    metadata.write_text("{}")
    ignored = processed / "derived" / "many_tiles" / "excluded.JSON"
    ignored.parent.mkdir(parents=True)
    ignored.write_text("{}")
    monkeypatch.setattr(
        Path, "expanduser", lambda path: work / str(path)[2:] if str(path).startswith("~") else path
    )
    cfg.paths.phase05_processed_ortho_root = Path("~/photogrammetry")
    cfg.paths.phase05_source = campaign
    candidates = phase_input_candidates(
        cfg, register, Phase05DroneLidar(), raw_index={}, dry_run=False
    )
    selected = {item.path for item in candidates if item.source_key == "phase05_processed_orthos"}
    assert selected == {master, metadata}
    survey = drone_survey.inspect_survey(
        campaign,
        target_epsg=32647,
        survey=drone_survey.SurveyLayoutSpec(processed_ortho_root=cfg.phase05_processed_ortho_root),
    )
    ortho = survey.blocks[0].preferred_ortho
    assert ortho is not None and ortho.path == master
