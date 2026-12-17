"""A licence's deposit hypotheses in its 3-D view: the bodies a deposit-hypotheses run ranked,
drawn from the view's own models, every one shown when the page opens, in the colour of the
quantity it was found in, its leading deposit model's colour on its label, and glowing as strongly
as its evidence. A deposit-maps run's rasters are not drawn: the view lays no image on its ground
(the owner's decision of 9 December 2026)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from tests.helpers import deposit_runs
from tests.helpers.coincidence import CELL, joint_ip_run, magnetic_run

EPSG = 32649
WEST, SOUTH = 683_000.0, 5_452_000.0
ORIGIN = (WEST + 200.0, SOUTH + 200.0, 600.0)
MAGNETIC = ((4, 8), (4, 8), (6, 9))
#: Nearly a quarter of the joint model's core, its values rising eastwards, so the model's 90th
#: percentile falls inside it and the inventory's chargeable body is its eastern four columns.
CHARGEABLE = ((9, 15), (2, 13), (3, 9))
LICENCE = box(WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)
PRIORS = {"porphyry_cu_mo": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}
#: The chargeable body's evidence favours the porphyry over barren ground, the magnetic body's
#: barren ground. Inside the intrusion is the felsic host read again (the catalogue scores the
#: band given the host), so the porphyry's lead rests on the host, the conductive split and the
#: magnetic low beside a magnetic high.
LEVELS = {
    "G01-SCALAR-01": {
        "magnetic": ["direct"],
        "host_rock": ["clastic"],
        "intrusion_proximity": ["remote"],
    },
    "IP3D-01": {
        "ip": ["chargeable_conductive"],
        "magnetic": ["halo"],
        "host_rock": ["felsic_intrusive"],
        "intrusion_proximity": ["inside"],
    },
}


def _hypotheses(tmp_path: Path, magnetic: Path, chargeable: Path) -> Path:
    licence = deposit_runs.licence(tmp_path, PRIORS)
    return deposit_runs.body_hypotheses_run(
        tmp_path / "hypotheses",
        licence,
        magnetic_runs=[magnetic],
        ip_volume_runs=[chargeable],
        areas=[("Block", LICENCE)],
        levels=LEVELS,
    )


def _spec(tmp_path: Path) -> Path:
    """The test licence's view."""

    from tests.test_interpretation_scene import _spec as licence_spec

    return licence_spec(tmp_path)


def _view(tmp_path: Path, **runs) -> tuple[dict, Path]:
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    magnetic = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)
    chargeable = joint_ip_run(tmp_path / "ip", ORIGIN, CHARGEABLE, epsg=EPSG, graded=True)
    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        magnetics_runs=[magnetic],
        ip_volume_runs=[chargeable],
        deposit_hypotheses_run=_hypotheses(tmp_path, magnetic, chargeable),
        **runs,
    )
    return facts, tmp_path / "out"


def deposit_of(body: dict) -> dict:
    return body["deposit"]


