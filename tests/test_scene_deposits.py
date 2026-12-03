"""A licence's deposit hypotheses in its 3-D view: the bodies a deposit-hypotheses run ranked,
drawn from the view's own models, every one shown when the page opens, in its leading deposit
model's colour and glowing as strongly as its evidence, and a deposit-maps run's rasters as
hidden ground images."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from tests.helpers import deposit_runs
from tests.helpers.coincidence import CELL, joint_ip_run, magnetic_run
from tests.helpers.value_drapes import image_of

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


def test_the_view_draws_every_ranked_body_shown_in_its_leading_models_colour(tmp_path):
    """Each body the run ranked is drawn from the view's own model, solid, with its rank in its
    area, the run's ranking of the deposit models and its source, and every one opens shown: the
    chargeable body in its leading model's (the porphyry's) colour with positive evidence (a
    Bayes factor of 4.2), the magnetic body, which the run ranks barren ground first for, in its
    leading deposit model's (the skarn's) colour and faint; the view records the opening and glow
    rules, the ranks, each body's bands, the faint bodies and what it drew."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_deposits import (
        DEPOSIT_METHOD,
        DEPOSIT_NOTE,
        FAINT_ALPHA,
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
    # The glow is the leading model's factor alone; the barren-first body is faint.
    assert record["glow"]["ip IP3D-01"] == "positive"
    assert record["faint"] == ["mag G01-SCALAR-01"] and record["faint_alpha"] == FAINT_ALPHA
    ranks = {item["target"]: item for item in record["ranks"]}
    assert ranks["ip IP3D-01"] == {"target": "ip IP3D-01", "area": "Block", "rank": 1, "ranked": 2}
    assert ranks["mag G01-SCALAR-01"]["rank"] == 2
    assert facts["layers"]["deposit_bodies"] == facts["layers"]["deposit_bodies_shown"] == 2

    scene = read_scene_payload(out / facts["html"])
    bodies = {body["deposit"]["target"]: body for body in scene["bodies"] if "deposit" in body}
    chargeable, magnetic = bodies["ip IP3D-01"], bodies["mag G01-SCALAR-01"]
    porphyry = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_MODEL_COLOURS["porphyry_cu_mo"])
    assert chargeable["colour"] == pytest.approx(porphyry)
    # Barren ground first, the body keeps its leading deposit model's colour, drawn faint.
    assert magnetic["colour"] == pytest.approx(
        color_ramps.hex_to_rgb(color_ramps.DEPOSIT_MODEL_COLOURS["cu_au_skarn"])
    )
    assert (
        magnetic["deposit"]["barren_first"] is True and not deposit_of(chargeable)["barren_first"]
    )
    assert magnetic["deposit"]["faint_alpha"] == FAINT_ALPHA
    assert "faint_alpha" not in chargeable["deposit"]
    for body in bodies.values():
        assert body["visible_default"] is True
        assert body["scope_area"] == "Block" and body["scope_method"] == DEPOSIT_METHOD
        assert body["run_id"] == "hypotheses" and body["decision_use"] == "eligible"
        assert body["surface_smoothing"]["refine"] == 2
        assert body["surface_smoothing"]["taubin_iterations"] == 0
    deposit = chargeable["deposit"]
    assert deposit["evidence"] == "positive" and magnetic["deposit"]["evidence"] == "barren"
    assert (deposit["rank"], deposit["ranked"], deposit["method"]) == (1, 2, "electrical")
    assert deposit["model"] == "ip: IP_3D:IP3D" and deposit["body"] == "IP3D-01"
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
    # Each solid wraps its own cells: the magnetic body's five columns of 25 m cells, its surface
    # crossing between their centres and the weak ground around them.
    points, _faces = decode_display_surface(magnetic)
    assert 125.0 < float(np.ptp(points[:, 0])) < 150.0
    assert DEPOSIT_NOTE in scene["scene_notes"]
    # Each shell of a body's inversion names the body, which draws it translucent while shown;
    # the view opens with both bodies shown, so both inversions' shells open translucent.
    assert record["shell_rule"] == SHELL_RULE
    assert record["inversions"] == {
        "ip IP3D-01": "ip: IP_3D", "mag G01-SCALAR-01": "mag: block_GROUND_B01"
    }  # fmt: skip
    assert record["translucent_at_opening"] == ["ip: IP_3D", "mag: block_GROUND_B01"]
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


