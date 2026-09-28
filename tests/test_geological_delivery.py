"""Portable geological rendering, independent dependencies and complete map groups."""

import json
import subprocess
import sys
import zipfile
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.products.geological_mapping import (
    UNIFIED_GROUP,
    UNIFIED_LAYERS,
    qgis_layers,
    stratigraphy_pages,
)
from mining_pipeline.products.qgis_project import QgzExtent, write_layered_qgz
from mining_pipeline.products.raster_render import image_window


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


@pytest.mark.parametrize("kind", ["gray", "palette", "rgb", "rgba", "gray16"])
def test_source_legend_preserves_grayscale_palette_and_rgb_content(tmp_path, kind):
    values = np.array([[0, 1], [2, 3]], dtype="uint8")
    expected = np.stack([values * 50] * 3, axis=-1)
    data = (values * 50)[None]
    if kind == "palette":
        data = values[None]
        palette = {
            0: (255, 20, 30, 255),
            1: (20, 255, 30, 255),
            2: (20, 30, 255, 255),
            3: (50, 60, 70, 255),
        }
        expected = np.array([[palette[int(v)][:3] for v in row] for row in values], dtype="uint8")
    elif kind in ("rgb", "rgba"):
        data = np.stack([values * 50, np.full_like(values, 80), np.full_like(values, 140)])
        expected = data.transpose(1, 2, 0).copy()
        if kind == "rgba":
            alpha = np.full_like(values, 255)
            alpha[0, 0] = 0
            data = np.concatenate([data, alpha[None]])
            expected[0, 0] = 255
    elif kind == "gray16":
        data = (1000 + values.astype("uint16") * 1000)[None]
        expected = np.repeat((values * 85)[:, :, None], 3, axis=2)
    path = tmp_path / f"{kind}.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=len(data),
        dtype=data.dtype,
        crs="EPSG:32646",
        transform=from_origin(500000, 5100000, 1, 1),
    ) as ds:
        ds.write(data)
        if kind == "palette":
            ds.write_colormap(1, palette)
        if kind == "rgba":
            ds.colorinterp = (
                ColorInterp.red,
                ColorInterp.green,
                ColorInterp.blue,
                ColorInterp.alpha,
            )
    image = image_window(path, [0, 0, 2, 2])
    np.testing.assert_array_equal(np.array(image), expected)
    context = {
        "sources": [
            {
                "id": "legend",
                "path": str(path),
                "description": "Historical source",
                "legend_window": [0, 0, 2, 2],
            }
        ],
        "units": [],
        "spatial_assignment": "Unknown",
        "thickness_status": "Unknown",
    }
    pages = stratigraphy_pages({"stratigraphy": context})
    assert pages[-1].images["Legend"].rgb == expected.tobytes()


def test_nodata_source_legend_is_white_and_crop_size_is_bounded(tmp_path):
    path = tmp_path / "float.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float32",
        nodata=-9999,
        crs="EPSG:32646",
        transform=from_origin(500000, 5100000, 1, 1),
    ) as ds:
        values = np.arange(16, dtype="float32").reshape(4, 4)
        values[0, 0] = -9999
        ds.write(values, 1)
    image = image_window(path, [0, 0, 4, 4])
    np.testing.assert_array_equal(np.asarray(image)[0, 0], [255, 255, 255])
    assert image_window(path, [0, 0, 4, 4], maximum_size=(2, 2)).size == (2, 2)


def test_rgb_nodata_does_not_erase_valid_zero_valued_colour_channels(tmp_path):
    path = tmp_path / "primary_colours.tif"
    rgb = np.array([[[255, 0, 0], [0, 255, 0]], [[0, 0, 255], [0, 0, 0]]], dtype="uint8")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        count=3,
        width=2,
        height=2,
        dtype="uint8",
        nodata=0,
        crs="EPSG:32646",
        transform=from_origin(500000, 5100000, 1, 1),
    ) as ds:
        ds.write(rgb.transpose(2, 0, 1))
    rgb[1, 1] = 255
    np.testing.assert_array_equal(np.asarray(image_window(path, [0, 0, 2, 2])), rgb)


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
    for suffix in ("pdf", "html", "qgz"):
        assert (tmp_path / f"delivery/IP_Survey_Plan.{suffix}").stat().st_size > 100
