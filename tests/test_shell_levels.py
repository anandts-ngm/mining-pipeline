"""What a shell's level means: a fixed level wraps the model's own cells at or above it, in the
run and in the view alike; a percentile is ranked inside the depth of investigation; and every
body says how much of it the data constrain."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.magnetics import bodies, contour_levels
from mining_pipeline.core.spatial.model_surfaces import read_surface
from tests.helpers.scenes import record_doi_levels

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


def test_every_level_is_of_the_model_as_inverted_and_says_so(tmp_path):
    """Nothing a shell is drawn from is smoothed (the owner's decision of 10 December 2026): a
    percentile is ranked over the model's own cells, as a fixed level is contoured on them."""

    centres = _cells()
    values = LEVEL / 10 + LEVEL * np.exp(
        -(((centres - centres.mean(axis=0)) / (3 * CELL)) ** 2).sum(axis=1)
    )
    found = _write(tmp_path, values, absolute_levels_si=(LEVEL / 2,))
    assert {body["level_kind"] for body in found} == {"percentile", "absolute"}
    assert {body["level_model"] for body in found} == {contour_levels.UNSMOOTHED_MODEL}
    for body in found:
        if body["level_kind"] == "percentile":
            assert body["level"] == pytest.approx(np.percentile(values, body["percentile"]))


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


def _drawn(shell: dict) -> set[tuple[float, float, float]]:
    """The centres of the model cells the view draws a shell as (its ``cell_mask``)."""

    from mining_pipeline.products.scene_compose import mask_cells

    held, _, origin, cell = mask_cells(shell["cell_mask"])
    k, j, i = np.nonzero(held)
    return _set(origin + (np.column_stack((i, j, k)) + 0.5) * cell)


def _set(centres: np.ndarray) -> set[tuple[float, float, float]]:
    return {tuple(point) for point in np.round(centres, 3).tolist()}


@pytest.mark.parametrize("width", [1, 2, 3, 5])
def test_the_view_draws_a_fixed_level_as_the_model_cells_at_or_above_it(tmp_path, width):
    """The view draws a shell as its model's own cells (the owner's decision of 9 December
    2026): a fixed level is of the model as inverted, so it holds exactly the block of cells at
    or above it, however narrow, where the run's shell wraps the same block."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import shell_cells

    folder, centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, width), 2 * LEVEL, LEVEL / 10)
    )
    block = _block(centres, width)
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    assert shell["level_model"] == contour_levels.UNSMOOTHED_MODEL
    record_doi_levels([shell], magnetic=0.2)
    shell_cells([shell], _ground)
    assert _drawn(shell) == _set(centres[block])
    run_points, run_faces = read_surface(shell["path"])
    assert _enclosed(run_points, run_faces, centres[block]).all()
    assert shell["inside_doi_fraction"] == 1.0 and "beyond" not in shell["cell_mask"]
    assert not {"doi_solid", "display_shell"} & set(shell)


def test_a_shell_leaves_out_the_cells_below_its_runs_sensitivity_floor(tmp_path):
    """The run blanks the least-seen quarter of its core, by volume, before it contours a shell
    (here two columns of sixteen, seen a hundred times less than the rest), and the view leaves
    the same cells out of the shell's cells, so it draws no cell the run's shell leaves out."""

    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_models import above_sensitivity_floor
    from mining_pipeline.products.scene_solids import shell_cells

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
    record_doi_levels([shell], magnetic=0.2)
    shell_cells([shell], _ground)
    assert _drawn(shell) == _set(centres[block & ~weak])
    # The run's shell closes at the face of the last cell it wraps, where the cells end.
    run_points, _ = read_surface(shell["path"])
    assert WEST + 9 * CELL <= run_points[:, 0].max() <= WEST + 9 * CELL + 1.0
    np.testing.assert_array_equal(above_sensitivity_floor(shell, model.cell_data), ~weak)


def test_a_block_cut_by_the_ground_and_the_core_depth_keeps_the_cells_between_them(tmp_path):
    """A column of cells above the level runs through the whole model, and the run keeps only
    the five layers whose centres lie between the ground, 5 m below the model's top, and the core
    depth, 130 m under it. The view draws those 45 cells, the run's shell closes at their faces,
    and its depth to top is read as nil, the body reaching the ground."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import shell_cells

    def ground(eastings, northings):
        return np.full(np.shape(eastings), TOP - 5.0)

    column = (3, 3, CELLS)
    folder, centres = _scope(
        tmp_path,
        lambda centres: np.where(_column(centres, column), 2 * LEVEL, LEVEL / 10),
        metadata={"depth_core_m": 130.0},
    )
    (shell,) = model_shells(folder, tmp_path / "shells", ground, EPSG, levels_si=(LEVEL,))
    record_doi_levels([shell], magnetic=0.2)
    shell_cells([shell], ground)
    kept = _column(centres, column) & (centres[:, 2] < TOP - 5.0) & (centres[:, 2] > TOP - 135.0)
    assert kept.sum() == 45 and _drawn(shell) == _set(centres[kept])
    # A blank cell counts as far below the level, so the run's surface crosses within a
    # centimetre or so of the face; the surface file stores single-precision coordinates.
    shell_points, _ = read_surface(shell["path"])
    assert TOP <= shell_points[:, 2].max() <= TOP + 1.0
    assert TOP - 5 * CELL - 1.0 <= shell_points[:, 2].min() <= TOP - 5 * CELL
    (part,) = shell["parts"]
    assert part["depth_to_top_m"] == 0.0
    assert shell["volume_m3"] == pytest.approx(45 * CELL**3, rel=0.05)


def test_a_lone_cell_ringed_by_blanked_cells_is_one_cell_in_its_shell_and_the_view(tmp_path):
    """One cell above the level whose 26 neighbours fall below the run's sensitivity floor is
    one whole cell, in the run's shell and in the view's cells alike."""

    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import shell_cells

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
    record_doi_levels([shell], magnetic=0.2)
    shell_cells([shell], _ground)
    assert _drawn(shell) == _set(centres[lone])
    shell_points, shell_faces = read_surface(shell["path"])
    assert _enclosed(shell_points, shell_faces, centres[lone]).all()
    np.testing.assert_allclose(np.ptp(shell_points, axis=0), CELL, atol=1.0)
    assert _volume(shell_points, shell_faces) == pytest.approx(CELL**3, rel=0.05)
    assert shell["volume_m3"] == pytest.approx(CELL**3, rel=0.05)


def test_a_shell_recorded_before_its_level_model_is_drawn_as_the_same_cells(tmp_path):
    """A body written before bodies recorded which model their level is of was contoured on the
    smoothed model; the view draws it as the model's own cells at its level, nothing smoothed,
    so a block two cells wide, which the smoothing took below the level, is drawn as it is."""

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import shell_cells

    folder, centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, 2), 2 * LEVEL, LEVEL / 10)
    )
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    earlier = {key: value for key, value in shell.items() if key != "level_model"}
    record_doi_levels([shell, earlier], magnetic=0.2)
    shell_cells([shell, earlier], _ground)
    assert _drawn(earlier) == _drawn(shell) == _set(centres[_block(centres, 2)])


