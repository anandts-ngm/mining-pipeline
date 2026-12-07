"""The 3-D view's drawing standard (architecture.md, Drawing standard of the 3-D view): each visual
channel keeps one meaning, and the colours it reserves stay apart from everything drawn beside
them. A rule the view breaks today is marked xfail with its reason and listed in BACKLOG.md under
the 3-D view; the mark comes off with the change that settles it."""

from __future__ import annotations

import json
import re
from itertools import combinations
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.products import color_ramps, drill_style, dug_trenches, licence_scene
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import shell_colour
from tests.helpers.colour_vision import ciede2000, simulated

VIEWER = Path(color_ramps.__file__).parent / "viewer"

#: The least CIEDE2000 between two meanings drawn beside each other, for normal vision.
APART = 15.0
#: The least CIEDE2000 between two meanings told apart by colour alone, for readers with a
#: colour-vision deficiency as Machado, Oliveira and Fernandes (2009) simulate them: the floor
#: the deposit colours were searched to (tests/test_color_ramps.py).
COLOUR_BLIND_FLOOR = {"protan": 7.9, "deutan": 7.9, "tritan": 6.0}
#: The order in which the kinds of label take their places on the screen, most important first
#: (scene_labels.ts, RANKS): a measurement, an area, a deposit body, the best proposed hole, the
#: other proposed holes, a line or trench, a drilled hole, any other feature, a pXRF track's
#: element, a shell part's depth, a coordinate tick.
LABEL_ORDER = (
    "measure",
    "area",
    "deposit",
    "best",
    "proposed",
    "line",
    "hole",
    "feature",
    "track",
    "part",
    "tick",
)

hex_rgb = color_ramps.hex_to_rgb


def shell_colours() -> dict[str, tuple[float, float, float]]:
    """Every colour a shell can be drawn in: levels across each quantity's fixed scale, and a joint
    IP model's two classes of chargeable ground."""

    colours = {}
    for quantity, scale in color_ramps.SHELL_SCALES.items():
        for level in np.geomspace(scale.minimum, scale.maximum, 129):
            colours[f"{quantity} {level:.3g} {scale.unit}"] = tuple(shell_colour(quantity, level))
    for quantity in color_ramps.SHELL_CLASS_POSITIONS:
        colours[quantity] = tuple(shell_colour(quantity))
    return colours


def deposit_fills() -> dict[str, tuple[float, float, float]]:
    """Every colour a deposit body is filled in: its quantity's, and its leading deposit model's
    while the reader colours the bodies by deposit model."""

    quantities = {
        f"deposit fill {fill}": hex_rgb(colour)
        for fill, colour in color_ramps.BODY_FILL_COLOURS.items()
    }
    models = {
        f"deposit {model}": hex_rgb(colour)
        for model, colour in color_ramps.DEPOSIT_MODEL_COLOURS.items()
    }
    return quantities | models


def body_colours() -> dict[str, tuple[float, float, float]]:
    """Every colour a solid of the view takes: the deposit bodies, the shells and the coincidence
    volumes."""

    coincidence = {"coincidence": hex_rgb(color_ramps.COINCIDENCE_COLOUR)}
    return deposit_fills() | shell_colours() | coincidence


def hole_colours() -> dict[str, tuple[float, float, float]]:
    """The colour of each status of hole: the current drilling's, the historical campaigns' and
    the one planned colour a proposed hole takes where its scene records no drill-package colour.
    The view draws every other proposed hole in its package colour (package_hole_colours)."""

    return {
        "current hole": hex_rgb(color_ramps.DRILL_TRACE_COLOUR),
        "historical hole": hex_rgb(color_ramps.HISTORICAL_HOLE_COLOUR),
        "proposed hole, no package colour": hex_rgb(color_ramps.PROPOSED_HOLE_COLOUR),
    }


def drawn_hole_colours() -> dict[str, tuple[float, float, float]]:
    """Every colour a hole's line can take in the view."""

    return hole_colours() | package_hole_colours()


