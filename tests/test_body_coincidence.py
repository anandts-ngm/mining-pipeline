"""Where a magnetic body and a chargeable body hold the same ground, and how many members of a
model's sensitivity ensemble draw each of its bodies, as the 3-D view draws them."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from tests.helpers.coincidence import CELL, SHAPE, inside, joint_ip_run, magnetic_run

EPSG = 32649
WEST, SOUTH = 683_000.0, 5_452_000.0
ORIGIN = (WEST + 200.0, SOUTH + 200.0, 600.0)
TOP = ORIGIN[2] + SHAPE[2] * CELL
MAGNETIC = ((4, 8), (4, 8), (6, 9))


def _bodies(tmp_path: Path, chargeable_block, shift: float = 0.0):
    """The magnetic run's bodies and the joint IP run's chargeable bodies, as the view reads
    them through the body inventory; the IP model's cells ``shift`` metres east of the magnetic
    model's."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.interpretation.body_coincidence import (
        PaintedModel,
        chargeable_bodies,
        inventory_bodies,
    )
    from mining_pipeline.core.interpretation.target_table import block_models
    from mining_pipeline.core.ip.contracts import chargeability_views

    run = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)
    ((scope, paths, record),) = block_models(run)
    (model,) = [
        item
        for item in inventory_volumes.magnetic_models(scope, paths, record)
        if item.tag == "SCALAR"
    ]
    painted = PaintedModel("mag: B01", model, inventory.volume_inventory(model, variants=False))
    shifted = (ORIGIN[0] + shift, ORIGIN[1], ORIGIN[2])
    ip = joint_ip_run(tmp_path / "ip", shifted, chargeable_block, epsg=EPSG)
    folder = ip / "inversion" / "IP_3D"
    record = json.loads((folder / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    (fit,) = inventory_volumes.ip_volume_models(
        folder / "IP_3D_Chargeability_Model_v01.vtu", record
    )
    (view,) = chargeability_views(record)
    charged = PaintedModel("ip: IP_3D", fit, inventory.volume_inventory(fit, variants=False))
    return inventory_bodies(painted), chargeable_bodies(charged, view["chargeable_threshold_mv_v"])


def test_a_magnetic_and_a_chargeable_body_coincide_in_the_cells_both_hold(tmp_path):
    """Two blocks of 100 cells overlapping by two columns share 40 cells: a coincidence of
    625,000 m3 holding two fifths of each body, its top 50 m below the ground, all of it
    inside both depths of investigation; the field it is contoured from is at or above 1 in
    exactly those cells."""

    from mining_pipeline.core.interpretation.body_coincidence import coincidences

    magnetic, chargeable = _bodies(tmp_path, ((7, 11), (4, 8), (6, 9)))
    # The magnetic model holds 0.06 SI in a fiftieth of its ground, so its 90th percentile is
    # its background and the body is cut at its floor of 0.01 SI, as the inventory cuts it.
    (body,) = magnetic
    assert body.body_id == "G01-SCALAR-01" and body.level == pytest.approx(0.01)
    assert body.cells == 100 and "floor" in body.level_basis
    (charged,) = chargeable
    assert charged.body_id == "IP3D-CT01" and charged.level == 10.0 and charged.cells == 100
    (found,) = coincidences(magnetic, chargeable)
    facts = found.facts(lambda e, n: np.full(np.shape(e), TOP))
    assert facts["cells"] == 40 and facts["pieces"] == 1
    assert facts["volume_m3"] == pytest.approx(40 * CELL**3)
    assert facts["magnetic_share"] == pytest.approx(0.4)
    assert facts["chargeable_share"] == pytest.approx(0.4)
    # The block's top cells reach 850 m (cells 6 to 9 above the 600 m base), 50 m below ground.
    assert facts["elevation_top_m"] == pytest.approx(850.0)
    assert facts["depth_to_top_m"] == pytest.approx(50.0)
    assert facts["inside_both_doi_share"] == pytest.approx(1.0)
    grid, origin, cell = found.field()
    assert cell == CELL and int(np.count_nonzero(grid >= 1.0)) == 40
    # The field's lower corner lies on the shared lattice, two cells beyond the coincidence.
    assert origin[0] == pytest.approx(ORIGIN[0] + 5 * CELL)


@pytest.mark.parametrize(("shift", "cells", "west"), [(10.0, 40, 5), (15.0, 20, 6)])
def test_bodies_of_offset_meshes_are_compared_on_the_magnetic_models_cells(
    tmp_path, shift, cells, west
):
    """Each model is painted on its own cells, so an IP mesh offset from the magnetic one keeps
    its offset. The overlap is counted on the magnetic cells, each holding the chargeability
    read at its centre: 10 m east, the IP block still holds the centres of the magnetic block's
    two eastern columns (40 cells); 15 m east, only of the last (20 cells). The field is drawn on
    the magnetic lattice, which is the magnetic model's own."""

    from mining_pipeline.core.interpretation.body_coincidence import coincidences

    magnetic, chargeable = _bodies(tmp_path, ((7, 11), (4, 8), (6, 9)), shift)
    (found,) = coincidences(magnetic, chargeable)
    facts = found.facts(lambda e, n: np.full(np.shape(e), TOP))
    assert facts["cells"] == cells and facts["inside_both_doi_share"] == pytest.approx(1.0)
    grid, origin, cell = found.field()
    assert int(np.count_nonzero(grid >= 1.0)) == cells
    assert origin[0] == pytest.approx(ORIGIN[0] + west * CELL)
    # The chargeable body keeps its own ground: its cells' centres are the IP model's.
    (charged,) = chargeable
    corner = charged.painted.anchor + charged.index.min(axis=0) * CELL
    assert corner[0] == pytest.approx(ORIGIN[0] + shift + 7 * CELL)


def test_bodies_apart_or_touching_by_a_speck_make_no_coincidence(tmp_path):
    from mining_pipeline.core.interpretation.body_coincidence import coincidences

    magnetic, chargeable = _bodies(tmp_path / "apart", ((11, 14), (4, 8), (6, 9)))
    assert len(magnetic) == len(chargeable) == 1
    assert coincidences(magnetic, chargeable) == []
    # One shared column of four cells is a speck, not a coincidence: fewer than 8 cells.
    magnetic, chargeable = _bodies(tmp_path / "speck", ((8, 12), (4, 4), (6, 9)))
    assert chargeable[0].cells == 20
    assert coincidences(magnetic, chargeable) == []


#: A second block every member but the base model and four of the members leaves out, and the
#: top layer of the body one member leaves out.
EXTRA = ((11, 13), (4, 8), (6, 9))
TOP_LAYER = ((4, 8), (4, 8), (9, 9))


def _members(index: np.ndarray, values: np.ndarray) -> list[np.ndarray]:
    """Nine members: each holds the base body but the last, which leaves out its top layer; the
    first four also hold a block the base model does not."""

    members = []
    for number in range(1, 10):
        member = values.copy()
        if number <= 4:
            member[inside(index, EXTRA)] = 0.06
        if number == 9:
            member[inside(index, TOP_LAYER)] = 0.001
        members.append(member)
    return members


def _certainty(tmp_path: Path):
    from mining_pipeline.products import licence_scene, scene_certainty, scene_solids

    run = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC, members=_members)
    shells = licence_scene.model_shells(
        run / "inversion" / "block_GROUND_B01",
        tmp_path / "shells",
        lambda e, n: np.full(np.shape(e), TOP),
        EPSG,
        levels_si=(0.01,),
    )
    (shell,) = [item for item in shells if item["level"] == pytest.approx(0.01)]
    candidates, without = scene_certainty.certainty_shells([shell])
    scene_solids.shell_cells([shell, *candidates], lambda e, n: np.full(np.shape(e), TOP))
    return (
        shell,
        {item["certainty"]: item for item in scene_certainty.finish_certainty(candidates)},
        without,
    )


def _centres(body: dict) -> np.ndarray:
    """The centres of the cells a body holds, as the page draws them."""

    from mining_pipeline.products.scene_compose import mask_cells

    held, _, origin, cell = mask_cells(body["cell_mask"])
    k, j, i = np.nonzero(held)
    return np.asarray(origin) + (np.column_stack((i, j, k)) + 0.5) * cell


def test_a_cell_every_member_holds_is_in_the_core_and_one_some_hold_in_the_widest_extent(tmp_path):
    """The certain core is the body less the layer one member leaves out; the widest extent adds
    the block four members hold; each holds model cells as the shell's own body does, on the
    same lattice, and the shell's agreement is counted on the model's cells."""

    shell, certain, without = _certainty(tmp_path)
    assert without == []
    assert set(certain) == {"core", "widest"}
    for item in certain.values():
        assert item["certainty_of"] == shell["node_id"]
        assert item["cell_mask"]["cell"] == shell["cell_mask"]["cell"]
        assert "quantity_field" not in item
    base = _centres(shell)
    core, widest = (_centres(certain[kind]) for kind in ("core", "widest"))
    # The core stops below the layer the ninth member leaves out (its cells centred at 837.5 m),
    # where the least value falls below the level; the shell holds that layer.
    assert core[:, 2].max() < 837.0 and base[:, 2].max() == pytest.approx(837.5)
    # The widest extent reaches the block only four members hold, beyond the shell's own body.
    extra = ORIGIN[0] + 11 * CELL
    assert widest[:, 0].max() > extra and base[:, 0].max() < extra and core[:, 0].max() < extra
    agreement = shell["member_agreement"]
    cell = CELL**3
    assert agreement["members"] == 9
    assert agreement["volume_m3"] == pytest.approx(100 * cell)
    assert agreement["core_volume_m3"] == pytest.approx(75 * cell)
    assert agreement["widest_volume_m3"] == pytest.approx((100 + 60) * cell)
    assert agreement["all_members_share"] == pytest.approx(0.75)
    assert agreement["mean_agreement"] == pytest.approx((75 + 25 * 8 / 9) / 100)
    assert certain["core"]["member_agreement"] == agreement


def test_a_model_without_its_ensemble_draws_no_certainty_and_says_so(tmp_path):
    from mining_pipeline.products import licence_scene, scene_certainty

    run = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)
    shells = licence_scene.model_shells(
        run / "inversion" / "block_GROUND_B01",
        tmp_path / "shells",
        lambda e, n: np.full(np.shape(e), TOP),
        EPSG,
    )
    candidates, without = scene_certainty.certainty_shells(shells)
    assert candidates == [] and without == ["block_GROUND_B01"]
    assert not any("member_agreement" in shell for shell in shells)


