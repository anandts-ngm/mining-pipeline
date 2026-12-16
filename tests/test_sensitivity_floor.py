"""The sensitivity floor is a share of the core's volume: it does not move with the mesh's
padding, wherever a model is cut by it."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from mining_pipeline.core.sensitivity_doi import model_core, sensitivity_floor

EPSG = 32649
CELL = 25.0
COARSE = 200.0
WEST, SOUTH, TOP = 600_000.0, 5_000_000.0, 1_000.0
#: The core: 400 x 400 m of 25 m cells, 200 m deep.
CORE_CELLS = (16, 16, 8)
CORE_DEPTH = CORE_CELLS[2] * CELL
SCOPE = "block_GROUND_B01"
PERCENTILE = 25.0


def _ground(eastings, northings):
    return np.full(np.shape(eastings), TOP)


def _octree(rings: int):
    """The cells of a tree mesh as a model file holds them: the core's 25 m cells first, then
    ``rings`` rings of 200 m padding cells around and below it. The sensitivity falls away from
    the middle of the core's top, so the padding holds the least sensitive cells. Returns the
    centres, widths, sensitivity and the core mask."""

    nx, ny, nz = CORE_CELLS
    east, north, up = np.meshgrid(
        WEST + (np.arange(nx) + 0.5) * CELL,
        SOUTH + (np.arange(ny) + 0.5) * CELL,
        TOP - (np.arange(nz) + 0.5) * CELL,
        indexing="ij",
    )
    fine = np.column_stack((east.ravel(), north.ravel(), up.ravel()))
    span = np.arange(-rings, 2 + rings)
    east, north, layer = np.meshgrid(span, span, np.arange(1 + rings), indexing="ij")
    coarse = np.column_stack((east.ravel(), north.ravel(), layer.ravel()))
    # The two by two coarse cells of the top layer are the core itself.
    padding = coarse[
        ~((coarse[:, :2] >= 0) & (coarse[:, :2] <= 1)).all(axis=1) | (coarse[:, 2] > 0)
    ]
    coarse_centres = np.column_stack(
        (
            WEST + (padding[:, 0] + 0.5) * COARSE,
            SOUTH + (padding[:, 1] + 0.5) * COARSE,
            TOP - (padding[:, 2] + 0.5) * COARSE,
        )
    )
    centres = np.vstack((fine, coarse_centres))
    widths = np.vstack((np.full_like(fine, CELL), np.full_like(coarse_centres, COARSE)))
    away = np.linalg.norm(centres - [WEST + 200.0, SOUTH + 200.0, TOP], axis=1)
    core = np.arange(len(centres)) < len(fine)
    return centres, widths, np.exp(-away / 150.0), core


def _write_model(folder, rings: int, *, mark_core: bool = True):
    """The octree as a scope's scalar model file with its record, as a run seals them."""

    import pyvista as pv

    centres, widths, sensitivity, core = _octree(rings)
    corners = np.array([[x, y, z] for z in (-0.5, 0.5) for y in (-0.5, 0.5) for x in (-0.5, 0.5)])
    points = (centres[:, None, :] + corners[None, :, :] * widths[:, None, :]).reshape(-1, 3)
    cells = np.column_stack(
        (np.full(len(centres), 8), np.arange(8 * len(centres)).reshape(-1, 8))
    ).ravel()
    grid = pv.UnstructuredGrid(cells, np.full(len(centres), pv.CellType.VOXEL), points)
    middle = np.array([WEST + 200.0, SOUTH + 200.0, TOP - 100.0])
    grid.cell_data["susceptibility_si"] = 0.001 + 0.05 * np.exp(
        -(((centres - middle) / 75.0) ** 2).sum(axis=1)
    )
    grid.cell_data["sensitivity"] = sensitivity
    grid.cell_data["depth_below_surface_m"] = TOP - centres[:, 2]
    grid.cell_data["sensitivity_doi_index"] = np.full(len(centres), 0.1)
    if mark_core:
        grid.cell_data["in_core"] = core.astype(float)
    folder.mkdir(parents=True)
    path = folder / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu"
    grid.save(path)
    record = {
        "mesh": {"depth_core_m": CORE_DEPTH},
        "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2, "basis": "sensitivity"},
        "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
    }
    (folder / f"{SCOPE}_Inversion_Metadata_v01.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    return path, record


def test_the_floor_is_a_share_of_the_cores_volume_whatever_the_padding():
    floors = []
    for rings in (1, 4):
        centres, widths, sensitivity, core = _octree(rings)
        volumes = widths.prod(axis=1)
        floor = sensitivity_floor(sensitivity, volumes, PERCENTILE, core)
        floors.append(floor)
        below = volumes[core & (sensitivity < floor)].sum()
        to_floor = volumes[core & (sensitivity <= floor)].sum()
        assert below <= PERCENTILE / 100.0 * volumes[core].sum() < to_floor
    assert floors[0] == floors[1]
    # A percentile by cell count over every cell, as the floor was taken, moves with the mesh.
    counted = [np.percentile(_octree(rings)[2], PERCENTILE) for rings in (1, 4)]
    assert counted[0] != counted[1]


def test_the_floor_weights_each_cell_by_the_ground_it_stands_for():
    sensitivity = np.array([1.0, 2.0, 3.0])
    # The least sensitive cell is a quarter of the ground: at 25 % it alone lies below the floor.
    assert sensitivity_floor(sensitivity, [2.0, 3.0, 3.0], 25.0) == 2.0
    assert sensitivity_floor(sensitivity, [2.0, 3.0, 3.0], 24.0) == 1.0
    # Split into children of its own value, a cell leaves the floor where it was.
    split = np.array([1.0, 1.0, 2.0, 3.0])
    assert sensitivity_floor(split, [1.0, 1.0, 3.0, 3.0], 25.0) == 2.0
    # Nothing is cut at zero, and nothing passes where no core cell has a sensitivity.
    assert sensitivity_floor(sensitivity, np.ones(3), 0.0) == -math.inf
    assert sensitivity_floor(sensitivity, np.ones(3), 25.0, np.zeros(3, dtype=bool)) == math.inf
    assert sensitivity_floor([np.nan, np.nan], np.ones(2), 25.0) == math.inf


def test_a_models_core_is_the_cells_it_marks_or_else_those_within_the_core_depth():
    depths = np.array([-5.0, 10.0, 150.0, 250.0, np.nan])
    np.testing.assert_array_equal(
        model_core(None, depths, 200.0), [False, True, True, False, False]
    )
    marked = np.array([1.0, 0.0, 1.0, np.nan, 0.0])
    np.testing.assert_array_equal(
        model_core(marked, depths, 200.0), [True, False, True, False, False]
    )


def _shells(tmp_path, rings: int) -> dict:
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies

    centres, widths, sensitivity, _core = _octree(rings)
    middle = np.array([WEST + 200.0, SOUTH + 200.0, TOP - 100.0])
    values = 0.001 + 0.05 * np.exp(-(((centres - middle) / 75.0) ** 2).sum(axis=1))
    out = tmp_path / f"rings{rings}"
    bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities={"susceptibility": values},
        output_dir=out,
        scope=SCOPE,
        cell=CELL,
        epsg=EPSG,
        terrain_of=_ground,
        max_depth_m=CORE_DEPTH,
        footprint_geometry=box(WEST, SOUTH, WEST + 400.0, SOUTH + 400.0),
        sensitivity={"susceptibility": sensitivity},
        min_sensitivity_percentile=PERCENTILE,
    )
    return json.loads((out / f"{SCOPE}_Inversion_Bodies_v01.json").read_text(encoding="utf-8"))