def test_the_view_draws_every_ranked_body_shown_in_its_quantitys_colour(tmp_path):
    """Each body the run ranked is drawn from the view's own model, with its rank in its area, the
    run's ranking of the deposit models and its source, and every one opens shown, in the colour
    of the quantity it was found in (the owner's choice of 7 December 2026): the chargeable body
    yellow with positive evidence (a support ratio of 4.2), its leading model the porphyry, the
    magnetic body, which the run ranks barren ground first for, red,
    its leading model the skarn, each model's colour recorded for the body's label; the view
    records the opening and glow rules, the ranks, each body's bands and fill, the bodies barren
    ground leads and what it drew; each body is drawn as its own cells. Every shell of both
    bodies' inversions opens hidden, and the piece of the shell each body was cut from names it,
    while the shells of the same models at other levels, which hold its cells too, name none
    (the owner's decision of 14 December 2026)."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_compose import mask_cells
    from mining_pipeline.products.scene_deposits import (
        DEPOSIT_METHOD,
        DEPOSIT_NOTE,
        GLOW_RULE,
        OPENING_RULE,
        SHELL_RULE,
    )
    from tests.test_scene_omf import _read

    facts, out = _view(tmp_path)
    record = facts["deposit_hypotheses"]
    assert facts["runs"]["deposit_hypotheses"] == record["run"] == "hypotheses"
    assert record["rule"] == OPENING_RULE and record["bodies"] == 2
    assert record["glow_rule"] == GLOW_RULE and "opening_bayes_factor" not in record
    assert sorted(record["drawn"]) == sorted(record["shown"]) == ["ip IP3D-01", "mag G01-SCALAR-01"]
    assert record["not_drawn"] == {}
    assert record["evidence"] == {"ip IP3D-01": "positive", "mag G01-SCALAR-01": "barren"}
    # The glow is the leading model's factor alone; the barren-first body is recorded as such.
    assert record["glow"]["ip IP3D-01"] == "positive"
    assert record["barren_first"] == ["mag G01-SCALAR-01"]
    assert "faint" not in record and "faint_alpha" not in record
    ranks = {item["target"]: item for item in record["ranks"]}
    assert ranks["ip IP3D-01"] == {"target": "ip IP3D-01", "area": "Block", "rank": 1, "ranked": 2}
    assert ranks["mag G01-SCALAR-01"]["rank"] == 2
    assert facts["layers"]["deposit_bodies"] == facts["layers"]["deposit_bodies_shown"] == 2

    scene = read_scene_payload(out / facts["html"])
    bodies = {body["deposit"]["target"]: body for body in scene["bodies"] if "deposit" in body}
    chargeable, magnetic = bodies["ip IP3D-01"], bodies["mag G01-SCALAR-01"]
    # Each is filled in its quantity's colour, whatever deposit model leads it, barren ground
    # first or not; its leading deposit model's colour is recorded for its label's dot.
    fills = color_ramps.BODY_FILL_COLOURS
    assert chargeable["colour"] == pytest.approx(color_ramps.hex_to_rgb(fills["chargeability"]))
    assert magnetic["colour"] == pytest.approx(color_ramps.hex_to_rgb(fills["magnetic"]))
    assert (deposit_of(chargeable)["fill"], deposit_of(magnetic)["fill"]) == (
        "chargeability",
        "magnetic",
    )
    models = color_ramps.DEPOSIT_MODEL_COLOURS
    assert deposit_of(chargeable)["model_colour"] == models["porphyry_cu_mo"]
    assert deposit_of(magnetic)["model_colour"] == models["cu_au_skarn"]
    assert record["fill"] == {"ip IP3D-01": "chargeability", "mag G01-SCALAR-01": "magnetic"}
    assert (
        magnetic["deposit"]["barren_first"] is True and not deposit_of(chargeable)["barren_first"]
    )
    assert "faint_alpha" not in magnetic["deposit"] and "faint_alpha" not in chargeable["deposit"]
    for body in bodies.values():
        assert body["visible_default"] is True
        assert body["scope_area"] == "Block" and body["scope_method"] == DEPOSIT_METHOD
        assert body["run_id"] == "hypotheses" and body["decision_use"] == "eligible"
        assert "surface_smoothing" not in body and "vertices" not in body
        # Drawn as its own cells, every one of them, of the model's cell.
        held, _, _, cell = mask_cells(body["cell_mask"])
        assert int(held.sum()) == body["deposit"]["cells"] and cell == CELL
    deposit = chargeable["deposit"]
    assert deposit["evidence"] == "positive" and magnetic["deposit"]["evidence"] == "barren"
    assert (deposit["rank"], deposit["ranked"], deposit["method"]) == (1, 2, "electrical")
    assert deposit["model"] == "ip: IP_3D:IP3D" and deposit["body"] == "IP3D-01"
    # A chargeable body is called by its id, a magnetic body by its number in its model and the
    # model's scope in words (``target_table.magnetic_body_words``).
    assert deposit["name"] == "IP3D-01"
    assert magnetic["deposit"]["body"] == "G01-SCALAR-01"
    assert magnetic["deposit"]["name"] == "magnetic body 01 of the B01 ground survey"
    assert deposit["cells"] == 4 * 12 * 7 and deposit["volume_m3"] == pytest.approx(336 * CELL**3)
    # Four columns east by twelve north and seven cells deep: its size as the package gives it.
    assert (deposit["plan_length_m"], deposit["plan_width_m"]) == pytest.approx((300.0, 100.0))
    assert deposit["long_axis_bearing_deg"] == pytest.approx(0.0)
    assert deposit["vertical_extent_m"] == deposit["mean_vertical_thickness_m"] == 7 * CELL
    assert deposit["leading"]["model"] == deposit["top"]["model"] == "porphyry_cu_mo"
    assert deposit["leading"]["factor_text"] == "5.4"
    assert deposit["leading"]["relative_weight"] == pytest.approx(0.6796, abs=1e-4)
    assert deposit["barren_weight"] == pytest.approx(0.2524, abs=1e-4)
    assert [item["model"] for item in deposit["models"]] == [
        "porphyry_cu_mo", "barren_lithology", "cu_au_skarn"
    ]  # fmt: skip
    # The magnetic body: barren ground first, its leading deposit model the skarn.
    assert magnetic["deposit"]["top"]["barren"] is True
    assert magnetic["deposit"]["leading"]["model"] == "cu_au_skarn"
    assert DEPOSIT_NOTE in scene["scene_notes"]
    # A body is a piece of a shell of its inversion: the body opens shown and the shell hidden,
    # and the piece of the shell at the body's own level names it.
    assert record["shell_rule"] == SHELL_RULE
    assert record["inversions"] == {
        "ip IP3D-01": "ip: IP_3D", "mag G01-SCALAR-01": "mag: block_GROUND_B01"
    }  # fmt: skip
    shells = [
        body
        for body in scene["bodies"]
        if "deposit" not in body and not body.get("certainty") and body["quantity"] != "coincidence"
    ]
    assert {shell["scope"].partition(":")[0] for shell in shells} == {"ip", "mag"}
    assert not any(shell["visible_default"] for shell in shells)
    named = {
        (shell["quantity"], shell["level"]): shell["solid_pieces"].get("deposits")
        for shell in shells
    }
    assert named == {
        ("susceptibility", 0.01): [[magnetic["node_id"]]],
        ("susceptibility", 0.05): None,
        ("chargeability", 260.0): [[chargeable["node_id"]]],
        ("chargeability", 300.0): None,
        ("chargeability", 10.0): None,
    }
    by_level = {(shell["quantity"], shell["level"]): shell["node_id"] for shell in shells}
    assert record["held_by"] == {
        "ip IP3D-01": [{"shell": by_level["chargeability", 260.0], "piece": 1}],
        "mag G01-SCALAR-01": [{"shell": by_level["susceptibility", 0.01], "piece": 1}],
    }
    described = {
        element.name: element.description for element in _read(out / facts["omf"]).elements
    }
    assert any("ranked 1 of 2 in Block" in text for text in described.values())


#: A shell's cells for the piece tests: three groups joined face to face, of 12, 4 and 2 cells,
#: on 10 m cells from (1000, 2000, 300), apart from one another.
PIECE_CELL = 10.0
PIECE_ORIGIN = np.array([1000.0, 2000.0, 300.0])


def _pieces_shell(scope="mag-r1: block_GROUND_A", quantity="susceptibility", level=0.01, **extra):
    """A shell of three pieces, as the view writes one: its cells and its pieces' cell counts."""

    from mining_pipeline.products.scene_compose import cell_mask
    from mining_pipeline.products.scene_solids import cell_pieces

    held = np.zeros((3, 4, 12), dtype=bool)  # (z, y, x)
    held[0:3, 0:2, 0:2] = True  # 12 cells
    held[0, 0:2, 5:7] = True  # 4 cells
    held[2, 3, 10:12] = True  # 2 cells
    return {
        "node_id": f"body:{scope}:{level}",
        "scope": scope,
        "quantity": quantity,
        "level": level,
        "cell_mask": cell_mask(held, PIECE_ORIGIN, PIECE_CELL),
        "solid_pieces": {"cells": [len(piece) for piece in cell_pieces(held)]},
        **extra,
    }


def _centres(cells) -> np.ndarray:
    """The centres of the shell lattice's cells at (x, y, z) indices ``cells``."""

    return PIECE_ORIGIN + (np.asarray(cells, dtype=float) + 0.5) * PIECE_CELL


def test_each_piece_of_a_shell_names_the_bodies_its_cells_hold():
    """The piece of a shell that holds a body's cells names the body (the owner's decision of 14
    December 2026), read on the cells: a shell of three pieces and one body in its second names
    the body there and nothing in the other two; a body lying across two pieces is named by
    both, and two bodies in one piece by that piece."""

    from mining_pipeline.products.scene_deposits import FoundBody, held_bodies

    shell = _pieces_shell()
    assert shell["solid_pieces"]["cells"] == [12, 4, 2]
    body = FoundBody(
        "deposit:h:mag G01", "mag-r1: block_GROUND_A", "susceptibility", 0.01,
        _centres([(5, 0, 0), (6, 1, 0)]),
    )  # fmt: skip
    holding = held_bodies([shell], [body])
    assert shell["solid_pieces"]["deposits"] == [[], ["deposit:h:mag G01"], []]
    assert holding == {"deposit:h:mag G01": [(shell["node_id"], 1)]}

    shell = _pieces_shell()
    across = FoundBody(
        "deposit:h:mag G02", "mag-r1: block_GROUND_A", "susceptibility", 0.01,
        _centres([(0, 0, 0), (10, 3, 2)]),
    )  # fmt: skip
    beside = FoundBody(
        "deposit:h:mag G03", "mag-r1: block_GROUND_A", "susceptibility", 0.01,
        _centres([(1, 1, 2)]),
    )  # fmt: skip
    held_bodies([shell], [across, beside])
    assert shell["solid_pieces"]["deposits"] == [
        ["deposit:h:mag G02", "deposit:h:mag G03"],
        [],
        ["deposit:h:mag G02"],
    ]