def _view(tmp_path: Path, chargeable_block, *, members=True) -> tuple[dict, Path]:
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_interpretation_scene import _spec

    spec = _spec(tmp_path)
    facts = execute(
        spec,
        tmp_path / "out",
        magnetics_runs=[
            magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC, members=_members if members else None)
        ],
        ip_volume_runs=[joint_ip_run(tmp_path / "ip", ORIGIN, chargeable_block, epsg=EPSG)],
    )
    return facts, tmp_path / "out"


def test_the_view_records_and_draws_the_coincidence_and_the_certainty(tmp_path):
    """The view draws the coincidence as a sky-blue body of its own with its facts, and each
    magnetic shell's certain core and widest extent hidden beside it, and records both."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_certainty import CERTAINTY_NOTE
    from mining_pipeline.products.scene_coincidence import COINCIDENCE_METHOD, COINCIDENCE_NOTE

    facts, out = _view(tmp_path, ((7, 11), (4, 8), (6, 9)))
    assert facts["layers"]["coincidence_volumes"] == 1
    ((compared),) = facts["coincidence"]["compared"]
    assert compared["magnetic_bodies"] == compared["chargeable_bodies"] == 1
    assert compared["coincidences"] == 1 and compared["chargeable_threshold_mv_v"] == 10.0
    (volume,) = facts["coincidence"]["volumes"]
    assert volume["volume_m3"] == pytest.approx(40 * CELL**3) and volume["drawn"] is True
    assert volume["magnetic_body"]["id"] == "G01-SCALAR-01"
    assert volume["chargeable_body"]["id"] == "IP3D-CT01"
    assert volume["chargeable_body"]["heading"]["scope_method"] == "3-D IP"
    # Below the view's terrain, which rises from 900 m, the top lies at least 50 m down.
    assert volume["depth_to_top_m"] >= 50.0
    scene = read_scene_payload(out / facts["html"])
    (body,) = [item for item in scene["bodies"] if item["quantity"] == "coincidence"]
    # Listed apart from both the magnetic and the IP models it comes from.
    assert body["category"] == "coincidence"
    assert {
        item["category"] for item in scene["bodies"] if item["quantity"] == "chargeability"
    } == {"ip"}
    assert body["colour"] == pytest.approx(color_ramps.hex_to_rgb(color_ramps.COINCIDENCE_COLOUR))
    assert body["visible_default"] is True and "leading" not in body
    assert (
        body["scope_method"] == COINCIDENCE_METHOD and body["name"] == "G01-SCALAR-01 × IP3D-CT01"
    )
    assert body["coincidence"]["magnetic_share"] == pytest.approx(0.4)
    assert body["cell_mask"]["encoding"] == "deflate_bits"
    # Each magnetic shell's certain core and widest extent are drawn beside it, hidden.
    shells = {item["node_id"]: item for item in scene["bodies"]}
    certain = [item for item in scene["bodies"] if item.get("certainty")]
    # Every shell opens hidden, its certain core and widest extent too, and the coincidence
    # shown (the owner's decision of 14 December 2026).
    others = [item for item in scene["bodies"] if not item.get("certainty")]
    assert {"susceptibility", "chargeability", "coincidence"} <= {
        item["quantity"] for item in others
    }
    assert len({item["level"] for item in others if item["quantity"] == "susceptibility"}) > 1
    assert [item["visible_default"] for item in others] == [
        item["quantity"] == "coincidence" for item in others
    ]
    assert not any(item["visible_default"] for item in certain)
    assert facts["layers"]["certainty_shells"] == len(certain) == 4
    for item in certain:
        base = shells[item["certainty_of"]]
        assert base["quantity"] == "susceptibility" and "member_agreement" in base
        assert base["category"] == item["category"] == "magnetics"
        # Each extent is drawn in its shell's own colour, in its place (no paler widest extent).
        assert item["colour"] == base["colour"]
    assert {item["shell"] for item in facts["certainty"]["agreement"]} == {
        item["certainty_of"] for item in certain
    }
    assert facts["certainty"]["without_ensemble"] == ["ip: IP_3D"]
    notes = scene["scene_notes"]
    assert COINCIDENCE_NOTE in notes and CERTAINTY_NOTE in notes
    assert any(note.startswith("These inversions carry no complete") for note in notes)
    # The coincidence and the certainty shells are in the OMF file, each described as such.
    from tests.test_scene_omf import _read

    described = {
        element.name: element.description for element in _read(out / facts["omf"]).elements
    }
    assert "G01-SCALAR-01 × IP3D-CT01" in described
    assert "both hold" in described["G01-SCALAR-01 × IP3D-CT01"]
    cores = [name for name in described if name.endswith("(certain core)")]
    assert len(cores) == 2 and all("every member" in described[name] for name in cores)


def test_a_view_whose_bodies_lie_apart_draws_no_coincidence_and_says_how_far(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    facts, out = _view(tmp_path, ((11, 14), (4, 8), (6, 9)), members=False)
    assert facts["layers"]["coincidence_volumes"] == 0
    assert facts["layers"]["certainty_shells"] == 0
    assert facts["coincidence"]["volumes"] == []
    (compared,) = facts["coincidence"]["compared"]
    # The bodies' nearest cells are columns 8 and 11: two cells of 25 m apart.
    assert compared["nearest_gap_m"] == pytest.approx(50.0)
    scene = read_scene_payload(out / facts["html"])
    assert (
        "mag: block_GROUND_B01 and ip: IP_3D: no magnetic body shares a cell with a chargeable body; the nearest lie 50 m apart."
        in scene["scene_notes"]
    )


def test_the_coincidence_colour_stands_apart_from_both_bodies_and_every_hole_and_trench():
    """Sky blue lies far (CIEDE2000) from every colour the shells it joins can take: a magnetic
    shell at any level from 0.001 SI up (orange to crimson) and a chargeability shell at any
    level on its scale; 20 or more from every conductor and resistor and from the chargeable
    classes; and far from the drilled holes of both campaigns, the proposed holes' colour and
    every trench colour."""

    from skimage.color import deltaE_ciede2000, rgb2lab

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_compose import shell_colour

    def distance(colour) -> float:
        lab = [
            rgb2lab(np.asarray(item, float).reshape(1, 1, 3)).reshape(3) for item in (sky, colour)
        ]
        return float(deltaE_ciede2000(*lab))

    sky = color_ramps.hex_to_rgb(color_ramps.COINCIDENCE_COLOUR)
    for quantity, low, high, least in (
        ("susceptibility", 1e-3, 1e-1, 45),
        ("mvi_amplitude", 1e-3, 1e-1, 45),
        ("chargeability", 1.0, 100.0, 30),
        ("resistivity", 1.0, 1e5, 20),
        ("conductivity", 1e-2, 1e3, 20),
    ):
        nearest = min(
            distance(shell_colour(quantity, level)) for level in np.geomspace(low, high, 97)
        )
        assert nearest > least, (quantity, nearest)
    for quantity in color_ramps.SHELL_CLASS_POSITIONS:
        assert distance(shell_colour(quantity)) > 40, quantity
    others = [
        color_ramps.DRILL_TRACE_COLOUR,
        color_ramps.HISTORICAL_HOLE_COLOUR,
        color_ramps.PROPOSED_HOLE_COLOUR,
        color_ramps.PROPOSED_TRENCH_COLOUR,
        color_ramps.TRENCH_COLOUR,
    ]
    for colour in others:
        assert distance(color_ramps.hex_to_rgb(colour)) > 25, colour


def test_bodies_that_touch_without_sharing_a_cell_are_said_to_touch(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    facts, out = _view(tmp_path, ((9, 12), (4, 8), (6, 9)), members=False)
    (compared,) = facts["coincidence"]["compared"]
    assert compared["coincidences"] == 0 and compared["nearest_gap_m"] == 0.0
    notes = read_scene_payload(out / facts["html"])["scene_notes"]
    assert (
        "mag: block_GROUND_B01 and ip: IP_3D: no magnetic body shares a cell with a chargeable "
        "body, though the nearest touch." in notes
    )


def test_a_joint_model_without_depths_below_ground_is_said_so_and_left_out(tmp_path):
    """A joint 3-D IP model whose cells carry no depth below the ground gives the view no
    chargeable body: the note says so and the run is passed over, not compared."""

    import pyvista as pv

    from mining_pipeline.products.scene_coincidence import _chargeable

    run = joint_ip_run(tmp_path / "ip", ORIGIN, MAGNETIC, epsg=EPSG)
    path = run / "inversion" / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu"
    model = pv.read(path)
    del model.cell_data["depth_below_surface_m"]
    model.save(str(path))
    notes: list[str] = []
    assert _chargeable([("ip-r1", run)], notes) == []
    assert notes == ["ip-r1: its model holds no chargeability with depths below ground."]


def test_every_sentence_the_view_writes_of_coincidence_and_certainty_has_its_mongolian(tmp_path):
    """The notes, headings and bases the pipeline writes for the coincidence volumes and the
    certainty are in the viewer's dictionary, the names they hold kept as recorded."""

    from mining_pipeline.products.scene_certainty import CERTAINTY_NOTE
    from mining_pipeline.products.scene_coincidence import COINCIDENCE_METHOD, COINCIDENCE_NOTE
    from tests.helpers.browser import require_node, run_node, viewer_scripts

    node = require_node("the coincidence and certainty sentences in Mongolian")
    sentences = [
        COINCIDENCE_NOTE,
        CERTAINTY_NOTE,
        COINCIDENCE_METHOD,
        "No magnetic model of the view covers the ground of a joint 3-D IP model, so no "
        "coincidence is drawn.",
        "m-r1: block_GROUND_B01 and ip-r1: IP_3D: no coincidence, since ip-r1: IP_3D draws no "
        "body at its level.",
        "m-r1: block_GROUND_B01 and ip-r1: IP_3D: no magnetic body shares a cell with a "
        "chargeable body, though the nearest touch.",
        "m-r1: block_GROUND_B01 and ip-r1: IP_3D: no magnetic body shares a cell with a "
        "chargeable body; the nearest lie 50 m apart.",
        "These inversions carry no complete sensitivity ensemble, so how certain their bodies "
        "are is not drawn: ip-r1: IP_3D, ip-r1: IP_3D_Conductors.",
        "the chargeable threshold the run recorded for the fit",
        *(
            "the 90th percentile of the interpretable model, or its floor where higher "
            f"(set by the {basis})"
            for basis in ("percentile", "floor")
        ),
    ]
    checks = f"""
const assert=require('node:assert/strict');SceneI18n.set('mn');
const DATA=['m-r1: block_GROUND_B01','ip-r1: IP_3D_Conductors','ip-r1: IP_3D','SI'];
for(const sentence of {json.dumps(sentences)}){{const said=SceneI18n.t(sentence);
 assert.notEqual(said,sentence,sentence);
 const rest=DATA.reduce((text,name)=>text.split(name).join(' '),said);
 assert.ok(!/[A-Za-z]{{4,}}/.test(rest),said);}}
"""
    run_node(
        node,
        tmp_path,
        viewer_scripts() + checks,
    )