def test_shells_are_cut_at_the_same_sensitivity_whatever_the_padding(tmp_path):
    few, many = (_shells(tmp_path, rings) for rings in (1, 4))
    centres, widths, sensitivity, core = _octree(1)
    floor = sensitivity_floor(sensitivity, widths.prod(axis=1), PERCENTILE, core)
    for manifest in (few, many):
        assert manifest["display_cutoff"]["sensitivity_floor"] == {"susceptibility": floor}
        assert "core's volume" in manifest["display_cutoff"]["basis"]
    assert [body["level"] for body in few["bodies"]] == [body["level"] for body in many["bodies"]]
    assert [body["volume_m3"] for body in few["bodies"]] == pytest.approx(
        [body["volume_m3"] for body in many["bodies"]]
    )


@pytest.mark.parametrize("mark_core", [True, False])
def test_targets_and_inventory_bodies_are_cut_at_the_same_sensitivity(tmp_path, mark_core):
    """With the core marked, padding of any extent leaves the floor where it was. A model that
    marks no core is cut over the cells within its core depth."""

    from mining_pipeline.core.interpretation import inventory_volumes, target_table

    floors, kept = [], []
    for rings in (1, 4):
        run = tmp_path / f"rings{rings}"
        path, record = _write_model(run / "inversion" / SCOPE, rings, mark_core=mark_core)
        _targets, _masks, _lattices, facts = target_table._volume_targets_for(
            run, SCOPE.removeprefix("block_")
        )
        floors.append(facts[f"{SCOPE.removeprefix('block_')}:SCALAR"]["sensitivity_floor"])
        (model,) = inventory_volumes.magnetic_models(SCOPE, {"scalar": path}, record)
        core = _octree(rings)[3]
        kept.append(inventory_volumes.kept_cells(model, model.field, model.judged)[core])
    centres, widths, sensitivity, core = _octree(1)
    volumes = widths.prod(axis=1)
    if mark_core:
        expected = sensitivity_floor(sensitivity, volumes, PERCENTILE, core)
        assert floors == [expected, expected]
        np.testing.assert_array_equal(kept[0], kept[1])
        np.testing.assert_array_equal(kept[0], sensitivity[core] >= expected)
    else:
        within = TOP - centres[:, 2] <= CORE_DEPTH
        assert floors[0] == sensitivity_floor(sensitivity, volumes, PERCENTILE, within)


