"""What a shell's level means: a fixed level wraps the model's own cells at or above it, in the
run and in the view alike; a percentile is ranked inside the depth of investigation; and every
body says how much of it the data constrain."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.magnetics import bodies, contour_levels, isosurfaces
from mining_pipeline.core.spatial.model_surfaces import read_surface

EPSG = 32649
CELL = 25.0
CELLS = 16
WEST, SOUTH, BASE = 600_000.0, 5_000_000.0, 1_000.0
TOP = BASE + CELLS * CELL
LEVEL = 0.01
SCOPE = "block_GROUND_B01"


def _ground(eastings, northings):
    return np.full(np.shape(eastings), TOP)


def _cells() -> np.ndarray:
    axis = (np.arange(CELLS) + 0.5) * CELL
    east, north, up = np.meshgrid(WEST + axis, SOUTH + axis, BASE + axis, indexing="ij")
    return np.column_stack((east.ravel(), north.ravel(), up.ravel()))


def _block(centres: np.ndarray, width: int, corner: int | None = None) -> np.ndarray:
    """The cells of a cube ``width`` cells wide: in the middle of the model, or with its lowest
    cell ``corner`` cells in from the model's south-west bottom corner."""

    first = CELLS // 2 - width // 2 if corner is None else corner
    low = np.array([WEST, SOUTH, BASE]) + first * CELL
    return ((centres >= low) & (centres < low + width * CELL)).all(axis=1)


def _column(centres: np.ndarray, size: tuple[int, int, int]) -> np.ndarray:
    """The cells of a box ``size`` cells along east, north and up, centred in plan and standing
    on the model's base."""

    first = np.array([CELLS // 2 - size[0] // 2, CELLS // 2 - size[1] // 2, 0])
    low = np.array([WEST, SOUTH, BASE]) + first * CELL
    return ((centres >= low) & (centres < low + np.asarray(size) * CELL)).all(axis=1)


def _enclosed(points: np.ndarray, faces: np.ndarray, sites: np.ndarray) -> np.ndarray:
    """Which of ``sites`` lie inside the closed surface."""

    import pyvista as pv

    surface = pv.PolyData(points, np.column_stack((np.full(len(faces), 3), faces)).ravel())
    chosen = pv.PolyData(sites).select_enclosed_points(surface, check_surface=False)
    return np.asarray(chosen["SelectedPoints"]).astype(bool)


def _volume(points: np.ndarray, faces: np.ndarray) -> float:
    import pyvista as pv

    surface = pv.PolyData(points, np.column_stack((np.full(len(faces), 3), faces)).ravel())
    return float(abs(surface.volume))


def _write(tmp_path, values, **settings) -> list[dict]:
    centres = _cells()
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, CELL),
        quantities={"susceptibility": values},
        output_dir=tmp_path / SCOPE,
        scope=SCOPE,
        cell=CELL,
        epsg=EPSG,
        terrain_of=_ground,
        **settings,
    )
    manifest = tmp_path / SCOPE / f"{SCOPE}_Inversion_Bodies_v01.json"
    return json.loads(manifest.read_text(encoding="utf-8"))["bodies"]


@pytest.mark.parametrize("width", [1, 2, 3, 5])
def test_a_fixed_level_shell_wraps_the_cells_at_or_above_its_level(tmp_path, width):
    """A block of cells at twice the level, in ground a tenth of it, is wrapped by the level's
    shell however narrow it is. Contoured from a smoothed copy of the model, a block one or two
    cells wide fell below the level and drew no shell."""

    centres = _cells()
    block = _block(centres, width)
    (body,) = _write(
        tmp_path, np.where(block, 2 * LEVEL, LEVEL / 10), levels=(), absolute_levels_si=(LEVEL,)
    )
    assert (body["level_kind"], body["level"]) == ("absolute", LEVEL)
    assert body["level_model"] == contour_levels.UNSMOOTHED_MODEL
    points, faces = read_surface(tmp_path / SCOPE / body["ply"])
    assert _enclosed(points, faces, centres[block]).all()
    assert not _enclosed(points, faces, centres[~block]).any()
    # The surface crosses between the centre of a cell at or above the level and its neighbour
    # below where the value, taken linearly between them, is the level: here 10/19 of a cell
    # out from the block's outer centres, so within half a cell of its faces on every side.
    reach = (2 * LEVEL - LEVEL) / (2 * LEVEL - LEVEL / 10)
    # The surface file stores single-precision map coordinates, half a metre at this northing.
    np.testing.assert_allclose(np.ptp(points, axis=0), (width - 1 + 2 * reach) * CELL, atol=1.0)
    assert ((width - 1) * CELL) ** 3 <= body["volume_m3"] <= ((width + 1) * CELL) ** 3
    assert body["volume_m3"] == pytest.approx(_volume(points, faces), rel=1e-3)