def test_bodies_are_ranked_in_their_areas_and_banded_by_their_evidence():
    """Bodies are ranked within the area the run assigned them to, the bodies of no area among
    themselves, by their leading deposit model's Bayes factor against barren ground, equal
    factors sharing a rank. Each glows by the band its factor falls in on the scale of Kass and
    Raftery (1995): below 3 none, 3 to 20 positive, 20 to 150 strong, above 150 very strong, a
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
        columns=["target", "area", "top_model", "leading_bayes_factor"],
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
    """Every body opens shown, so the view has no opening Bayes factor: the processing standard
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
    # A map is a surface the page draws from its values between its cell centres (the owner's
    # decisions of 2 and 3 December 2026): no picture, its palette as a table and its stretch.
    assert factor["image_kind"] == "surface" and factor["interpolation"] == "linear"
    assert factor["classes"] is False and "image" not in factor
    assert factor["value_drape"]["normalization"] == "symmetric"
    # The package contours a Bayes factor against barren ground at Kass and Raftery's bounds
    # (in log10, as the map holds it) and a relative weight at its levels, dashed; it does not
    # contour the factor against the other models.
    from mining_pipeline.products.between_centres import display_standard

    standard = display_standard().deposit_maps
    barren = drapes[f"{label} · Bayes factor against barren ground (log10)"]["value_drape"]
    assert barren["contours"]["levels"] == pytest.approx(
        [np.log10(level) for level in standard.factor_levels]
    )
    assert barren["contours"]["colouring"] == "scale" and barren["contours"]["heavier"][-1]
    weighted = drapes[f"{label} · relative weight"]["value_drape"]["contours"]
    assert weighted["levels"] == pytest.approx(list(standard.weight_levels))
    assert weighted["dashed"] and weighted["halo"] == [1.0, 1.0, 1.0]
    assert "contours" not in factor["value_drape"]
    weight = drapes[f"{label} · relative weight"]["legend"]
    assert (weight["minimum"], weight["maximum"], weight["palette"]) == (0.0, 1.0, "cividis")
    leading = drapes["Deposit model ranked first"]
    # The classes are drawn from the areas contoured between the cell centres, on squares an
    # eighth of a cell across, by nearest pixel so no two classes blend.
    assert leading["classes"] is True and leading["pixels"] == [128, 128]
    assert leading["image_kind"] == "data" and leading["interpolation"] == "nearest"
    # A map of a quantity carries its cells' values, which the status bar reads; a class map
    # says its class by its colour.
    assert factor["values"]["unit"] == "log10" and "values" not in leading
    images = {item["name"]: item for item in facts["layers"]["ground_images"]}
    assert images[f"{label} · relative weight"]["cursor"] == "value"
    assert images["Deposit model ranked first"]["cursor"] == "class"
    assert [item["label"] for item in leading["legend"]["classes"]] == [
        "Barren rock unit", label, "no family observes the cell"
    ]  # fmt: skip
    families = drapes["Families of evidence observing each cell"]["legend"]["classes"]
    assert [item["label"] for item in families][:3] == ["no family", "1 family", "2 families"]
    # The northern row is outside the licence: clear in every image.
    for item in drapes.values():
        image = image_of(item)
        assert (image[0, :, 3] == 0).all() and (image[1:, :, 3] > 0).any()
    assert DEPOSIT_MAPS_NOTE in scene["scene_notes"]
    assert {item["name"] for item in facts["layers"]["ground_images"]} >= set(drapes)