def fills() -> dict[str, tuple[float, float, float]]:
    """Every colour a picked feature, or the view behind it, can be drawn in: the solids, the
    holes, the trenches (the dug trench's rim, floor and uncoded walls, its walls' geological
    units and a proposed trench), the relief, the licence boundary, the Areas outlines and both
    ends of the backdrop."""

    trenches = {
        "trench rim": hex_rgb(color_ramps.TRENCH_COLOUR),
        "proposed trench": hex_rgb(color_ramps.PROPOSED_TRENCH_COLOUR),
        "trench floor": hex_rgb(dug_trenches.FLOOR_COLOUR),
        "trench wall, not coded": hex_rgb(dug_trenches.UNLOGGED_COLOUR),
    }
    units = color_ramps.geology_unit_colours([f"U{index:02d}" for index in range(60)])
    walls = {f"trench wall {code}": hex_rgb(colour) for code, colour in units.items()}
    context = {
        "relief": hex_rgb(color_ramps.RELIEF_COLOUR),
        "licence boundary": hex_rgb(color_ramps.LICENCE_BOUNDARY_SCENE_COLOUR),
        "Areas outlines": hex_rgb(licence_scene.AREA_OUTLINE_COLOUR),
        "backdrop top": hex_rgb(color_ramps.BACKDROP_TOP_COLOUR),
        "backdrop bottom": hex_rgb(color_ramps.BACKDROP_BOTTOM_COLOUR),
    }
    return body_colours() | drawn_hole_colours() | trenches | walls | context


def seen(first, second, kind: str | None = None) -> float:
    if kind is None:
        return ciede2000(first, second)
    return ciede2000(simulated(first, kind), simulated(second, kind))


def test_each_reserved_colour_is_one_meaning_of_its_own():
    """The meaning table in code names each reserved colour once, for one meaning, and the page
    draws the glow, the relief, the selection mark's rim and line, the licence boundary, the
    backdrop and the holes in exactly those colours: each page carries the fixed colours it
    draws in (``color_ramps.scene_style``), and its scripts write none of their own."""

    reserved = color_ramps.RESERVED_SCENE_COLOURS
    assert len(set(reserved.values())) == len(reserved)
    assert reserved["strength of evidence (glow)"] == color_ramps.DEPOSIT_GLOW_COLOUR
    assert reserved["barren ground"] == color_ramps.deposit_colour(None, barren=True)

    page = render_scene_html({})
    found = re.search(r'<script id="scene-style" type="application/json">(.*?)</script>', page)
    assert found and json.loads(found.group(1)) == color_ramps.scene_style()
    style = color_ramps.scene_style()
    for key, colour in (
        ("glow", color_ramps.DEPOSIT_GLOW_COLOUR),
        ("relief", color_ramps.RELIEF_COLOUR),
        ("selection_line", color_ramps.SELECTION_ACCENT_COLOUR),
        ("selection_rim", color_ramps.SELECTION_RIM_COLOUR),
        ("boundary", color_ramps.LICENCE_BOUNDARY_SCENE_COLOUR),
        ("backdrop_top", color_ramps.BACKDROP_TOP_COLOUR),
        ("backdrop_bottom", color_ramps.BACKDROP_BOTTOM_COLOUR),
    ):
        assert style[key] == pytest.approx(hex_rgb(colour), abs=1e-6), key
    style = drill_style.drillhole_style({})
    for key, colour in (
        ("actual_color", color_ramps.DRILL_TRACE_COLOUR),
        ("historical_color", color_ramps.HISTORICAL_HOLE_COLOUR),
        ("planned_color", color_ramps.PROPOSED_HOLE_COLOUR),
    ):
        assert style[key] == pytest.approx(hex_rgb(colour)), key


def test_the_selection_mark_reads_on_every_fill_for_every_reader():
    """Of the selection mark's two tones, a dark rim and a light line, one lies 15 CIEDE2000 or
    more from every colour a picked feature or the view behind it can take, and above the
    colour-blind floor for every reader, so the mark is read from its shape whatever it goes
    round and whatever hue the page's accent takes."""

    tones = [
        hex_rgb(color_ramps.SELECTION_RIM_COLOUR),
        hex_rgb(color_ramps.SELECTION_ACCENT_COLOUR),
    ]
    for name, colour in fills().items():
        assert max(seen(tone, colour) for tone in tones) >= APART, name
        for kind, floor in COLOUR_BLIND_FLOOR.items():
            assert max(seen(tone, colour, kind) for tone in tones) >= floor, (name, kind)