def test_a_percentile_level_is_of_the_smoothed_model_and_says_so(tmp_path):
    centres = _cells()
    blob = np.exp(-(((centres - centres.mean(axis=0)) / (3 * CELL)) ** 2).sum(axis=1))
    found = _write(tmp_path, LEVEL / 10 + LEVEL * blob, absolute_levels_si=(LEVEL / 2,))
    by_kind = {body["level_kind"]: body for body in found}
    assert by_kind["percentile"]["level_model"] == contour_levels.SMOOTHED_MODEL
    assert by_kind["absolute"]["level_model"] == contour_levels.UNSMOOTHED_MODEL
    # With no smoothing asked for, a percentile is of the model as inverted too.
    plain = _write(tmp_path / "plain", LEVEL / 10 + LEVEL * blob, smoothing_cells=0.0)
    assert {body["level_model"] for body in plain} == {contour_levels.UNSMOOTHED_MODEL}


def _scope(tmp_path, values_of, *, held_of=None, metadata=None):
    """A models-only magnetic scope: the scalar model on the test cells, every cell inside its
    depth of investigation, and the record beside it."""

    import pyvista as pv

    folder = tmp_path / "run" / "inversion" / SCOPE
    folder.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(CELLS + 1,) * 3, spacing=(CELL,) * 3, origin=(WEST, SOUTH, BASE)
    ).cast_to_unstructured_grid()
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    grid.cell_data["susceptibility_si"] = values_of(centres)
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["sensitivity_doi_index"] = np.full(len(centres), 0.1)
    if held_of is not None:
        grid.cell_data["susceptibility_at_bound"] = held_of(centres).astype(float)
    grid.save(folder / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu")
    record = {"depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2}}
    (folder / f"{SCOPE}_Inversion_Metadata_v01.json").write_text(
        json.dumps({**record, **(metadata or {})}), encoding="utf-8"
    )
    return folder, centres


@pytest.mark.parametrize("width", [1, 2, 3, 5])
def test_the_view_draws_a_fixed_level_as_its_run_contoured_it(tmp_path, width):
    """The view contours the model again by what each shell records. A fixed level is of the
    model as inverted, so its solid wraps the same block of cells, however narrow, and reaches
    as far as the run's shell does."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import doi_solids

    folder, centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, width), 2 * LEVEL, LEVEL / 10)
    )
    block = _block(centres, width)
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    assert shell["level_model"] == contour_levels.UNSMOOTHED_MODEL
    doi_solids([shell], _ground, magnetic=0.2)
    points, faces = shell["doi_solid"]
    assert _enclosed(points, faces, centres[block]).all()
    assert not _enclosed(points, faces, centres[~block]).any()
    run_points, _ = read_surface(shell["path"])
    np.testing.assert_allclose(points.min(axis=0), run_points.min(axis=0), atol=1.0)
    np.testing.assert_allclose(points.max(axis=0), run_points.max(axis=0), atol=1.0)
    assert shell["inside_doi_fraction"] == 1.0
    # The whole the view once contoured beside the solid is no longer made: nothing draws it.
    assert "display_shell" not in shell


def test_a_solid_leaves_out_the_cells_below_its_runs_sensitivity_floor(tmp_path):
    """The run blanks the least-seen quarter of its core, by volume, before it contours a shell
    (here two columns of sixteen, seen a hundred times less than the rest), and the solid drawn
    for the shell leaves out the same cells, so it wraps no cell the shell leaves out. Drawn
    without the floor, the solid ran two cells past the shell."""

    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_models import above_sensitivity_floor
    from mining_pipeline.products.scene_solids import doi_solids

    folder, centres = _scope(
        tmp_path,
        lambda centres: np.where(_block(centres, 5), 2 * LEVEL, LEVEL / 10),
        metadata={"display_cutoff": {"min_sensitivity_percentile": 25.0}},
    )
    path = folder / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu"
    model = pv.read(path)
    column = np.floor((centres[:, 0] - WEST) / CELL).astype(int)
    weak = (column >= 9) & (column <= 10)
    model.cell_data["sensitivity"] = np.where(weak, 0.01, 1.0)
    model.save(path)
    block = _block(centres, 5)
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    assert shell["sensitivity_floor"] == pytest.approx(1.0)
    doi_solids([shell], _ground, magnetic=0.2)
    points, faces = shell["doi_solid"]
    assert _enclosed(points, faces, centres[block & ~weak]).all()
    assert not _enclosed(points, faces, centres[block & weak]).any()
    # The shell and the solid both close at the face of the last cell they wrap.
    run_points, _ = read_surface(shell["path"])
    assert WEST + 9 * CELL <= run_points[:, 0].max() <= WEST + 9 * CELL + 1.0
    assert run_points[:, 0].max() == pytest.approx(points[:, 0].max())
    np.testing.assert_array_equal(above_sensitivity_floor(shell, model.cell_data), ~weak)


def test_a_block_cut_by_the_ground_and_the_core_depth_closes_at_its_cells_faces(tmp_path):
    """A column of cells above the level runs through the whole model, and the run keeps only
    the five layers whose centres lie between the ground, 5 m below the model's top, and the core
    depth, 130 m under it. The shell and its solid both close at the faces of the last cells kept:
    the top faces 5 m above the ground and the base faces 125 m below the model's top. On the
    model's own cells the shell closed half a cell inside both, at the last cells' centres. Its
    depth to top is read as nil, the body reaching the ground."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import doi_solids

    def ground(eastings, northings):
        return np.full(np.shape(eastings), TOP - 5.0)

    column = (3, 3, CELLS)
    folder, centres = _scope(
        tmp_path,
        lambda centres: np.where(_column(centres, column), 2 * LEVEL, LEVEL / 10),
        metadata={"depth_core_m": 130.0},
    )
    (shell,) = model_shells(folder, tmp_path / "shells", ground, EPSG, levels_si=(LEVEL,))
    doi_solids([shell], ground, magnetic=0.2)
    shell_points, _ = read_surface(shell["path"])
    solid_points, _ = shell["doi_solid"]
    # A blank cell counts as far below the level, so the surface crosses within a centimetre or
    # so of the face; the surface file stores single-precision coordinates.
    for points in (shell_points, solid_points):
        assert TOP <= points[:, 2].max() <= TOP + 1.0
        assert TOP - 5 * CELL - 1.0 <= points[:, 2].min() <= TOP - 5 * CELL
    np.testing.assert_allclose(shell_points.min(axis=0), solid_points.min(axis=0), atol=1.0)
    np.testing.assert_allclose(shell_points.max(axis=0), solid_points.max(axis=0), atol=1.0)
    (part,) = shell["parts"]
    assert part["depth_to_top_m"] == 0.0
    # Shell and solid hold the same ground, the 45 cells kept: the sides cross between a cell at
    # twice the level and its neighbour at a tenth of it, 10/19 of a cell out from the outer
    # centres, and the interpolation rounds the column's vertical edges.
    assert shell["volume_m3"] == pytest.approx(_volume(*shell["doi_solid"]), rel=1e-3)
    assert shell["volume_m3"] == pytest.approx(45 * CELL**3, rel=0.05)


def test_a_lone_cell_ringed_by_blanked_cells_is_one_cell_in_its_shell_and_its_solid(tmp_path):
    """One cell above the level whose 26 neighbours fall below the run's sensitivity floor is
    drawn as one whole cell, by its shell and its solid alike. On the model's own cells its shell
    was a speck at the cell's centre while its solid was the cube."""

    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import doi_solids

    folder, centres = _scope(
        tmp_path,
        lambda centres: np.where(_block(centres, 1), 2 * LEVEL, LEVEL / 10),
        metadata={"display_cutoff": {"min_sensitivity_percentile": 25.0}},
    )
    path = folder / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu"
    model = pv.read(path)
    lone = _block(centres, 1)
    ring = _block(centres, 3) & ~lone
    model.cell_data["sensitivity"] = np.where(ring, 0.01, 1.0)
    model.save(path)
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    doi_solids([shell], _ground, magnetic=0.2)
    shell_points, shell_faces = read_surface(shell["path"])
    solid_points, solid_faces = shell["doi_solid"]
    for points, faces in ((shell_points, shell_faces), (solid_points, solid_faces)):
        assert _enclosed(points, faces, centres[lone]).all()
        np.testing.assert_allclose(np.ptp(points, axis=0), CELL, atol=1.0)
        assert _volume(points, faces) == pytest.approx(CELL**3, rel=0.05)
    np.testing.assert_allclose(shell_points.min(axis=0), solid_points.min(axis=0), atol=1.0)
    assert shell["volume_m3"] == pytest.approx(CELL**3, rel=0.05)


def test_a_shell_recorded_before_its_level_model_is_contoured_on_the_smoothed_model(tmp_path):
    """A body written before bodies recorded which model their level is of was contoured on the
    smoothed model, whatever its level, and the view contours it that way again: a block two
    cells wide, which the smoothing takes below the level, leaves such a shell no solid."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import doi_solids

    folder, _centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, 2), 2 * LEVEL, LEVEL / 10)
    )
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    earlier = {key: value for key, value in shell.items() if key != "level_model"}
    doi_solids([shell, earlier], _ground, magnetic=0.2)
    assert len(shell["doi_solid"][1]) and not len(earlier["doi_solid"][1])


def test_the_view_says_how_each_drawn_surface_was_contoured_and_smoothed(tmp_path):
    """The page states beside each shell how the surface it draws was made: the run's own shell
    as the run contoured it, a solid as the view contoured it again inside the DOI."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_compose import drawn_surface
    from mining_pipeline.products.scene_solids import doi_solids

    folder, _centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, 3), 2 * LEVEL, LEVEL / 10)
    )
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    earlier = {
        key: value for key, value in shell.items() if key not in ("level_model", "contour_refine")
    }
    unsmoothed = {"model_sigma_cells": 0.0, "taubin_iterations": 0, "taubin_pass_band": 0.0}
    smoothed = {
        "model_sigma_cells": 1.0,
        "taubin_iterations": isosurfaces.TAUBIN_ITERATIONS,
        "taubin_pass_band": isosurfaces.TAUBIN_PASS_BAND,
    }
    # A fixed level is of the model as inverted, its surface left as contoured, on samples twice
    # as fine as the cells; a shell recorded before either record existed was contoured on the
    # cells themselves, on the model smoothed by the run's cells.
    assert shell["smoothing_cells"] == 1.0
    assert shell["contour_refine"] == isosurfaces.CONTOUR_REFINE == 2
    assert drawn_surface(shell) == {"refine": isosurfaces.CONTOUR_REFINE, **unsmoothed}
    assert drawn_surface(earlier) == {"refine": 1, **smoothed}
    # Judged, each is drawn as its solid, contoured on samples between the cell centres.
    doi_solids([shell, earlier], _ground, magnetic=0.2)
    assert drawn_surface(shell) == {"refine": isosurfaces.CONTOUR_REFINE, **unsmoothed}
    assert drawn_surface(earlier) == {"refine": isosurfaces.CONTOUR_REFINE, **smoothed}


