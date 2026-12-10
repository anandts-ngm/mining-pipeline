"""A magnetic model that marks its core is read inside it alone: no body, no percentile
population and no target lies in its padding. A model that marks none is read whole."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.interpretation import body_inventory, inventory_volumes, target_table

CELL = 25.0
SHAPE_XYZ = (32, 16, 8)
WEST, SOUTH, BASE = 600_000.0, 5_000_000.0, 300.0
TOP = BASE + SHAPE_XYZ[2] * CELL
#: The western half of the model is its core, the eastern half padding.
EDGE = WEST + SHAPE_XYZ[0] * CELL / 2
BLOCK = "MAG_B01"
SCOPE = f"block_{BLOCK}"
LEVEL_PERCENTILE = 90.0


def _values(centres: np.ndarray, padding_gain: float) -> np.ndarray:
    """A blob in the core and one in the padding, the padding's ``padding_gain`` times as
    strong, on a weak background."""

    middle = np.array([0.0, SOUTH + SHAPE_XYZ[1] * CELL / 2, BASE + SHAPE_XYZ[2] * CELL / 2])
    inner = np.exp(-(((centres - (middle + [EDGE - 200.0, 0.0, 0.0])) / 60.0) ** 2).sum(axis=1))
    outer = np.exp(-(((centres - (middle + [EDGE + 200.0, 0.0, 0.0])) / 60.0) ** 2).sum(axis=1))
    return 0.001 + 0.02 * inner + 0.02 * padding_gain * outer


def _run(root, *, mark_core: bool, padding_gain: float = 2.0):
    """A sealed scope's scalar model and record; returns the run folder, the model the body
    inventory reads and the cell centres."""

    import pyvista as pv

    folder = root / "inversion" / SCOPE
    folder.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=tuple(n + 1 for n in SHAPE_XYZ), spacing=(CELL,) * 3, origin=(WEST, SOUTH, BASE)
    ).cast_to_unstructured_grid()
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    grid.cell_data["susceptibility_si"] = _values(centres, padding_gain)
    grid.cell_data["depth_below_surface_m"] = TOP - centres[:, 2]
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["doi_index"] = np.full(len(centres), 0.1)
    if mark_core:
        grid.cell_data["in_core"] = (centres[:, 0] < EDGE).astype(float)
    path = folder / f"{SCOPE}_Scalar_Susceptibility_Model_v01.vtu"
    grid.save(path)
    record = {
        "mesh": {"depth_core_m": 400.0},
        "depth_of_investigation": {
            "status": "ESTIMATED",
            "threshold": 0.2,
            "basis": "reference_pair",
        },
        "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
        "scalar_assumption": "induced magnetization parallel to IGRF-14",
    }
    (folder / f"{SCOPE}_Inversion_Metadata_v01.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    (model,) = inventory_volumes.magnetic_models(SCOPE, {"scalar": path}, record)
    return root, model, centres


def _drawn(run, model):
    """The inventory's bodies and the interpreted-body table's targets of one run, each with
    the level it was cut at."""

    inventory = body_inventory.volume_inventory(model)
    targets, _masks, _lattices, facts = target_table._volume_targets_for(run, BLOCK)
    return inventory, targets, facts[f"{BLOCK}:SCALAR"]


def test_a_model_that_marks_its_core_is_read_inside_it_alone(tmp_path):
    run, model, centres = _run(tmp_path / "marked", mark_core=True)
    core = centres[:, 0] < EDGE
    inventory, targets, facts = _drawn(run, model)
    expected = float(np.percentile(_values(centres, 2.0)[core], LEVEL_PERCENTILE))

    # The level is the core's own 90th percentile; the stronger blob in the padding is not in
    # the population it is taken over.
    assert inventory.level == pytest.approx(expected)
    assert facts["level"] == pytest.approx(expected)
    assert facts["octree_cells_interpretable"] == int(core.sum())
    assert inventory.keep is not None and not inventory.keep[~core].any()
    # Every body and target lies in the core, and the two tables draw the same ones.
    assert inventory.bodies and targets
    for body in inventory.bodies:
        assert (body.points[:, 0] < EDGE).all()
    assert all(target.centroid_easting_m < EDGE for target in targets)
    assert [body.body_id for body in inventory.bodies] == [target.target_id for target in targets]

    # What the padding holds changes nothing that is drawn.
    other_run, other_model, _ = _run(tmp_path / "stronger", mark_core=True, padding_gain=50.0)
    other, other_targets, other_facts = _drawn(other_run, other_model)
    assert other.level == pytest.approx(inventory.level)
    assert other_facts["level"] == pytest.approx(facts["level"])
    assert [body.body_id for body in other.bodies] == [body.body_id for body in inventory.bodies]
    for body, same in zip(inventory.bodies, other.bodies, strict=True):
        np.testing.assert_array_equal(body.points, same.points)
    assert [target.centroid_easting_m for target in other_targets] == [
        target.centroid_easting_m for target in targets
    ]


def test_a_model_that_marks_no_core_is_read_whole(tmp_path):
    """A model written before its run marked the core holds no ``in_core``: every cell within
    the core depth is read, the padding's blob with the core's."""

    run, model, centres = _run(tmp_path, mark_core=False)
    assert model.in_core is None
    inventory, targets, facts = _drawn(run, model)
    expected = float(np.percentile(_values(centres, 2.0), LEVEL_PERCENTILE))
    assert inventory.level == pytest.approx(expected)
    assert facts["level"] == pytest.approx(expected)
    assert facts["octree_cells_interpretable"] == len(centres)
    assert any((body.points[:, 0] > EDGE).all() for body in inventory.bodies)
    assert any(target.centroid_easting_m > EDGE for target in targets)