def test_the_mark_the_page_draws_reads_on_every_body():
    """The three.js engine marks a picked feature in both tones, so one of them lies 15 CIEDE2000
    or more from every body's colour: blue 4 alone lies 3.6 from the pyritic silicified
    replacement's blue (#6099fd) and 7 to 13 from some shell colours."""

    style = color_ramps.scene_style()
    tones = [style["selection_rim"], style["selection_line"]]
    near = {
        name: max(seen(tone, colour) for tone in tones) for name, colour in body_colours().items()
    }
    assert min(near.values()) >= APART, sorted(near.items(), key=lambda item: item[1])[:3]


def test_the_glow_white_stays_apart_from_every_body_for_every_reader():
    """White is the glow's alone: every solid's colour lies 25 CIEDE2000 or more from it, and
    every deposit colour above the colour-blind floor, so a glowing rim reads as evidence and
    never as a body's own colour."""

    white = hex_rgb(color_ramps.DEPOSIT_GLOW_COLOUR)
    for name, colour in (body_colours() | drawn_hole_colours()).items():
        assert seen(white, colour) >= 25.0, name
    for model, colour in color_ramps.DEPOSIT_MODEL_COLOURS.items():
        for kind, floor in COLOUR_BLIND_FLOOR.items():
            assert seen(white, hex_rgb(colour), kind) >= floor, (model, kind)


def test_the_body_fills_say_one_quantity_each_apart_from_everything_kept():
    """A deposit body's fill says the quantity it was found in, one colour each (the owner's choice
    of 7 December 2026): chargeability yellow, magnetic red and resistivity green, the high ends
    of their palettes in the solids' band. The three lie 15 CIEDE2000 or more from one another and
    from every colour the view keeps for one meaning, the trench brown, the proposed trenches'
    blue, the licence boundary's red and both ends of the backdrop, and above the colour-blind
    floor for every reader."""

    fills = {fill: hex_rgb(colour) for fill, colour in color_ramps.BODY_FILL_COLOURS.items()}
    for (first, a), (second, b) in combinations(fills.items(), 2):
        assert seen(a, b) >= APART, (first, second, round(seen(a, b), 1))
        for kind, floor in COLOUR_BLIND_FLOOR.items():
            assert seen(a, b, kind) >= floor, (first, second, kind)
    kept: dict[str, tuple[float, ...]] = {
        **{name: hex_rgb(colour) for name, colour in color_ramps.RESERVED_SCENE_COLOURS.items()},
        "trench brown": hex_rgb(color_ramps.TRENCH_COLOUR),
        "proposed trench": hex_rgb(color_ramps.PROPOSED_TRENCH_COLOUR),
        "licence boundary": hex_rgb(color_ramps.LICENCE_BOUNDARY_SCENE_COLOUR),
        "backdrop top": hex_rgb(color_ramps.BACKDROP_TOP_COLOUR),
        "backdrop bottom": hex_rgb(color_ramps.BACKDROP_BOTTOM_COLOUR),
    }
    for fill, colour in fills.items():
        for name, other in kept.items():
            assert seen(colour, other) >= APART, (fill, name, round(seen(colour, other), 1))
            for kind, floor in COLOUR_BLIND_FLOOR.items():
                assert seen(colour, other, kind) >= floor, (fill, name, kind)
        # Each lies in the solids' band, a colour and not a grey, to within the rounding of an
        # sRGB code: the yellow light, the red and the green clearly chromatic.
        lightness, chroma, _ = color_ramps.oklch(colour)
        assert 0.555 <= lightness <= 0.865 and 0.115 <= chroma <= 0.165, (fill, lightness, chroma)
    assert 90 <= color_ramps.oklch(fills["chargeability"])[2] <= 115
    assert 10 <= color_ramps.oklch(fills["magnetic"])[2] <= 40
    assert 125 <= color_ramps.oklch(fills["resistivity"])[2] <= 160


def test_no_body_shell_or_hole_is_drawn_in_a_grey():
    """Grey is kept for barren ground, readings below detection and the relief: no deposit body,
    shell, coincidence volume or hole takes a colour of OKLCH chroma below 0.03, where the barren
    grey has 0.008 and the relief 0.016."""

    for name, colour in (body_colours() | drawn_hole_colours()).items():
        assert color_ramps.oklch(colour)[1] >= 0.03, name
    for grey in (color_ramps.DEPOSIT_BARREN_COLOUR, color_ramps.RELIEF_COLOUR):
        assert color_ramps.oklch(grey)[1] < 0.03, grey