def test_a_shell_that_records_no_display_cell_is_drawn_on_its_models_cells(tmp_path):
    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import shell_cells

    folder, _centres = _scope(
        tmp_path, lambda centres: np.where(_block(centres, 3), 2 * LEVEL, LEVEL / 10)
    )
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    unrecorded: dict = {**shell, "display_cell_m": None}
    record_doi_levels([shell, unrecorded], magnetic=0.2)
    shell_cells([shell, unrecorded], _ground)
    assert unrecorded["cell_mask"]["cell"] == CELL
    assert unrecorded["cell_mask"] == shell["cell_mask"]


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
    area, and its cells are drawn wherever it was inverted but in the ground the view's area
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
    from mining_pipeline.products.scene_solids import shell_cells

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
    record_doi_levels([licence], magnetic=0.2)
    shell_cells([licence], _ground)
    # The eastern block is drawn; the western one, in ground the area's model covers, is not.
    assert _drawn(licence) == _set(centres[_block(centres, 3, corner=10)])
    # With no area model beside it the licence-wide model is drawn whole.
    name_scopes([alone], areas)
    licence_wide_ground([alone])
    assert alone["licence_wide"] is True and "drawn_within_wkt" not in alone
    record_doi_levels([alone], magnetic=0.2)
    shell_cells([alone], _ground)
    assert _drawn(alone) == _set(centres[blocks(centres)])