def test_a_shell_that_records_no_display_cell_is_contoured_on_its_models_cells(tmp_path):
    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import doi_solids

    folder, _centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, 3), 2 * LEVEL, LEVEL / 10)
    )
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    unrecorded: dict = {**shell, "display_cell_m": None}
    doi_solids([shell, unrecorded], _ground, magnetic=0.2)
    assert len(unrecorded["doi_solid"][1])
    np.testing.assert_allclose(unrecorded["doi_solid"][0], shell["doi_solid"][0])


def test_an_inversion_is_headed_by_the_shells_that_record_a_centre():
    """A shell with no centre, or one that is not a number, says nothing of where its inversion
    lies; the heading is taken from the shells that do, and stands without an area where none
    does."""

    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import name_scopes

    areas = [
        ("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400)),
        ("Far", box(WEST + 5_000, SOUTH, WEST + 6_000, SOUTH + 1_000)),
    ]
    placed = {"centroid_easting_m": WEST + 200.0, "centroid_northing_m": SOUTH + 200.0}
    shells = [
        {"scope": "block_GROUND_B01", "quantity": "susceptibility", **placed},
        {"scope": "block_GROUND_B01", "quantity": "susceptibility"},
        {
            "scope": "block_GROUND_B01",
            "quantity": "susceptibility",
            "centroid_easting_m": None,
            "centroid_northing_m": float("nan"),
        },
        {"scope": "block_GROUND_B02", "quantity": "susceptibility"},
    ]
    name_scopes(shells, areas)
    assert [shell.get("scope_area") for shell in shells] == ["Near", "Near", "Near", None]
    assert {shell["scope_method"] for shell in shells} == {"ground magnetics"}


def test_a_licence_wide_model_is_drawn_beyond_the_areas_and_left_out_where_they_are(tmp_path):
    """A model whose footprint covers most of every area of the view is licence-wide: it heads no
    area, and its solid is drawn wherever it was inverted but in the ground the view's area
    models cover, which show that ground at their own detail (the owner's decision of 4 December
    2026). An area's model keeps its area and its whole footprint; with no area model beside it
    the licence-wide model is drawn whole."""

    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import (
        LICENCE_WIDE_GROUND,
        licence_wide_ground,
        model_shells,
        name_scopes,
    )
    from mining_pipeline.products.scene_solids import doi_solids

    west, east = (box(WEST, SOUTH, WEST + 200, SOUTH + 400), box(WEST + 200, SOUTH, WEST + 400, SOUTH + 400))  # fmt: skip
    areas = [("West", west), ("East", east)]

    def blocks(centres):
        return _block(centres, 3, corner=2) | _block(centres, 3, corner=10)

    folder, centres = _scope(tmp_path, lambda centres: np.where(blocks(centres), 2 * LEVEL, LEVEL / 10))  # fmt: skip
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    middle = {"centroid_easting_m": WEST + 100.0, "centroid_northing_m": SOUTH + 200.0}
    licence: dict = {**shell, **middle, "scope": "lic: block_Licence", "footprint_wkt": west.union(east).wkt}  # fmt: skip
    alone: dict = {**licence, "scope": "alone: block_Licence"}
    area = {"scope": "area: block_GROUND_West", "quantity": "susceptibility", **middle, "footprint_wkt": west.wkt}  # fmt: skip
    name_scopes([licence, area], areas)
    assert licence["licence_wide"] is True and "scope_area" not in licence
    assert area["scope_area"] == "West" and "licence_wide" not in area
    licence_wide_ground([licence, area])
    assert licence["drawn_within_basis"] == LICENCE_WIDE_GROUND
    assert "drawn_within_wkt" not in area
    doi_solids([licence], _ground, magnetic=0.2)
    points, faces = licence["doi_solid"]
    # The eastern block is drawn; the western one, in ground the area's model covers, is not.
    assert _enclosed(points, faces, centres[_block(centres, 3, corner=10)]).all()
    assert not _enclosed(points, faces, centres[_block(centres, 3, corner=2)]).any()
    # With no area model beside it the licence-wide model is drawn whole.
    name_scopes([alone], areas)
    licence_wide_ground([alone])
    assert alone["licence_wide"] is True and "drawn_within_wkt" not in alone
    doi_solids([alone], _ground, magnetic=0.2)
    points, faces = alone["doi_solid"]
    assert _enclosed(points, faces, centres[blocks(centres)]).all()


def test_a_run_and_the_view_leave_the_same_held_cells_out_of_a_fixed_level(tmp_path):
    """Two blocks at twice the level, one of them held at a ceiling by its fit. The run draws its
    shells with the cells the fit held; the view contours the sealed model again and reads them
    from the field the model marks them in. Both wrap the unheld block alone, in one shell."""

    from types import SimpleNamespace

    import geopandas as gpd
    from shapely.geometry import Point, box

    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.model_quality import SUSCEPTIBILITY_AT_BOUND
    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    def values_of(centres):
        blocks = _block(centres, 3, corner=3) | _block(centres, 3, corner=10)
        return np.where(blocks, 2 * LEVEL, LEVEL / 10)

    def held_of(centres):
        return _block(centres, 3, corner=10)

    centres = _cells()
    depth = CELLS * CELL
    # The run takes its ground from its readings' terrain where it has no DEM: one reading.
    readings = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"terrain_m": [TOP]}, geometry=[Point(WEST, SOUTH)], crs=f"EPSG:{EPSG}"
    )
    _write_qgis_products(
        SimpleNamespace(h_gridded=np.full_like(centres, CELL), cell_centers=centres),
        np.ones(len(centres), dtype=bool),
        values_of(centres),
        np.ones(len(centres)),
        None,
        None,
        readings,
        box(WEST, SOUTH, WEST + depth, SOUTH + depth),
        tmp_path / "drawn" / SCOPE,
        SCOPE,
        depth,
        CampaignSettings(target_epsg=EPSG, body_absolute_levels_si=(LEVEL,)),
        None,
        {},
        held_at_bound={"susceptibility": (SUSCEPTIBILITY_AT_BOUND, held_of(centres))},
    )
    (drawn,) = [
        body for body in bodies.load_bodies(tmp_path / "drawn") if body["level_kind"] == "absolute"
    ]

    folder, _centres = _scope(
        tmp_path,
        values_of,
        held_of=held_of,
        metadata={
            "display_cutoff": {"min_sensitivity_percentile": 25.0},
            "body_absolute_levels_si": [LEVEL],
            "depth_core_m": depth,
        },
    )
    (viewed,) = model_shells(folder, tmp_path / "shells", _ground, EPSG)

    for shell in (drawn, viewed):
        assert shell["held_at_bound_field"] == SUSCEPTIBILITY_AT_BOUND
        points, faces = read_surface(shell["path"])
        assert _enclosed(points, faces, centres[_block(centres, 3, corner=3)]).all()
        assert not _enclosed(points, faces, centres[held_of(centres)]).any()
    assert viewed["volume_m3"] == pytest.approx(drawn["volume_m3"], rel=1e-6)
    np.testing.assert_allclose(read_surface(viewed["path"])[0], read_surface(drawn["path"])[0])