@pytest.mark.xfail(
    strict=True,
    reason="A resistivity shell near 50 ohm m, viridis's blue brought into the solids' band, "
    "lies 14.8 CIEDE2000 from the barren grey (BACKLOG.md, 3-D view).",
)
def test_every_body_stands_apart_from_the_barren_grey():
    barren = hex_rgb(color_ramps.DEPOSIT_BARREN_COLOUR)
    near = {name: seen(barren, colour) for name, colour in body_colours().items()}
    assert min(near.values()) >= APART, sorted(near.items(), key=lambda item: item[1])[:3]


@pytest.mark.xfail(
    strict=True,
    reason="The barren grey (#6e7276) lies 12.6 CIEDE2000 from the relief grey (#8f8a80), so a "
    "deposit map's barren cells read as bare relief at the map's edge (BACKLOG.md, 3-D view).",
)
def test_barren_ground_stands_apart_from_the_relief():
    barren, relief = color_ramps.DEPOSIT_BARREN_COLOUR, color_ramps.RELIEF_COLOUR
    assert seen(hex_rgb(barren), hex_rgb(relief)) >= APART


def test_the_hole_statuses_stay_apart_for_every_reader():
    """A hole's line says its status alone, by colour: the current drilling's magenta, the
    historical campaigns' sage and the planned aquamarine lie 15 CIEDE2000 or more apart, and
    above the colour-blind floor for every reader."""

    for (first, a), (second, b) in combinations(hole_colours().items(), 2):
        assert seen(a, b) >= APART, (first, second)
        for kind, floor in COLOUR_BLIND_FLOOR.items():
            assert seen(a, b, kind) >= floor, (first, second, kind)


def package_hole_colours() -> dict[str, tuple[float, float, float]]:
    """The proposed holes' colours in the drill packages (``color_ramps.proposed_hole_colour``),
    which the view draws each hole in too."""

    holes = {
        f"package hole {rank}": hex_rgb(colour)
        for rank, colour in enumerate(color_ramps.PROPOSED_HOLE_COLOURS, start=1)
    }
    return holes | {"package option": hex_rgb(color_ramps.PROPOSED_OPTION_COLOUR)}


@pytest.mark.xfail(
    strict=True,
    reason="A design option's deep sky blue, which its drill package and the view draw it in, lies "
    "4.6 CIEDE2000 from the current holes' magenta for a deuteranope (BACKLOG.md, 3-D view).",
)
def test_each_package_hole_colour_stays_apart_from_the_drilled_holes_for_every_reader():
    drilled = {
        "current hole": hex_rgb(color_ramps.DRILL_TRACE_COLOUR),
        "historical hole": hex_rgb(color_ramps.HISTORICAL_HOLE_COLOUR),
    }
    for hole, a in package_hole_colours().items():
        for status, b in drilled.items():
            assert seen(a, b) >= APART, (hole, status)
            for kind, floor in COLOUR_BLIND_FLOOR.items():
                assert seen(a, b, kind) >= floor, (hole, status, kind)


def test_each_proposed_hole_has_one_package_colour_from_the_shared_standard():
    """The drill packages and the view's record of a proposed hole take its colour from one
    place, by its programme rank in its run: the run's first hole alone lime."""

    colours = [color_ramps.proposed_hole_colour(rank) for rank in range(1, 16)]
    assert colours[0] == color_ramps.PROPOSED_HOLE_COLOURS[0]
    assert colours[0] not in colours[1:]
    assert set(colours[1:]) == set(color_ramps.PROPOSED_HOLE_COLOURS[1:])
    assert color_ramps.proposed_hole_colour(None) == color_ramps.PROPOSED_OPTION_COLOUR
    assert color_ramps.PROPOSED_OPTION_COLOUR not in color_ramps.PROPOSED_HOLE_COLOURS