def test_a_shell_names_only_the_bodies_of_its_own_run_quantity_and_level():
    """A body is named only by the shell it was cut from: its own run and model, quantity and
    level. On the very same cells, a body of another run, of another quantity, or of the same
    model at another level (a 90th-percentile shell a hair above the chargeable threshold among
    them) is named by none; nor does a shell's certain core or widest extent name its shell's
    bodies. A shell no body was found in records no bodies at all, and one whose cells no longer
    make the pieces it records is refused rather than named wrongly."""

    from mining_pipeline.products.scene_deposits import FoundBody, held_bodies

    cells = _centres([(0, 0, 0), (5, 0, 0)])
    own = "mag-r1: block_GROUND_A"
    strangers = [
        FoundBody("other run", "mag-r2: block_GROUND_A", "susceptibility", 0.01, cells),
        FoundBody("other quantity", own, "mvi_amplitude", 0.01, cells),
        FoundBody("other level", own, "susceptibility", 0.01 * (1 + 6e-5), cells),
    ]
    shell = _pieces_shell()
    core = _pieces_shell(certainty="core", certainty_of=shell["node_id"])
    assert held_bodies([shell, core], strangers) == {}
    assert "deposits" not in shell["solid_pieces"] and "deposits" not in core["solid_pieces"]

    # The same level written once and read again is the same level.
    same = FoundBody("same level", own, "susceptibility", 0.01 * (1 + 1e-9), cells)
    held_bodies([shell, core], [same])
    assert shell["solid_pieces"]["deposits"] == [["same level"], ["same level"], []]
    assert "deposits" not in core["solid_pieces"]

    stale = _pieces_shell()
    stale["solid_pieces"]["cells"] = [10, 6, 2]
    with pytest.raises(ValueError, match="pieces"):
        held_bodies([stale], [same])


def test_a_body_its_run_ranks_in_no_area_is_listed_under_the_area_whose_survey_made_it(tmp_path):
    """A body the run ranks outside every area (its footprint shares no ground with any) is
    listed under the area heading the inversion it was found in, Block, which heads both
    surveys' shells, not licence-wide; its details still say it is ranked outside the detail
    areas (the consistency audit of 7 December 2026, F03)."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    magnetic = magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)
    chargeable = joint_ip_run(tmp_path / "ip", ORIGIN, CHARGEABLE, epsg=EPSG, graded=True)
    far = box(WEST + 5000, SOUTH + 5000, WEST + 5500, SOUTH + 5500)
    hypotheses = deposit_runs.body_hypotheses_run(
        tmp_path / "hypotheses",
        deposit_runs.licence(tmp_path, PRIORS),
        magnetic_runs=[magnetic],
        ip_volume_runs=[chargeable],
        areas=[("Far", far)],
        levels=LEVELS,
    )
    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        magnetics_runs=[magnetic],
        ip_volume_runs=[chargeable],
        deposit_hypotheses_run=hypotheses,
    )
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    bodies = [body for body in scene["bodies"] if "deposit" in body]
    assert len(bodies) == 2
    assert {(body["deposit"]["area"], body["scope_area"]) for body in bodies} == {(None, "Block")}


def test_a_body_the_view_cannot_find_as_the_run_scored_it_is_not_drawn_and_said_so(tmp_path):
    """A body whose model the view is not given, and one its model now draws elsewhere, are not
    drawn; the facts give each one's reason and a note behind About names them."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.scene_deposits import MOVED, NOT_HELD

    scored = tmp_path / "scored"
    hypotheses = _hypotheses(
        scored,
        magnetic_run(scored / "mag", ORIGIN, MAGNETIC),
        joint_ip_run(scored / "ip", ORIGIN, CHARGEABLE, epsg=EPSG, graded=True),
    )
    # The view's magnetic run of the same id holds its body two cells further east.
    moved = ((6, 10), (4, 8), (6, 9))
    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        magnetics_runs=[magnetic_run(tmp_path / "mag", ORIGIN, moved)],
        deposit_hypotheses_run=hypotheses,
    )
    record = facts["deposit_hypotheses"]
    assert record["drawn"] == [] and record["shown"] == []
    assert record["not_drawn"] == {"mag G01-SCALAR-01": MOVED, "ip IP3D-01": NOT_HELD}
    notes = read_scene_payload(tmp_path / "out" / facts["html"])["scene_notes"]
    assert (
        "Deposit-hypothesis bodies not drawn, since no run of the view holds their model: "
        "ip IP3D-01." in notes
    )
    assert any(
        note.endswith("other ground than the run scored: mag G01-SCALAR-01.") for note in notes
    )


@pytest.mark.parametrize("defect", [KeyError("depth_below_surface_m"), ValueError("mesh")])
def test_a_run_whose_model_files_cannot_be_read_is_recorded_and_any_other_error_fails(
    tmp_path, monkeypatch, defect
):
    """A view's run whose model record is missing or not JSON is recorded as unread, with why,
    and its bodies are not drawn; any other error reading its models is a defect or a model the
    code no longer reads, and fails the view rather than becoming a note."""

    from mining_pipeline.products import scene_characteristics, scene_deposits

    run = tmp_path / "ip"
    wanted = {("ip", "IP3D")}
    painted, unread = scene_deposits.painted_models([], [("ip", run)], wanted)
    assert painted == {} and "IP_3D_Inversion_Metadata_v01.json" in unread["ip"]

    record = run / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json"
    record.parent.mkdir(parents=True)
    record.write_text("{", encoding="utf-8")
    painted, unread = scene_deposits.painted_models([], [("ip", run)], wanted)
    assert painted == {} and set(unread) == {"ip"}

    def broken(kind, folder):
        raise defect

    monkeypatch.setattr(scene_characteristics, "run_models", broken)
    with pytest.raises(type(defect)):
        scene_deposits.painted_models([], [("ip", run)], wanted)


def test_bodies_are_ranked_in_their_areas_and_banded_by_their_evidence():
    """Bodies are ranked within the area the run assigned them to, the bodies of no area among
    themselves, by their leading deposit model's weighted support ratio against barren ground, equal
    ratios sharing a rank. Each glows by the band its ratio falls in, Kass and Raftery's (1995)
    categories for a Bayes factor used as a convention: below 3 none, 3 to 20 positive, 20 to 150 strong, 150 and more very strong, a
    factor at a bound up to rounding in the band above it; a body the run ranks barren ground
    first for is barren, however strong its leading deposit model."""

    from mining_pipeline.products.scene_deposits import evidence_band, ranked_bodies

    frame = pd.DataFrame(
        [
            ("a1", "A", "skarn", 151.0),
            # At the threshold, and the same factor up to rounding: both reach it, sharing a rank.
            ("a2", "A", "vein", 20.0),
            ("a3", "A", "skarn", 20.0 * (1 - 1e-12)),
            ("a4", "A", "vein", 19.9),
            # Strong evidence for its leading deposit model, but the run ranks barren ground first.
            ("a5", "A", "barren", 58.0),
            ("b1", "B", "skarn", 9.5),
            ("b2", "B", "vein", 9.0),
            ("n1", None, "vein", 26.0),
            ("n2", np.nan, "barren", np.nan),
        ],
        columns=["target", "area", "top_model", "leading_support_ratio"],
    )
    ranked = ranked_bodies(frame)
    assert {key: ranked[key]["rank"] for key in ranked} == {
        "a1": 1, "a5": 2, "a2": 3, "a3": 3, "a4": 5, "b1": 1, "b2": 2, "n1": 1, "n2": 2,
    }  # fmt: skip
    assert ranked["n2"]["area"] is None and ranked["a1"]["ranked"] == 5
    bands = {
        factor: evidence_band(factor, False)
        for factor in (None, float("nan"), 0.5, 2.99, 3.0, 19.9, 20.0 * (1 - 1e-12), 149.0, 150.0, 151.0)
    }  # fmt: skip
    assert list(bands.values()) == [
        "weak", "weak", "weak", "weak", "positive", "positive", "strong", "strong",
        "very strong", "very strong",
    ]  # fmt: skip
    assert evidence_band(58.0, True) == "barren"