def test_a_run_and_the_view_leave_the_same_held_cells_out_of_a_fixed_level(tmp_path):
    """Two blocks at twice the level, one of them held at a ceiling by its fit. The run draws its
    shells with the cells the fit held; the view contours the sealed model again and reads them
    from the field the model marks them in. Both wrap the unheld block alone, in one shell, and
    the view's cells of it are that block alone."""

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
    from mining_pipeline.products.scene_solids import shell_cells

    record_doi_levels([viewed], magnetic=0.2)
    shell_cells([viewed], _ground)
    assert _drawn(viewed) == _set(centres[_block(centres, 3, corner=3)])


@pytest.mark.parametrize(("definition", "inside"), [(0.2, 1.0), (0.05, 0.0)])
def test_a_model_whose_run_records_no_doi_threshold_is_judged_by_the_magnetic_definition(
    tmp_path, monkeypatch, definition, inside
):
    """Every cell's index is 0.1. A run that records no threshold is read as every reader reads
    such a record, by the magnetic definition (``sensitivity_doi.MAGNETIC_DOI_THRESHOLD``, 0.2):
    inside it; and the view follows that definition, not a number of its own."""

    from mining_pipeline.products import licence_scene

    monkeypatch.setattr(licence_scene, "MAGNETIC_DOI_THRESHOLD", definition)
    folder, _centres = _scope(
        tmp_path,
        lambda centres: np.where(_block(centres, 3), 2 * LEVEL, LEVEL / 10),
        metadata={"depth_of_investigation": {"status": "ESTIMATED"}},
    )
    (shell,) = licence_scene.model_shells(
        folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,)
    )
    assert shell["doi_constrained_fraction"] == pytest.approx(inside)


@pytest.mark.parametrize(("threshold", "inside"), [(0.05, 0.0), (0.2, 1.0)])
def test_the_view_judges_a_model_by_the_doi_threshold_its_run_records(tmp_path, threshold, inside):
    """Every cell's index is 0.1: inside the depth of investigation at the run's 0.2, beyond it
    at 0.05, and the shell's constrained share follows the run's record."""

    from mining_pipeline.products.licence_scene import model_shells

    folder, _centres = _scope(
        tmp_path,
        lambda centres: np.where(_block(centres, 3), 2 * LEVEL, LEVEL / 10),
        metadata={"depth_of_investigation": {"status": "ESTIMATED", "threshold": threshold}},
    )
    (shell,) = model_shells(folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL,))
    assert shell["doi_constrained_fraction"] == pytest.approx(inside)


def test_the_view_contours_its_own_levels_apart_from_the_runs(tmp_path):
    """The run records one level; the view declares it and one more. The run's level is
    contoured as the run would have contoured it, alone and first in its rank, and the view's
    added level apart from it, each shell naming whose level it is."""

    from mining_pipeline.products.licence_scene import VIEW_LEVELS, model_shells

    folder, _centres = _scope(
        tmp_path,
        lambda centres: np.where(_block(centres, 3), 4 * LEVEL, LEVEL / 10),
        metadata={"body_absolute_levels_si": [LEVEL]},
    )
    shells = model_shells(
        folder, tmp_path / "shells", _ground, EPSG, levels_si=(LEVEL, 2.5 * LEVEL)
    )
    by_source = {shell["level_of"]: shell for shell in shells}
    assert set(by_source) == {"run", "view"} and len(shells) == 2
    assert {shell["contoured_by"] for shell in shells} == {"view"}
    run, view = by_source["run"], by_source["view"]
    assert run["level"] == pytest.approx(LEVEL) and run["rank"] == 0
    assert view["level"] == pytest.approx(2.5 * LEVEL)
    assert run["path"].parent == tmp_path / "shells" / SCOPE
    assert view["path"].parent == tmp_path / "shells" / VIEW_LEVELS / SCOPE
    manifest = json.loads(
        (run["path"].parent / f"{SCOPE}_Inversion_Bodies_v01.json").read_text(encoding="utf-8")
    )
    assert manifest["levels_absolute_si"] == [LEVEL]
    # A level the run records is never contoured twice, even declared by the view again.
    (alone,) = model_shells(folder, tmp_path / "again", _ground, EPSG, levels_si=(LEVEL,))
    assert alone["level_of"] == "run"
    np.testing.assert_allclose(read_surface(alone["path"])[0], read_surface(run["path"])[0])


