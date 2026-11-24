"""A licence's deposit hypotheses in its 3-D view: the bodies a deposit-hypotheses run ranked,
drawn from the view's own models and opened where their evidence is strong, and a deposit-maps
run's rasters as hidden ground images."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PIL import Image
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
#: magnetite-destructive halo beside it.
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


#: The opening threshold the test view declares: the chargeable body's drafted evidence gives a
#: Bayes factor of 5.4, short of the standard's 20.
OPENING = 4.0


def _spec(tmp_path: Path) -> Path:
    """The test licence's view, its deposit bodies opening at ``OPENING``."""

    from tests.test_interpretation_scene import _spec as licence_spec

    spec = licence_spec(tmp_path)
    declared = json.loads(spec.read_text(encoding="utf-8"))
    declared["deposit_body_opening_bayes_factor"] = OPENING
    declared["standard_exceptions"]["deposit_body_opening_bayes_factor"] = (
        "the synthetic run's drafted evidence gives a factor of 5.4"
    )
    spec.write_text(json.dumps(declared), encoding="utf-8")
    return spec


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


def test_the_view_draws_the_ranked_bodies_and_opens_where_the_evidence_reaches_its_threshold(
    tmp_path,
):
    """Each body the run ranked is drawn from the view's own model, near white and solid, with
    its rank in its area, the run's ranking of the deposit models and its source; the body whose
    leading deposit model reaches the view's Bayes factor and leads it opens shown, the one the
    run ranks barren ground first for hidden, and the view records the rule with its threshold,
    the ranks and what it drew."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_deposits import (
        DEPOSIT_METHOD,
        DEPOSIT_NOTE,
        OPENING_RULE,
        SHELL_RULE,
    )
    from tests.test_scene_omf import _read

    facts, out = _view(tmp_path)
    record = facts["deposit_hypotheses"]
    assert facts["runs"]["deposit_hypotheses"] == record["run"] == "hypotheses"
    assert record["rule"] == OPENING_RULE.format("4") and record["bodies"] == 2
    assert record["opening_bayes_factor"] == OPENING
    assert "at least 4 and the run ranks a deposit model" in record["rule"]
    assert sorted(record["drawn"]) == ["ip IP3D-01", "mag G01-SCALAR-01"]
    assert record["shown"] == ["ip IP3D-01"] and record["not_drawn"] == {}
    ranks = {item["target"]: item for item in record["ranks"]}
    assert ranks["ip IP3D-01"] == {
        "target": "ip IP3D-01", "area": "Block", "rank": 1, "ranked": 2, "shown": True
    }  # fmt: skip
    assert ranks["mag G01-SCALAR-01"]["rank"] == 2 and not ranks["mag G01-SCALAR-01"]["shown"]
    assert facts["layers"]["deposit_bodies"] == 2 and facts["layers"]["deposit_bodies_shown"] == 1

    scene = read_scene_payload(out / facts["html"])
    bodies = {body["deposit"]["target"]: body for body in scene["bodies"] if "deposit" in body}
    chargeable, magnetic = bodies["ip IP3D-01"], bodies["mag G01-SCALAR-01"]
    white = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BODY_COLOUR)
    for body in bodies.values():
        assert body["colour"] == pytest.approx(white)
        assert body["scope_area"] == "Block" and body["scope_method"] == DEPOSIT_METHOD
        assert body["run_id"] == "hypotheses" and body["decision_use"] == "eligible"
        assert body["surface_smoothing"]["refine"] == 2
        assert body["surface_smoothing"]["taubin_iterations"] == 0
    assert chargeable["visible_default"] is True and magnetic["visible_default"] is False
    deposit = chargeable["deposit"]
    assert (deposit["rank"], deposit["ranked"], deposit["method"]) == (1, 2, "electrical")
    assert deposit["model"] == "ip: IP_3D:IP3D" and deposit["body"] == "IP3D-01"
    assert deposit["cells"] == 4 * 12 * 7 and deposit["volume_m3"] == pytest.approx(336 * CELL**3)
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
    # Each solid wraps its own cells: the magnetic body's five columns of 25 m cells, its surface
    # crossing between their centres and the weak ground around them.
    points, _faces = decode_display_surface(magnetic)
    assert 125.0 < float(np.ptp(points[:, 0])) < 150.0
    assert DEPOSIT_NOTE.format("4") in scene["scene_notes"]
    # Each shell of a body's inversion names the body, which draws it translucent while shown;
    # the view opens with the chargeable body shown, so its inversion's shells open translucent.
    assert record["shell_rule"] == SHELL_RULE
    assert record["inversions"] == {
        "ip IP3D-01": "ip: IP_3D", "mag G01-SCALAR-01": "mag: block_GROUND_B01"
    }  # fmt: skip
    assert record["translucent_at_opening"] == ["ip: IP_3D"]
    shells = [body for body in scene["bodies"] if "deposit" not in body]
    for shell in shells:
        named = chargeable if shell["scope"].startswith("ip: ") else magnetic
        assert shell["deposit_bodies"] == [named["node_id"]], shell["node_id"]
    assert {shell["scope"] for shell in shells if shell["visible_default"]} >= {"ip: IP_3D"}
    described = {
        element.name: element.description for element in _read(out / facts["omf"]).elements
    }
    assert any("ranked 1 of 2 in Block" in text for text in described.values())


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


def test_a_body_opens_where_its_leading_deposit_model_reaches_strong_evidence():
    """Bodies are ranked within the area the run assigned them to, the bodies of no area among
    themselves, by their leading deposit model's Bayes factor against barren ground, equal
    factors sharing a rank. A body opens shown where that factor reaches the threshold (20,
    where Kass and Raftery's strong evidence begins) and the run ranks a deposit model, not
    barren ground, first for it, whatever its rank: an area opens with as many bodies as reach
    it, or none."""

    from mining_pipeline.products.scene_deposits import ranked_bodies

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
        columns=["target", "area", "top_model", "leading_bayes_factor"],
    )
    ranked = ranked_bodies(frame, "barren", 20.0)
    assert {key: (ranked[key]["rank"], ranked[key]["shown"]) for key in ranked} == {
        "a1": (1, True), "a5": (2, False), "a2": (3, True), "a3": (3, True), "a4": (5, False),
        "b1": (1, False), "b2": (2, False), "n1": (1, True), "n2": (2, False),
    }  # fmt: skip
    assert ranked["n2"]["area"] is None and ranked["a1"]["ranked"] == 5
    # The threshold is the view's: below a4's factor, a4 opens too; barren ground first still
    # keeps a5 hidden however low it is.
    lowered = ranked_bodies(frame, "barren", 19.0)
    assert lowered["a4"]["shown"] is True and lowered["a5"]["shown"] is False


def test_the_view_opens_deposit_bodies_at_the_standard_s_bayes_factor_unless_it_says_why(
    tmp_path,
):
    """The threshold is the processing standard's, 20; a licence's view takes another only with
    its reason under ``standard_exceptions``."""

    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec
    from tests.test_interpretation_scene import _spec as licence_spec

    path = licence_spec(tmp_path)

    def read() -> SceneSpec:
        return SceneSpec.model_validate(read_specification(path, "interpretation.scene"))

    assert read().deposit_body_opening_bayes_factor == 20.0
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["deposit_body_opening_bayes_factor"] = 10.0
    path.write_text(json.dumps(declared), encoding="utf-8")
    with pytest.raises(ValueError, match="deposit_body_opening_bayes_factor"):
        read()
    declared["standard_exceptions"]["deposit_body_opening_bayes_factor"] = "a reason"
    path.write_text(json.dumps(declared), encoding="utf-8")
    assert read().deposit_body_opening_bayes_factor == 10.0


def test_the_deposit_maps_are_hidden_ground_images_on_their_own_scales(tmp_path):
    """A deposit-maps run's rasters are listed among the ground images under the run, all
    hidden: each model's two Bayes-factor maps on the run's -2 to 2 log10 scale and its relative
    weight from 0 to 1, barren ground's weight, the model ranked first and the families
    observing each cell in their classes; cells outside the licence are clear."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.scene_deposits import DEPOSIT_MAPS_NOTE
    from tests.test_interpretation_scene import _spec

    maps = deposit_runs.deposit_maps_run(
        tmp_path / "maps", (WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)
    )
    facts = execute(_spec(tmp_path), tmp_path / "out", deposit_maps_run=maps)
    assert facts["runs"]["deposit_maps"] == "maps"
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    drapes = {
        item["name"]: item
        for item in scene["surfaces"]
        if item.get("group") == "Deposit maps (maps)"
    }
    label = "Porphyry Cu-Mo(-Au) stockwork"
    assert list(drapes) == [
        f"{label} · Bayes factor against the other models (log10)",
        f"{label} · Bayes factor against barren ground (log10)",
        f"{label} · relative weight",
        "Barren rock unit · relative weight",
        "Deposit model ranked first",
        "Families of evidence observing each cell",
    ]
    assert not any(item["visible_default"] for item in drapes.values())
    factor = drapes[f"{label} · Bayes factor against the other models (log10)"]
    assert (factor["legend"]["minimum"], factor["legend"]["maximum"]) == (-2.0, 2.0)
    assert (
        factor["legend"]["normalization"] == "symmetric" and factor["legend"]["palette"] == "RdBu_r"
    )
    assert factor["pixels"] == [16, 16] and factor["cell_m"] == [50.0, 50.0]
    assert factor["image_kind"] == "data" and factor["classes"] is False
    weight = drapes[f"{label} · relative weight"]["legend"]
    assert (weight["minimum"], weight["maximum"], weight["palette"]) == (0.0, 1.0, "cividis")
    leading = drapes["Deposit model ranked first"]
    assert leading["classes"] is True
    assert [item["label"] for item in leading["legend"]["classes"]] == [
        "Barren rock unit", label, "no family observes the cell"
    ]  # fmt: skip
    families = drapes["Families of evidence observing each cell"]["legend"]["classes"]
    assert [item["label"] for item in families][:3] == ["no family", "1 family", "2 families"]
    # The northern row is outside the licence: clear in every image.
    for item in drapes.values():
        image = np.asarray(Image.open(io.BytesIO(base64.b64decode(item["image"].split(",", 1)[1]))))
        assert (image[0, :, 3] == 0).all() and (image[1:, :, 3] > 0).any()
    assert DEPOSIT_MAPS_NOTE in scene["scene_notes"]
    assert {item["name"] for item in facts["layers"]["ground_images"]} >= set(drapes)


def test_a_view_without_deposit_runs_draws_and_records_none(tmp_path):
    """Without a deposit-hypotheses or deposit-maps run the view draws no deposit body or map,
    says nothing of them behind About, and records them as absent."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.scene_deposits import DEPOSIT_MAPS_NOTE, DEPOSIT_NOTE
    from tests.test_interpretation_scene import _spec

    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        magnetics_runs=[magnetic_run(tmp_path / "mag", ORIGIN, MAGNETIC)],
    )
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    assert not any("deposit" in body for body in scene["bodies"])
    assert not any("Deposit maps" in str(item.get("group")) for item in scene["surfaces"])
    assert (
        DEPOSIT_NOTE not in scene["scene_notes"] and DEPOSIT_MAPS_NOTE not in scene["scene_notes"]
    )
    assert facts["deposit_hypotheses"] is None
    assert facts["runs"]["deposit_hypotheses"] is None and facts["runs"]["deposit_maps"] is None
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


def test_the_operation_takes_both_runs_as_run_folders_and_passes_its_run_id(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows import interpretation_scene
    from mining_pipeline.engine.workflows.adapters import interpretation_scene as adapter

    for key in ("deposit_hypotheses_run", "deposit_maps_run"):
        assert key in adapter.OPERATION.input_keys and key in adapter.OPERATION.run_folder_inputs
    seen = {}
    monkeypatch.setattr(interpretation_scene, "execute", lambda spec, output, **kw: seen.update(kw))
    given = {
        "deposit_hypotheses_run": tmp_path / "hypotheses",
        "deposit_maps_run": tmp_path / "maps",
    }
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
    assert seen["deposit_maps_run"] == tmp_path / "maps"


def test_the_deposit_body_colour_stands_apart_from_every_solid_hole_and_trench():
    """Near white lies far (CIEDE2000) from every shell colour, the coincidence blue, the
    drilled traces, the proposed holes' classes and the trench and survey colours."""

    from skimage.color import deltaE_ciede2000, rgb2lab

    from mining_pipeline.core.drilling.hole_support import TRENCH_COLOUR
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_compose import (
        SHELL_PALETTES,
        SHELL_POSITIONS,
        widest_colour,
    )

    def distance(colour) -> float:
        lab = [
            rgb2lab(np.asarray(item, float).reshape(1, 1, 3)).reshape(3) for item in (white, colour)
        ]
        return float(deltaE_ciede2000(*lab))

    white = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BODY_COLOUR)
    for quantity, (pair, fixed) in SHELL_POSITIONS.items():
        palette = color_ramps.palette_of(SHELL_PALETTES.get(quantity, quantity))
        shells = [color_ramps.sample(palette, t) for t in (*pair, *fixed)]
        assert min(distance(colour) for colour in shells) > 30, quantity
        assert min(distance(widest_colour(colour)) for colour in shells) > 20, quantity
    for colour in (
        color_ramps.COINCIDENCE_COLOUR,
        color_ramps.DRILL_TRACE_COLOUR,
        *color_ramps.PROPOSED_HOLE_COLOURS.values(),
        *color_ramps.PROPOSED_TRENCH_COLOURS,
    ):
        assert distance(color_ramps.hex_to_rgb(colour)) > 30, colour
    assert distance(TRENCH_COLOUR) > 30
    assert (
        min(
            distance(color_ramps.hex_to_rgb(item))
            for item in color_ramps.PROPOSED_SURVEY_COLOURS.values()
        )
        > 20
    )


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
  result.visible=[visible[top],visible[other]];result.opacity=bodyOpacity(top);
  const around=j=>S.bodies.map((_,i)=>i).filter(i=>(S.bodies[i].deposit_bodies||[]).includes(S.bodies[j].node_id));
  const chargeable=around(top),magnetic=around(other);
  result.opening=[chargeable.map(i=>visible[i]),chargeable.map(bodyOpacity),magnetic.map(bodyOpacity)];
  result.labels=[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent,l.title]);
  result.legend=document.getElementById('legend-layers').textContent;
  inspector.inspect('body:'+top);
  result.details=document.getElementById('feature-inspector').textContent;
  document.querySelector(`#layers-deposits input[data-i="${other}"]`).click();
  result.after=visible[other];result.magneticAfter=magnetic.map(bodyOpacity);
  document.querySelector(`#layers-deposits input[data-i="${top}"]`).click();
  result.chargeableAfter=[visible[top],chargeable.map(bodyOpacity)];
  result.glError=gl.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='deposit-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_lists_the_bodies_by_rank_opens_the_strong_and_describes_each(tmp_path):
    """In the page the bodies are listed under Deposit hypotheses, not among the inversions, by
    rank with their leading model and weight; the body whose evidence reaches the view's
    threshold is shown, solid and labelled by its rank and its leading model's short name (the
    full name and weight its label's hover), inside its inversion's translucent shells, the other
    a tick away; the legend names them, and a
    body's details give its rank, the run's ranking with Bayes factors and weights, and the model
    it was drawn from."""

    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("the deposit bodies in the page")
    facts, out = _view(tmp_path)
    page = before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), PAGE_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "deposit-result", window="1200,900", budget_ms=6000, timeout=90
    )
    assert "error" not in result, result
    assert result["glError"] == 0
    assert result["group"] == "Deposit hypotheses"
    assert result["rows"][0].startswith("#1 IP3D-01 · Porphyry Cu-Mo(-Au) stockwork · weight 0.68")
    assert result["rows"][1].startswith("#2 G01-SCALAR-01 · Cu(-Au-Mo) skarn · weight 0.03")
    assert [checked for _, checked in result["ticks"]] == [True, False]
    assert result["inGeophysics"] == []
    assert result["visible"] == [True, False] and result["opacity"] == 1
    # The chargeable body opens solid inside its inversion's shells, shown and translucent; the
    # hidden magnetic body leaves its shells as they are. Showing a body draws its inversion's
    # shells translucent, and hiding it draws them opaque again.
    shown, chargeable, magnetic = result["opening"]
    assert chargeable and magnetic and all(shown)
    assert chargeable == [pytest.approx(0.4)] * len(chargeable) and set(magnetic) == {1}
    assert result["magneticAfter"] == [pytest.approx(0.4)] * len(magnetic)
    assert result["chargeableAfter"] == [False, [1] * len(chargeable)]
    assert result["labels"] == [
        ["#1 Porphyry Cu-Mo", "#1 IP3D-01 · Porphyry Cu-Mo(-Au) stockwork · weight 0.68"]
    ]
    assert "Deposit-hypothesis bodies (1)" in result["legend"]
    for words in (
        "Deposit-hypothesis body",
        "1 of 2 in its area",
        "Bayes factor against barren ground",
        "5.4",
        "0.68",
        "reference (1)",
        "ip: IP_3D:IP3D",
        "hypotheses",
    ):
        assert words in result["details"], words
    assert result["after"] is True