def test_no_opening_threshold_is_declared_or_taken(tmp_path):
    """Every body opens shown, so the view has no opening support ratio: the processing standard
    declares none, and a view that declares one is refused."""

    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec
    from tests.test_interpretation_scene import _spec as licence_spec

    standard = Path(__file__).parents[1] / "config/methodology/processing_standard.json"
    assert "deposit_body_opening_bayes_factor" not in standard.read_text(encoding="utf-8")
    path = licence_spec(tmp_path)
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["deposit_body_opening_bayes_factor"] = 10.0
    declared["standard_exceptions"]["deposit_body_opening_bayes_factor"] = "a reason"
    path.write_text(json.dumps(declared), encoding="utf-8")
    with pytest.raises(ValueError, match="deposit_body_opening_bayes_factor"):
        SceneSpec.model_validate(read_specification(path, "interpretation.scene"))


def test_a_view_without_deposit_runs_draws_and_records_none(tmp_path):
    """Without a deposit-hypotheses run the view draws no deposit body, says nothing of them
    behind About, and records them as absent."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.scene_deposits import DEPOSIT_NOTE
    from tests.test_interpretation_scene import _spec

    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        magnetics_runs=[magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)],
    )
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    assert not any("deposit" in body for body in scene["bodies"])
    assert DEPOSIT_NOTE not in scene["scene_notes"]
    assert facts["deposit_hypotheses"] is None
    assert facts["runs"]["deposit_hypotheses"] is None and "deposit_maps" not in facts["runs"]
    assert facts["layers"]["deposit_bodies"] == facts["layers"]["deposit_bodies_shown"] == 0


def test_the_page_names_the_views_own_run(tmp_path):
    """The page names the run the view was drawn in, which the operation passes, not the
    scientific folder it is written to; a view drawn outside a run names its folder."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_interpretation_scene import _spec

    output = tmp_path / "runs" / "nkh-scene-r9" / "staging" / "11" / "scientific"
    facts = execute(_spec(tmp_path), output, run_id="nkh-scene-r9")
    assert read_scene_payload(output / facts["html"])["run_id"] == "nkh-scene-r9"
    facts = execute(_spec(tmp_path), tmp_path / "loose")
    assert read_scene_payload(tmp_path / "loose" / facts["html"])["run_id"] == "loose"


def test_the_operation_takes_the_hypotheses_run_as_a_run_folder_and_passes_its_run_id(
    tmp_path, monkeypatch
):
    """The view takes a deposit-hypotheses run, and no deposit-maps run, whose rasters it no
    longer lays on its ground."""

    from types import SimpleNamespace

    from mining_pipeline.engine.workflows import interpretation_scene
    from mining_pipeline.engine.workflows.adapters import interpretation_scene as adapter

    key = "deposit_hypotheses_run"
    assert key in adapter.OPERATION.input_keys and key in adapter.OPERATION.run_folder_inputs
    assert "deposit_maps_run" not in adapter.OPERATION.input_keys
    seen = {}
    monkeypatch.setattr(interpretation_scene, "execute", lambda spec, output, **kw: seen.update(kw))
    given = {"deposit_hypotheses_run": tmp_path / "hypotheses"}
    operation = SimpleNamespace(
        source_spec=tmp_path / "scene.json",
        invocation=SimpleNamespace(parameters={}),
        operation=SimpleNamespace(id="interpretation.scene"),
        path=lambda key, optional=False: given.get(key),
        paths=lambda key: [],
    )
    adapter._run(operation, SimpleNamespace(run_id="nkh-scene-r9"), tmp_path / "out")  # ty: ignore[invalid-argument-type]
    assert seen["run_id"] == "nkh-scene-r9"
    assert seen["deposit_hypotheses_run"] == tmp_path / "hypotheses"
    assert "deposit_maps_run" not in seen


def test_every_deposit_model_has_a_colour_of_its_own():
    """Every deposit model of the catalogue but barren ground has a colour, one family found by
    search, at least 18 CIEDE2000 from one another (``test_color_ramps`` holds the rest of what
    the search kept); barren ground's grey, which the maps draw, lies far from them all. A body's
    leading model's colour is recorded whatever its run ranks first, and no body is grey: a body
    without a deposit model is not drawn, and a model without a colour is refused."""

    from itertools import combinations

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_deposits import model_colour

    catalogue = json.loads(
        (Path(__file__).parents[1] / "config/methodology/deposit_models.json").read_text(
            encoding="utf-8"
        )
    )
    models = set(catalogue["models"]) - {"barren_lithology"}
    assert set(color_ramps.DEPOSIT_MODEL_COLOURS) == models
    colours = [
        color_ramps.hex_to_rgb(value) for value in color_ramps.DEPOSIT_MODEL_COLOURS.values()
    ]
    assert min(_distance(a, b) for a, b in combinations(colours, 2)) > 18
    grey = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BARREN_COLOUR)
    assert min(_distance(grey, colour) for colour in colours) > 24.5
    assert model_colour("porphyry_cu_mo") == "#f58d58"
    for model in ("unknown_model", None):
        with pytest.raises(ValueError, match="no colour"):
            model_colour(model)  # ty: ignore[invalid-argument-type]


