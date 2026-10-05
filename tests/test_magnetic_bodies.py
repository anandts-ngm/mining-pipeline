"""Smooth 3-D bodies from voxel inversion models: surfaces, footprints, scene, atlas pages."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.core.magnetics import anomalies, bodies
from mining_pipeline.products import magnetic_atlas, qgis_project

EPSG = 32649
CELL = 20.0
GROUND = 1_200.0
# A 25 m regular "octree" of 20 m cubes over 600 x 600 m and 300 m depth, holding one body.
BODY_CENTRE = (683_300.0, 5_452_300.0, GROUND - 120.0)


def _voxel_model():
    eastings = np.arange(683_000.0 + CELL / 2, 683_600.0, CELL)
    northings = np.arange(5_452_000.0 + CELL / 2, 5_452_600.0, CELL)
    elevations = np.arange(GROUND - 300.0 + CELL / 2, GROUND, CELL)
    ee, nn, zz = np.meshgrid(eastings, northings, elevations, indexing="ij")
    centres = np.column_stack((ee.ravel(), nn.ravel(), zz.ravel()))
    widths = np.full_like(centres, CELL)
    radius = np.sqrt(
        ((centres[:, 0] - BODY_CENTRE[0]) / 90.0) ** 2
        + ((centres[:, 1] - BODY_CENTRE[1]) / 60.0) ** 2
        + ((centres[:, 2] - BODY_CENTRE[2]) / 50.0) ** 2
    )
    amplitude = 0.08 * np.exp(-(radius**2)) + 0.0005
    return centres, widths, amplitude


def _terrain(eastings, northings):
    return np.full(len(np.asarray(eastings)), GROUND)


def _reject_non_finite(token):
    raise AssertionError(f"non-standard JSON constant written: {token}")


@pytest.mark.parametrize("unit", [None, ""])
@pytest.mark.parametrize("percentile", [None, 90])
def test_explicit_unknown_body_unit_is_not_labelled_as_si(unit, percentile):
    record = {"quantity": "susceptibility", "level": 0.02, "unit": unit, "percentile": percentile}
    label = bodies.body_label(record, field_nt=50000)
    assert "unit unrecorded" in label
    assert "SI" not in label and "A/m" not in label
    if percentile is None:
        assert "unit unrecorded" in bodies.level_tag(record)


@pytest.mark.parametrize("quantity,unit", [("susceptibility", "SI"), ("chargeability", "mV/V")])
def test_legacy_body_without_a_unit_keeps_its_known_quantity_convention(quantity, unit):
    record = {"quantity": quantity, "level": 0.02, "percentile": 90}
    assert unit in bodies.body_label(record)


def test_json_safe_turns_non_finite_values_into_null():
    payload = {"a": float("nan"), "b": [1.0, np.float64("inf"), np.int64(3)], "c": (2.5, "x")}
    assert bodies._json_safe(payload) == {"a": None, "b": [1.0, None, 3], "c": [2.5, "x"]}


def test_scope_footprints_come_from_the_campaign_coverage_like_the_inversion(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.spatial import vector_io

    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01", "MAG-B02"], "line_count": [148, 2]},
        geometry=[
            box(683_000.0, 5_452_000.0, 683_600.0, 5_452_600.0),
            box(684_000.0, 5_452_000.0, 684_100.0, 5_452_100.0),
        ],
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(
        coverage, tmp_path / "X_Phase11_Magnetic_Campaign_Data_v01.gpkg", "survey_coverage"
    )
    footprints = bodies.scope_footprints(tmp_path)
    assert set(footprints) == {"regional", "block_MAG_B01", "block_MAG_B02"}
    assert footprints["block_MAG_B01"].area == 600.0 * 600.0  # ty: ignore[unresolved-attribute]
    assert footprints["regional"].area == 600.0 * 600.0 + 100.0 * 100.0  # ty: ignore[unresolved-attribute]
    assert bodies.scope_footprints(tmp_path / "missing") == {}

    scope_dir = tmp_path / "inversion" / "block_MAG_B01"
    scope_dir.mkdir(parents=True)
    (scope_dir / "block_MAG_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps({"depth_core_m": 250.0}), "utf-8"
    )
    depth, footprint, basis = bodies._scope_constraints(scope_dir, footprints["block_MAG_B01"])
    assert depth == 250.0 and footprint is footprints["block_MAG_B01"]
    assert basis == "survey coverage of the inversion scope"
    depth, footprint, basis = bodies._scope_constraints(scope_dir)  # no voxels saved: no hull
    assert depth == 250.0 and footprint is None and basis is None


def test_terrain_sampler_applies_the_campaign_dem_datum_offset(tmp_path):
    import rasterio

    dem = tmp_path / "dem.tif"
    with rasterio.open(
        dem,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="int16",
        crs=f"EPSG:{EPSG}",
        transform=Affine(100.0, 0.0, 683_000.0, 0.0, -100.0, 5_452_400.0),
        nodata=32767,
    ) as dataset:
        data = np.full((4, 4), 850, dtype="int16")
        data[0, 0] = 32767
        dataset.write(data, 1)
    (tmp_path / "X_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps({"settings": {"dem_vertical_offset_m": 26.0}, "metrics": {}}), "utf-8"
    )
    offset = bodies.campaign_dem_vertical_offset(tmp_path)
    assert offset == 26.0
    assert bodies.campaign_dem_vertical_offset(tmp_path / "missing") == 0.0
    sample = bodies.terrain_sampler(
        dem, epsg=EPSG, fallback_elevation=float("nan"), vertical_offset_m=offset
    )
    values = sample([683_250.0, 683_050.0, 690_000.0], [5_452_150.0, 5_452_350.0, 5_452_150.0])
    assert values[0] == 876.0  # DEM 850 + 26 m datum alignment
    assert np.isnan(values[1])  # nodata cell is not offset into a fake elevation
    assert np.isnan(values[2])  # outside the DEM: fallback


@pytest.mark.parametrize("with_airborne", [False, True])
def test_ground_contours_use_the_ground_survey_footprint(tmp_path, with_airborne):
    import geopandas as gpd
    from shapely import equals
    from shapely.geometry import box

    package = tmp_path / "X_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    ground_polygon = box(100, 200, 400, 500)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["GROUND-B01"]}, geometry=[ground_polygon], crs=EPSG
    )
    frame.to_file(package, layer="ground_magnetic_coverage", driver="GPKG")
    if with_airborne:
        frame.assign(block_id="MAG-B01").to_file(package, layer="survey_coverage", driver="GPKG")
    footprints = bodies.scope_footprints(tmp_path)
    assert equals(footprints["block_GROUND_B01"], ground_polygon)


def test_regular_grid_marching_cubes_and_footprint_recover_the_body(tmp_path):
    centres, widths, amplitude = _voxel_model()
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    assert grid.shape == (15, 30, 30) and cell == CELL
    assert np.isfinite(grid).all()
    smoothed = bodies.smooth_grid(grid, 1.0)
    level = float(np.percentile(amplitude, 97))
    surface = bodies.extract_isosurface(smoothed, origin, cell, level)
    assert surface is not None and surface.n_cells > 20 and surface.n_open_edges == 0
    points = np.asarray(surface.points)
    assert abs(points[:, 0].mean() - BODY_CENTRE[0]) < 2 * CELL
    assert abs(points[:, 1].mean() - BODY_CENTRE[1]) < 2 * CELL
    assert abs(points[:, 2].mean() - BODY_CENTRE[2]) < 2 * CELL

    footprint = bodies.footprints(smoothed, origin, cell, level, _terrain, epsg=EPSG)
    assert len(footprint) == 1
    from shapely.geometry import Point

    assert footprint.iloc[0].geometry.contains(Point(BODY_CENTRE[0], BODY_CENTRE[1]))
    depth = footprint.iloc[0]["depth_to_top_m"]
    assert 20.0 <= depth <= 120.0  # top of the body is above its centre at 120 m depth


def test_body_and_footprint_preserve_analytical_sphere_centre():
    axis = np.arange(10.0, 620.0, CELL)
    xyz = np.meshgrid(axis, axis, axis, indexing="ij")
    centres = np.column_stack([a.ravel() for a in xyz])
    centre = np.full(3, 310.0)
    values = np.exp(-np.sum((centres - centre) ** 2, axis=1) / 80.0**2)
    grid, origin, cell = bodies.build_regular_grid(
        centres, np.full_like(centres, CELL), values, cell=CELL
    )
    surface = bodies.extract_isosurface(grid, origin, cell, 0.5)
    assert surface is not None
    points = np.asarray(surface.points)
    # Symmetry fixes the centre independently of interpolation and surface triangulation.
    np.testing.assert_allclose((points.min(0) + points.max(0)) / 2, centre, atol=0.25)
    footprint = bodies.footprints(grid, origin, cell, 0.5, _terrain, epsg=EPSG)
    bounds = footprint.total_bounds
    np.testing.assert_allclose((bounds[:2] + bounds[2:]) / 2, centre[:2], atol=1e-8)


def test_resampling_uses_cell_containment_not_input_order():
    # An octree origin need not be an integer multiple of the requested display spacing.
    axis = np.arange(10.0, 130.0, CELL) + 3.0
    xyz = np.meshgrid(axis, axis, axis, indexing="ij")
    centres = np.column_stack([a.ravel() for a in xyz])
    widths = np.full_like(centres, CELL)
    values = centres @ np.array([1.0, 2.0, 3.0])
    grid, origin, spacing = bodies.build_regular_grid(centres, widths, values, cell=CELL)
    z, y, x = np.indices(grid.shape)
    sample = np.stack([x, y, z], axis=-1) * spacing + np.asarray(origin) + spacing / 2
    inside = ((sample >= 3.0) & (sample < 123.0)).all(axis=-1)
    containing_centres = 13.0 + np.floor((sample - 3.0) / CELL) * CELL
    expected = containing_centres @ np.array([1.0, 2.0, 3.0])
    np.testing.assert_allclose(grid[inside], expected[inside])
    assert np.isnan(grid[~inside]).all()
    permutation = np.random.default_rng(39).permutation(len(values))
    permuted, other_origin, _ = bodies.build_regular_grid(
        centres[permutation], widths[permutation], values[permutation], cell=CELL
    )
    assert other_origin == origin
    np.testing.assert_equal(permuted, grid)


def test_scope_bodies_scene_and_atlas_pages(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString, box

    centres, widths, amplitude = _voxel_model()
    scope_dir = tmp_path / "inversion" / "block_MAG_B01"
    outputs = bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"mvi_amplitude": amplitude, "susceptibility": amplitude * 0.5},
        output_dir=scope_dir,
        scope="block_MAG_B01",
        cell=CELL,
        epsg=EPSG,
        terrain_of=_terrain,
    )
    names = [path.name for path in outputs]
    assert "block_MAG_B01_Inversion_Bodies_v01.json" in names
    assert "block_MAG_B01_Inversion_Bodies_v01.gpkg" in names
    assert "block_MAG_B01_Inversion_Body_Footprints_v01.gpkg" in names
    assert sum(name.endswith(".ply") for name in names) == 4  # two quantities x two levels
    assert sum(name.endswith(".obj") for name in names) == 4
    manifest = json.loads(
        (scope_dir / "block_MAG_B01_Inversion_Bodies_v01.json").read_text("utf-8"),
        parse_constant=_reject_non_finite,
    )
    assert len(manifest["bodies"]) == 4 and manifest["terrain_median_m"] == GROUND
    assert manifest["bodies_geopackage"] == "block_MAG_B01_Inversion_Bodies_v01.gpkg"

    import fiona

    with fiona.open(
        scope_dir / "block_MAG_B01_Inversion_Bodies_v01.gpkg", layer="inversion_bodies"
    ) as source:
        assert source.schema["geometry"] == "3D MultiPolygon"
        features = list(source)
    assert [feature["properties"]["body"] for feature in features] == [
        body["ply"].removesuffix(".ply") for body in manifest["bodies"]
    ]
    surface = features[1]["geometry"]
    assert surface["type"] == "MultiPolygon" and len(surface["coordinates"]) > 20
    ring = surface["coordinates"][0][0]
    assert len(ring) == 4 and len(ring[0]) == 3 and GROUND - 300.0 < ring[0][2] < GROUND
    body = manifest["bodies"][1]  # the tighter p97 body; p90 reaches the surface here
    assert body["quantity"] == "mvi_amplitude" and body["percentile"] == 97.0
    assert 30.0 < body["depth_to_top_m"] < 130.0 and body["face_count"] > 20
    obj_text = (scope_dir / body["obj"]).read_text("ascii").splitlines()
    assert obj_text[1].startswith("# coordinates: projected easting northing elevation")
    assert any(line.startswith("v 683") for line in obj_text[:50])

    records = bodies.load_bodies(tmp_path / "inversion")
    assert len(records) == 4 and records[0]["path"].is_file()
    assert bodies.surface_elevation_for(records) == GROUND
    records[0]["elevation_shift_m"] = -26.0

    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(682_950.0, 5_451_950.0, 683_650.0, 5_452_650.0)],
        crs=f"EPSG:{EPSG}",
    )
    transform = Affine(CELL, 0.0, 683_000.0, 0.0, -CELL, 5_452_600.0)
    eastings, northings = anomalies.grid_axes((30, 30), transform)
    xx, yy = np.meshgrid(eastings, northings)
    residual = 60.0 * np.exp(-((xx - BODY_CENTRE[0]) ** 2 + (yy - BODY_CENTRE[1]) ** 2) / 20_000.0)
    scene = bodies.write_scene_html(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="bodies-test",
        epsg=EPSG,
        bodies=records,
        surface_rgb=magnetic_atlas.residual_rgb(residual),
        surface_extent=magnetic_atlas.grid_extent(residual.shape, transform),
        surface_elevation_m=GROUND,
        boundary=boundary,
        status="PROVISIONAL_NON_SCORING",
        context_drapes=(
            (
                "Satellite composite",
                np.full((10, 10, 4), 200, dtype=np.uint8),
                magnetic_atlas.grid_extent(residual.shape, transform),
            ),
        ),
    )
    html = scene.read_text(encoding="utf-8")
    assert scene.name == "XV023099_Test_Phase11_Magnetic_3D_Scene_v01.html"
    assert "data:image/png;base64," in html and '"bodies": [' in html
    assert "EPSG" in html and "vertical exaggeration" in html.lower()
    assert "<script src=" not in html  # self-contained: no external libraries
    # The browser's JSON.parse is strict: a bare NaN would leave the page blank.
    start = html.index('<script id="scene" type="application/json">')
    payload = html[html.index(">", start) + 1 : html.index("</script>", start)]
    scene_json = json.loads(payload, parse_constant=_reject_non_finite)
    assert len(scene_json["bodies"]) == 4 and scene_json["epsg"] == EPSG

    from mining_pipeline.products.scientific_scene import decode_display_surface

    rendered, _ = decode_display_surface(scene_json["bodies"][0])
    original, _ = bodies.read_surface(records[0]["path"])
    np.testing.assert_allclose(rendered[:, :2], original[:, :2])
    np.testing.assert_allclose(rendered[:, 2], original[:, 2] - 26, atol=0.001)
    unchanged, _ = bodies.read_surface(records[0]["path"])
    np.testing.assert_array_equal(unchanged, original)
    for native, rendered_part in zip(
        records[0]["parts"], scene_json["bodies"][0]["parts"], strict=True
    ):
        for key in ("centroid_elevation_m", "top_elevation_m", "ground_elevation_m"):
            assert rendered_part[key] == pytest.approx(native[key] - 26)
        assert rendered_part["depth_to_top_m"] == native["depth_to_top_m"]
    assert scene_json["bodies"][1]["parts"] == records[1]["parts"]
    # The residual field is the default drape; registered imagery can be swapped in for it.
    assert [surface["name"] for surface in scene_json["surfaces"]] == [
        "Residual magnetic field",
        "Satellite composite",
    ]
    assert {tuple(surface["extent"]) for surface in scene_json["surfaces"]} == {
        magnetic_atlas.grid_extent(residual.shape, transform)
    }
    assert scene_json["surface_elevation_m"] == GROUND
    assert 'id="drape"' in html

    from mining_pipeline.products import magnetics as magnetic_products

    body_layers = magnetic_products._body_qgis_layers(
        qgis_project.QgzLayer(
            "Inversion Bodies",
            "inversion/block_MAG_B01/block_MAG_B01_Inversion_Bodies_v01.gpkg|layername=inversion_bodies",
            "MultiPolygon",
            group=magnetic_products.BODIES_GROUP,
        ),
        scope_dir / "block_MAG_B01_Inversion_Bodies_v01.gpkg",
    )
    assert [layer.name for layer in body_layers] == [
        "block_MAG_B01: mvi_amplitude p90 body (3D)",
        "block_MAG_B01: mvi_amplitude p97 body (3D)",
        "block_MAG_B01: susceptibility p90 body (3D)",
        "block_MAG_B01: susceptibility p97 body (3D)",
    ]
    assert body_layers[1].subset_string == "\"body\" = 'block_MAG_B01_mvi_amplitude_p97_Body_v01'"
    styles = [layer.polygon_3d_style for layer in body_layers]
    assert all(style is not None for style in styles)
    assert [style.opacity for style in styles if style is not None] == [0.45, 1.0, 0.45, 1.0]

    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1"], "block_id": ["MAG-B01"]},
        geometry=[LineString([(683_100.0, 5_452_000.0), (683_100.0, 5_452_600.0)])],
        crs=f"EPSG:{EPSG}",
    )
    grids = {"residual_tmi": residual, "analytic_signal": np.hypot(*np.gradient(residual, CELL))}
    picks = anomalies.pick_anomalies(grids, transform, boundary, epsg=EPSG)
    atlas, *side_reports = magnetic_atlas.write_anomaly_atlas(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="bodies-test",
        epsg=EPSG,
        grids=grids,
        transform=transform,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        status="PROVISIONAL_NON_SCORING",
        stage="INVERSION_READY",
        grid_spacing_m=CELL,
        bodies=records,
        surface_elevation_m=GROUND,
    )
    data = atlas.read_bytes()
    # summary + residual + analytic signal + oblique + footprints + table
    assert b"/Count 5" in data
    assert b"(Oblique 3-D view: inversion bodies beneath the residual field)" in data
    assert b"(Inversion body footprints and depth to top \\(m below ground\\))" in data
    assert b"vertical exaggeration" in data.lower()


def test_bodies_from_saved_models_round_trip(tmp_path):
    """The post-hoc path reads the .vtu the inversion writes and rebuilds the same bodies."""

    import discretize
    import pyvista as pv

    centres, widths, amplitude = _voxel_model()
    # Build a tensor mesh matching the synthetic cells so to_vtk() mirrors the inversion writer.
    h = [np.full(30, CELL), np.full(30, CELL), np.full(15, CELL)]
    mesh = discretize.TensorMesh(h, origin=(683_000.0, 5_452_000.0, GROUND - 300.0))
    order = np.lexsort((mesh.cell_centers[:, 0], mesh.cell_centers[:, 1], mesh.cell_centers[:, 2]))
    values = np.full(mesh.nC, np.nan)
    source_order = np.lexsort((centres[:, 0], centres[:, 1], centres[:, 2]))
    values[order] = amplitude[source_order]
    scope_dir = tmp_path / "inversion" / "regional"
    scope_dir.mkdir(parents=True)
    grid = mesh.to_vtk(models={"magnetization_amplitude_si": values}).cast_to_unstructured_grid()
    grid.save(scope_dir / "regional_MVI_Sparse_Spherical_Model_v01.vtu")
    assert pv.read(scope_dir / "regional_MVI_Sparse_Spherical_Model_v01.vtu").n_cells == 13_500

    outputs = bodies.bodies_from_models(
        tmp_path / "inversion",
        epsg=EPSG,
        terrain_of=bodies.terrain_sampler(None, epsg=EPSG, fallback_elevation=GROUND),
    )
    names = [path.name for path in outputs]
    assert "regional_Inversion_Bodies_v01.json" in names
    records = bodies.load_bodies(tmp_path / "inversion")
    assert len(records) == 2 and all(record["quantity"] == "mvi_amplitude" for record in records)
    assert abs(records[0]["centroid_easting_m"] - BODY_CENTRE[0]) < 2 * CELL
    assert [record["percentile"] for record in records] == [90.0, 97.0]


def test_tidy_surface_drops_degenerate_cells_instead_of_failing():
    """Cleaning can collapse a sliver into a line cell; decimation used to refuse the mesh."""

    vertices = np.array(
        [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [10.0, 10.0, 0.0], [10.0, 10.0, 0.0]]
    )
    faces = np.array([[0, 1, 2], [1, 3, 2], [3, 4, 1]])  # the last face is a degenerate sliver
    surface = bodies._tidy_surface(vertices, faces)
    assert surface is not None and surface.is_all_triangles and surface.n_cells >= 2


def test_cells_above_the_ground_surface_are_blanked_before_contouring():
    centres, widths, amplitude = _voxel_model()
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    # A sloping ground surface that cuts through the upper third of the model.
    masked = bodies.mask_above_terrain(
        grid, origin, cell, lambda e, n: GROUND - 100.0 + (np.asarray(e) - 683_000.0) * 0.2
    )
    z_centres = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    for column, easting in ((0, 683_010.0), (29, 683_590.0)):
        ground = GROUND - 100.0 + (easting - 683_000.0) * 0.2
        assert np.isnan(masked[z_centres > ground, 5, column]).all()
        assert np.isfinite(masked[z_centres < ground, 5, column]).all()
    level = float(np.percentile(amplitude, 97))
    footprint = bodies.footprints(
        masked,
        origin,
        cell,
        level,
        lambda e, n: GROUND - 100.0 + (np.asarray(e) - 683_000.0) * 0.2,
        epsg=EPSG,
    )
    assert len(footprint) >= 1 and (footprint["depth_to_top_m"] >= 0).all()


def test_bodies_are_confined_to_the_core_depth_and_footprint(tmp_path):
    from shapely.geometry import box

    centres, widths, amplitude = _voxel_model()
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    west_half = box(683_000.0, 5_452_000.0, 683_300.0, 5_452_600.0)
    masked = bodies.mask_outside_core(grid, origin, cell, _terrain, 150.0, west_half)
    z_centres = origin[2] + (np.arange(grid.shape[0]) + 0.5) * cell
    assert np.isnan(masked[z_centres < GROUND - 150.0]).all()  # below the core depth
    assert np.isfinite(masked[z_centres >= GROUND - 150.0, :, :14]).all()  # west columns kept
    assert np.isnan(masked[:, :, 16:]).all()  # east columns are outside the footprint
    assert bodies.mask_outside_core(grid, origin, cell, _terrain, None, None) is grid

    scope_dir = tmp_path / "inversion" / "core_only"
    outputs = bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"mvi_amplitude": amplitude},
        output_dir=scope_dir,
        scope="core_only",
        cell=CELL,
        epsg=EPSG,
        terrain_of=_terrain,
        max_depth_m=150.0,
        footprint_geometry=box(683_000.0, 5_452_000.0, 683_600.0, 5_452_600.0),
    )
    manifest = json.loads((scope_dir / "core_only_Inversion_Bodies_v01.json").read_text("utf-8"))
    assert len(manifest["bodies"]) == 2
    for body in manifest["bodies"]:
        assert body["elevation_bottom_m"] >= GROUND - 150.0 - CELL
        assert body["depth_to_top_m"] >= 0.0
    assert any(path.suffix == ".ply" for path in outputs)


def test_part_metrics_measure_each_blob_against_the_ground_above_it():
    """Two separate blobs must be measured separately, with depth from the DEM above each."""

    centres, widths, amplitude = _voxel_model()
    # A second, deeper and smaller blob to the east of the main one.
    second = np.sqrt(
        ((centres[:, 0] - 683_520.0) / 40.0) ** 2
        + ((centres[:, 1] - 5_452_100.0) / 40.0) ** 2
        + ((centres[:, 2] - (GROUND - 240.0)) / 30.0) ** 2
    )
    amplitude = amplitude + 0.08 * np.exp(-(second**2))
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    smoothed = bodies.smooth_grid(grid, 1.0)
    surface = bodies.extract_isosurface(smoothed, origin, cell, float(np.percentile(amplitude, 98)))
    parts = bodies.part_metrics(surface, _terrain)

    assert len(parts) == 2
    assert [part["part"] for part in parts] == [1, 2]  # numbered largest first
    main, deep = parts
    assert main["strike_length_m"] > deep["strike_length_m"]
    # The main blob is a 90 x 60 m ellipsoid in plan, so it has a real strike; the second is a
    # 40 x 40 m sphere and must not be given one.
    assert main["elongation"] >= bodies.MIN_STRIKE_ELONGATION
    assert main["strike_azimuth_deg"] is not None
    assert deep["elongation"] < bodies.MIN_STRIKE_ELONGATION
    assert deep["strike_azimuth_deg"] is None
    for part in parts:
        assert part["closed"] and part["volume_m3"] > 0.0
        assert part["depth_to_top_m"] < part["depth_to_base_m"]
        # Strike is reported only for an elongated part; a round blob honestly reports none.
        if part["elongation"] >= bodies.MIN_STRIKE_ELONGATION:
            assert 0.0 <= part["strike_azimuth_deg"] < 180.0
        else:
            assert part["strike_azimuth_deg"] is None
        assert part["ground_elevation_m"] == GROUND
        assert part["depth_to_top_m"] == pytest.approx(GROUND - part["top_elevation_m"], abs=1e-6)
    # The main blob is the flat 90 x 60 x 50 m ellipsoid centred 120 m down; the second is deeper.
    assert 60.0 < main["depth_to_top_m"] < 130.0
    assert deep["depth_to_top_m"] > main["depth_to_top_m"]
    assert bodies.part_metrics(None, _terrain) == []


def test_scene_carries_part_measurements_a_ground_grid_and_coordinate_labels(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    centres, widths, amplitude = _voxel_model()
    scope_dir = tmp_path / "inversion" / "block_MAG_B01"
    bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"mvi_amplitude": amplitude},
        output_dir=scope_dir,
        scope="block_MAG_B01",
        cell=CELL,
        epsg=EPSG,
        terrain_of=_terrain,
        max_depth_m=250.0,
    )
    manifest = json.loads(
        (scope_dir / "block_MAG_B01_Inversion_Bodies_v01.json").read_text("utf-8"),
        parse_constant=_reject_non_finite,
    )
    assert manifest["core_depth_m"] == 250.0 and manifest["parts_layer"] == "inversion_body_parts"
    assert all(body["parts"] for body in manifest["bodies"])

    import fiona

    gpkg = scope_dir / "block_MAG_B01_Inversion_Bodies_v01.gpkg"
    assert "inversion_body_parts" in fiona.listlayers(gpkg)
    expected = sum(len(body["parts"]) for body in manifest["bodies"])
    with fiona.open(gpkg, layer="inversion_body_parts") as source:
        fields = set(source.schema["properties"])
        assert {
            "strike_length_m",
            "across_strike_width_m",
            "vertical_extent_m",
            "volume_m3",
        } <= fields
        assert len(source) == expected

    # Rebuilding a folder replaces the package; it must not stack another copy of every part.
    bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"mvi_amplitude": amplitude},
        output_dir=scope_dir,
        scope="block_MAG_B01",
        cell=CELL,
        epsg=EPSG,
        terrain_of=_terrain,
        max_depth_m=250.0,
    )
    with fiona.open(gpkg, layer="inversion_body_parts") as source:
        assert len(source) == expected

    records = bodies.load_bodies(tmp_path / "inversion")
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(682_950.0, 5_451_950.0, 683_650.0, 5_452_650.0)],
        crs=f"EPSG:{EPSG}",
    )
    transform = Affine(CELL, 0.0, 683_000.0, 0.0, -CELL, 5_452_600.0)
    residual = np.zeros((30, 30))
    scene = bodies.write_scene_html(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="parts-test",
        epsg=EPSG,
        bodies=records,
        surface_rgb=magnetic_atlas.residual_rgba(residual),
        surface_extent=magnetic_atlas.grid_extent(residual.shape, transform),
        surface_elevation_m=GROUND,
        boundary=boundary,
        status="PROVISIONAL_NON_SCORING",
    )
    html = scene.read_text(encoding="utf-8")
    start = html.index('<script id="scene" type="application/json">')
    payload = html[html.index(">", start) + 1 : html.index("</script>", start)]
    data = json.loads(payload, parse_constant=_reject_non_finite)
    assert data["core_depth_m"] == 250.0 and data["surface_elevation_m"] == GROUND
    for body in data["bodies"]:
        assert body["parts"] and "strike_length_m" in body["parts"][0]
        assert "top_easting_m" in body["parts"][0] and "ground_elevation_m" in body["parts"][0]
    # The page draws a ground grid with coordinate ticks and a dropper per part.
    assert 'id="labels"' in html and 'id="panel"' in html
    assert "groundGrid" in html and "droppers" in html and "Model bodies" in html
    assert "Ground grid and coordinates" in html and "Depth-to-top droppers" in html
    # Strike is known per part, so the scene draws a bar along it and labels the azimuth.
    assert "strikeVerts" in html and "Strike bars and azimuth" in html
    assert "strike_azimuth_deg" in payload and "&deg;" in html
    # One button clears both panels away, and it stays on screen so they can come back.
    assert 'id="toggle"' in html and "Hide panels" in html and "Show panels" in html


def test_four_bodies_get_four_distinct_colours_by_quantity_and_level():
    """Hue separates the two quantities, shade separates halo from core.

    A three-colour palette cycled by index gave the MVI halo and the susceptibility core the same
    orange, so two of the four surfaces were indistinguishable in the scene, atlas and QGIS.
    """

    surfaces = [
        ("mvi_amplitude", 90.0),
        ("mvi_amplitude", 97.0),
        ("susceptibility", 90.0),
        ("susceptibility", 97.0),
    ]
    colours = [bodies.body_colour(q, p, i) for i, (q, p) in enumerate(surfaces)]
    assert len(set(colours)) == 4
    # Within a quantity the core is the darker shade; across quantities the hue differs.
    assert sum(colours[0]) > sum(colours[1]) and sum(colours[2]) > sum(colours[3])
    assert colours[0][0] > colours[0][2] and colours[2][2] > colours[2][0]
    # An unknown quantity still gets a colour rather than failing.
    assert bodies.body_colour("something_else", 97.0, 1) in bodies.BODY_COLOURS
    assert bodies.body_colour(None, None, 0) in bodies.BODY_COLOURS


def test_open_parts_get_a_voxel_counted_volume_from_the_grid():
    """A decimated or truncated surface encloses nothing; the voxels it bounds still have a size."""

    import pyvista as pv

    centres, widths, amplitude = _voxel_model()
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    smoothed = bodies.smooth_grid(grid, 1.0)
    level = float(np.percentile(amplitude, 97))
    surface = bodies.extract_isosurface(smoothed, origin, cell, level)
    assert surface is not None and surface.n_open_edges == 0
    closed_volume = float(abs(surface.volume))

    faces = np.asarray(surface.faces).reshape(-1, 4)
    torn = pv.PolyData(surface.points, faces[12:].ravel())  # tear a hole: no longer watertight
    assert torn.n_open_edges > 0

    unmeasured = bodies.part_metrics(torn, _terrain)
    assert len(unmeasured) == 1 and not unmeasured[0]["closed"]
    assert np.isnan(unmeasured[0]["volume_m3"])
    assert unmeasured[0]["volume_basis"] == "open surface, not measured"

    measured = bodies.part_metrics(torn, _terrain, voxels=(smoothed, origin, cell, level))
    part = measured[0]
    assert not part["closed"] and part["volume_basis"] == bodies.OPEN_VOLUME_BASIS
    # Voxel counting a ~100 m body on 20 m cells agrees with the mesh to well within a factor of two.
    assert 0.5 * closed_volume < part["volume_m3"] < 1.5 * closed_volume
    assert part["volume_m3"] % CELL**3 == 0.0  # whole voxels

    intact = bodies.part_metrics(surface, _terrain, voxels=(smoothed, origin, cell, level))
    assert intact[0]["closed"] and intact[0]["volume_basis"] == "closed surface"
    assert intact[0]["volume_m3"] == closed_volume


def test_body_volume_ignores_auxiliary_vertex_cells():
    import pyvista as pv

    sphere = pv.Sphere(radius=10.0)
    expected = sphere.volume
    faces = sphere.n_cells
    sphere.verts = np.c_[np.ones(sphere.n_points, dtype=int), np.arange(sphere.n_points)].ravel()
    parts = bodies.part_metrics(sphere, lambda x, y: np.zeros_like(x))
    assert len(parts) == 1
    assert parts[0]["closed"]
    assert parts[0]["face_count"] == faces
    assert parts[0]["volume_m3"] == pytest.approx(expected)


def test_block_summaries_name_and_place_each_flight_block():
    """A block heading has to say which survey a body surface came from, and how well it fitted."""

    import geopandas as gpd
    from shapely.geometry import LineString

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "block_id": ["MAG-B01", "MAG-B01", "MAG-B02"],
            "source_stem": ["SRVY0-ACQU58", "SRVY0-ACQU59", "SRVY0-ACQU1"],
            "start_utc": [
                "2026-09-05T01:00:00Z",
                "2026-09-06T02:00:00Z",
                "2026-08-22T03:00:00Z",
            ],
        },
        geometry=[
            LineString([(681_600.0, 5_455_000.0), (683_600.0, 5_455_000.0)]),
            LineString([(681_600.0, 5_455_100.0), (683_600.0, 5_455_100.0)]),
            LineString([(684_000.0, 5_450_000.0), (687_000.0, 5_450_000.0)]),
        ],
        crs=f"EPSG:{EPSG}",
    )
    metrics = {
        "block_MAG_B01_observations": 2030,
        "block_MAG_B01_representative_line_spacing_m": 49.7,
        "block_MAG_B01_scalar_normalized_rmse": 1.3378,
        "block_MAG_B01_mvi_normalized_rmse": 1.2812,
    }

    blocks = bodies.block_summaries(frame, metrics)

    assert [block["scope"] for block in blocks] == ["block_MAG_B01", "block_MAG_B02"]
    first = blocks[0]
    assert "MAG-B01" in first["title"] and "north-west of the survey centre" in first["title"]
    assert "2 lines about 50 m apart" in first["facts"]
    assert "flown 2026-09-05 to 2026-09-06, 2 flight file(s)" in first["facts"]
    assert "2,030 block-averaged readings inverted" in first["facts"]
    assert "fit 1.34 x the noise floor (susceptibility), 1.28 x (MVI)" in first["facts"]
    assert "E 681.6-683.6 km, N 5455.0-5455.1 km" in first["facts"]
    # A block the inversion skipped has no metrics, and still says where it is and when it flew.
    assert "south-east of the survey centre" in blocks[1]["title"]
    assert "1 line;" in blocks[1]["facts"] and "readings inverted" not in blocks[1]["facts"]
    assert bodies.block_summaries(None) == ()
    assert bodies.block_summaries(frame.drop(columns="block_id")) == ()


def test_scene_groups_bodies_by_block_links_test_holes_and_draws_the_extraction_floor(tmp_path):
    """The scene has to say which block a surface belongs to, which hole tests it, and where the
    contouring floor is: a flat base is that cut, not geology."""

    import geopandas as gpd
    from shapely.geometry import Point, box

    centres, widths, amplitude = _voxel_model()
    scope_dir = tmp_path / "inversion" / "block_MAG_B01"
    bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"mvi_amplitude": amplitude},
        output_dir=scope_dir,
        scope="block_MAG_B01",
        cell=CELL,
        epsg=EPSG,
        terrain_of=_terrain,
        max_depth_m=250.0,
    )
    records = bodies.load_bodies(tmp_path / "inversion")
    target = records[0]
    stem = target["path"].stem
    part_number = int(target["parts"][0]["part"])
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "drill_hole_id": ["MSC-01"],
            "rl_m": [GROUND],
            "planned_depth_m": [240.0],
            "azimuth_deg": [330.0],
            "dip_deg": [-60.0],
            "aim_depth_m": [150.0],
            "source_body": [stem],
            "source_part": [f"MAG-B01-MVI-p97-{part_number}"],
            "nearest_anomaly": ["AN-001"],
        },
        geometry=[Point(BODY_CENTRE[0], BODY_CENTRE[1])],
        crs=f"EPSG:{EPSG}",
    )

    holes = bodies.scene_proposed_holes(collars)
    # The part number comes from the part label, not from a column of its own.
    assert holes[0]["kind"] == "proposed" and holes[0]["body"] == stem
    assert holes[0]["part"] == part_number and holes[0]["z1"] < GROUND

    scene = bodies.write_scene_html(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="scene-test",
        epsg=EPSG,
        bodies=records,
        surface_rgb=None,
        surface_extent=None,
        surface_elevation_m=GROUND,
        boundary=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": ["licence"]},
            geometry=[box(683_000.0, 5_452_000.0, 683_600.0, 5_452_600.0)],
            crs=f"EPSG:{EPSG}",
        ),
        status="PROVISIONAL_NON_SCORING",
        drillholes=holes,
        blocks=[
            {
                "scope": "block_MAG_B01",
                "id": "MAG-B01",
                "title": "Flight block MAG-B01, north of the survey centre",
                "facts": "38 lines about 50 m apart.",
            }
        ],
    )
    html = scene.read_text(encoding="utf-8")
    start = html.index('<script id="scene" type="application/json">')
    payload = html[html.index(">", start) + 1 : html.index("</script>", start)]
    data = json.loads(payload, parse_constant=_reject_non_finite)

    assert data["blocks"][0]["title"].startswith("Flight block MAG-B01")
    assert {body["scope"] for body in data["bodies"]} == {"block_MAG_B01"}
    assert any(body["stem"] == stem for body in data["bodies"])
    proposed = [hole for hole in data["drillholes"] if hole["kind"] == "proposed"]
    assert proposed and proposed[0]["body"] == stem and proposed[0]["part"] == part_number
    # Volumes read in cubic metres, and the depth columns say what they measure from.
    assert "<th>Volume m3</th>" in html and "<th>Mm3</th>" not in html
    assert "Top m below ground" in html and "Base m below ground" in html
    assert "Test hole" in html and "Where this survey says to test" in html
    # The contouring floor is drawn and named, so a flat base is not a mystery.
    assert "floorGrid" in html and "Model floor:" in html and "m below ground" in html
    # Magnetisation arrows are no longer the drill-hole colour.
    assert "cyan arrow" in html and "purple arrow" not in html
    assert "Left-drag: rotate" in html and "R: reset view" in html
    assert "Right-drag / Shift-drag / middle-drag: pan" in html
    # An unterminated template literal once killed the whole page, so the script is checked.
    scripts = re.findall(
        r"<script(?![^>]*(?:src=|type=\"application/json\"))[^>]*>(.*?)</script>", html, re.S
    )
    assert len(scripts) == 1
    node = shutil.which("node")
    if node is not None:
        script = tmp_path / "scene.js"
        script.write_text(scripts[0], encoding="utf8")
        result = subprocess.run(
            [node, "--check", str(script)], capture_output=True, text=True, timeout=20
        )
        assert result.returncode == 0, result.stderr


def _scene_payload(path):
    import json

    html = path.read_text(encoding="utf-8")
    start = html.index('<script id="scene" type="application/json">')
    payload = html[html.index(">", start) + 1 : html.index("</script>", start)]
    return html, json.loads(payload, parse_constant=_reject_non_finite)


def test_terrain_grid_fills_what_it_can_sample_and_declines_what_it_cannot():
    import base64

    def patchy(eastings, northings):
        values = np.full(len(np.asarray(eastings)), 900.0)
        values[::2] = np.nan
        return values

    grid = bodies.terrain_grid(patchy, (0.0, 0.0, 100.0, 100.0), cells=8, name="test DEM")
    assert grid is not None and grid["nx"] == grid["ny"] == 8 and grid["source"] == "test DEM"
    elevation = np.frombuffer(base64.b64decode(grid["z"]), dtype="<f4")
    # Half the samples were holes; they take the median rather than reaching the page as NaN,
    # which would blank the ground where the DEM has none.
    assert np.isfinite(elevation).all() and elevation.min() == elevation.max() == 900.0

    nothing = bodies.terrain_grid(
        lambda e, n: np.full(len(np.asarray(e)), np.nan), (0.0, 0.0, 100.0, 100.0), cells=8
    )
    assert nothing is None
    assert bodies.terrain_grid(patchy, (0.0, 0.0, 0.0, 100.0), cells=8) is None


def test_the_scene_drapes_its_ground_on_the_terrain_so_depth_below_surface_is_what_you_see(
    tmp_path,
):
    """A flat sheet at the median elevation is wrong by the relief of the survey.

    At Nergui Undur the walked ground stands about 100 m above that median, so an outline drawn
    on the sheet sat under bodies drawn at their true elevation and could not be seen at all,
    and no depth below ground could be read off the page. With a terrain grid the drape, the
    outlines and the grids all follow the real surface.
    """

    import base64

    import geopandas as gpd
    from shapely.geometry import box

    extent = (683_000.0, 5_452_000.0, 683_600.0, 5_452_600.0)

    def ramp(eastings, northings):
        # 100 m of relief west to east, the same order as the licence's own.
        return 1_000.0 + (np.asarray(eastings, dtype=float) - extent[0]) / 6.0

    overlay = {
        "name": "Induced-polarisation lines (Elrec Pro)",
        "title": "IP lines",
        "classes": [{"key": "ZN-L5", "label": "ZN-L5", "colour": [0.9, 0.4, 1.0], "count": 1}],
        "rings": [
            {
                "cls": "ZN-L5",
                "pts": [[683_050.0, 5_452_100.0], [683_550.0, 5_452_100.0]],
                "label": "ZN-L5 (inverted 2.5-D + 3-D)",
                "title": "ZN-L5 - inverted 2.5-D + 3-D",
            }
        ],
    }
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(*extent)], crs=f"EPSG:{EPSG}"
    )

    def build(folder: str, terrain_of=None):
        (tmp_path / folder).mkdir()
        return bodies.write_scene_html(
            tmp_path / folder,
            "XV_T",
            project_name="Nergui Undur",
            run_id="terrain-test",
            epsg=EPSG,
            bodies=[],
            surface_rgb=np.full((8, 8, 4), 180, dtype=np.uint8),
            surface_extent=extent,
            surface_elevation_m=1_050.0,
            boundary=boundary,
            status="PROVISIONAL_NON_SCORING",
            overlays=[overlay],
            terrain_of=terrain_of,
            terrain_name="test DEM",
        )

    draped = build("draped", terrain_of=ramp)
    html, data = _scene_payload(draped)
    terrain = data["terrain"]
    assert terrain["nx"] == terrain["ny"] and terrain["source"] == "test DEM"
    elevation = np.frombuffer(base64.b64decode(terrain["z"]), dtype="<f4")
    assert elevation.min() == pytest.approx(1_000.0) and elevation.max() == pytest.approx(1_100.0)
    assert terrain["extent"] == [float(value) for value in extent]
    # The drape is a mesh sampled on that terrain, not one flat quad.
    assert "function terrainZ" in html and "const DRAPE_N=TER?160:1" in html
    assert "Terrain:" in html and "m elevation" in html
    # Outlines are ribbons: a one-pixel line over a drape, or under a body, cannot be seen.
    assert "const RIBBON_M=" in html and "tri:true" in html
    assert "ZN-L5 (inverted 2.5-D + 3-D)" in html
    # Each outline set has its own toggle: the IP lines and the walked ground answer different
    # questions, and a reader wants one of them at a time.
    assert "overlayVisible[l.ov]" in html and 'id="ovl"' not in html
    assert 'input type="checkbox" data-ov=' in html
    assert "Induced-polarisation lines (Elrec Pro)" in html

    flat = build("flat")
    flat_html, flat_data = _scene_payload(flat)
    assert flat_data["terrain"] is None
    assert "Surface elevation:" in flat_html