def _two_blobs(centres: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A weak blob in the upper half of the model, which the data resolve, and a broad one five
    times as strong in the lower half, beyond the depth of investigation, as a smooth fit
    spreads one. Returns the values and the DOI index."""

    middle = np.array([WEST, SOUTH, BASE]) + CELLS * CELL / 2
    upper = middle + [0.0, 0.0, 4 * CELL]
    lower = middle - [0.0, 0.0, 4 * CELL]
    values = (
        LEVEL / 10
        + LEVEL * np.exp(-(((centres - upper) / (2 * CELL)) ** 2).sum(axis=1))
        + 5 * LEVEL * np.exp(-(((centres - lower) / (4 * CELL)) ** 2).sum(axis=1))
    )
    return values, np.where(centres[:, 2] > middle[2], 0.1, 0.9)


def test_a_percentile_is_ranked_inside_the_depth_of_investigation(tmp_path):
    """Ranked over the whole core, the 90th percentile is a level of the unresolved lower blob
    and no shell reaches the resolved one. Ranked inside the depth of investigation it wraps
    the resolved blob, and still wraps the ground beyond, which is never trimmed: the body says
    instead how much of its volume the data constrain."""

    centres = _cells()
    values, doi = _two_blobs(centres)
    middle = BASE + CELLS * CELL / 2

    (whole,) = _write(tmp_path / "whole", values, levels=(90.0,))
    assert whole["percentile_population"] == contour_levels.POPULATION_CORE
    # The resolved blob is centred four cells above the middle and is two cells in radius.
    assert whole["elevation_top_m"] < middle + CELL
    assert whole["volume_inside_doi_m3"] is None and whole["doi_constrained_fraction"] is None

    (body,) = _write(tmp_path, values, levels=(90.0,), doi_index=doi, doi_threshold=0.2)
    assert body["percentile_population"] == contour_levels.POPULATION_INSIDE_DOI
    assert body["level"] < whole["level"]
    assert body["elevation_top_m"] > middle + 4 * CELL
    assert body["elevation_bottom_m"] < middle - 4 * CELL
    assert 0.0 < body["doi_constrained_fraction"] < 0.5
    assert body["volume_inside_doi_m3"] == pytest.approx(
        body["volume_m3"] * body["doi_constrained_fraction"]
    )


def test_a_percentile_population_is_the_resolved_cells_or_else_the_core():
    grid = np.random.default_rng(7).random((6, 6, 6))
    models = {"absolute": grid, "percentile": grid}
    resolved = np.zeros(grid.shape, dtype=bool)
    resolved[3:] = True
    (spec,), population = contour_levels.level_specs(models, resolved, (90.0,), (), "linear")
    assert population == contour_levels.POPULATION_INSIDE_DOI
    assert spec[2] == spec[3] == pytest.approx(np.percentile(grid[3:], 90.0))
    # Too few resolved cells to rank, or no depth of investigation at all: the whole core.
    resolved[:] = False
    resolved[0, 0, :5] = True
    for selection in (resolved, None):
        (spec,), population = contour_levels.level_specs(models, selection, (90.0,), (), "linear")
        assert population == contour_levels.POPULATION_CORE
        assert spec[3] == pytest.approx(np.percentile(grid, 90.0))


def test_a_fixed_level_of_a_class_is_drawn_where_most_of_the_class_reaches_it(tmp_path):
    """A fixed level under the median of a model would wrap most of it and is not drawn. A
    quantity that exists only in its own kind of ground, as a chargeable class of a joint IP
    model does, is different: where most of that ground reaches the level, the level's shell
    is still the outline of the ground that does. Here the class is a block of 75 cells, 45 of
    them at or above its level."""

    centres = _cells()
    low = np.array([WEST, SOUTH, BASE]) + 5 * CELL
    kind = ((centres >= low) & (centres < low + np.array([5, 5, 3]) * CELL)).all(axis=1)
    reaches = kind & (centres[:, 0] < low[0] + 3 * CELL)
    assert (int(kind.sum()), int(reaches.sum())) == (75, 45)
    ratio = np.where(kind, np.where(reaches, 2.0, 0.5), np.nan)

    assert _write(tmp_path / "model", ratio, levels=(), absolute_levels_si=(1.0,)) == []
    (body,) = _write(
        tmp_path,
        ratio,
        levels=(),
        absolute_levels_si=(1.0,),
        level_unit="x threshold",
        wrap_most=True,
    )
    points, faces = read_surface(tmp_path / SCOPE / body["ply"])
    assert _enclosed(points, faces, centres[reaches]).all()
    assert not _enclosed(points, faces, centres[kind & ~reaches]).any()
    # Where every cell of the class reaches the level, the shell wraps the whole class.
    (whole,) = _write(
        tmp_path / "whole",
        np.where(kind, 2.0, np.nan),
        levels=(),
        absolute_levels_si=(1.0,),
        wrap_most=True,
    )
    points, faces = read_surface(tmp_path / "whole" / SCOPE / whole["ply"])
    assert _enclosed(points, faces, centres[kind]).all()
