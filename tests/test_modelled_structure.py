"""Structural evidence read off the geological models' modelled faults."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core.geology.structural_model import FAULT_DRAW_COLUMNS
from mining_pipeline.core.interpretation import modelled_structure as ms
from mining_pipeline.core.interpretation.target_model import SourceModel, _follow
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid

GROUND = 1_000.0
GRID = VoxelGrid(origin=(-400.0, -400.0, 600.0), cell=20.0, shape=(40, 40, 20))


def _terrain(e, n):
    return np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, GROUND)


def _fault(fault_id, field, start, end, dip, dip_direction, *, half=400.0, aspect=1.0):
    line = LineString([start, end])
    middle = line.interpolate(0.5, normalized=True)
    strike = math.degrees(math.atan2(end[0] - start[0], end[1] - start[1])) % 180.0
    return {
        "field": field, "scenario": field, "fault_id": fault_id, "kind": "assumed",
        "dip_deg": dip, "dip_direction_deg": dip_direction, "aspect_ratio": aspect,
        "strike_deg": strike, "length_m": line.length, "centre_easting": middle.x,
        "centre_northing": middle.y, "half_extent_m": half, "strike_radius_m": half,
        "dip_radius_m": half / aspect, "trace_wkt": line.wkt,
    }  # fmt: skip


def _crossing_faults(field="scenario_01_unit_index"):
    """An east-west fault dipping 60 south and a vertical north-south fault, crossing at 0, 0."""

    return pd.DataFrame(
        [
            _fault("F01", field, (-400.0, 0.0), (400.0, 0.0), 60.0, 180.0),
            _fault("F02", field, (0.0, -400.0), (0.0, 400.0), 90.0, 90.0),
        ],
        columns=list(FAULT_DRAW_COLUMNS),
    )


def _spec(**features):
    return {
        "features": features,
        "reach_m": [40.0],
        "minimum_half_width_m": 5.0,
        "position_sd_m": 5.0,
        "intrusive_classes": ["granite"],
        "basis": "test",
    }


def _geology(faults, classes=None):
    fields = [f for f in dict.fromkeys(faults["field"]) if f != "unit_index"]
    if classes is None:
        classes = np.ones((len(fields), GRID.count), dtype=np.int8)
    return {"faults": faults, "fields": fields, "classes": classes}


def _centres():
    return np.column_stack([a.ravel() for a in np.meshgrid(*GRID.centres(), indexing="ij")])


def test_fault_intersection_evidence_lands_at_the_intersection():
    built = ms.modelled_structure_source(
        _spec(fault_intersection={"reliability": 0.3, "basis": "test"}),
        _geology(_crossing_faults()),
        GRID,
        class_names=["cover", "volcanic", "granite"],
        terrain=_terrain,
        seed=0,
    )
    assert built.source is not None and built.source.follows == "geology"
    sites = built.table
    assert set(sites["feature"]) == {"fault_intersection"} and set(sites["faults"]) == {"F01 x F02"}
    # The faults meet along a line from the crossing at the ground down the vertical fault, at
    # the east-west fault's 60-degree dip southward: y = -depth / tan(60).
    depth = GROUND - sites["elevation_m"]
    assert np.allclose(sites["easting"], 0.0, atol=1e-6)
    assert np.allclose(sites["northing"], -depth / math.tan(math.radians(60.0)), atol=1e-6)
    layer = built.source.layer(0)
    assert isinstance(layer, BeliefLayer)
    target = layer.target
    centres = _centres()
    strongest = centres[np.argmax(target)]
    line_depth = GROUND - strongest[2]
    assert abs(strongest[0]) <= GRID.cell
    assert abs(strongest[1] + line_depth / math.tan(math.radians(60.0))) <= GRID.cell
    assert target.max() == pytest.approx(0.3, abs=0.03)
    assert (layer.against == 0).all()
    # Ground far from both faults commits nothing.
    far = np.hypot(centres[:, 0] - 300.0, centres[:, 1] - 300.0) < 50.0
    assert (target[far] == 0).all()


def test_parallel_faults_that_never_meet_give_no_site():
    faults = pd.DataFrame(
        [
            _fault("F01", "scenario_01_unit_index", (-400.0, 0.0), (400.0, 0.0), 80.0, 0.0),
            _fault("F02", "scenario_01_unit_index", (-400.0, 300.0), (400.0, 300.0), 80.0, 0.0),
        ],
        columns=list(FAULT_DRAW_COLUMNS),
    )
    built = ms.modelled_structure_source(
        _spec(fault_intersection={"reliability": 0.3}),
        _geology(faults),
        GRID,
        class_names=["cover", "volcanic", "granite"],
        terrain=_terrain,
        seed=0,
    )
    assert built.source is None and not len(built.table)


def test_a_fault_near_an_intrusion_is_evidence_only_there():
    faults = pd.DataFrame(
        [_fault("F01", "scenario_01_unit_index", (-400.0, 0.0), (400.0, 0.0), 90.0, 180.0)],
        columns=list(FAULT_DRAW_COLUMNS),
    )
    centres = _centres()
    classes = np.where(centres[:, 0] > 200.0, 2, 1).astype(np.int8)[None, :]
    built = ms.modelled_structure_source(
        _spec(fault_near_intrusion={"reliability": 0.2, "distance_m": 60.0}),
        _geology(faults, classes),
        GRID,
        class_names=["cover", "volcanic", "granite"],
        terrain=_terrain,
        seed=0,
    )
    sites = built.table
    assert len(sites) and set(sites["feature"]) == {"fault_near_intrusion"}
    # The granite's contact is the plane x = 200; the sites lie on the fault within 60 m of it.
    assert sites["easting"].between(140.0 - 20.0, 260.0 + 20.0).all()
    assert np.allclose(sites["northing"], 0.0, atol=1e-6)
    assert built.record["features"]["fault_near_intrusion"]["distance_m"] == 60.0


def test_each_model_reads_its_own_faults():
    first = _crossing_faults("scenario_01_unit_index")
    second = _crossing_faults("scenario_02_unit_index")
    second.loc[second["fault_id"] == "F01", "dip_direction_deg"] = 0.0
    built = ms.modelled_structure_source(
        _spec(fault_intersection={"reliability": 0.3}),
        _geology(pd.concat([first, second], ignore_index=True)),
        GRID,
        class_names=["cover", "volcanic", "granite"],
        terrain=_terrain,
        seed=0,
    )
    assert built.source is not None
    sites = built.table
    # The fault dipping south in one model and north in the other puts the line on either side.
    assert (sites.loc[sites["model"] == 0, "northing"] <= 0).all()
    assert (sites.loc[sites["model"] == 1, "northing"] >= 0).all()
    assert len(built.source.options) == 2


def test_the_modelled_structure_follows_the_geological_model_drawn():
    def layer():
        return BeliefLayer("x", "x", "volume", np.zeros(1), np.zeros(1))

    geology = SourceModel("geology", [layer] * 3, np.ones(3), ["a", "b", "c"])
    follower = SourceModel(
        "modelled_structure", [layer] * 6, np.ones(6), [str(n) for n in range(6)], follows="geology"
    )
    draws = {"geology": np.array([0, 1, 2, 2]), "modelled_structure": np.array([5, 0, 3, 1])}
    _follow([geology, follower], draws)
    # Blocks of three options (one reach each): the block its own draw chose, the geology's model.
    assert draws["modelled_structure"].tolist() == [3 + 0, 0 + 1, 3 + 2, 0 + 2]


def test_modelled_structure_needs_modelled_faults_and_known_features():
    with pytest.raises(ValueError, match="geology.faults"):
        ms.modelled_structure_source(
            _spec(fault_bend={"reliability": 0.1}),
            {"faults": None, "classes": np.zeros((1, GRID.count))},
            GRID,
            class_names=["cover"],
            terrain=_terrain,
            seed=0,
        )
    with pytest.raises(ValueError, match="must name some of"):
        ms.modelled_structure_source(
            _spec(fault_jog={"reliability": 0.1}),
            _geology(_crossing_faults()),
            GRID,
            class_names=["cover", "volcanic", "granite"],
            terrain=_terrain,
            seed=0,
        )


def test_a_saved_geology_stage_gives_back_its_faults(tmp_path):
    import json
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows.drill_targeting import load_geology

    folder = tmp_path / "02_geology"
    folder.mkdir()
    np.savez_compressed(
        folder / "Geology_Classes.npz", classes=np.zeros((1, 4)), weights=np.ones(1)
    )
    (folder / "Geology_Summary.json").write_text(json.dumps({}), encoding="utf-8")
    pd.DataFrame({"field": ["scenario_01_unit_index"]}).to_csv(
        folder / "Geology_Scenario_Weights.csv", index=False
    )
    ctx = SimpleNamespace(output=tmp_path)
    # A model built without faults has no fault table.
    assert load_geology(ctx)["faults"] is None  # ty: ignore[invalid-argument-type]
    _crossing_faults().to_csv(folder / "Geology_Faults.csv", index=False)
    loaded = load_geology(ctx)  # ty: ignore[invalid-argument-type]
    assert loaded["fields"] == ["scenario_01_unit_index"]
    assert list(loaded["faults"]["fault_id"]) == ["F01", "F02"]