def test_a_body_is_filled_by_its_quantity_one_colour_each():
    """A body's fill says the quantity of the model it was found in, one colour for each and not
    by value: chargeability yellow, susceptibility and magnetisation amplitude one red,
    resistivity and conductivity one green, however a quantity is written. A quantity with no
    fill is refused, so a body of a new kind of model is given one before anything draws it."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_deposits import body_fill

    fills = color_ramps.BODY_FILL_COLOURS
    assert set(fills) == {"chargeability", "magnetic", "resistivity"}
    for quantity, fill in (
        ("chargeability", "chargeability"),
        ("susceptibility", "magnetic"),
        ("magnetisation amplitude", "magnetic"),
        ("mvi_amplitude", "magnetic"),
        ("Magnetisation  Amplitude", "magnetic"),
        ("resistivity", "resistivity"),
        ("conductivity", "resistivity"),
    ):
        assert color_ramps.body_fill(quantity) == fill
        assert body_fill(quantity) == color_ramps.hex_to_rgb(fills[fill])
    # Every shell quantity on a fixed scale has a fill, so a body of any of them can be drawn.
    assert set(color_ramps.SHELL_SCALE_OF) <= set(color_ramps.BODY_FILL_OF)
    for quantity in ("deposit_body", "coincidence", ""):
        with pytest.raises(ValueError, match="no body fill"):
            body_fill(quantity)


def test_greisen_is_a_light_clear_colour_away_from_everything_a_body_is_drawn_beside():
    """Greisen's colour is a lavender, never the buff that read as grey (the owner's decision of
    3 December 2026: no body is ever grey): light enough to glow (L* 45 or more), clearly
    chromatic (C*ab 45 or more, the buff 27.7), at least 18 CIEDE2000 from every other model
    colour and 25 from the barren grey, and 20 or more from the white glow, the relief grey and
    the holes' and trenches' colours."""

    from skimage.color import rgb2lab

    from mining_pipeline.products import color_ramps

    greisen = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_MODEL_COLOURS["greisen"])
    lightness, a, b = rgb2lab(np.asarray(greisen, float).reshape(1, 1, 3)).reshape(3)
    assert lightness >= 45 and np.hypot(a, b) >= 45
    others = [
        color_ramps.hex_to_rgb(value)
        for model, value in color_ramps.DEPOSIT_MODEL_COLOURS.items()
        if model != "greisen"
    ]
    assert min(_distance(greisen, colour) for colour in others) >= 18.0
    assert _distance(greisen, color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BARREN_COLOUR)) >= 25.0
    beside = [
        color_ramps.hex_to_rgb(value)
        for value in (
            color_ramps.DEPOSIT_GLOW_COLOUR,
            color_ramps.COINCIDENCE_COLOUR,
            color_ramps.DRILL_TRACE_COLOUR,
            color_ramps.HISTORICAL_HOLE_COLOUR,
            color_ramps.PROPOSED_HOLE_COLOUR,
            color_ramps.TRENCH_COLOUR,
            color_ramps.PROPOSED_TRENCH_COLOUR,
        )
    ]
    beside.append((0.56, 0.54, 0.5))  # the relief grey the page lights the terrain in
    assert min(_distance(greisen, colour) for colour in beside) >= 20.0


def _distance(first, second) -> float:
    from skimage.color import deltaE_ciede2000, rgb2lab

    lab = [rgb2lab(np.asarray(item, float).reshape(1, 1, 3)).reshape(3) for item in (first, second)]
    return float(deltaE_ciede2000(*lab))


#: Run in the page before its first frame: the tree, the opening, a label, the legend and the
#: details of a deposit body.
PAGE_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  const index=t=>S.bodies.findIndex(b=>b.deposit&&b.deposit.target===t);
  const top=index('ip IP3D-01'),other=index('mag G01-SCALAR-01');
  draw();
  result.group=document.querySelector('#layers-deposits>summary')?.textContent;
  result.rows=[...document.querySelectorAll('#layers-deposits label.shell')].map(r=>r.textContent.trim());
  result.ticks=[...document.querySelectorAll('#layers-deposits input[data-i]')].map(t=>[+t.dataset.i,t.checked]);
  result.inGeophysics=[...document.querySelectorAll('#layers-geophysics input[data-i]')].map(t=>+t.dataset.i).filter(i=>i===top||i===other);
  result.visible=[visible[top],visible[other]];result.opacity=[bodyOpacity(top),bodyOpacity(other)];
  // The shells of both inversions open hidden, a tick away; one turned on is drawn solid, and
  // switched off again leaves the bodies drawn.
  const shells=S.bodies.map((_,i)=>i).filter(i=>!S.bodies[i].deposit&&!S.bodies[i].certainty&&S.bodies[i].quantity!=='coincidence');
  result.shellsOpen=[shells.filter(i=>visible[i]).length,shells.length];
  // Each method's group says where its anomaly bodies are listed.
  result.treeNotes=[...document.querySelectorAll('#layers-geophysics .tree-note')].map(n=>[n.closest('details').id,n.textContent]);
  const shell=shells.find(i=>S.bodies[i].scope.startsWith('ip: '));
  const shellTick=document.querySelector(`#layers-geophysics input[data-i="${shell}"]`);
  shellTick.click();result.shellOn=[visible[shell],bodyOpacity(shell)];
  shellTick.click();result.shellOff=[visible[shell],visible[top]];
  const depositLabels=()=>[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent,l.title,l.className]);
  result.labels=depositLabels();
  // The page opens with Label every anomaly body (under Display) off: the barren-first body, too
  // weak to glow, is named only while the pointer is over it or its details are open. Switched on,
  // every body is named; a link records the switch only while it is on, and opens the page with
  // it on.
  const named=()=>{draw();return [...document.querySelectorAll('#labels .deposit')].map(l=>l.textContent.slice(0,2)).sort();};
  const everything=document.getElementById('label-all');result.labelAllOn=!!everything&&everything.checked;
  const labelsTag=SceneLink.tag('labels'),recorded=()=>{const state=linkState();return [state.on.includes(labelsTag),state.off.includes(labelsTag)];};
  result.linkOpening=recorded();result.namedOff=named();
  highlightUnder('body:'+other);result.namedHover=named();highlightUnder(null);result.namedAway=named();
  inspector.inspect('body:'+other);result.namedOpen=named();window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));result.namedClosed=named();
  everything.checked=true;everything.dispatchEvent(new Event('change'));result.namedOn=named();result.linkOn=recorded();
  const onLink=linkState();everything.checked=false;everything.dispatchEvent(new Event('change'));
  applyLink(onLink);result.linkApplied=[everything.checked,labelEverything,named()];
  draw();result.labelsAll=depositLabels();
  result.labelStyles=[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent.slice(0,2),parseFloat(getComputedStyle(l).fontSize),parseFloat(getComputedStyle(l).opacity)]);
  // A barren-first body that glows is named in the same style, its band in its label.
  const glow=S.bodies[other].deposit.glow;S.bodies[other].deposit.glow='positive';draw();
  result.barrenGlowing=[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent,l.className]);
  S.bodies[other].deposit.glow=glow;draw();
  // Which names are written always (SceneLabels.place's ``always``): every body's, the
  // barren-first body's whether it glows or not.
  const place=SceneLabels.place;let asked=[];
  SceneLabels.place=(candidates,...rest)=>{asked=candidates;return place(candidates,...rest);};
  const always=()=>asked.filter(c=>c.kind==='deposit').map(c=>[c.text.slice(0,2),!!c.always]).sort();
  draw();result.crowd=always();
  S.bodies[other].deposit.glow='positive';draw();result.crowdGlowing=always();
  S.bodies[other].deposit.glow=glow;SceneLabels.place=place;draw();
  result.legend=document.getElementById('legend-layers').textContent;
  result.swatches=[...document.querySelectorAll('#layers-deposits .sw')].map(s=>[s.className,getComputedStyle(s).opacity]);
  result.barrenSwitch=document.querySelectorAll('#layers-deposits input[data-barren-solid]').length;
  // Picking the barren-first body opens its details and names it.
  inspector.inspect('body:'+other);
  result.barrenDetails=document.getElementById('feature-inspector').textContent;
  inspector.inspect('body:'+top);
  result.details=document.getElementById('feature-inspector').textContent;
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  // The piece of the shell the chargeable body was cut from says first what a shell is, then
  // names the body by a link that opens its details; a piece of a shell at another level names
  // no body.
  const holding=shells.find(i=>(S.bodies[i].solid_pieces?.deposits?.[0]??[]).includes(S.bodies[top].node_id));
  const lower=shells.find(i=>S.bodies[i].quantity==='chargeability'&&i!==holding);
  for(const i of [holding,lower])document.querySelector(`#layers-geophysics input[data-i="${i}"]`).click();
  const card=document.getElementById('feature-inspector');
  inspector.inspect(`piece:${holding}:0`);
  const link=card.querySelector('a[data-go]');
  result.piece=[card.querySelector('.note')?.textContent,link&&link.dataset.go,link&&link.textContent,`body:${top}`];
  link?.click();
  result.followed=[card.textContent.includes('Deposit-hypothesis body'),card.textContent.includes('IP3D-01'),visible[top]];
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  inspector.inspect(`piece:${lower}:0`);
  result.lowerPiece=[card.querySelector('.note')?.textContent,card.querySelectorAll('a[data-go]').length,card.textContent.includes('Holds anomaly body')];
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  // The pointer's card over each piece says the same, and names the body the piece holds.
  result.hover=[hoverCard(`body:${holding}`,`piece:${holding}:0`),hoverCard(`body:${lower}`,`piece:${lower}:0`),hoverCard(`body:${holding}`)];
  for(const i of [holding,lower])document.querySelector(`#layers-geophysics input[data-i="${i}"]`).click();
  document.querySelector(`#layers-deposits input[data-i="${other}"]`).click();
  result.after=[visible[other],visible[top]];
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='deposit-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_lists_the_bodies_by_rank_shows_them_all_and_describes_each(tmp_path):
    """In the page the bodies are listed under Deposit hypotheses, not among the inversions, by
    rank with their leading model and weight, a magnetic body called in words; every body is shown
    when the page opens, solid whether it glows or not (the owner's request of 9 December 2026),
    and the shells of their inversions hidden, a tick away (the owner's decision of 14 December
    2026). A piece of a shell says first that it is a model shell, not an anomaly body, and the
    piece a body was cut from names it by a link to its details, and the pointer's card over the
    piece names it too. Each is labelled by its rank, its leading
    model's short name, and that model's weighted support ratio against barren ground with its band of
    evidence (the full name, the weights and barren ground first on its label's hover), in one
    style whatever its run ranks first and whether it glows or not (the owner's decision of 4
    December 2026; the consistency audit of 7 December 2026, F02), and written always where it
    glows (the owner's request of 7 December 2026); one too weak to glow is named too while Label
    every anomaly body, under Display, is on, as it is when the page opens (the owner's decision
    of 14 December 2026), and with it off only while the pointer is over it or its details are
    open (the owner's request of 9 December 2026); a link records the switch only when it is off.
    Nothing in the tree, the
    labels or the legend is faint. The legend names the deposit types shown, the glow's bands and
    the bodies barren ground leads; a body's details give its rank, its band of evidence, how it
    is drawn and why, the run's ranking with support ratios and weights, and the model it was drawn
    from."""

    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("the deposit bodies in the page")
    facts, out = _view(tmp_path)
    page = before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), PAGE_CHECKS)
    result = browser_result(
        browser,
        tmp_path,
        page,
        "deposit-result",
        window="1200,900",
        budget_ms=6000,
        timeout=90,
    )
    assert "error" not in result, result
    assert result["glError"] == 0
    assert result["group"] == "Deposit hypotheses"
    assert result["rows"][0].startswith("#1 IP3D-01 · Porphyry Cu-Mo(-Au) stockwork · weight 0.68")
    assert result["rows"][1].startswith(
        "#2 magnetic body 01 of the B01 ground survey · Cu(-Au-Mo) skarn · weight 0.03"
    )
    assert "· barren ground first, weight 0." in result["rows"][1]
    assert [checked for _, checked in result["ticks"]] == [True, True]
    assert result["inGeophysics"] == []
    assert result["visible"] == [True, True] and result["opacity"] == [1, 1]
    opened, shells = result["shellsOpen"]
    assert opened == 0 and shells > 0
    assert result["shellOn"] == [True, 1] and result["shellOff"] == [False, True]
    # The shells' groups say where the anomaly bodies cut from them are, since a reader finding
    # Magnetics with nothing ticked took the magnetics to be off (17 December 2026).
    assert result["treeNotes"] == [
        ["layers-magnetics", "The magnetic anomaly bodies cut from these models are under Deposit hypotheses; listed here are the models themselves."],
        ["layers-ip", "The IP anomaly bodies cut from these models are under Deposit hypotheses; listed here are the models themselves."],
    ], result["treeNotes"]  # fmt: skip
    shell_is = (
        "Model shell: the model drawn at this level, not an anomaly body; it carries no deposit "
        "hypothesis."
    )
    note, go, text, key = result["piece"]
    assert note == shell_is and go == key
    assert text.startswith("IP3D-01 · Porphyry Cu-Mo") and "barren" not in text, text
    assert result["followed"] == [True, True, True]
    assert result["lowerPiece"] == [shell_is, 0, False]
    holding, lower, whole = result["hover"]
    assert holding["kind"] == lower["kind"] == whole["kind"] == shell_is
    label, named = holding["rows"][0]
    assert label == "Holds anomaly body" and named == text, holding
    assert not any(row[0].startswith("Holds") for row in [*lower["rows"], *whole["rows"]])
    # At opening only the body that glows is named; the barren-first one, too weak to glow, is
    # named only while the pointer is over it and while its details are open (the owner's decision
    # of 17 December 2026). Label every anomaly body names both; a link records the switch only
    # when it is on and opens with it on.
    assert sorted(label[0][:2] for label in result["labels"]) == ["#1"], result["labels"]
    assert result["labelAllOn"] is False, result
    assert result["linkOpening"] == [False, False] and result["linkOn"] == [True, False], result
    assert result["namedOff"] == ["#1"] and result["namedOn"] == ["#1", "#2"], result
    assert result["namedHover"] == result["namedOpen"] == ["#1", "#2"], result
    assert result["namedAway"] == result["namedClosed"] == ["#1"], result
    assert result["linkApplied"] == [True, True, ["#1", "#2"]], result
    # With the switch on both are named alike, each by its leading deposit model's support ratio
    # and band; the barren-first one's hover says barren ground is first, with its weight, and
    # what its model and band mean (tests/test_scene_glossary.py). The checks below run with it on.
    labels = sorted(result["labelsAll"])
    text, hover, kind = labels[0]
    assert [text, hover.split("\n")[0], kind] == [
        "#1 Porphyry Cu-Mo · SR 5.4 (positive)", "#1 IP3D-01 · Porphyry Cu-Mo(-Au) stockwork · weight 0.68", "deposit"
    ], labels  # fmt: skip
    barren, hover, kind = labels[1]
    assert re.fullmatch(r"#2 Cu skarn · SR [\d.]+ \(weak\)", barren) and kind == "deposit", labels
    assert hover.startswith("#2 magnetic body 01 of the B01 ground survey · Cu(-Au-Mo) skarn")
    assert re.search(r" · barren ground first, weight 0\.\d\d$", hover.split("\n")[0]), labels
    # Given a glow, the barren-first body is named in the same style, its band in its label.
    glowing = sorted(result["barrenGlowing"])
    assert [kind for _, kind in glowing] == ["deposit", "deposit"]
    assert re.fullmatch(r"#2 Cu skarn · SR [\d.]+ \(positive\)", glowing[1][0]), glowing
    # Every body's name is written always, the barren-first body's whether it glows or not; where
    # the names crowd, each finds a clear row with a line back (tests/test_scene_labels.py).
    assert result["crowd"] == [["#1", True], ["#2", True]]
    assert result["crowdGlowing"] == [["#1", True], ["#2", True]]
    styles = {rank: (size, opacity) for rank, size, opacity in result["labelStyles"]}
    assert styles["#1"] == styles["#2"] and styles["#1"][1] == 1, result["labelStyles"]
    # No switch draws faint bodies solid, for none is faint, and no swatch is dimmed; each row's
    # swatch is its leading deposit model's dot.
    assert result["barrenSwitch"] == 0
    assert all(cls == "sw dot" and float(opacity) == 1 for cls, opacity in result["swatches"])
    # Colour bodies by deposit model is on when the page opens, so the legend names the deposit
    # types as the bodies' colour and not the quantities measured (the owner's request of 9
    # December 2026).
    assert "Measured quantity (fill)" not in result["legend"], result["legend"]
    for words in (
        "Deposit-hypothesis bodies (2)",
        "Deposit type (colour)",
        "Porphyry Cu-Mo(-Au) stockwork (1)",
        "Cu(-Au-Mo) skarn (1)",
        "Evidence (white glow)",
        "positive, a support ratio of 3 to 20: faint glow (1)",
        "below 3: no glow (1)",
        "Barren ground ranked first, drawn as the rest: 1,",
        "the shells of their inversions open hidden",
    ):
        assert words in result["legend"], (words, result["legend"])
    assert "Barren more likely" not in result["legend"]
    assert (
        "Solid, as every deposit body is. Filled in its leading deposit model's colour, the dot on "
        "its label's, while Colour bodies by deposit model, under Display, is on, as it is when the "
        "page opens, and otherwise in the colour of what was measured, Magnetic susceptibility or "
        "magnetisation." in result["barrenDetails"]
    )
    for words in (
        "Deposit-hypothesis body",
        "1 of 2 in its area",
        "weighted support ratio against barren ground",
        "5.4",
        "0.68",
        "positive, a support ratio of 3 to 20: faint glow",
        "Solid, as every deposit body is.",
        "otherwise in the colour of what was measured, Chargeability.",
        "reference (1)",
        "ip: IP_3D:IP3D",
        "hypotheses",
    ):
        assert words in result["details"], words
    assert result["after"] == [False, True]


def _drilled(tmp_path: Path) -> Path:
    """A drilling specification of the test register whose DH-3694-1 (vertical, 305.9 m from
    the ground near 910 m) stands at its field fix over the chargeable body's eastern columns,
    read over a box holding its holes."""

    import geopandas as gpd

    from tests.helpers.historical import write_drill_specification

    x0, y0 = WEST + 500.0, SOUTH + 383.0
    path = write_drill_specification(tmp_path / "drill", epsg=EPSG, origin=(x0, y0))
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["holes"]},
        geometry=[box(x0 - 20.0, y0 - 20.0, x0 + 160.0, y0 + 120.0)],
        crs=f"EPSG:{EPSG}",
    ).to_file(tmp_path / "drill" / "inputs" / "holes.gpkg", driver="GPKG")
    spec = json.loads(path.read_text(encoding="utf-8"))
    extent = {"footprints": [{"vector": "../inputs/holes.gpkg"}], "buffer_m": 0.0}
    spec["grid"] = {"extent": {**extent, "clip_to_boundary": False}, "cell_m": 10.0}
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_a_hole_through_a_body_is_drawn_in_its_colour_where_the_check_finds_it(tmp_path):
    """Where a hole passes through a deposit body the view draws, the view records the stretch
    with the body's rank, id, leading model and colour, on the hole the page draws; the stretch
    is the one the deposit check finds on the same trace, and a hole that misses every body
    records none."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.core.drilling.crossings import TRACE_STEP_M, body_crossings, hole_samples
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.scene_deposits import CROSSING_NOTE

    facts, out = _view(tmp_path, drill_specs=[_drilled(tmp_path)])
    crossings = facts["deposit_crossings"]
    # DH-3694-1 passes through the chargeable body and DH-3694-3, 90 m deep, ends in its top
    # cells; the other holes miss it and the magnetic body.
    assert set(crossings) == {"DH-3694-1", "DH-3694-3"}
    (stretch,) = crossings["DH-3694-1"]
    (top,) = crossings["DH-3694-3"]
    assert top["target"] == "ip IP3D-01" and top["to_m"] == pytest.approx(90.0)
    filled = color_ramps.BODY_FILL_COLOURS["chargeability"]
    assert stretch["target"] == "ip IP3D-01" and stretch["body"] == "IP3D-01"
    assert (stretch["rank"], stretch["ranked"], stretch["area"]) == (1, 2, "Block")
    assert stretch["leading_model"] == "Porphyry Cu-Mo(-Au) stockwork"
    assert stretch["colour"] == filled.lower() and stretch["read_by"] == "cells"
    assert facts["layers"]["deposit_crossings"] == 2
    scene = read_scene_payload(out / facts["html"])
    hole = next(item for item in scene["drillholes"] if item["id"] == "DH-3694-1")
    body = next(
        item for item in scene["bodies"] if item.get("deposit", {}).get("body") == "IP3D-01"
    )
    assert hole["deposit_crossings"][0]["node_id"] == body["node_id"]
    assert CROSSING_NOTE in scene["scene_notes"]
    # The deposit check, sampling the same straight trace at its own step, finds the same stretch.
    collars = pd.DataFrame(
        [
            {
                "hole_id": hole["id"],
                "easting": hole["e"],
                "northing": hole["n"],
                "elevation_m": hole["z"],
                "azimuth_deg": 0.0,
                "dip_deg": 90.0,
                "length_m": hole["depth_m"],
            }
        ]
    )
    run = read_results(tmp_path / "hypotheses")
    checked = body_crossings(
        hole_samples(collars, TRACE_STEP_M), {hole["id"]: hole["z"]}, run.bodies, run.body_cells
    )
    assert checked[["target", "from_m", "to_m"]].values.tolist() == [
        ["ip IP3D-01", stretch["from_m"], stretch["to_m"]]
    ]
    # The stretch is where the hole is inside the body's cells, from their top to their base.
    assert run.body_cells is not None
    cells = run.body_cells[run.body_cells["target"] == "ip IP3D-01"]
    top, base = cells["elevation_m"].max() + CELL / 2, cells["elevation_m"].min() - CELL / 2
    assert hole["z"] - stretch["from_m"] == pytest.approx(top, abs=TRACE_STEP_M + 1e-6)
    assert hole["z"] - stretch["to_m"] == pytest.approx(base, abs=TRACE_STEP_M + 1e-6)


#: Run in the page: the colour drawn where the hole's stretch lies inside its body, with the body
#: shown, then hidden, the legend line and the hole's details.
CROSSING_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  const gl_=canvas.getContext('webgl2');
  const hi=S.drillholes.findIndex(h=>h.id==='DH-3694-3'),hole=S.drillholes[hi],c=hole.deposit_crossings[0];
  const bi=S.bodies.findIndex(b=>b.node_id===c.node_id);
  const middle=(c.from_m+c.to_m)/2,z=hole.z-middle;
  groundOpacity=0;showGround=showFloor=false;camera.orient(0,-35);
  const middlePoint=[hole.e-O[0],hole.n-O[1],(z-O[2])*vexag];camera.frame(middlePoint,120);
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);gl_.readPixels(0,0,canvas.width,canvas.height,gl_.RGBA,gl_.UNSIGNED_BYTE,data);
   const p=project(hole.e,hole.n,z);return {data,x:Math.round(p.x),y:canvas.height-1-Math.round(p.y)};};
  const read=()=>{const {data,x,y}=pixels(),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  const across=()=>{const {data,x,y}=pixels();return [-4,-3,-2,-1,0,1,2,3,4].map(dx=>{const i=4*(y*canvas.width+x+dx);return [data[i],data[i+1],data[i+2]];});};
  // Colour bodies by deposit model opens on: the stretch is in the body's model's colour; off, in
  // the body's own.
  const tick=document.getElementById('by-model');result.byModelOn=tick.checked;
  result.modelColour=S.bodies[bi].deposit.model_colour;result.opened=read();
  tick.checked=false;tick.dispatchEvent(new Event('change'));
  result.colour=c.colour;result.shown=read();
  tick.checked=true;tick.dispatchEvent(new Event('change'));result.byModel=read();
  tick.checked=false;tick.dispatchEvent(new Event('change'));result.shownAgain=read();
  updateLegend();result.legend=document.getElementById('legend-body').textContent;
  inspector.inspect('hole:'+hi);result.details=document.getElementById('feature-inspector').textContent;
  visible[bi]=false;updateLegend();result.legendHidden=document.getElementById('legend-body').textContent;
  // With its body hidden the stretch is the hole's trace again, seen once no other shell covers
  // it, and from the side: a hole is a line of one width on the screen, which seen from straight
  // above, as the reads before are, is only a dot of its dark rim. The pixels across the line.
  S.bodies.forEach((_,i)=>{visible[i]=false;});camera.orient(0,1.2);camera.frame(middlePoint,120);result.hidden=across();
  result.kind=hole.kind;result.trace=(hole.kind==='historical'?drillStyle.historical_color:drillStyle.actual_color).map(v=>Math.round(v*255));
  result.glError=gl_.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='crossing-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_draws_the_stretch_in_its_bodys_colour_while_the_body_is_shown(tmp_path):
    """In the page the hole's stretch inside the body is drawn in the body's colour, through the
    body's surface, while the body is shown, with a legend line saying so and the stretch in the
    hole's details, and in the body's leading model's colour while Colour bodies by deposit model
    is on, as it is when the page opens; hidden, the body leaves the hole its ordinary trace
    there."""

    from mining_pipeline.products import color_ramps
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("a hole through a deposit body in the page")
    facts, out = _view(tmp_path, drill_specs=[_drilled(tmp_path)])
    page = before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), CROSSING_CHECKS)
    path = out / "crossing.html"
    result = browser_result(
        browser, tmp_path, page, "crossing-result", window="1000,800", budget_ms=6000,
        timeout=90, path=path, url=path.as_uri(),
    )  # fmt: skip
    assert "error" not in result, result
    assert result["glError"] == 0
    body = [round(255 * v) for v in color_ramps.hex_to_rgb(result["colour"])]
    assert np.abs(np.array(result["shown"]) - body).max() <= 3, (result["shown"], body)
    model = [round(255 * v) for v in color_ramps.hex_to_rgb(result["modelColour"])]
    assert result["byModelOn"], result
    assert np.abs(np.array(result["opened"]) - model).max() <= 3, (result["opened"], model)
    assert np.abs(np.array(result["byModel"]) - model).max() <= 3, (result["byModel"], model)
    assert np.abs(np.array(result["shownAgain"]) - body).max() <= 3, result["shownAgain"]
    # The hole is a historical one, so its ordinary trace is the historical holes' sage.
    assert result["kind"] == "historical"
    assert result["trace"] == [
        round(255 * v) for v in color_ramps.hex_to_rgb(color_ramps.HISTORICAL_HOLE_COLOUR)
    ]
    nearest = min(np.abs(np.array(pixel) - result["trace"]).max() for pixel in result["hidden"])
    assert nearest <= 3, result["hidden"]
    assert "Hole interval inside a deposit body, in the body's colour" in result["legend"]
    assert "Hole interval inside a deposit body" not in result["legendHidden"]
    for words in ("Inside deposit bodies", "IP3D-01", "1 of 2 in its area", "Porphyry"):
        assert words in result["details"], words


def test_a_trench_over_a_body_records_the_stretch_its_cut_opens(monkeypatch):
    """A programme trench opens a deposit body where its cut, from the ground down to its floor,
    passes through one of the body's cells: the stretch along its line, in the body's colour,
    once however many of its samples find it; a body deeper than the floor is not opened."""

    from types import SimpleNamespace

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.products import scene_deposits

    def cells(target: str, xs: list[float], top: float) -> pd.DataFrame:
        # A row of 25 m cells along x, from y = -12.5 to 12.5, their tops at ``top`` m RL.
        return pd.DataFrame({"easting": xs}).assign(
            target=target, northing=0.0, elevation_m=top - 12.5, cell_m=25.0
        )

    near, deep = cells("near", [112.5, 137.5, 162.5], 101.0), cells("deep", [212.5], 80.0)
    run = SimpleNamespace(
        bodies=gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"target": ["near", "deep"], "depth_from_m": [0.0, 20.0], "depth_to_m": [24.0, 45.0]},
            geometry=[box(100, -12.5, 175, 12.5), box(200, -12.5, 225, 12.5)],
        ),
        body_cells=pd.concat([near, deep], ignore_index=True),
    )
    monkeypatch.setattr(
        "mining_pipeline.products.deposit_hypotheses.read_results", lambda folder: run
    )

    def record(target, colour):
        leading = {"label": "Porphyry"}
        deposit = {"target": target, "body": target.upper(), "rank": 1, "ranked": 2,
                   "area": "Block", "leading": leading}  # fmt: skip
        return {"deposit": deposit, "display_colour": colour, "node_id": f"node-{target}"}

    trench = {"id": "TR-DB01", "line": [[0.0, 0.0], [300.0, 0.0]], "proposed": {"depth_m": 3.0}}
    records = [record("near", (1.0, 0.0, 0.0)), record("deep", (0.0, 0.0, 1.0))]
    # The ground at 100 m RL: the near body's top cells hold the ground; the deep body lies
    # 20 m down, below the trench's 3 m floor.
    found = scene_deposits.trench_crossings(
        [trench], Path("hypotheses"), records, lambda x, y: np.full(np.shape(x), 100.0)
    )
    (stretch,) = found["TR-DB01"]
    assert (stretch["target"], stretch["colour"], stretch["node_id"]) == (
        "near",
        "#ff0000",
        "node-near",
    )
    assert stretch["from_m"] == pytest.approx(100.0, abs=1.0)
    assert stretch["to_m"] == pytest.approx(175.0, abs=1.0)