def test_the_deposit_maps_contours_and_areas_are_hidden_outlines_with_the_maps(tmp_path):
    """A deposit-maps run's contours lie on the ground as outline layers, contoured from the
    run's rasters between the cell centres as its package contours them: each deposit model's
    Bayes factor against barren ground at Kass and Raftery's bounds, in the factor scale's
    colours, and its relative weight, then the edges of the ground each model ranks first in the
    models' colours, all hidden when the page opens and listed with the maps."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.deposit_maps import factor_colour
    from mining_pipeline.products.scene_deposits import (
        DEPOSIT_MAPS_BETWEEN_NOTE,
        deposit_map_outlines,
    )
    from tests.test_interpretation_scene import _spec

    maps = deposit_runs.deposit_maps_run(
        tmp_path / "maps", (WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)
    )
    label = "Porphyry Cu-Mo(-Au) stockwork"
    outlines = deposit_map_outlines(maps, deposit_runs.EPSG)
    names = [layer["name"] for layer in outlines]
    assert names == [
        f"{label} · Bayes factor against barren ground, contours",
        f"{label} · relative weight, contours",
        "Deposit model ranked first, outlines",
    ]
    factors = outlines[0]["classes"]
    # The fixture's factors run from 1/1000 to 1000 across the licence: every bound is crossed.
    assert [item["key"] for item in factors] == [
        "against_barren:3", "against_barren:20", "against_barren:150"
    ]  # fmt: skip
    assert factors[0]["label"] == "Bayes factor 3 against barren ground (positive evidence)"
    assert factors[0]["colour"] == pytest.approx(color_ramps.hex_to_rgb(factor_colour(3.0)))
    # No line enters the row outside the licence: every point lies south of the northern row's
    # cells, at or below the centres of the row beneath it.
    north = SOUTH + 900 - 50.0 - 25.0
    assert all(y <= north + 1e-6 for ring in outlines[0]["rings"] for _x, y in ring["pts"])
    leading = outlines[2]["classes"]
    assert [item["label"] for item in leading][0] == label
    assert not any(layer["visible_default"] for layer in outlines)
    facts = execute(_spec(tmp_path), tmp_path / "out", deposit_maps_run=maps)
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    drawn = {item["name"]: item for item in scene["overlays"]}
    assert set(names) <= set(drawn)
    assert {drawn[name]["category"] for name in names} == {"targeting"}
    assert DEPOSIT_MAPS_BETWEEN_NOTE in scene["scene_notes"]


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


def test_every_deposit_model_has_a_colour_of_its_own():
    """Every deposit model of the catalogue but barren ground has a colour, Kelly's colours of
    maximum contrast and two found by search, at least 15 CIEDE2000 from one another
    (intrusion-related gold's pale yellow, the epithermal's mustard); barren ground's grey, which
    the maps draw, lies far from them all. A body keeps its leading model's colour whatever its run
    ranks first. A model without a colour is refused."""

    from itertools import combinations

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_deposits import body_colour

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
    assert min(_distance(a, b) for a, b in combinations(colours, 2)) > 14.9
    grey = color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BARREN_COLOUR)
    assert min(_distance(grey, colour) for colour in colours) > 25
    assert body_colour("porphyry_cu_mo") == color_ramps.hex_to_rgb("#f38400")
    assert body_colour(None) == grey
    with pytest.raises(ValueError, match="no colour"):
        body_colour("unknown_model")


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
  result.visible=[visible[top],visible[other]];result.opacity=bodyOpacity(top);
  const around=j=>S.bodies.map((_,i)=>i).filter(i=>(S.bodies[i].deposit_bodies||[]).includes(S.bodies[j].node_id));
  const chargeable=around(top),magnetic=around(other);
  result.opening=[chargeable.map(i=>visible[i]),chargeable.map(bodyOpacity),magnetic.map(bodyOpacity)];
  result.labels=[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent,l.title]);
  // A faint body that glows is named at opening, smaller and dimmer (3 December 2026).
  const glow=S.bodies[other].deposit.glow;S.bodies[other].deposit.glow='positive';draw();
  result.faintGlowing=[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent.slice(0,2),l.classList.contains('faint')]);
  S.bodies[other].deposit.glow=glow;draw();
  // The pointer resting on the faint body names it, smaller and dimmer than the solid body's.
  hoveredBody=other;draw();
  result.hovered=[...document.querySelectorAll('#labels .deposit')].map(l=>l.textContent);
  result.labelStyles=[...document.querySelectorAll('#labels .deposit')].map(l=>[l.textContent.slice(0,2),l.classList.contains('faint'),parseFloat(getComputedStyle(l).fontSize),parseFloat(getComputedStyle(l).opacity)]);
  hoveredBody=-1;draw();
  result.unhovered=[...document.querySelectorAll('#labels .deposit')].length;
  result.faint=[bodyOpacity(other),faintBody(other),faintBody(top)];
  result.legend=document.getElementById('legend-layers').textContent;
  // Picking the faint body opens its details and names it.
  inspector.inspect('body:'+other);
  result.faintDetails=document.getElementById('feature-inspector').textContent;
  result.picked=[...document.querySelectorAll('#labels .deposit')].map(l=>l.textContent);
  inspector.inspect('body:'+top);
  result.details=document.getElementById('feature-inspector').textContent;
  const solid=document.querySelector('#layers-deposits input[data-barren-solid]');
  result.switch=solid?solid.parentElement.textContent.trim():null;window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));solid.click();draw();
  result.solid=[bodyOpacity(other),faintBody(other),[...document.querySelectorAll('#labels .deposit')].length];solid.click();
  document.querySelector(`#layers-deposits input[data-i="${other}"]`).click();
  result.after=visible[other];result.magneticAfter=magnetic.map(bodyOpacity);
  document.querySelector(`#layers-deposits input[data-i="${top}"]`).click();
  result.chargeableAfter=[visible[top],chargeable.map(bodyOpacity)];
  result.glError=gl.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='deposit-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_lists_the_bodies_by_rank_shows_them_all_and_describes_each(tmp_path):
    """In the page the bodies are listed under Deposit hypotheses, not among the inversions, by
    rank with their leading model and weight; every body is shown when the page opens, inside its
    inversion's translucent shells: the one whose run ranks a deposit model first solid and
    labelled by its rank, its leading model's short name and weight (the full name its label's
    hover), the barren-first one faint and labelled as well, barren first (the owner's request
    of 2 December 2026: every deposit body's name at all times); one click in the group draws
    it solid. The legend names the deposit types shown, the glow's bands and the
    faint bodies; a body's details give its rank, its band of evidence, how it is drawn and why,
    the run's ranking with Bayes factors and weights, and the model it was drawn from."""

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
    assert "· barren ground first, weight 0." in result["rows"][1]
    assert [checked for _, checked in result["ticks"]] == [True, True]
    assert result["inGeophysics"] == []
    assert result["visible"] == [True, True] and result["opacity"] == 1
    # Both bodies open solid inside their inversions' shells, shown and translucent. Hiding a body
    # draws its inversion's shells opaque again.
    shown, chargeable, magnetic = result["opening"]
    assert chargeable and magnetic and all(shown)
    assert chargeable == [pytest.approx(0.4)] * len(chargeable)
    assert magnetic == [pytest.approx(0.4)] * len(magnetic)
    assert result["after"] is False and result["magneticAfter"] == [1] * len(magnetic)
    assert result["chargeableAfter"] == [False, [1] * len(chargeable)]
    # Only the solid body carries its label at opening (at all times, the owner's request of
    # 2 December 2026); the faint one, which does not glow, shows its label while the pointer
    # rests on it or it is picked (the owner's choice of the same day), its leading deposit model
    # first and barren ground's weight after it (3 December 2026).
    assert result["labels"] == [
        ["#1 Porphyry Cu-Mo · 68%", "#1 IP3D-01 · Porphyry Cu-Mo(-Au) stockwork · weight 0.68"]
    ], result["labels"]
    for shown in (result["hovered"], result["picked"]):
        faint = [text for text in shown if text.startswith("#2")]
        assert (
            len(faint) == 1 and faint[0].startswith("#2 Cu skarn · ") and "% · barren " in faint[0]
        ), shown
    assert result["unhovered"] == 1
    # Given a glow, the faint body is named at opening too, in its smaller, dimmer letters.
    assert sorted(result["faintGlowing"]) == [["#1", False], ["#2", True]], result["faintGlowing"]
    # The faint body's name is smaller and dimmer than the solid body's.
    styles = {rank: (faint, size, opacity) for rank, faint, size, opacity in result["labelStyles"]}
    assert styles["#1"][0] is False and styles["#2"][0] is True, result["labelStyles"]
    assert styles["#2"][1] < styles["#1"][1] and styles["#2"][2] < styles["#1"][2] == 1
    # The barren-first body opens faint, the switch of its group draws it solid and labelled.
    assert result["faint"] == [pytest.approx(0.3), True, False]
    assert result["switch"] == "Draw the faint bodies solid (1)"
    assert result["solid"] == [1, False, 2]
    for words in (
        "Deposit-hypothesis bodies (2)",
        "Deposit type (colour)",
        "Porphyry Cu-Mo(-Au) stockwork (1)",
        "Cu(-Au-Mo) skarn (1)",
        "Evidence (white glow)",
        "positive, a Bayes factor of 3 to 20: faint glow (1)",
        "Barren more likely (faint)",
        "Barren ground ranked first, drawn faint: 1,",
        "Faint and glowing: second-tier candidates.",
    ):
        assert words in result["legend"], (words, result["legend"])
    assert "Faint, in its leading deposit model's colour" in result["faintDetails"]
    for words in (
        "Deposit-hypothesis body",
        "1 of 2 in its area",
        "Bayes factor against barren ground",
        "5.4",
        "0.68",
        "positive, a Bayes factor of 3 to 20: faint glow",
        "Solid, in its leading deposit model's colour",
        "reference (1)",
        "ip: IP_3D:IP3D",
        "hypotheses",
    ):
        assert words in result["details"], words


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
    from mining_pipeline.core.drilling.deposit_check import TRACE_STEP_M, body_crossings
    from mining_pipeline.core.drilling.model_check import hole_samples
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
    porphyry = color_ramps.DEPOSIT_MODEL_COLOURS["porphyry_cu_mo"]
    assert stretch["target"] == "ip IP3D-01" and stretch["body"] == "IP3D-01"
    assert (stretch["rank"], stretch["ranked"], stretch["area"]) == (1, 2, "Block")
    assert stretch["leading_model"] == "Porphyry Cu-Mo(-Au) stockwork"
    assert stretch["colour"] == porphyry.lower() and stretch["read_by"] == "cells"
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
  const hi=S.drillholes.findIndex(h=>h.id==='DH-3694-3'),hole=S.drillholes[hi],c=hole.deposit_crossings[0];
  const bi=S.bodies.findIndex(b=>b.node_id===c.node_id);
  const middle=(c.from_m+c.to_m)/2,z=hole.z-middle;
  groundOpacity=0;showGround=showFloor=false;camera.orient(0,-35);
  camera.frame([hole.e-O[0],hole.n-O[1],(z-O[2])*vexag],120);
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,data);
   const p=project(hole.e,hole.n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  result.colour=c.colour;result.shown=read();
  updateLegend();result.legend=document.getElementById('legend-body').textContent;
  inspector.inspect('hole:'+hi);result.details=document.getElementById('feature-inspector').textContent;
  visible[bi]=false;updateLegend();result.legendHidden=document.getElementById('legend-body').textContent;
  // With its body hidden the stretch is the hole's trace again, seen once no other shell covers it.
  S.bodies.forEach((_,i)=>{visible[i]=false;});result.hidden=read();
  result.kind=hole.kind;result.trace=(hole.kind==='historical'?drillStyle.historical_color:drillStyle.actual_color).map(v=>Math.round(v*255));
  result.glError=gl.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='crossing-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_draws_the_stretch_in_its_bodys_colour_while_the_body_is_shown(tmp_path):
    """In the page the hole's stretch inside the body is drawn in the body's colour, through the
    body's surface, while the body is shown, with a legend line saying so and the stretch in the
    hole's details; hidden, the body leaves the hole its ordinary trace there."""

    from mining_pipeline.products import color_ramps
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("a hole through a deposit body in the page")
    facts, out = _view(tmp_path, drill_specs=[_drilled(tmp_path)])
    page = before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), CROSSING_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "crossing-result", window="1000,800", budget_ms=6000, timeout=90
    )
    assert "error" not in result, result
    assert result["glError"] == 0
    body = [round(255 * v) for v in color_ramps.hex_to_rgb(result["colour"])]
    assert np.abs(np.array(result["shown"]) - body).max() <= 3, (result["shown"], body)
    # The hole is a historical one, so its ordinary trace is the historical holes' sage.
    assert result["kind"] == "historical"
    assert result["trace"] == [
        round(255 * v) for v in color_ramps.hex_to_rgb(color_ramps.HISTORICAL_HOLE_COLOUR)
    ]
    assert np.abs(np.array(result["hidden"]) - result["trace"]).max() <= 3, result["hidden"]
    assert "Hole interval inside a deposit body, in the body's colour" in result["legend"]
    assert "Hole interval inside a deposit body" not in result["legendHidden"]
    for words in ("Inside deposit bodies", "IP3D-01", "1 of 2 in its area", "Porphyry"):
        assert words in result["details"], words
