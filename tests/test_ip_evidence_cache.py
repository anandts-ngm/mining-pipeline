import json
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.core.ip import evidence_cache


@pytest.fixture
def cache(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("original observations")
    field = tmp_path / "field"
    field.mkdir()
    (field / "first.txt").write_text("field observations")
    spec = {
        "epsg": 32646,
        "boundary": {"path": str(source)},
        "samples": {"path": str(source), "layer": "samples"},
        "planning_evidence": {
            "geological_mapping": {"observations": [{"path": str(field), "glob": "*.txt"}]}
        },
    }
    frame = gpd.GeoDataFrame({"value": [7]}, geometry=[Point(450000, 5100000)], crs=32646)  # ty: ignore[no-matching-overload]
    result = {"rasters": [], "frames": {"geology": frame}, "metadata": {"aster": {"date": "2002"}}}
    sources = [
        {"path": p, "sha256": sha256_file(Path(p)), "role": "static input"}
        for p in evidence_cache.input_selection(spec, Path)
    ]
    path = evidence_cache.save(tmp_path / "old", result, spec, sources, resolve=Path)
    return path, spec, source, field


def test_static_reuse_preserves_geometry_and_rejects_changed_source(cache, tmp_path):
    path, spec, source, _ = cache
    used = []
    result = evidence_cache.load(
        path, tmp_path / "new", spec, lambda p, role: used.append(p), resolve=Path
    )
    assert len(used) == 2
    assert result["frames"]["geology"].iloc[0].geometry == Point(450000, 5100000)
    assert result["metadata"]["aster"]["date"] == "2002"
    source.write_text("new observations")
    with pytest.raises(ValueError, match="input changed"):
        evidence_cache.load(path, tmp_path / "new", spec, lambda *args: None, resolve=Path)


def test_static_reuse_detects_added_field_acquisition_and_sample_layer(cache, tmp_path):
    path, spec, _, field = cache
    (field / "second.txt").write_text("new field observations")
    with pytest.raises(ValueError, match="selection changed"):
        evidence_cache.load(path, tmp_path / "new", spec, lambda *args: None, resolve=Path)
    spec["samples"]["layer"] = "different_samples"
    with pytest.raises(ValueError, match="settings changed"):
        evidence_cache.load(path, tmp_path / "new", spec, lambda *args: None, resolve=Path)


def test_static_reuse_rejects_altered_product(cache, tmp_path):
    path, spec, _, _ = cache
    record = json.loads(path.read_text())
    (path.parent.parent / record["package"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="artifact changed"):
        evidence_cache.load(path, tmp_path / "new", spec, lambda *args: None, resolve=Path)


def test_static_reuse_rejects_a_changed_algorithm_or_runtime(cache, tmp_path, monkeypatch):
    path, spec, _, _ = cache
    monkeypatch.setattr(evidence_cache, "numerical_identity", lambda: {"code_sha256": "changed"})
    with pytest.raises(ValueError, match="code/runtime changed"):
        evidence_cache.load(path, tmp_path / "new", spec, lambda *args: None, resolve=Path)