def test_sections_are_cut_at_the_same_sensitivity_whatever_the_padding(tmp_path):
    from mining_pipeline.core.magnetics import sections

    centres, widths, sensitivity, core = _octree(1)
    floor = sensitivity_floor(sensitivity, widths.prod(axis=1), PERCENTILE, core)
    for rings in (1, 4):
        folder = tmp_path / f"rings{rings}" / "inversion" / SCOPE
        _write_model(folder, rings)
        loaded = sections.load_scope_grids(
            folder, epsg=EPSG, terrain_of=_ground, cutoff_percentile=PERCENTILE
        )["susceptibility"]
        grid, origin, cell = loaded["grid"], loaded["origin"], loaded["cell"]
        assert cell == CELL
        column = np.rint((centres[core, 0] - origin[0]) / cell - 0.5).astype(int)
        row = np.rint((centres[core, 1] - origin[1]) / cell - 0.5).astype(int)
        level = np.rint((centres[core, 2] - origin[2]) / cell - 0.5).astype(int)
        np.testing.assert_array_equal(
            np.isfinite(grid[level, row, column]), sensitivity[core] >= floor
        )


def test_an_extent_takes_a_models_outline_above_the_same_floor_whatever_the_padding(tmp_path):
    from mining_pipeline.core.interpretation import analysis_extent

    outlines, cores = [], []
    for rings in (1, 4):
        path, _record = _write_model(tmp_path / f"rings{rings}" / "inversion" / SCOPE, rings)
        item = {"magnetic_models": [str(path)], "sensitivity_field": "sensitivity"}
        cores.append(analysis_extent.footprint(item, epsg=EPSG, resolve=lambda value: value))
        item["sensitivity_percentile"] = PERCENTILE
        outlines.append(analysis_extent.footprint(item, epsg=EPSG, resolve=lambda value: value))
    assert outlines[0].area > 0 and outlines[0].equals_exact(outlines[1], 1e-6)
    # A footprint that declares no percentile keeps the whole of the core the model marks and
    # none of its padding, however much of it there is.
    assert cores[0].equals_exact(cores[1], 1e-6)
    assert cores[0].covers(outlines[0]) and cores[0].area > outlines[0].area