def test_each_magnetic_body_records_how_far_the_other_representation_holds_it(tmp_path):
    """MAG-03: a scalar block of 100 cells and an MVI block of 100 cells on the same mesh,
    overlapping by two columns (40 cells), with a fifth of the scalar block outside the MVI's
    depth of investigation and a second MVI block far from any scalar body. Each body records
    the share of its cells the other model's bodies hold, the share where the other reaches its
    own level and the share the other does not interpret; unread ground is kept apart from
    ground the other reads below its level."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.interpretation.body_coincidence import (
        REPRESENTATION_OVERLAP,
        representation_overlap,
    )
    from mining_pipeline.core.interpretation.target_table import block_models

    run = magnetic_run(
        tmp_path / "mag",
        ORIGIN,
        MAGNETIC,
        mvi=([((7, 11), (4, 8), (6, 9)), ((12, 14), (12, 14), (2, 4))], ((0, 4), (0, 15), (0, 11))),
    )
    ((scope, paths, record),) = block_models(run)
    models = inventory_volumes.magnetic_models(scope, paths, record)
    assert [model.tag for model in models] == ["SCALAR", "MVI"]
    drawn = [(model, inventory.volume_inventory(model, variants=False)) for model in models]
    found = representation_overlap(drawn)
    (scalar,) = drawn[0][1].bodies
    first, second = drawn[1][1].bodies
    assert (scalar.record["cell_count"], first.record["cell_count"]) == (100, 100)
    assert second.record["cell_count"] == 27
    assert found[scalar.body_id] == {
        "other_model": f"{scope}:MVI",
        "cells": 100,
        "share_in_other_bodies": pytest.approx(0.4),
        "other_bodies": [first.body_id],
        "other_level": pytest.approx(0.01),
        "share_above_other_level": pytest.approx(0.4),
        # The scalar block's westmost column of cells, x = 4, is outside the MVI's DOI.
        "share_outside_other_support": pytest.approx(0.2),
    }
    assert found[first.body_id]["share_in_other_bodies"] == pytest.approx(0.4)
    assert found[first.body_id]["other_bodies"] == [scalar.body_id]
    assert found[first.body_id]["share_outside_other_support"] == 0.0
    # Read by the scalar model below its level: held by no body, and not unobserved.
    assert found[second.body_id]["other_bodies"] == []
    assert found[second.body_id]["share_in_other_bodies"] == 0.0
    assert found[second.body_id]["share_above_other_level"] == 0.0
    assert found[second.body_id]["share_outside_other_support"] == 0.0
    assert "not independent corroboration" in REPRESENTATION_OVERLAP
    # A scope with one model has no other representation, and no body gains a record.
    assert representation_overlap(drawn[:1]) == {}


def test_the_inventory_row_carries_the_other_representation_and_changes_nothing_else(tmp_path):
    """The overlap is reporting only: the body inventory's row gains its columns, every other
    column stays as it was, and a body without the record has them empty."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.interpretation.body_coincidence import representation_overlap
    from mining_pipeline.core.interpretation.target_table import block_models
    from mining_pipeline.products.body_inventory import inventory_row

    run = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC, mvi=([((7, 11), (4, 8), (6, 9))], None))
    ((scope, paths, record),) = block_models(run)
    drawn = [
        (model, inventory.volume_inventory(model, variants=False))
        for model in inventory_volumes.magnetic_models(scope, paths, record)
    ]
    found = representation_overlap(drawn)
    (body,) = drawn[0][1].bodies
    item = {"body": body, "relation": {}, "rock_classes": {}, "hypotheses": {"probabilities": {}}}
    plain = inventory_row(item, ())
    row = inventory_row({**item, "representation": found[body.body_id]}, ())
    assert row.keys() == plain.keys()
    assert {key: value for key, value in row.items() if not key.startswith("representation_")} == {
        key: value for key, value in plain.items() if not key.startswith("representation_")
    }
    assert row["representation_other"] == f"{scope}:MVI"
    assert row["representation_body_share"] == pytest.approx(0.4)
    assert row["representation_bodies"] == "G01-MVI-01"
    assert row["representation_level_share"] == pytest.approx(0.4)
    assert row["representation_unread_share"] == 0.0
    assert plain["representation_other"] is None and plain["representation_bodies"] == ""
