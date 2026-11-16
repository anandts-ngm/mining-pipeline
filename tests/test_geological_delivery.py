"""Portable geological rendering and complete map groups."""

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
    polygon = frame({"class_id": [1], "tir_domain_id": [1], "geometry": [area]})
    trace = frame({"geometry": [LineString([(500000, 5100000), (500900, 5100900)])]})
    frames = dict.fromkeys(
        (
            "aster_alteration",
            "aster_spectral_coincidence",
            "geological_mapping",
            "aster_tir_domains",
        ),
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
    assert "aster_tir_domains" not in sources
    assert any("TIR index base" in n.get("name", "") for n in group.findall("layer-tree-layer"))