def test_a_drill_calculation_reads_a_model_inside_its_core_above_the_same_floor(tmp_path):
    from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
    from mining_pipeline.core.interpretation.target_model import cell_centres
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    # A drill grid of 25 m cells over the core and 200 m of its padding on every side.
    grid = VoxelGrid(
        origin=(WEST - 200.0, SOUTH - 200.0, TOP - CORE_DEPTH), cell=CELL, shape=(32, 32, 8)
    )
    ground = np.full((32, 32), TOP)
    supported = []
    for rings in (1, 4):
        path, _record = _write_model(tmp_path / f"rings{rings}" / "inversion" / SCOPE, rings)
        found = magnetic_members(
            {
                "doi_threshold": 0.2,
                "maximum_depth_m": 400.0,
                "sensitivity_percentile": PERCENTILE,
                "models": [
                    {
                        "pattern": str(path),
                        "quantity": "susceptibility_si",
                        "kind": "scalar",
                        "sensitivity_field": "sensitivity",
                    }
                ],
            },
            grid,
            ground,
            resolve=lambda pattern: pattern,
        )
        supported.append(found["members"]["scalar"][0].supported)
    centres = cell_centres(grid)
    in_core = (
        (centres[:, 0] > WEST)
        & (centres[:, 0] < WEST + 400.0)
        & (centres[:, 1] > SOUTH)
        & (centres[:, 1] < SOUTH + 400.0)
    )
    # The padding supports nothing, although its cells pass the model's DOI, and the floor
    # leaves out the least-seen quarter of the core whatever padding the mesh has.
    assert supported[0].any() and not supported[0][~in_core].any()
    assert np.array_equal(supported[0], supported[1])
    # The cells under the floor hold at most a quarter of the core; cells at the floor stay.
    assert 0.75 * in_core.sum() <= supported[0].sum() < 0.80 * in_core.sum()


def test_held_to_its_floor_a_magnetic_member_is_no_target_under_its_runs_lowest_body_level(
    tmp_path,
):
    """The model's susceptibility rises from 0.001 SI at the core's edge to 0.051 SI at its
    middle, and its run was given body levels of 0.01, 0.02 and 0.05 SI: held to the lowest, a
    cell seen under 0.01 SI is no target and commits nothing without a body test, and only a
    cell at or above it and above the member's median may be one. Not held to it, the method of
    record, the member is read as before, and the scope records what the floor would do."""

    from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
    from mining_pipeline.core.interpretation.target_sources import geophysical_source
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    grid = VoxelGrid(origin=(WEST, SOUTH, TOP - CORE_DEPTH), cell=CELL, shape=(16, 16, 8))
    ground = np.full((16, 16), TOP)
    path, record = _write_model(tmp_path / "inversion" / SCOPE, 1)
    metadata = path.parent / f"{SCOPE}_Inversion_Metadata_v01.json"
    metadata.write_text(
        json.dumps({**record, "body_absolute_levels_si": [0.01, 0.02, 0.05]}), encoding="utf-8"
    )
    spec = {
        "doi_threshold": 0.2,
        "maximum_depth_m": 400.0,
        "sensitivity_percentile": PERCENTILE,
        "models": [
            {
                "pattern": str(path),
                "quantity": "susceptibility_si",
                "kind": "scalar",
                "sensitivity_field": "sensitivity",
            }
        ],
    }

    def read(floored):
        found = magnetic_members(spec, grid, ground, resolve=lambda p: p, floored=floored)
        (member,) = found["members"]["scalar"]
        (scope,) = found["scopes"]
        layer = geophysical_source(
            "magnetics",
            [member],
            threshold_percentiles=[50.0],
            reliability=0.6,
            width_fraction=0.25,
        ).layer(0)
        return member, scope, layer

    member, scope, layer = read(True)
    seen = member.supported
    weak = seen & (member.values < 0.01)
    assert weak.any() and (seen & ~weak).any()
    assert np.array_equal(member.below_floor, weak)
    median = float(np.median(member.values[seen]))
    assert np.array_equal(member.positive, seen & (member.values > median) & ~weak)
    assert layer.target[weak] == pytest.approx(0.0) and layer.against[weak] == pytest.approx(0.0)
    assert scope["floor"] == 0.01 and scope["physical_floor_applied"] is True
    states = scope["cell_states_per_member"][0]
    assert states["below_floor"] == int(weak.sum())
    assert states["may_be_target"] == int(member.positive.sum())
    # The method of record reads the same cells with no floor: its median, under 0.002 SI, sets
    # its 50th-percentile threshold, and ground under the floor is taken for a target.
    plain, unfloored, before = read(False)
    assert np.array_equal(plain.supported, seen)
    assert plain.below_floor is None and plain.positive is None and plain.least is None
    assert unfloored["physical_floor_applied"] is False
    assert unfloored["cell_states_per_member"] == scope["cell_states_per_member"]
    assert median < 0.002 and before.target[weak].max() > 0.5


