"""Smooth 3-D bodies from voxel inversion models: surfaces, footprints, scene, atlas pages."""

from __future__ import annotations

import json
import math
import re

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.core.magnetics import anomalies, bodies, isosurfaces
from mining_pipeline.core.terrain import scene_grid
from mining_pipeline.products import magnetic_maps, qgis_project, scene_compose
from tests.helpers.browser import require_node, run_node
from tests.helpers.rasters import write_raster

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


def test_terrain_sampler_applies_the_campaign_dem_datum_offset(tmp_path):
    data = np.full((4, 4), 850, dtype="int16")
    data[0, 0] = 32767
    dem = write_raster(
        tmp_path / "dem.tif",
        data,
        crs=f"EPSG:{EPSG}",
        transform=Affine(100.0, 0.0, 683_000.0, 0.0, -100.0, 5_452_400.0),
        nodata=32767,
    )
    sample = bodies.terrain_sampler(
        dem, epsg=EPSG, fallback_elevation=float("nan"), vertical_offset_m=26.0
    )
    values = sample([683_250.0, 683_050.0, 690_000.0], [5_452_150.0, 5_452_350.0, 5_452_150.0])
    assert values[0] == 876.0  # DEM 850 + 26 m datum alignment
    assert np.isnan(values[1])  # nodata cell is not offset into a fake elevation
    assert np.isnan(values[2])  # outside the DEM: fallback


def test_regular_grid_marching_cubes_and_footprint_recover_the_body(tmp_path):
    centres, widths, amplitude = _voxel_model()
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    assert grid.shape == (15, 30, 30) and cell == CELL
    assert np.isfinite(grid).all()
    smoothed = isosurfaces.smooth_grid(grid, 1.0)
    level = float(np.percentile(amplitude, 97))
    surface = isosurfaces.extract_isosurface(smoothed, origin, cell, level)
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


def test_the_regular_grid_stands_on_the_models_own_cells():
    """A model whose cells lie off whole multiples of the grid's cell (its corner 7.3 m east,
    13.9 m north and 4.1 m up of one) is painted on its own cells: each grid cell holds one model
    cell, read at that cell's own centre, and a block of high cells is wrapped where the model
    puts it. On a grid laid on multiples of the cell it moved by up to half a cell (here 7 m west,
    11 m north and 4 m down). The grid's corner stays on the model's cells of its size below an
    octree's larger cells, a padding cell grown by another step and a finer cell refined
    inside."""

    cell = 25.0
    corner = np.array([683_007.3, 5_452_013.9, 604.1])
    index = np.stack(np.meshgrid(*(np.arange(12),) * 3, indexing="ij"), axis=-1).reshape(-1, 3)
    centres = corner + (index + 0.5) * cell
    block = ((index >= 4) & (index <= 7)).all(axis=1)
    values = np.where(block, 1.0, 0.0)
    grid, origin, spacing = bodies.build_regular_grid(
        centres, np.full_like(centres, cell), values, cell=cell
    )
    np.testing.assert_allclose(origin, corner, atol=1e-6)
    assert spacing == cell and grid.shape == (12, 12, 12)
    np.testing.assert_array_equal(grid[index[:, 2], index[:, 1], index[:, 0]], values)
    surface = isosurfaces.extract_isosurface(grid, origin, spacing, 0.5, smooth=False)
    assert surface is not None
    points = np.asarray(surface.points)
    middle = corner + 6.0 * cell
    np.testing.assert_allclose((points.min(axis=0) + points.max(axis=0)) / 2, middle, atol=0.01)

    # A 50 m cell whose lower corner is two cells below, and a 37 m cell 62 m west.
    coarse = corner - 2 * cell + cell
    padding = corner + np.array([-62.0 + 18.5, 18.5, 18.5])
    mixed = np.vstack((centres[:1], coarse, padding))
    widths = np.array([[cell] * 3, [2 * cell] * 3, [37.0] * 3])
    lowest = bodies.model_lattice_origin(mixed, widths, cell)
    np.testing.assert_allclose(lowest, corner - np.array([75.0, 50.0, 50.0]), atol=1e-6)
    # A 12.5 m cell refined in the second half of a 25 m one (as at an electrode) leaves the
    # grid on the 25 m cells; laid from the 12.5 m cell, it would read them half a cell off.
    refined = np.vstack((centres[:1], corner + np.array([25.0 + 12.5 + 6.25, 6.25, 6.25])))
    lowest = bodies.model_lattice_origin(refined, np.array([[cell] * 3, [12.5] * 3]), cell)
    np.testing.assert_allclose(lowest, corner, atol=1e-6)