@pytest.mark.xfail(
    strict=True,
    reason="The drill packages' hole colours lie near colours the view keeps for other meanings: "
    "the third hole's gold 3.9 CIEDE2000 from the chargeability body fill, the options' deep sky "
    "blue 3.0 from the coincidence blue, the fifth hole's chocolate 7.5 from the trench brown, "
    "the fourth's dark orchid 13.9 and the seventh's slate blue 12.6 from the proposed trenches' "
    "blue (BACKLOG.md, 3-D view).",
)
def test_the_package_hole_colours_stay_apart_from_the_colours_the_view_keeps():
    kept = {
        **{name: hex_rgb(colour) for name, colour in color_ramps.RESERVED_SCENE_COLOURS.items()},
        **{f"fill {name}": hex_rgb(c) for name, c in color_ramps.BODY_FILL_COLOURS.items()},
        "coincidence": hex_rgb(color_ramps.COINCIDENCE_COLOUR),
        "trench brown": hex_rgb(color_ramps.TRENCH_COLOUR),
        "proposed trench": hex_rgb(color_ramps.PROPOSED_TRENCH_COLOUR),
        "licence boundary": hex_rgb(color_ramps.LICENCE_BOUNDARY_SCENE_COLOUR),
    }
    near = [
        (hole, name, round(seen(colour, other), 1))
        for hole, colour in package_hole_colours().items()
        for name, other in kept.items()
        if seen(colour, other) < APART
    ]
    assert not near, near


@pytest.mark.xfail(
    strict=True,
    reason="Two drill-package hole colours lie close together: dark orchid and slate blue 11.9 "
    "CIEDE2000 apart, and lime, orange and gold below the colour-blind floor for a "
    "deuteranope (BACKLOG.md, 3-D view).",
)
def test_the_package_hole_colours_stay_apart_from_one_another():
    for (first, a), (second, b) in combinations(package_hole_colours().items(), 2):
        assert seen(a, b) >= APART, (first, second)
        for kind, floor in COLOUR_BLIND_FLOOR.items():
            assert seen(a, b, kind) >= floor, (first, second, kind)


def _sleeve_palettes() -> dict[str, list[tuple[float, float, float]]]:
    style = drill_style.drillhole_style({})
    return {
        "assays and other numeric channels": [tuple(c) for c in style["numeric_palette"]],
        "core pXRF classes": list(color_ramps.class_colours("element_classes", 6)),
        "deposit bodies crossed": list(deposit_fills().values()),
        "logged classes": [tuple(c) for c in style["categorical_palette"]],
        "logged classes, wide": [tuple(c) for c in style["categorical_palette_wide"]],
    }


_CATEGORICAL_PINK = pytest.mark.xfail(
    strict=True,
    reason="The categorical palettes' pink (tab10 #e377c2) lies 14.0 CIEDE2000 from the current "
    "holes' magenta, so a logged class can read as the hole's status (BACKLOG.md, 3-D view).",
)


@pytest.mark.parametrize(
    "palette",
    [
        "assays and other numeric channels",
        "core pXRF classes",
        "deposit bodies crossed",
        pytest.param("logged classes", marks=_CATEGORICAL_PINK),
        pytest.param("logged classes, wide", marks=_CATEGORICAL_PINK),
    ],
)
def test_a_holes_status_and_its_downhole_data_never_share_a_colour(palette):
    """Downhole data are drawn as a sleeve round the hole's line in colours that lie 15 CIEDE2000
    or more from every hole status, so the line's colour is read as status alone."""

    colours = _sleeve_palettes()[palette]
    for status, colour in hole_colours().items():
        nearest = min(seen(colour, other) for other in colours)
        assert nearest >= APART, (status, round(nearest, 1))


@pytest.mark.xfail(
    strict=True,
    reason="The drill packages' hole colours, which the view draws its proposed holes in, lie near "
    "the colours a hole's stretch through a deposit body takes: the third hole's gold 3.9 "
    "CIEDE2000 from the chargeability fill, the second's orange 4.8 from intrusion-related gold, "
    "the sixth's hot pink 8.3 from Cu-Zn VMS, the fifth's chocolate 11.8 from porphyry Cu-Mo and "
    "the first's lime 14.9 from Cu-Au skarn (BACKLOG.md, 3-D view).",
)
def test_a_proposed_holes_colour_and_its_stretches_through_bodies_never_share_a_colour():
    """A proposed hole carries no logged data, but its stretches through the deposit bodies are
    drawn on it in their bodies' colours, so its own colour lies 15 CIEDE2000 or more from them."""

    crossings = _sleeve_palettes()["deposit bodies crossed"]
    near = {
        hole: round(min(seen(colour, other) for other in crossings), 1)
        for hole, colour in package_hole_colours().items()
    }
    assert min(near.values()) >= APART, near


