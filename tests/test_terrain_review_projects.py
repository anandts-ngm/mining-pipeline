"""QGIS projects for terrain runs, and one review project across terrain and satellite runs."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pytest
import rasterio
from shapely.geometry import LineString

from mining_pipeline.core.spatial.raster_writers import read_physical
from mining_pipeline.core.terrain import processing
from mining_pipeline.products import qgis_project, terrain
from tests.test_terrain_processing import _source, _spec


def _scale(layer_xml: str) -> dict:
    marker = 'scientificColorScale="'
    start = layer_xml.index(marker) + len(marker)
    return json.loads(layer_xml[start : layer_xml.index('"', start)].replace("&quot;", '"'))


def _layers_by_name(project: Path) -> dict[str, dict[str, str]]:
    return {layer["name"]: layer for layer in qgis_project.read_qgz_layers(project)}


def _terrain_run(tmp_path):
    glo = _source(tmp_path, "regional", "COPERNICUS_GLO30")
    glo["derivatives"] = []
    ged = _source(tmp_path, "ground", "GEDTM30", offset=-3, scale=0.1)
    spec = _spec(
        glo,
        ged,
        derivatives=["hillshade_045", "hillshade_315", "aspect", "lrm_60m", "lrm_120m"],
    )
    out = tmp_path / "out"
    result = processing.process(spec, out, base=tmp_path)
    draft = out / "ground" / "lineaments.gpkg"
    gpd.GeoDataFrame(
        {"length_m": [380.0]},
        geometry=[LineString([(600030, 5099970), (600300, 5099700)])],
        crs="EPSG:32649",
    ).to_file(draft, layer="lineament_draft")  # ty: ignore[no-matching-overload]
    products = [
        *result["products"],
        {
            "name": "ground:lineaments",
            "path": str(draft),
            "quantity": "lineament_draft",
            "role": "x",
        },
    ]
    return out, products


def test_terrain_project_groups_and_styles_every_product_from_its_contract(tmp_path):
    out, products = _terrain_run(tmp_path)

    view = terrain.write_project(
        products, out, target_epsg=32649, title="Terrain", default_source="ground"
    )

    project = Path(view["project"])
    assert project == out / terrain.PROJECT
    layers = _layers_by_name(project)
    assert layers["ground / hillshade_315 [1]"]["checked"] == "Qt::Checked"
    assert layers["ground / lineaments"]["checked"] == "Qt::Checked"
    assert layers["ground / lineaments"]["group"] == terrain.STRUCTURE
    assert layers["ground / lineaments"]["datasource"].endswith("|layername=lineament_draft")
    hidden = {name for name, layer in layers.items() if layer["checked"] != "Qt::Checked"}
    assert "ground / hillshade_045 [1]" in hidden and "regional / elevation [m]" in hidden
    assert layers["ground / lrm_60m [m]"]["group"] == terrain.RELIEF
    for layer in layers.values():
        assert (project.parent / layer["datasource"].partition("|")[0]).is_file()

    styles = {entry["name"]: entry["scale"] for entry in view["layers"]}
    # Local relief is signed, so zero sits on the diverging ramp's neutral centre.
    relief = styles["ground:lrm_60m"]
    assert relief["palette"] == "signed_terrain" and relief["minimum"] == -relief["maximum"]
    assert relief["palette_name"] == "BrBG"
    assert styles["ground:elevation"]["palette_name"] == "terrain 0.25-1"
    assert styles["ground:aspect"]["palette_name"] == "twilight"
    assert styles["ground:aspect"]["normalization"] == "cyclic"
    assert (styles["ground:aspect"]["minimum"], styles["ground:aspect"]["maximum"]) == (0.0, 360.0)
    # The two elevation surfaces share one stretch so they compare directly...
    assert styles["regional:elevation"]["minimum"] == styles["ground:elevation"]["minimum"]
    assert "shared" in styles["ground:elevation"]["limits_basis"]
    assert styles["regional:elevation"]["unit"] == "m"
    # ...and the stretch is in metres, although the ground source stores scaled integers.
    physical = []
    for name in ("regional", "ground"):
        with rasterio.open(out / name / "elevation.tif") as raster:
            physical.append(read_physical(raster).compressed())
    low, high = min(v.min() for v in physical), max(v.max() for v in physical)
    shared = styles["ground:elevation"]
    assert low - 1e-6 <= shared["minimum"] < shared["maximum"] <= high + 1e-6
    # ...while each relief radius is stretched on its own values.
    assert "shared" not in styles["ground:lrm_60m"]["limits_basis"]
    assert "shared" not in styles["ground:lrm_120m"]["limits_basis"]
    with pytest.raises(ValueError, match="already exists"):
        terrain.write_project(products, out, target_epsg=32649, title="Terrain")


def test_terrain_project_refuses_products_outside_the_run_and_unknown_quantities(tmp_path):
    out, products = _terrain_run(tmp_path)
    outside = [dict(products[0], path=str(tmp_path / "regional.tif"))]
    with pytest.raises(ValueError, match="outside the run output"):
        terrain.write_project(outside, out, target_epsg=32649, title="Terrain")
    unknown = [dict(products[0], quantity="wetness_index")]
    with pytest.raises(ValueError, match="no terrain display"):
        terrain.write_project(unknown, out, target_epsg=32649, title="Terrain")


def _small_project(folder: Path, colour: str) -> Path:
    folder.mkdir(parents=True)
    package = folder / "layers.gpkg"
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[LineString([(0, 0), (10, 10)])], crs="EPSG:32649"
    ).to_file(package, layer="faults")  # ty: ignore[no-matching-overload]
    return qgis_project.write_layered_qgz(
        folder / "project.qgz",
        epsg=32649,
        title=folder.name,
        layers=[
            qgis_project.QgzLayer(
                name="Licence boundary",
                source="layers.gpkg|layername=faults",
                geometry="LineString",
                group="Context",
                symbol=("line", {"line_color": colour, "line_width": "0.4"}),
            ),
            qgis_project.QgzLayer(
                name="Hidden copy",
                source="layers.gpkg|layername=faults",
                geometry="LineString",
                group="Context",
                visible=False,
            ),
        ],
    )