def test_body_and_footprint_preserve_analytical_sphere_centre():
    axis = np.arange(10.0, 620.0, CELL)
    xyz = np.meshgrid(axis, axis, axis, indexing="ij")
    centres = np.column_stack([a.ravel() for a in xyz])
    centre = np.full(3, 310.0)
    values = np.exp(-np.sum((centres - centre) ** 2, axis=1) / 80.0**2)
    grid, origin, cell = bodies.build_regular_grid(
        centres, np.full_like(centres, CELL), values, cell=CELL
    )
    surface = isosurfaces.extract_isosurface(grid, origin, cell, 0.5)
    assert surface is not None
    points = np.asarray(surface.points)
    # Symmetry fixes the centre independently of interpolation and surface triangulation.
    np.testing.assert_allclose((points.min(0) + points.max(0)) / 2, centre, atol=0.25)
    footprint = bodies.footprints(grid, origin, cell, 0.5, _terrain, epsg=EPSG)
    bounds = footprint.total_bounds
    np.testing.assert_allclose((bounds[:2] + bounds[2:]) / 2, centre[:2], atol=1e-8)

    # Contoured on a grid twice as fine, interpolated between the same cells, the sphere keeps
    # its centre and size and comes closer to round: more triangles, less spread of the radius.
    fine_grid, fine_origin, fine_cell = isosurfaces.refine_grid(grid, origin, cell, 2)
    assert fine_grid.shape == tuple(2 * n - 1 for n in grid.shape) and fine_cell == cell / 2
    # Every cell centre is a sample of the finer grid and keeps its value; the samples between
    # two centres are their mean.
    np.testing.assert_array_equal(fine_grid[::2, ::2, ::2], grid)
    np.testing.assert_allclose(fine_grid[1::2, ::2, ::2], (grid[:-1] + grid[1:]) / 2)
    np.testing.assert_allclose(
        np.asarray(fine_origin) + fine_cell / 2, np.asarray(origin) + cell / 2
    )
    refined = isosurfaces.extract_isosurface(fine_grid, fine_origin, fine_cell, 0.5)
    assert refined is not None and refined.n_open_edges == 0
    fine = np.asarray(refined.points)
    np.testing.assert_allclose((fine.min(0) + fine.max(0)) / 2, centre, atol=0.25)
    true_radius = 80.0 * np.sqrt(np.log(2.0))
    radius = np.linalg.norm(points - centre, axis=1)
    fine_radius = np.linalg.norm(fine - centre, axis=1)
    assert refined.n_cells > 2 * surface.n_cells
    assert abs(np.median(fine_radius) - true_radius) < 0.25 * CELL
    assert fine_radius.std() < radius.std()
    # A blank cell stays blank at the finer spacing, and its neighbours are not dragged towards a
    # fill value: blanking the sphere's eastern half leaves the western half as it was, and the
    # samples on the face between the last cell and the first blank one take the cell's value
    # rather than a mean with the blanked one's.
    blanked = grid.copy()
    blanked[:, :, blanked.shape[2] // 2 :] = np.nan
    half_grid, _, _ = isosurfaces.refine_grid(blanked, origin, cell, 2)
    edge = 2 * (blanked.shape[2] // 2)
    assert np.isnan(half_grid[:, :, edge:]).all() and np.isfinite(half_grid[:, :, :edge]).all()
    np.testing.assert_allclose(half_grid[:, :, : edge - 1], fine_grid[:, :, : edge - 1])
    np.testing.assert_allclose(half_grid[:, :, edge - 1], fine_grid[:, :, edge - 2])
    # One cell alone keeps its value on the finer grid, at its own centre, so a level it reaches
    # still has something to wrap.
    lone = np.zeros((5, 5, 5))
    lone[2, 2, 2] = 1.0
    assert isosurfaces.refine_grid(lone, (0.0, 0.0, 0.0), cell, 2)[0][4, 4, 4] == 1.0


def test_a_blank_cell_lends_no_value_to_the_finer_samples_beside_it():
    # Cells blanked inside a model (below its sensitivity floor, outside its footprint) sit
    # beside cells of every value. A sample of the finer grid is read only from the cells around
    # it that hold a value, so it never rises above the greatest of them: the surface of a level
    # never wraps ground between a cell below the level and a blank one, as the shell contoured
    # on the cells does not.
    rng = np.random.default_rng(7)
    grid = rng.uniform(0.0, 1.0, (6, 7, 8))
    grid[rng.uniform(size=grid.shape) < 0.35] = np.nan
    fine = isosurfaces.refine_grid(grid, (0.0, 0.0, 0.0), CELL, 2)[0]
    padded = np.pad(grid, ((0, 1), (0, 1), (0, 1)), constant_values=np.nan)
    for index in np.ndindex(fine.shape):
        sources = padded[tuple(slice(i // 2, i // 2 + 1 + i % 2) for i in index)]
        held = sources[np.isfinite(sources)]
        if not held.size:
            assert np.isnan(fine[index])
        else:
            assert held.min() - 1e-12 <= fine[index] <= held.max() + 1e-12
    # A face sample between a cell and a blank one takes the cell's own value.
    faces = fine[::2, ::2, 1::2]
    left, right = grid[:, :, :-1], grid[:, :, 1:]
    beside = np.isfinite(left) & np.isnan(right)
    np.testing.assert_array_equal(faces[beside], left[beside])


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
    from shapely.geometry import box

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

    from mining_pipeline.core.spatial import vector_io

    package = scope_dir / "block_MAG_B01_Inversion_Bodies_v01.gpkg"
    assert vector_io.layer_info(package, "inversion_bodies").geometry_type == "MultiPolygon Z"
    features = gpd.read_file(package, layer="inversion_bodies")
    assert list(features["body"]) == [
        body["ply"].removesuffix(".ply") for body in manifest["bodies"]
    ]
    surface = features.geometry.iloc[1]
    assert surface.geom_type == "MultiPolygon" and len(surface.geoms) > 20
    ring = list(surface.geoms[0].exterior.coords)
    assert len(ring) == 4 and len(ring[0]) == 3 and GROUND - 300.0 < ring[0][2] < GROUND
    body = manifest["bodies"][1]  # the tighter p97 body; p90 reaches the surface here
    assert body["quantity"] == "mvi_amplitude" and body["percentile"] == 97.0
    assert 30.0 < body["depth_to_top_m"] < 130.0 and body["face_count"] > 20
    obj_text = (scope_dir / body["obj"]).read_text("ascii").splitlines()
    assert obj_text[1].startswith("# coordinates: projected easting northing elevation")
    assert any(line.startswith("v 683") for line in obj_text[:50])

    records = bodies.load_bodies(tmp_path / "inversion")
    assert len(records) == 4 and records[0]["path"].is_file()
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
    scene = scene_compose.write_scene_html(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="bodies-test",
        epsg=EPSG,
        bodies=records,
        surface_rgb=magnetic_maps.residual_rgb(residual),
        surface_extent=magnetic_maps.grid_extent(residual.shape, transform),
        surface_elevation_m=GROUND,
        boundary=boundary,
        status="PROVISIONAL_NON_SCORING",
        context_drapes=(
            (
                "Satellite composite",
                np.full((10, 10, 4), 200, dtype=np.uint8),
                magnetic_maps.grid_extent(residual.shape, transform),
            ),
        ),
    )
    html = scene.read_text(encoding="utf-8")
    assert scene.name == "XV023099_Test_3D_View.html"
    assert "data:image/png;base64," in html and '"bodies": [' in html
    assert "EPSG" in html and "vertical exaggeration" in html.lower()
    assert "<script src=" not in html  # self-contained: no external libraries
    # The browser's JSON.parse is strict: a bare NaN would leave the page blank.
    scene_json = json.loads(SceneDocument(html).scene_json, parse_constant=_reject_non_finite)
    assert len(scene_json["bodies"]) == 4 and scene_json["epsg"] == EPSG
    # Magnetisation amplitude's shells carry the stripes the view draws over them; the
    # susceptibility shells, in the same colour family, carry none.
    for record, shell in zip(records, scene_json["bodies"], strict=True):
        striped = record["quantity"] == "mvi_amplitude"
        assert shell.get("pattern") == ("stripes" if striped else None), record["quantity"]
    assert {record["quantity"] for record in records} == {"mvi_amplitude", "susceptibility"}

    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface

    rendered, _ = decode_display_surface(scene_json["bodies"][0])
    original, _ = bodies.read_surface(records[0]["path"])
    # The page holds each vertex to within half its 16-bit step (at most 5 cm) on every axis.
    half = np.asarray(scene_json["bodies"][0]["quantization_step_m"]) / 2 + 1e-6
    np.testing.assert_allclose(rendered[:, :2], original[:, :2], rtol=0, atol=half[:2].max())
    np.testing.assert_allclose(rendered[:, 2], original[:, 2] - 26, rtol=0, atol=half[2])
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
        magnetic_maps.grid_extent(residual.shape, transform)
    }
    assert scene_json["surface_elevation_m"] == GROUND
    assert '<select id="drape${suffix}" data-drape=' in html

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


def test_tidy_surface_drops_degenerate_cells_instead_of_failing():
    """Cleaning can collapse a sliver into a line cell; decimation used to refuse the mesh."""

    vertices = np.array(
        [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [10.0, 10.0, 0.0], [10.0, 10.0, 0.0]]
    )
    faces = np.array([[0, 1, 2], [1, 3, 2], [3, 4, 1]])  # the last face is a degenerate sliver
    surface = isosurfaces._tidy_surface(vertices, faces)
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


def _conductor_model():
    """Conductivity in mS/m on the voxel model: 1 mS/m around a broad 20 mS/m conductor at the
    body centre, a 3 x 3 x 3 cluster held at the 0.1 ohm m floor (10,000 mS/m) in one corner and
    one 3,000 mS/m cell the fit did not hold in another. Returns the cell centres and widths, the
    conductivity, the held cells and the cluster's and the lone cell's positions."""

    centres, widths, _amplitude = _voxel_model()
    radius = np.sqrt((((centres - BODY_CENTRE) / np.array([150.0, 150.0, 100.0])) ** 2).sum(axis=1))
    conductivity = 1.0 + 19.0 * np.exp(-(radius**2))
    cluster = np.array([683_510.0, 5_452_090.0, GROUND - 130.0])
    lone = np.array([683_090.0, 5_452_510.0, GROUND - 130.0])
    held = (np.abs(centres - cluster) <= CELL * 1.01).all(axis=1)
    conductivity[held] = 1.0e4
    conductivity[np.argmin(np.linalg.norm(centres - lone, axis=1))] = 3.0e3
    return centres, widths, conductivity, held, cluster, lone


def _nearest_vertex_m(directory, stem_glob: str, point) -> float:
    from mining_pipeline.core.spatial.model_surfaces import read_surface

    distances = [
        np.linalg.norm(read_surface(path)[0] - point, axis=1).min()
        for path in directory.glob(stem_glob)
    ]
    assert distances, stem_glob
    return float(min(distances))


def test_held_cells_are_left_out_and_conductivity_is_contoured_on_its_logarithm(tmp_path):
    """Cells the inversion held at a bound it was given are unknown: out of the percentile
    population and inside no shell. Conductivity is painted, smoothed and contoured on its
    logarithm, so one extreme cell does not lift its neighbours past the level as it does on the
    linear scale; the levels are still stated in mS/m and the manifest records both."""

    centres, widths, conductivity, held, cluster, lone = _conductor_model()
    log10 = {"conductivity": "log10"}
    held_cells = {"conductivity": ("resistivity_at_bound", held)}

    def write(name: str, contour_scale=None, held_at_bound=None):
        output_dir = tmp_path / name
        bodies.write_scope_bodies(
            centres=centres,
            widths=widths,
            quantities={"conductivity": conductivity},
            output_dir=output_dir,
            scope="IP_3D_Conductors",
            cell=CELL,
            epsg=EPSG,
            terrain_of=_terrain,
            level_unit="mS/m",
            contour_scale=contour_scale,
            held_at_bound=held_at_bound,
        )
        manifest = output_dir / "IP_3D_Conductors_Inversion_Bodies_v01.json"
        return output_dir, json.loads(manifest.read_text())

    logged, manifest = write("log10", log10, held_cells)
    assert manifest["contour_scale"] == {"conductivity": "log10"}
    assert manifest["held_at_bound"] == {
        "conductivity": {"field": "resistivity_at_bound", "cells": 27}
    }
    assert {body["percentile"] for body in manifest["bodies"]} == {90.0, 97.0}
    for body in manifest["bodies"]:
        assert (body["contour_scale"], body["held_at_bound_field"]) == (
            "log10",
            "resistivity_at_bound",
        )
        # In mS/m, between the background and the broad conductor's peak.
        assert body["unit"] == "mS/m" and 1.0 < body["level"] < 20.0
        assert "mS/m" in body["label"]
    # The broad conductor's shells stay about 140 m from either; a shell around one of them
    # would come within 100 m of its centre.
    for point in (cluster, lone):
        assert _nearest_vertex_m(logged, "*_Body_v01.ply", point) > 5 * CELL

    # Each is needed: on the logarithm alone the held cluster gets a shell of its own, leaving out
    # the held cells alone the lone cell does, and on the linear scale with nothing left out, as
    # conductor shells were contoured before, both do.
    for name, scale, left_out, shelled in (
        ("log10_only", log10, None, (True, False)),
        ("held_only", None, held_cells, (False, True)),
        ("linear", None, None, (True, True)),
    ):
        out, manifest = write(name, scale, left_out)
        for point, near in zip((cluster, lone), shelled, strict=True):
            assert (_nearest_vertex_m(out, "*_Body_v01.ply", point) < 5 * CELL) is near, name
    assert manifest["contour_scale"] == {"conductivity": "linear"}
    assert manifest["held_at_bound"] == {}
    assert {body["held_at_bound_field"] for body in manifest["bodies"]} == {""}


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
    smoothed = isosurfaces.smooth_grid(grid, 1.0)
    surface = isosurfaces.extract_isosurface(
        smoothed, origin, cell, float(np.percentile(amplitude, 98))
    )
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

    from mining_pipeline.core.spatial import vector_io

    gpkg = scope_dir / "block_MAG_B01_Inversion_Bodies_v01.gpkg"
    assert "inversion_body_parts" in vector_io.layer_names(gpkg)
    expected = sum(len(body["parts"]) for body in manifest["bodies"])
    parts = vector_io.layer_info(gpkg, "inversion_body_parts")
    assert {
        "strike_length_m",
        "across_strike_width_m",
        "vertical_extent_m",
        "volume_m3",
    } <= set(parts.fields)
    assert parts.feature_count == expected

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
    assert vector_io.layer_info(gpkg, "inversion_body_parts").feature_count == expected

    records = bodies.load_bodies(tmp_path / "inversion")
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(682_950.0, 5_451_950.0, 683_650.0, 5_452_650.0)],
        crs=f"EPSG:{EPSG}",
    )
    transform = Affine(CELL, 0.0, 683_000.0, 0.0, -CELL, 5_452_600.0)
    residual = np.zeros((30, 30))
    scene = scene_compose.write_scene_html(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="parts-test",
        epsg=EPSG,
        bodies=records,
        surface_rgb=magnetic_maps.residual_rgba(residual),
        surface_extent=magnetic_maps.grid_extent(residual.shape, transform),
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
        assert body["centroid_basis"] == "surface_vertex_mean"
        assert body["parts"][0]["orientation_basis"] == "horizontal_surface_vertex_pca"
    # The page draws a ground grid with coordinate ticks and a dropper per part.
    assert 'id="labels"' in html and 'id="panel"' in html
    assert "groundGrid" in html and "droppers" in html and "Table of shell parts" in html
    assert "Ground grid and coordinates" in html and "Depth-to-top droppers" in html
    # The bearing describes surface geometry; geological strike is not established by PCA, so the
    # table and a part's details give it with that caveat, and no bar along it is drawn in the
    # view, where it would read as a strike (the owner's decision of 3 December 2026).
    assert "strikeVerts" not in html and "Geometric long-axis bars" not in html
    assert "strike_azimuth_deg" in payload and "°" in html
    assert (
        "geometric axis bearing describes the extracted surface, not a measured geological strike"
        in html
    )
    # The panels open from the action bar, which stays on screen so they can come back, and one
    # button clears the open panel away.
    assert 'id="action-bar"' in html and 'id="dock-close"' in html and "Close the panel" in html


def test_shells_take_their_quantitys_palette_and_stay_apart_by_level():
    """A shell is drawn on its palette in the shared standard, and the four shells of two
    magnetic quantities at two levels remain four colours."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_compose import SHELL_POSITIONS, shell_colour

    surfaces = [
        ("mvi_amplitude", 90.0),
        ("mvi_amplitude", 97.0),
        ("susceptibility", 90.0),
        ("susceptibility", 97.0),
    ]
    colours = [shell_colour(q, p, i) for i, (q, p) in enumerate(surfaces)]
    assert len(set(colours)) == 4
    # Magnetic shells are samples of the magnetic field maps' palette, at its anomaly end; the
    # two quantities' sections still share susceptibility's own palette.
    assert colours[3] == color_ramps.sample(
        color_ramps.palette_of("reduced_to_pole"), SHELL_POSITIONS["susceptibility"][0][1]
    )
    assert color_ramps.palette_of("mvi_amplitude") == color_ramps.palette_of("susceptibility")
    assert shell_colour("chargeability", 97.0) == color_ramps.sample(
        color_ramps.palette_of("chargeability"), SHELL_POSITIONS["chargeability"][0][1]
    )
    # Absolute cutoffs climb the palette; an unknown quantity takes a categorical colour.
    assert shell_colour("mvi_amplitude", None, level_kind="absolute", rank=1) != shell_colour(
        "mvi_amplitude", 97.0
    )
    categorical = {color_ramps.hex_to_rgb(c) for c in color_ramps.categorical_colours(10)}
    assert shell_colour("something_else", 97.0, 1) in categorical


def test_open_parts_get_a_voxel_counted_volume_from_the_grid():
    """A decimated or truncated surface encloses nothing; the voxels it bounds still have a size."""

    import pyvista as pv

    centres, widths, amplitude = _voxel_model()
    grid, origin, cell = bodies.build_regular_grid(centres, widths, amplitude, cell=CELL)
    smoothed = isosurfaces.smooth_grid(grid, 1.0)
    level = float(np.percentile(amplitude, 97))
    surface = isosurfaces.extract_isosurface(smoothed, origin, cell, level)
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


def test_an_open_part_on_finer_samples_counts_the_model_cells_it_wraps():
    """A block of 3 by 3 by 3 cells ringed by blank cells, contoured on samples twice as fine,
    closes at its cells' faces, so every vertex lies in a blank cell beyond them. Torn open, the
    part still finds the region it wraps on the finer samples and counts the model's cells in
    it: 27 cells, its closed surface about as much."""

    import pyvista as pv

    # Just above the level, in a model whose least value is well below it, the surface crosses
    # the blank cells' first samples within a few centimetres of the faces. Small coordinates
    # keep them there in the surface's single-precision points.
    grid = np.full((7, 7, 7), np.nan)
    grid[2:5, 2:5, 2:5] = 1.05
    grid[0, 0, 0] = 0.0
    origin = (1_000.0, 2_000.0, 1_000.0)
    samples = isosurfaces.contour_samples(grid, origin, CELL, 2)
    surface = isosurfaces.extract_isosurface(*samples, 1.0, smooth=False)
    assert surface is not None and surface.n_open_edges == 0
    points = np.asarray(surface.points)
    low, high = np.asarray(origin) + 2 * CELL, np.asarray(origin) + 5 * CELL
    assert (points.min(axis=0) < low).all() and (points.min(axis=0) > low - 0.5).all()
    assert (points.max(axis=0) > high).all() and (points.max(axis=0) < high + 0.5).all()
    assert abs(surface.volume) == pytest.approx(27 * CELL**3, rel=0.05)

    faces = np.asarray(surface.faces).reshape(-1, 4)
    torn = pv.PolyData(surface.points, faces[12:].ravel())
    (part,) = bodies.part_metrics(torn, _terrain, voxels=(grid, origin, CELL, 1.0), refine=2)
    assert not part["closed"] and part["volume_basis"] == bodies.OPEN_VOLUME_BASIS
    assert part["volume_m3"] == 27 * CELL**3
    # Looked up on the model's own cells, the vertices beyond the faces found no region.
    (unfound,) = bodies.part_metrics(torn, _terrain, voxels=(grid, origin, CELL, 1.0))
    assert np.isnan(unfound["volume_m3"])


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


def test_scene_groups_bodies_by_block_links_test_holes_and_draws_the_extraction_floor(tmp_path):
    """The scene has to say which block a surface belongs to, which hole tests it, and where the
    contouring floor is: a flat base is that cut, not geology."""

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
    records = bodies.load_bodies(tmp_path / "inversion")
    target = records[0]
    stem = target["path"].stem
    part_number = int(target["parts"][0]["part"])
    # A planned hole at 60 degrees towards 330, 240 m long, aimed at the body's first part.
    plan = 240.0 * math.cos(math.radians(60.0))
    holes = [
        {
            "id": "DH-01",
            "label": "DH-01 240 m (planned)",
            "title": "DH-01: planned hole",
            "e": BODY_CENTRE[0],
            "n": BODY_CENTRE[1],
            "z": GROUND,
            "depth_m": 240.0,
            "e1": BODY_CENTRE[0] + plan * math.sin(math.radians(330.0)),
            "n1": BODY_CENTRE[1] + plan * math.cos(math.radians(330.0)),
            "z1": GROUND - 240.0 * math.sin(math.radians(60.0)),
            "kind": "proposed",
            "azimuth_deg": 330.0,
            "dip_deg": -60.0,
            "body": stem,
            "part": part_number,
        }
    ]

    scene = scene_compose.write_scene_html(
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
    assert "'Volume m3'" in html and "Mm3" not in html
    assert "Top m below ground" in html and "Base m below ground" in html
    assert "Test hole" in html and "Where this survey says to test" in html
    # A level floor at one RL closes the box the ground grid opens, named with its RL.
    assert "floorGrid" in html and "say('Floor')" in html and "floorFrame(FLOOR_RL)" in html
    # The floor is the box's outline and upright edges, not a second grid, and the ground grid
    # leaves unlabelled the lines through the RL post's corner, where they sat on its ticks.
    assert "gridAt(" not in html and "atPost(" in html
    # Magnetisation arrows are no longer the drill-hole colour.
    assert "cyan arrow" in html and "purple arrow" not in html
    assert "Left-drag: rotate" in html and "R: reset view" in html
    assert "Right-drag / Shift-drag / middle-drag: pan" in html
    # An unterminated template literal once killed the whole page, so every script is checked.
    # Between the parts of the page's data stand the load bar's one-call progress scripts.
    scripts = [
        script
        for script in re.findall(
            r"<script(?![^>]*(?:src=|type=\"application/json\"))[^>]*>(.*?)</script>", html, re.S
        )
        if not re.fullmatch(r"SceneLoading\.(read\(\{share:[0-9.]+\}\)|prepare\(\))", script)
    ]
    assert scripts
    node = require_node("scene script syntax check")
    for index, script in enumerate(scripts):
        run_node(node, tmp_path, script, name=f"scene_{index}.js", syntax_only=True)


def _scene_payload(path):
    import json

    html = path.read_text(encoding="utf-8")
    return html, json.loads(SceneDocument(html).scene_json, parse_constant=_reject_non_finite)


def test_terrain_grid_fills_what_it_can_sample_and_declines_what_it_cannot():
    import base64

    def patchy(eastings, northings):
        values = np.full(len(np.asarray(eastings)), 900.0)
        values[::2] = np.nan
        return values

    grid = scene_grid.terrain_grid(patchy, (0.0, 0.0, 100.0, 100.0), cells=8, name="test DEM")
    assert grid is not None and grid["nx"] == grid["ny"] == 8 and grid["source"] == "test DEM"
    elevation = np.frombuffer(base64.b64decode(grid["z"]), dtype="<f4")
    # Half the samples were holes; they take the median rather than reaching the page as NaN,
    # which would blank the ground where the DEM has none.
    assert np.isfinite(elevation).all() and elevation.min() == elevation.max() == 900.0

    nothing = scene_grid.terrain_grid(
        lambda e, n: np.full(len(np.asarray(e)), np.nan), (0.0, 0.0, 100.0, 100.0), cells=8
    )
    assert nothing is None
    assert scene_grid.terrain_grid(patchy, (0.0, 0.0, 0.0, 100.0), cells=8) is None


def test_the_ground_grid_takes_the_terrain_rasters_own_cell_within_its_vertex_cap():
    class Raster:
        """A sampler that reports its raster's cell, as ``SceneRasterTerrain`` does."""

        def __init__(self, cell):
            self.resolution_m = cell

        def __call__(self, eastings, northings):
            return 900.0 + 0.01 * np.asarray(eastings, dtype=float)

    # A view 13.2 by 7.3 km on a 30 m raster: one node per raster cell.
    nkh = (0.0, 0.0, 13_200.0, 7_300.0)
    grid = scene_grid.terrain_grid(Raster(30.0), nkh)
    assert grid is not None and (grid["nx"], grid["ny"]) == (441, 244)
    assert grid["cell_m"] == pytest.approx([30.0, 30.0], rel=0.01)
    assert "own cell, 30 by 30 m" in grid["cell_basis"]

    # A geographic raster's cell is narrower east to west than north to south, and the grid
    # follows each.
    class Geographic(Raster):
        cell_xy_m = (20.0, 25.0)

    grid = scene_grid.terrain_grid(Geographic(20.0), nkh)
    assert grid is not None and (grid["nx"], grid["ny"]) == (661, 293)
    # A finer raster is coarsened evenly to stay within the cap.
    fine = scene_grid.terrain_grid(Raster(5.0), nkh)
    assert fine is not None and fine["nx"] * fine["ny"] <= scene_grid.MAX_TERRAIN_VERTICES
    assert fine["nx"] * fine["ny"] > 0.9 * scene_grid.MAX_TERRAIN_VERTICES
    assert fine["cell_m"][0] == pytest.approx(fine["cell_m"][1], rel=0.01)
    assert "coarsened" in fine["cell_basis"]
    # A declared count is the nodes along the longer side, whatever the raster's cell.
    declared = scene_grid.terrain_grid(Raster(30.0), nkh, cells=256)
    assert declared is not None and (declared["nx"], declared["ny"]) == (256, 142)
    assert declared["cell_basis"].startswith("declared")
    # A bare function reports no cell and takes the old default.
    bare = scene_grid.terrain_grid(lambda e, n: np.full(np.shape(e), 900.0), nkh)
    assert bare is not None and bare["nx"] == scene_grid.DEFAULT_TERRAIN_CELLS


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
        return scene_compose.write_scene_html(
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
    assert "function terrainZ" in html and "const GROUND = TER ? groundMesh(TER) : null" in html
    assert "Terrain:" in html and "m elevation" in html
    # Outlines are ribbons: a one-pixel line over a drape, or under a body, cannot be seen.
    assert "const RIBBON_M = " in html and "tri: true" in html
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
