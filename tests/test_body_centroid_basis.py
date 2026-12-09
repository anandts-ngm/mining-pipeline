"""Surface mesh centres retain their numerical sampling basis in shared products."""

import json

import geopandas as gpd
import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import scene_body_context
from mining_pipeline.core.magnetics import bodies
from mining_pipeline.products import scene_compose
from tests.helpers.scenes import with_cells


def test_asymmetric_pyramid_vertex_mean_is_qualified_separately_from_volume_centroid():
    import pyvista as pv

    points = np.array([[0, 0, -10], [8, 0, -10], [8, 4, -10], [0, 4, -10], [1, 1, -4]])
    faces = np.array([[0, 2, 1], [0, 3, 2], [0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]])
    surface = pv.PolyData(points.astype(float), np.c_[np.full(len(faces), 3), faces].ravel())
    # A pyramid's volume centroid lies one quarter of the way from its base centre to apex.
    volume_centroid = np.array([3.25, 1.75, -8.5])
    vertex_mean = np.array([3.4, 1.8, -8.8])
    assert surface.volume == pytest.approx(8 * 4 * 6 / 3)
    assert not np.allclose(vertex_mean, volume_centroid)

    part = bodies.part_metrics(surface, lambda e, n: np.zeros_like(e), min_cells=1)[0]
    assert part["centroid_basis"] == "surface_vertex_mean"
    assert "unweighted" in part["centroid_basis_description"].lower()
    assert "volume" in part["centroid_basis_description"].lower()
    actual = [part[f"centroid_{axis}_m"] for axis in ("easting", "northing", "elevation")]
    assert actual == pytest.approx(vertex_mean)
    assert part["volume_m3"] == pytest.approx(64)
    assert part["orientation_basis"] == "horizontal_surface_vertex_pca"
    assert "geological" in part["orientation_basis_description"].lower()


def test_body_centroid_basis_survives_shared_scene_context():
    context = scene_body_context(
        {
            "centroid_basis": "surface_vertex_mean",
            "orientation_basis": "horizontal_surface_vertex_pca",
        },
        epsg=32649,
    )
    assert context["centroid_basis"] == "surface_vertex_mean"
    assert context["orientation_basis"] == "horizontal_surface_vertex_pca"


def test_native_body_manifest_gis_and_shared_scene_preserve_geometry_metric_bases(tmp_path):
    x, y, z = np.meshgrid(np.arange(5, 60, 10), np.arange(5, 60, 10), np.arange(-55, 0, 10))
    centres = np.column_stack((x.ravel(), y.ravel(), z.ravel()))
    values = np.exp(-np.sum((centres - [30, 30, -30]) ** 2, axis=1) / 300)
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 10),
        quantities={"chargeability": values},
        output_dir=tmp_path,
        scope="CENTRE",
        cell=10,
        epsg=32649,
        terrain_of=lambda e, n: np.zeros_like(e),
        levels=(80,),
        smoothing_cells=0,
        level_unit="mV/V",
    )
    manifest = json.loads(
        (tmp_path / "CENTRE_Inversion_Bodies_v01.json").read_text(encoding="utf-8")
    )
    records = manifest["bodies"]
    assert records and all(record["centroid_basis"] == "surface_vertex_mean" for record in records)
    rows = gpd.read_file(tmp_path / "CENTRE_Inversion_Bodies_v01.gpkg", layer=bodies.BODIES_LAYER)
    parts = gpd.read_file(tmp_path / "CENTRE_Inversion_Bodies_v01.gpkg", layer=bodies.PARTS_LAYER)
    assert rows.centroid_basis.eq("surface_vertex_mean").all()
    assert parts.centroid_basis.eq("surface_vertex_mean").all()
    assert parts.orientation_basis.eq("horizontal_surface_vertex_pca").all()
    context = scene_body_context(bodies.load_bodies(tmp_path)[0], epsg=32649)
    metadata = context["scientific_metadata"]
    assert metadata["centroid_basis"] == "surface_vertex_mean"
    assert "volume" in metadata["centroid_basis_description"].lower()
    assert metadata["part_orientation_basis"] == "horizontal_surface_vertex_pca"

    scene_path = scene_compose.write_scene_html(
        tmp_path,
        "CENTRE",
        project_name="Geometry basis fixture",
        run_id="centroid-basis",
        epsg=32649,
        bodies=with_cells(bodies.load_bodies(tmp_path), centres, {"chargeability": values}, 10),
        surface_elevation_m=0,
        boundary=None,
        status="DIAGNOSTIC_ONLY",
    )
    html = scene_path.read_text(encoding="utf-8")
    start = html.index('<script id="scene" type="application/json">')
    payload = json.loads(html[html.index(">", start) + 1 : html.index("</script>", start)])
    for body in payload["bodies"]:
        assert body["scientific_metadata"]["centroid_basis"] == "surface_vertex_mean"
        assert all(part["centroid_basis"] == "surface_vertex_mean" for part in body["parts"])
        assert all(
            part["orientation_basis"] == "horizontal_surface_vertex_pca" for part in body["parts"]
        )
    assert all(
        node["scientific_metadata"]["centroid_basis"] == "surface_vertex_mean"
        for node in payload["nodes"]
        if node["role"] == "model_prediction"
    )