@pytest.mark.xfail(
    strict=True,
    reason="Every drill-package hole colour, which the view draws its proposed holes in, lies within "
    "15 CIEDE2000 of a palette the view draws data in: gold 1.7 and orange 2.6 from plasma "
    "(chargeability sections and shells), orange 3.6 and chocolate 5.4 from the rainbow "
    "(magnetics), gold 5.2 from viridis (resistivity) the nearest; the planned aquamarine lies 15 "
    "or more from all of them (BACKLOG.md, 3-D view).",
)
def test_the_package_hole_colours_stay_apart_from_the_data_palettes():
    """A proposed hole is drawn through the sections, shells and drapes the view colours by value,
    so its colour lies 15 CIEDE2000 or more from every palette they are drawn in."""

    palettes = {
        key: [tuple(color_ramps.sample(key, t)) for t in np.linspace(0, 1, 65)]
        for key in (
            "resistivity", "chargeability", "susceptibility", "magnetic_field",
            "signed_geophysics", "geochemistry",
        )
    }  # fmt: skip
    near = [
        (hole, key, round(min(seen(colour, other) for other in ramp), 1))
        for hole, colour in package_hole_colours().items()
        for key, ramp in palettes.items()
    ]
    assert all(distance >= APART for _, _, distance in near), [n for n in near if n[2] < APART]


@pytest.mark.xfail(
    strict=True,
    reason="Readings below detection are grey #bebebe on the ground samples and #a8adb4 on the "
    "drill logs and pXRF tracks, where #a8adb4 also means a qualified result and no recorded "
    "value (BACKLOG.md, 3-D view).",
)
def test_below_detection_takes_one_grey_that_means_nothing_else():
    style = drill_style.drillhole_style({})
    samples = tuple(v / 255 for v in licence_scene.BELOW_DETECTION_RGB)
    assert samples == pytest.approx(style["qualified_color"], abs=0.51 / 255)
    assert style["missing_color"] != style["qualified_color"]


@pytest.mark.xfail(
    strict=True,
    reason="The Areas outlines are dotted (the owner's choice of 24 November 2026), where the "
    "standard keeps dots for ground that is concealed or beyond the depth of investigation; the "
    "owner to choose (BACKLOG.md, 3-D view).",
)
def test_dots_are_kept_for_concealed_ground():
    assert licence_scene.AREA_OUTLINE_STYLE != "dotted"


#: Words with a meaning of their own under the JORC Code (2012), which the view's exploration
#: information must not borrow; "not of an orebody" denies one, as balanced reporting asks.
_JORC_WORDS = re.compile(
    r"\b(mineral resources?|resources?|reserves?|ore ?bod(?:y|ies)|ore|exploration targets?)\b",
    re.IGNORECASE,
)
_DENIALS = ("not of an orebody",)


@pytest.mark.xfail(
    strict=True,
    reason="A proposed hole of the hole-value class 'resource' is named 'Resource hole' in the "
    "view (BACKLOG.md, 3-D view).",
)
def test_the_view_borrows_no_word_the_jorc_code_defines():
    """Every word the page shows is in its dictionary (tests/test_scene_language.py); none of them
    names the view's bodies, scores or holes a resource, reserve, ore or Exploration Target."""

    text = (VIEWER / "scene_i18n.ts").read_text(encoding="utf-8")
    words = "\n".join(line.split("//")[0] for line in text.splitlines())
    for denial in _DENIALS:
        words = words.replace(denial, "")
    found = sorted({match.group(0) for match in _JORC_WORDS.finditer(words)})
    assert not found, found


def test_labels_take_their_places_in_the_standards_order():
    text = (VIEWER / "scene_labels.ts").read_text(encoding="utf-8")
    match = re.search(r"const RANKS: Record<string, number> = \{([^}]*)\}", text)
    assert match
    ranks = {
        key.strip(): int(value)
        for key, value in (item.split(":") for item in match.group(1).split(","))
    }
    assert tuple(sorted(ranks, key=ranks.__getitem__)) == LABEL_ORDER
