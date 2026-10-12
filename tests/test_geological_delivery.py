"""Portable geological rendering, independent dependencies and complete map groups."""

import json
import subprocess
import sys
import zipfile
from xml.etree import ElementTree as ET

import geopandas as gpd
import pandas as pd
from shapely.geometry import LineString, Point, box

from mining_pipeline.products.geological_mapping import (
    UNIFIED_GROUP,
    UNIFIED_LAYERS,
    qgis_layers,
)
from mining_pipeline.products.qgis_project import QgzExtent, write_layered_qgz


def frame(records):
    return gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=32646)  # ty: ignore[no-matching-overload]


def test_unified_qgis_group_contains_all_four_themes_and_the_integrated_base(tmp_path):
    area = box(500000, 5100000, 500900, 5100900)
    polygon = frame({"class_id": [1], "lithology_id": [1], "geometry": [area]})
    trace = frame({"geometry": [LineString([(500000, 5100000), (500900, 5100900)])]})
    frames = dict.fromkeys(
        ("aster_alteration", "aster_mineralization", "geological_mapping", "aster_lithology"),
        polygon,
    )
    frames.update(
        aster_structure=trace,
        mapped_geological_trace=trace,
        field_geology_observation=frame({"geometry": [Point(500450, 5100450)]}),
    )
    package = tmp_path / "geology.gpkg"
    for key, data in frames.items():
        data.to_file(package, layer=key)
    layers = qgis_layers(package, frames, 32646)
    write_layered_qgz(
        tmp_path / "map.qgz",
        title="Geology",
        epsg=32646,
        layers=layers,
        initial_extent=QgzExtent(*area.bounds),
    )
    with zipfile.ZipFile(tmp_path / "map.qgz") as bundle:
        root = ET.fromstring(bundle.read(next(n for n in bundle.namelist() if n.endswith(".qgs"))))
    group = next(g for g in root.iter("layer-tree-group") if g.get("name") == UNIFIED_GROUP)
    sources = {
        n.get("source", "").split("layername=")[-1] for n in group.findall("layer-tree-layer")
    }
    assert sources == set(UNIFIED_LAYERS)
    assert all(n.get("checked") == "Qt::Checked" for n in group.findall("layer-tree-layer"))
    assert "aster_lithology" not in sources
    assert any("lithology base" in n.get("name", "") for n in group.findall("layer-tree-layer"))


def test_ip_evidence_delivery_runs_without_optional_satellite_processing(tmp_path):
    package = tmp_path / "source.gpkg"
    frame({"geometry": [box(498000, 5098000, 502000, 5102000)]}).to_file(package, layer="boundary")
    frame({"geometry": [box(499800, 5099800, 500200, 5100200)]}).to_file(package, layer="target")
    frame(
        {
            "sample_id": ["S1"],
            "sample_type": ["RockChip"],
            "anomalous_count": [1],
            "Cu_anomalous": [True],
            "Cu_ppm": [1000],
            "Au_ppm": [0.1],
            "geometry": [Point(500000, 5100000)],
        }
    ).to_file(package, layer="sample")
    spec = {
        "project": "Dependency regression",
        "epsg": 32646,
        "boundary": {"path": "{input}/source.gpkg"},
        "targets": [{"path": "{input}/source.gpkg", "layer": "target", "id_prefix": "T"}],
        "samples": {"path": "{input}/source.gpkg", "layer": "sample"},
        "metal_elements": ["Cu"],
        "rock_sample_types": ["RockChip"],
        "planning_evidence": {"consolidated_lines": True},
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    script = """
import importlib.abc, sys
from pathlib import Path
class NoSatelliteProcessing(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'skimage' or fullname.startswith('skimage.'):
            raise ModuleNotFoundError('Optional satellite processing dependency imported: ' + fullname)
sys.meta_path.insert(0, NoSatelliteProcessing())
from mining_pipeline.engine.workflows.ip_plan import execute
root=Path(sys.argv[1])
execute(root/'spec.json',root/'delivery',input_root=root,work_root=root)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / "delivery/IP_Survey_Plan.pdf").exists()
    for suffix in ("html", "qgz"):
        assert (tmp_path / f"delivery/IP_Survey_Plan.{suffix}").stat().st_size > 100