def test_the_view_gives_an_mvi_shell_the_runs_magnetisation_direction(tmp_path):
    """The run gives each part of a magnetisation amplitude shell its mean direction from the
    model's components; the view, contouring the sealed model again, reads the components the
    model records and gives each part the same direction, where it once gave none."""

    from types import SimpleNamespace

    import geopandas as gpd
    import pyvista as pv
    from shapely.geometry import Point, box

    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.products.licence_scene import VECTOR_FIELDS, model_shells
    from mining_pipeline.products.magnetic_inversion import _write_qgis_products

    inclination, declination, field_nt = 60.0, 10.0, 55_000.0
    direction = np.array(
        [
            np.cos(np.radians(inclination)) * np.sin(np.radians(declination)),
            np.cos(np.radians(inclination)) * np.cos(np.radians(declination)),
            -np.sin(np.radians(inclination)),
        ]
    )
    centres = _cells()
    amplitude = np.where(_block(centres, 3), 2 * LEVEL, LEVEL / 10)
    vector = amplitude[:, None] * direction
    depth = CELLS * CELL
    readings = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"terrain_m": [TOP]}, geometry=[Point(WEST, SOUTH)], crs=f"EPSG:{EPSG}"
    )
    _write_qgis_products(
        SimpleNamespace(h_gridded=np.full_like(centres, CELL), cell_centers=centres),
        np.ones(len(centres), dtype=bool),
        amplitude,
        np.ones(len(centres)),
        vector,
        np.ones(len(centres)),
        readings,
        box(WEST, SOUTH, WEST + depth, SOUTH + depth),
        tmp_path / "drawn" / SCOPE,
        SCOPE,
        depth,
        CampaignSettings(target_epsg=EPSG, body_absolute_levels_si=(LEVEL,)),
        None,
        {},
        inducing_field=(field_nt, inclination, declination),
    )
    (drawn,) = [
        body
        for body in bodies.load_bodies(tmp_path / "drawn")
        if body["quantity"] == "mvi_amplitude" and body["level_kind"] == "absolute"
    ]

    folder, _centres = _scope(
        tmp_path,
        lambda centres: amplitude,
        metadata={
            "display_cutoff": {"min_sensitivity_percentile": 25.0},
            "body_absolute_levels_si": [LEVEL],
            "depth_core_m": depth,
            "inducing_field": {
                "amplitude_nt": field_nt,
                "inclination_deg": inclination,
                "declination_deg": declination,
            },
        },
    )
    grid = pv.read(folder / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu")
    grid.cell_data.clear()
    grid.cell_data["magnetization_amplitude_si"] = amplitude
    for axis, name in enumerate(VECTOR_FIELDS):
        grid.cell_data[name] = vector[:, axis]
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["sensitivity_doi_index"] = np.full(len(centres), 0.1)
    grid.save(folder / f"{SCOPE}_MVI_Sparse_Spherical_Model_v01.vtu")
    (viewed,) = [
        shell
        for shell in model_shells(folder, tmp_path / "shells", _ground, EPSG)
        if shell["quantity"] == "mvi_amplitude"
    ]
    assert len(viewed["parts"]) == len(drawn["parts"]) == 1
    for key in ("mean_inclination_deg", "mean_declination_deg"):
        assert viewed["parts"][0][key] is not None
        assert viewed["parts"][0][key] == pytest.approx(drawn["parts"][0][key], abs=1e-6)
    assert viewed["parts"][0]["mean_inclination_deg"] == pytest.approx(inclination, abs=1e-3)
    assert viewed["parts"][0]["mean_declination_deg"] == pytest.approx(declination, abs=1e-3)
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
    resolved = np.zeros(grid.shape, dtype=bool)
    resolved[3:] = True
    (spec,), population = contour_levels.level_specs(grid, resolved, (90.0,), (), "linear")
    assert population == contour_levels.POPULATION_INSIDE_DOI
    assert spec[2] == spec[3] == pytest.approx(np.percentile(grid[3:], 90.0))
    # Too few resolved cells to rank, or no depth of investigation at all: the whole core.
    resolved[:] = False
    resolved[0, 0, :5] = True
    for selection in (resolved, None):
        (spec,), population = contour_levels.level_specs(grid, selection, (90.0,), (), "linear")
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