def test_under_detection_a_magnetic_member_tests_the_cells_it_reads_and_bounds_the_rest(
    tmp_path, monkeypatch
):
    """HYP-04 and DRL-09: with negative_support detection the block's body test also reaches the
    cells a member reads, which make its detection test; its bound, over the cells it does not
    read, is the method of record's."""

    from mining_pipeline.core.interpretation import magnetic_members as module
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    grid = VoxelGrid(origin=(WEST, SOUTH, TOP - CORE_DEPTH), cell=CELL, shape=(16, 16, 8))
    ground = np.full((16, 16), TOP)
    path, record = _write_model(tmp_path / "inversion" / SCOPE, 1)
    (path.parent / f"{SCOPE}_Inversion_Metadata_v01.json").write_text(
        json.dumps({**record, "body_absolute_levels_si": [0.01, 0.02, 0.05]}), encoding="utf-8"
    )
    asked = []

    def block_test(path, kind, body_test, centres, ground, cells, cache):
        asked.append(np.asarray(cells))
        return {
            "estimate": np.zeros(len(cells)),
            "information": np.full(len(cells), 4.0),
            "record": {"body_size_m": body_test["body_size_m"]},
        }

    monkeypatch.setattr(module, "magnetic_block_test", block_test)
    spec = {
        "doi_threshold": 0.2,
        "maximum_depth_m": 400.0,
        "sensitivity_percentile": PERCENTILE,
        "body_test": {"body_size_m": 50.0},
        "models": [
            {
                "pattern": str(path),
                "quantity": "susceptibility_si",
                "kind": "scalar",
                "sensitivity_field": "sensitivity",
            }
        ],
    }

    def read(negatives):
        found = module.magnetic_members(
            spec, grid, ground, resolve=lambda p: p, floored=True, negatives=negatives
        )
        (member,) = found["members"]["scalar"]
        return member

    record_member, tested = read("value"), read("detection")
    assert record_member.detection is None and tested.detection is not None
    assert record_member.bound is not None and tested.bound is not None
    assert np.array_equal(record_member.bound.cells, tested.bound.cells)
    reads = tested.reads()
    assert reads.any()
    assert np.array_equal(np.sort(tested.detection.cells), np.flatnonzero(reads))
    # The method of record never tests a cell the member reads.
    assert not reads[asked[0]].any() and reads[asked[1]].any()


def test_a_floor_that_cannot_be_put_in_the_models_unit_is_recorded_missing_unless_applied(
    tmp_path,
):
    """An amplitude read in A/m from a block whose record holds its body levels but not the
    inducing field: not held to the floor, the block is read as before and its scope says the
    floor is missing and why; held to it, the block is refused, since no floor can be applied."""

    import pyvista as pv

    from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    grid = VoxelGrid(origin=(WEST, SOUTH, TOP - CORE_DEPTH), cell=CELL, shape=(16, 16, 8))
    ground = np.full((16, 16), TOP)
    path, record = _write_model(tmp_path / "inversion" / SCOPE, 1)
    model = pv.read(path)
    model.cell_data["magnetization_amplitude"] = model.cell_data["susceptibility_si"]
    model.save(path)
    (path.parent / f"{SCOPE}_Inversion_Metadata_v01.json").write_text(
        json.dumps({**record, "body_absolute_levels_si": [0.01, 0.02, 0.05]}), encoding="utf-8"
    )
    spec = {
        "doi_threshold": 0.2,
        "maximum_depth_m": 400.0,
        "sensitivity_percentile": PERCENTILE,
        "models": [
            {
                "pattern": str(path),
                "quantity": "magnetization_amplitude",
                "kind": "scalar",
                "sensitivity_field": "sensitivity",
            }
        ],
    }
    found = magnetic_members(spec, grid, ground, resolve=lambda p: p)
    (scope,) = found["scopes"]
    assert found["members"]["scalar"][0].supported.any()
    assert scope["floor"] is None and scope["physical_floor_applied"] is False
    assert "inducing field" in scope["floor_basis"]
    with pytest.raises(ValueError, match="inducing field"):
        magnetic_members(spec, grid, ground, resolve=lambda p: p, floored=True)
