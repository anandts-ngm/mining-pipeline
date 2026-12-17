"""Shared scientific colour standard: one published palette per kind of data.

Every quantity a product draws is looked up by name in :data:`QUANTITY_PALETTES`, which gives
it the palette of its kind of data; a quantity not listed there is a magnitude and is drawn on
cividis. Callers ask by quantity (:func:`quantity_style`, :func:`palette_of`, :func:`colormap`),
never by palette name, so one kind of data looks the same on every map, section, QGIS project
and figure.

A diverging palette is used only where its midpoint means something: physical zero for a signed
field. The magnetic field maps (total and residual field, reduced to the pole, upward
continuations, analytic signal, horizontal gradient) take the traditional geophysics rainbow
on their percentile stretch, so a regional offset needs no centre. No numerical observation is
transformed by these display rules.
Classes with their own legends (alteration, mineralization, IP classes, mineral-system classes,
chronostratigraphic ages) keep them; lithological classes without one take
:func:`categorical_colours`. The units of a licence's delivered geological maps take the colours
their source maps fill them with (``geology_map.unit_colours``); a unit no declared map colours
takes :func:`geology_unit_colours`, in the sorted order of the union of their codes, and a unit
its map gives another unit's colour is set apart by ``colour_difference.distinct_colour``.
"""

from __future__ import annotations

import base64
import importlib.metadata
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import cmcrameri.cm  # noqa: F401  Registers Crameri's Scientific Colour Maps as cmc.<name>.
import matplotlib
import numpy as np

RGB = tuple[float, float, float]
Stop = tuple[float, str]

STYLE_VERSION = "6.0.0"
PALETTE_VERSION = (
    f"matplotlib-{matplotlib.__version__}; cmcrameri-{importlib.metadata.version('cmcrameri')}"
)
PALETTE_REFERENCE = "https://matplotlib.org/stable/users/explain/colors/colormaps.html"
COLORBREWER_REFERENCE = "https://colorbrewer2.org/"
#: Crameri, F. (2018), Scientific colour maps, Zenodo; Crameri, Shephard and Heron (2020), The
#: misuse of colour in science communication, Nature Communications 11, 5444.
CRAMERI_REFERENCE = "https://doi.org/10.5281/zenodo.1243862"
#: The colour table the owner chose on 4 September 2026 as the traditional geophysics rainbow,
#: after the default magnetics table of Geosoft Oasis montaj and the survey sheets of Geoscience
#: Australia and the USGS: cold blues for lows, green and yellow through the middle, red for
#: highs and magenta for the peaks beyond red.
GEOPHYSICS_RAINBOW_REFERENCE = "Geosoft Oasis montaj default magnetics colour table (clra128)"
#: Its eight equally spaced stops: indigo, blue, teal, green, yellow, orange, red and magenta.
GEOPHYSICS_RAINBOW = (
    (0.0, "#210d70"),
    (1 / 7, "#1c5cc2"),
    (2 / 7, "#29adb8"),
    (3 / 7, "#5ccc59"),
    (4 / 7, "#d9e033"),
    (5 / 7, "#f58c1c"),
    (6 / 7, "#d92121"),
    (1.0, "#b826a1"),
)


@dataclass(frozen=True)
class Palette:
    """One registered palette: a Matplotlib colormap, the stated ``portion`` of one, or a
    colour ``table`` of stops over 0-1 that no library publishes, interpolated linearly.

    A ``diverging`` palette has a neutral middle and is drawn only about a meaningful centre; a
    ``cyclic`` palette ends where it starts.
    """

    colormap: str
    reference: str = PALETTE_REFERENCE
    portion: tuple[float, float] = (0.0, 1.0)
    diverging: bool = False
    cyclic: bool = False
    table: tuple[Stop, ...] = ()
    #: The palette's name in records and on sheets where the colormap's own name is a library's
    #: registry key (``cmc.lapaz_r``).
    label: str = ""

    @property
    def name(self) -> str:
        low, high = self.portion
        if self.label:
            return self.label
        return self.colormap if self.portion == (0.0, 1.0) else f"{self.colormap} {low:g}-{high:g}"


#: The registered palettes, keyed by the kind of data each one draws.
PALETTES = {
    "signed_geophysics": Palette("RdBu_r", COLORBREWER_REFERENCE, diverging=True),
    # The traditional geophysics rainbow (GEOPHYSICS_RAINBOW_REFERENCE). It is not perceptually
    # uniform; it is kept for the magnetic field maps because exploration readers compare them
    # with the contractors' and survey agencies' sheets drawn this way.
    "magnetic_field": Palette(
        "geophysics rainbow", GEOPHYSICS_RAINBOW_REFERENCE, table=GEOPHYSICS_RAINBOW
    ),
    "signed_terrain": Palette("BrBG", COLORBREWER_REFERENCE, diverging=True),
    # The magnetic field maps' rainbow, low susceptibility indigo and the most magnetic ground
    # red to magenta, so every magnetic quantity reads alike, maps, sections, slices and the 3-D
    # view's shells (the owner's choice of 19 November 2026; lapaz reversed before), as Oasis
    # montaj and VOXI draw susceptibility models. Like the maps it is not perceptually uniform.
    "susceptibility": Palette(
        "geophysics rainbow", GEOPHYSICS_RAINBOW_REFERENCE, table=GEOPHYSICS_RAINBOW
    ),
    "chargeability": Palette("plasma"),
    "resistivity": Palette("viridis"),
    "geochemistry": Palette("YlOrRd", COLORBREWER_REFERENCE),
    # Matplotlib's terrain starts with the blues of open water; elevation on land takes only the
    # land part, so a low valley floor is never drawn as a lake.
    "elevation": Palette("terrain", portion=(0.25, 1.0)),
    "hillshade": Palette("gray"),
    "slope": Palette("magma"),
    "direction": Palette("twilight", cyclic=True),
    "magnitude": Palette("cividis"),
    # The fixed concentration classes of core pXRF along the holes of a 3-D view
    # (config/methodology/element_scales.json), one colour per class (class_colours), the same
    # for every element: the geochemistry palette, so every concentration a view draws, on the
    # ground or down a hole, is read on one ramp, and viridis means resistivity alone.
    "element_classes": Palette("YlOrRd", COLORBREWER_REFERENCE),
}
PALETTE_NAMES = {key: palette.name for key, palette in PALETTES.items()}

#: The colour of every hole of the current drilling (the drillhole database's holes, and the
#: holes a drilling specification does not class historical) in every 3-D view, sheet and QGIS
#: project: neon magenta, the sRGB red and blue primaries at full strength. Of the neon colours
#: compared it lies farthest (CIEDE2000) from every palette a view draws data in: 39 from
#: YlOrRd, so a trace never reads as a pXRF class or a surface sample; 36 from viridis
#: (resistivity), 20 from plasma (chargeability), 18 from the geophysics rainbow (magnetic
#: drapes and susceptibility, whose peaks are a darker magenta), 29 from RdBu_r (magnetic
#: derivatives), 32 from the terrain and hillshade greys and 13 from the nearest geology unit
#: colour (tab20b's pink). Neon blue lies 11 from RdBu_r and 9 from the geology colours, neon
#: green 11 from viridis. A historical hole takes ``HISTORICAL_HOLE_COLOUR`` (:func:`hole_colour`).
DRILL_TRACE_COLOUR = "#ff00ff"
#: The colour of every hole of the historical campaigns (a drilling specification's or a
#: register's historical holes, traced or marked at the collar only) in every 3-D view, sheet
#: and QGIS project: a muted sage. Searching the sRGB cube (every 8 levels, then every 2 about
#: the best), it is the colour whose smallest CIEDE2000 distance to everything else a view or a
#: sheet draws is largest, among the colours light enough to read inside a trace's dark rim and
#: against the view's dark backdrop: dark olives and browns lie up to 20 from everything but
#: vanish there. It lies 58 from the current holes' magenta; 15.3 from the nearest deposit-model
#: colour (the polymetallic vein's sea green; a hole's stretch inside a deposit body is drawn in
#: that body's colour) and 21 from the barren grey; 27 from the proposed holes' aquamarine; 45 from the proposed
#: trenches' brown; 31 from the coincidence blue, 32 from the trench brown, 50 from the licence
#: boundary's red and 30 from the areas' green; and 27 from YlOrRd, 14 from viridis, 32 from
#: plasma, 15 from the geophysics rainbow, 23 from RdBu_r, 18 from the terrain palette and 14
#: from the hillshade greys and the nearest geology unit colour (tab20c's grey), and 14 from the
#: nearest colour a 3-D shell can take. Every bright colour lies 11 or less from some palette
#: (neon green 10 from viridis and the rainbow's green); the sage gives up saturation for 14 from
#: everything, so it reads quieter than the current holes and is never read as a value.
HISTORICAL_HOLE_COLOUR = "#88a08a"
#: The thin dark rim a trace is drawn with, so it stays legible over bright shells and ground,
#: and the casing a proposed hole's line and sleeves are drawn over in a 3-D view
#: (``drill_style`` ``proposed_casing_px``).
DRILL_TRACE_HALO = "#1a0420"
#: The trenches of the record (a drilling specification's trench centre-lines) and the rim of
#: every trench channel a 3-D view cuts into the ground, in every view, sheet and QGIS project:
#: a burnt orange-brown, 32 CIEDE2000 from the historical holes' sage. A trench's logged zones
#: and lithologies keep their own colours.
TRENCH_COLOUR = "#bf731a"
#: The one planned colour: a proposed hole the native viewers draw, and one a 3-D view draws from
#: a scene that records no drill-package colour for it (a scene written before 7 December 2026;
#: the view draws every other in :func:`proposed_hole_colour`), whatever class a hole-value run
#: gives it: neon aquamarine (the owner's request of 1 December 2026). A proposed hole is drawn
#: as a continuous line, not dashed. A search over the sRGB
#: cube on 1 December 2026, against everything a view draws, found it the bright colour farthest
#: (CIEDE2000) from all of it: 58 from the current holes' magenta and 27 from the historical
#: holes' sage; 55 from the trench brown and 66 from a dug trench's unlogged walls and floor; 72
#: from the proposed trenches' brown; 27 from the coincidence blue, 17.8 from the nearest
#: deposit-model colour (porphyry Mo's teal), 42 from the barren grey and 26 from the white glow; 78 from the licence
#: boundary's red and 50 from the areas' green; 22 from viridis (resistivity), 37 from plasma
#: (chargeability), 17 from the geophysics rainbow (magnetic drapes and susceptibility), 22 from
#: RdBu_r (magnetic derivatives), 28 from YlOrRd (samples and pXRF classes), 35 from cividis, 25
#: from the hillshade greys, 21 from the terrain palette, 18 from the nearest geology unit colour
#: and 17.5 from the nearest colour a 3-D shell can take; the rainbow, which spans nearly every hue, and the
#: geology colours are its nearest. The amber an unclassed hole took before lay 6 from the
#: trench brown, and the periwinkle of an exploration hole 10 from the geology colours. The
#: drill packages' green best hole is not kept here: green lies 12 from viridis; a view draws
#: the best hole of each drill calculation wider instead.
PROPOSED_HOLE_COLOUR = "#00ffea"
#: The proposed holes as the drill packages draw them, each in a colour of its own by its place
#: in its run's programme (:func:`proposed_hole_colour`): the run's first hole lime, every later
#: one the next of the rest in turn (orange, gold, dark orchid, chocolate, hot pink, slate blue),
#: and a design option drawn beside them deep sky blue. The 3-D view draws each proposed hole in
#: it too (``package_colour``, ``proposed_holes``, since 7 December 2026), so
#: a hole reads alike in both. Judgement: the drill packages' colours since
#: their first pages, kept as drawn; where they lie near a colour the view or a sheet keeps for
#: another meaning, the drawing standard's tests say so (tests/test_scene_drawing_standard.py).
PROPOSED_HOLE_COLOURS = (
    "#00ff00",
    "#ffa500",
    "#ffd700",
    "#9932cc",
    "#d2691e",
    "#ff69b4",
    "#6a5acd",
)
PROPOSED_OPTION_COLOUR = "#00bfff"


def proposed_hole_colour(rank: int | None) -> str:
    """A proposed hole's colour in the drill packages (:data:`PROPOSED_HOLE_COLOURS`) by its
    programme rank in its run (1 the first), whatever a package names it; a design option, of
    no rank (``None``), takes :data:`PROPOSED_OPTION_COLOUR`."""

    if rank is None:
        return PROPOSED_OPTION_COLOUR
    rest = PROPOSED_HOLE_COLOURS[1:]
    return PROPOSED_HOLE_COLOURS[0] if rank <= 1 else rest[(rank - 2) % len(rest)]


#: The trenches a drill calculation proposes (``06_designs/Trench_Designs.csv``), in its trench
#: package and every 3-D view, where each is cut into the ground as a channel: every programme
#: trench one brown, the colour of a trench dug in earth (the owner's choice of 9 December 2026
#: over the electric blue of 30 November; each trench is labelled with its id, so no colour of
#: its own is needed). Searched over the browns (CIELCh hue 25 to 75 degrees, lightness 25 to
#: 65) for the one farthest (CIEDE2000) from everything else a view or sheet draws and from the
#: ground the views drape, it lies 24 from the trench brown that rims a dug trench, 17 from a dug
#: trench's unlogged walls and 25 from its floor, and 14 or more from each for a protanope or a
#: deuteranope, so a planned trench does not read as a dug one; 56 from the current holes'
#: magenta, 45 from the historical holes' sage and 72 from the proposed holes' aquamarine; 27
#: from the nearest deposit-model colour (the Fe-Zn skarn's), 30 from the barren grey and 62
#: from the white glow; 65 from the coincidence blue; 21 from the nearest survey colour; 18.5
#: from the licence boundary's red on the sheets (3 for a protanope, for whom the trench's label
#: tells the two apart) and 39 from the areas' green; 24.5 from the drill packages' nearest hole
#: colour; 21 from YlOrRd, 40 from viridis, 32 from plasma, 23 from the geophysics rainbow, 20
#: from RdBu_r, 29 from cividis, 23.5 from the hillshade greys, 18 from the terrain palette, 16
#: from the nearest geology unit colour, 25 from the nearest colour a 3-D shell can take and 16
#: from the Sentinel-2 natural-colour ground at Altan Jim. A trench is labelled with its id
#: wherever it is drawn, so it is never read as a value.
PROPOSED_TRENCH_COLOUR = "#733600"
#: The surveys a drill calculation values over the ground that came close to a target
#: (``06_designs/Survey_Options.csv``), in its drill package (the 3-D view proposes no survey),
#: by kind: an IP line maroon, magnetic infill jade and soil infill salmon. They are drawn over
#: the near-miss shading in the persistence palette and the hillshade greys, beside the
#: packages' programme and drilled holes, area outline and historical trenches, so they are
#: kept far (CIEDE2000) from all of these. Maroon: 49 from the current holes' magenta and 57
#: from the historical holes' sage, 94 from the proposed holes' aquamarine, 21 from the proposed
#: trenches' brown, 42 from the trench brown, 78 from the coincidence blue, at least 27 from every
#: other package hole, option, volume and outline colour, 31 from the persistence palette and 23
#: from the greys. Jade: 52 and 16; 29; 51; 44; 39; 22 (the area's dark green outline); 23 and
#: 25. Salmon: 37 and 38; 54; 47; 26; 48; 23 (chocolate); 27 and 22. The three lie at least 54
#: from one another; a recommended survey is labelled with its id, so none is read as a value.
PROPOSED_SURVEY_COLOURS = {"ip": "#550011", "magnetics": "#119966", "soil": "#ffaa99"}
#: Every surveyed DC/IP line (its electrodes' line, not a proposed survey) on every map page and in
#: every 3-D view: orchid. The consistency audit of 7 December 2026 (F13) found one licence's lines
#: red on the IP package's plan, purple on the drill and trench plans, orange in the view, black on
#: the depth slices and grey on the line sheets (since removed). An IP line is drawn as a line
#: beside other lines and over grids, so it is kept far (CIEDE2000) from every other line colour and
#: every palette data is drawn in: searched over the sRGB cube, it is the colour farthest from all
#: of them, 19.5 from the current holes' magenta (the nearest), 32 from the historical holes' sage,
#: 45 from the trench brown, 53 from the proposed trenches' brown, 49 from the proposed holes'
#: aquamarine, 53, 44 and 27 from the maroon, jade and salmon proposed surveys, 43 from the licence
#: boundary's red, 51 from the areas' green and 47 from the magnetic coverage navy; 37 from YlOrRd,
#: 35 from viridis, 24 from plasma (chargeability), 26 from the geophysics rainbow, 24 from RdBu_r,
#: 22 from the hillshade greys and 21 from the terrain palette; and 60 from the view's black
#: backdrop (35 from the slate one it had before 17 December 2026). For
#: protan and deutan readers (Machado, Oliveira and Fernandes 2009) it stays 16 and 11 from the
#: nearest line colour, the magenta. The drill packages' purple lay 6 from plasma, so on a
#: chargeability map it could pass for a value. It lies near some geology unit and deposit-model
#: colours (6), which are areas and solids, never lines.
IP_LINE_COLOUR = "#c396d2"
#: The ground a magnetic body and a chargeable body both hold, in every 3-D view: sky blue, far
#: (CIEDE2000) from both kinds of body it joins and from every hole and trench colour: 51 or
#: more from a magnetic shell at any level from 0.001 SI up, 31 from a chargeability shell at
#: any level of its scale, 43 and 60 from the chargeable ground's violet and rose and 21 from
#: the nearest conductor or resistor (the scales' teals); 15.0 from the nearest deposit-model
#: colour (porphyry Mo's teal); 55 from the current
#: holes' magenta, 31 from the historical holes' sage and 27 from the proposed holes'
#: aquamarine; 65 from the proposed trenches' brown, 53 from the trench brown and 63 from the
#: licence boundary's red. It lies nearer the ground images' palettes (8 from RdBu_r's blues, 14
#: from the geophysics rainbow), which are drawn on the ground and not as solids.
COINCIDENCE_COLOUR = "#40c8ff"
#: Each deposit model's colour on every view, sheet and QGIS project (:func:`deposit_colour`):
#: the model ranked first, favoured or top on the deposit maps, hypotheses and checks, and in
#: every 3-D view a deposit-hypothesis body's leading deposit model, on its label's dot, its
#: details, the legend and the layer tree, and as its fill when the reader asks to colour the
#: bodies by deposit model (a body is otherwise filled in its measured quantity's colour,
#: :data:`BODY_FILL_COLOURS`; its white glow says how strong the evidence is,
#: ``scene_deposits.GLOW_RULE``).
#:
#: The eleven colours are one family (the owner's request of 4 December 2026 for colours that are
#: in harmony, bold and clear). All lie in one band of OKLab lightness, 0.62 to 0.80, and of
#: OKLCH chroma, 0.12 to 0.16 (Ottosson 2020, "A perceptual color space for image processing",
#: a space in which equal steps look about equally large): no body shouts over another or fades
#: beside it, each is light enough to read against the view's dark backdrop and to glow, and none
#: is a pastel or a grey. The shells are drawn in the same band (:func:`solid_colour`). Inside the
#: band each model's hue lies in a window its commodity suggests where a convention gives one,
#: and the eleven were searched (simulated annealing over lightness, chroma and hue) to lie as
#: far apart as possible in CIEDE2000, for normal vision and for protan and deutan vision as
#: Machado, Oliveira and Fernandes (2009, IEEE Transactions on Visualization and Computer
#: Graphics 15(6), 1291-1298) simulate it, while keeping clear of everything a body is drawn
#: beside. The hue windows, in OKLCH degrees, and what each rests on:
#:
#: - intrusion-related gold 78 to 100, gold (Jmol's colour for gold, #ffd123), and the lightest
#:   (0.76 and above). It is a gold of the band, not a pale yellow: a pale yellow leaves the band
#:   and lies near the white glow;
#: - epithermal Ag-Au 100 to 125, electrum's greener gold, darker than the gold (judgement);
#: - porphyry Cu-Mo 45 to 70, copper's orange (Jmol's copper, #c88033);
#: - Fe-Zn skarn 25 to 48, iron's red-brown (Jmol's iron, #e06633), darker than the copper;
#: - buried intrusion 340 to 375, the pinks geological maps give intrusive rocks (judgement);
#: - Cu-Zn VMS 310 to 345, a magenta between the intrusion's pink and the greisen (judgement);
#: - greisen 275 to 315, a lavender (the owner's lavender of 3 December 2026, near the blues and
#:   violets of tungsten and bismuth in Jmol, #2194d6 and #9e4fb5);
#: - pyritic silicified replacement 235 to 280, a blue (judgement);
#: - porphyry Mo 195 to 240, molybdenum's teal (Jmol's molybdenum, #54b5b5);
#: - polymetallic vein 165 to 200, a sea green (judgement: lead and zinc have no colour of
#:   their own by any convention);
#: - Cu-Au skarn 135 to 168, the green of a skarn's garnet and pyroxene (judgement).
#:
#: Measured on sRGB under D65 in CIEDE2000: every pair 18.2 or more apart (the porphyry's copper
#: and the Fe-Zn skarn's red-brown the nearest); 8.0 or more for protan vision (greisen and the
#: replacement the nearest) and for deutan vision (porphyry Mo and greisen, the buried intrusion
#: and the Cu-Au skarn), and 6.2 for tritan vision (the Fe-Zn skarn and the VMS). Each lies 28.4
#: or more from the white glow, 15.0 from the coincidence blue, 15.1 from the current holes'
#: magenta, 15.3 from the historical holes' sage, 17.8 from the proposed holes' aquamarine, 15.3
#: from the trench brown, 27.2 from the proposed trenches' brown, 24.8 from the barren grey, 22.7
#: from the relief grey, 17.3 from the licence boundary's red, 30.0 from the backdrop's top then
#: (47.2 from the black backdrop since 17 December 2026) and
#: 21.3 from the natural-colour terrain's median. The shells take every hue of their scales
#: (:data:`SHELL_SCALES`), so some lie near a model's colour as drawn (:func:`solid_colour`):
#: 0.01 SI 6.2 from the copper and 0.02 SI 6.0 from the Fe-Zn skarn, 60 mV/V 6.9 from the gold,
#: resistors of 2,000 to 4,400 ohm m 6.5 to 9.0 from the Cu-Au skarn and conductors near 1 mS/m
#: 4.7 from the polymetallic vein. A deposit body is told from a shell by its label and, where
#: its evidence is strong enough, by its white glow and halo.
DEPOSIT_MODEL_COLOURS = {
    "porphyry_cu_mo": "#f58d58",
    "porphyry_mo": "#11bdc6",
    "buried_intrusion": "#fe9aa9",
    "cu_au_skarn": "#6ed987",
    "fe_zn_skarn": "#c8645d",
    "polymetallic_vein": "#029e76",
    "epithermal_ag_au": "#819820",
    "greisen": "#dba6f3",
    "intrusion_related_gold": "#f4ae1e",
    "cu_zn_vms": "#d263a6",
    "pyritic_silicified_replacement": "#6099fd",
}
#: Barren ground wherever a deposit model's colour is drawn on the maps and checks: barren
#: ground ranked first, favoured or top on the deposit maps, the hypotheses package's areas and
#: bodies and the deposit check's collars. A dim, cool grey, so it never reads as a target; 25.5
#: CIEDE2000 from every model colour and 12.5 from the terrain's relief grey. The 3-D view draws
#: no body in it, nor in any grey (the owner's decision of 3 December 2026: grey is the relief's
#: alone): a body its run ranks barren ground first for is filled as every body is, and its
#: label says barren ground is first (``scene_deposits.GLOW_RULE``).
DEPOSIT_BARREN_COLOUR = "#6e7276"
#: The glow of a deposit-hypothesis body in the 3-D view, one for every body whatever its colour
#: (the owner's request of 30 November 2026), so the glow says only how strong the evidence is:
#: white, lightening the body toward its silhouette and in a halo around it, as strongly as its
#: band of evidence (:func:`scene_style`, ``glow``).
DEPOSIT_GLOW_COLOUR = "#ffffff"
#: The mark the 3-D view draws round the feature whose details are open, and for nothing else
#: (architecture.md, Drawing standard of the 3-D view): two tones, a dark rim against the
#: feature's silhouette and a light line outside it. The rim is Blueprint's black, the page's
#: darkest colour; the line is the page's selection accent, Blueprint's blue 4 (the page's
#: ``--bp-blue-4``). One tone cannot be read on every fill: blue 4 lies 3.6 CIEDE2000 from the
#: pyritic silicified replacement's blue and 7 to 13 from some shell colours, and any light
#: colour lies as near to some body, shell or the backdrop. With two tones every colour a body,
#: shell, hole, trench, the relief, the licence boundary or the backdrop takes lies 15 or more
#: from one of them: the rim stands out on every fill, and the line on the dark backdrop and a
#: trench's dark floor where the rim would not. The mark is read from its shape, so the line's
#: hue may follow the page's accent without changing the rule (:func:`scene_style`,
#: ``selection_rim`` and ``selection_line``).
SELECTION_RIM_COLOUR = "#111418"
SELECTION_ACCENT_COLOUR = "#4c90f0"
#: The terrain's relief in the 3-D view, where the ground image has no pixel or none is chosen:
#: the only grey the view draws beside its bodies and shells, which are never grey, lit as a
#: hillshade is (:func:`scene_style`, ``relief``).
RELIEF_COLOUR = "#8f8a80"
#: The licence boundary's line in the 3-D view: a thin black line without a casing, as the areas'
#: outlines are black and dashed (the owner's request of 9 December 2026, where it was a lighter
#: red than the sheets', which keep theirs, ``map_sheets.BOUNDARY_COLOUR``). It is drawn on the
#: ground, where it has a WCAG 2 contrast of 6.1:1 against the relief grey and lies 44 CIEDE2000
#: from it; off the ground, against the black backdrop, 1:1, so where the ground is hidden the
#: line is not seen. It lies 4.7 from the selection's rim, which is told from it by its shape
#: round the picked feature.
LICENCE_BOUNDARY_SCENE_COLOUR = "#000000"
#: The measured line in the 3-D view, drawn through whatever lies in front of it: a yellow green
#: no layer draws data in.
MEASURE_COLOUR = "#d6ff59"
#: An outline on the ground whose class has no colour in its layer's legend.
OUTLINE_FALLBACK_COLOUR = "#e6801a"
#: The depth of investigation drawn across a section in the 3-D view, a hung IP section's and a
#: section cut through a 3-D model's alike: black, which lies apart from every colour of the
#: shells' band the sections are coloured in.
DOI_LINE_COLOUR = "#000000"
#: The 3-D view's backdrop: black, the one colour behind everything the view draws (the owner's
#: decision of 17 December 2026; a vertical gradient from slate, #4a5868, to a dark foot, #1b222a,
#: before it). Every body and shell colour lies further from it than from that slate, the
#: nearest deposit-model colour 47 CIEDE2000; the black licence boundary and Areas outlines are
#: seen only on the ground.
BACKDROP_COLOUR = "#000000"
#: The colours the 3-D view keeps for one meaning each (architecture.md, Drawing standard of the
#: 3-D view): no layer draws data in them, and each is kept apart from the others and from what
#: is drawn beside it (``tests/test_scene_drawing_standard.py``).
RESERVED_SCENE_COLOURS = {
    "selected feature, rim": SELECTION_RIM_COLOUR,
    "selected feature, line": SELECTION_ACCENT_COLOUR,
    "strength of evidence (glow)": DEPOSIT_GLOW_COLOUR,
    "barren ground": DEPOSIT_BARREN_COLOUR,
    "terrain relief": RELIEF_COLOUR,
    "hole of the current drilling": DRILL_TRACE_COLOUR,
    "historical hole": HISTORICAL_HOLE_COLOUR,
    "proposed hole, no package colour recorded": PROPOSED_HOLE_COLOUR,
}


def scene_style() -> dict[str, list[float]]:
    """The fixed colours the 3-D view draws in, each as red, green and blue from 0 to 1.

    ``scene_browser.render_scene_html`` writes them into every page, which draws with them
    (``SceneStyle``), so the view and the standard its colours are tested against are one.
    """

    colours = {
        "glow": DEPOSIT_GLOW_COLOUR,
        "relief": RELIEF_COLOUR,
        "selection_rim": SELECTION_RIM_COLOUR,
        "selection_line": SELECTION_ACCENT_COLOUR,
        "boundary": LICENCE_BOUNDARY_SCENE_COLOUR,
        "measure": MEASURE_COLOUR,
        "outline_fallback": OUTLINE_FALLBACK_COLOUR,
        "doi_line": DOI_LINE_COLOUR,
        "backdrop": BACKDROP_COLOUR,
    }
    return {
        key: [round(channel, 6) for channel in hex_to_rgb(colour)]
        for key, colour in colours.items()
    }


def deposit_colour(model: str | None, *, barren: bool = False) -> str:
    """The colour a deposit model is drawn in (:data:`DEPOSIT_MODEL_COLOURS`), or
    :data:`DEPOSIT_BARREN_COLOUR` for barren ground. A model the standard names no colour for is
    refused, so a new model of the catalogue is given one before anything draws it."""

    if barren:
        return DEPOSIT_BARREN_COLOUR
    if model not in DEPOSIT_MODEL_COLOURS:
        raise ValueError(
            f"deposit model {model!r} has no colour in color_ramps.DEPOSIT_MODEL_COLOURS"
        )
    return DEPOSIT_MODEL_COLOURS[str(model)]


#: The fill of a deposit-hypothesis body in every 3-D view, by the quantity of the model it was
#: found in, one colour per quantity (the owner's choice of 7 December 2026). A body filled in its
#: leading deposit model's colour made hue mean two things in one view: on a shell or a section
#: it says what was measured and how much, on a body which deposit type a run ranks first, so a
#: chargeable body in a sea green read as anything but chargeability. Filled by its quantity, a
#: body's hue says what was measured, as a shell's does; its leading deposit model is named in
#: its colour on the body's label, details, the legend and the layer tree
#: (:data:`DEPOSIT_MODEL_COLOURS`), and the page fills the bodies in it only when the reader asks.
#:
#: The fill says the quantity and not a value: every body is the high ground of its model (its
#: 90th percentile or the model's floor, ``body_inventory``), so each colour is taken from the
#: high end of its quantity's palette in this standard, where a strong anomaly of that quantity
#: lies on its shells and sections:
#:
#: - chargeability: plasma's yellow end, the IP sections' anomalous yellow;
#: - magnetic (susceptibility and magnetisation amplitude): the geophysics rainbow's red,
#:   softened, so it is no alarm red;
#: - resistivity and conductivity: viridis's green. No deposit-hypotheses run yet scores a body
#:   in a resistivity model; the colour is kept for the first one.
#:
#: Each was brought into the band the solids share (:func:`solid_colour`) and searched there,
#: within a hue window that keeps its palette's intent (OKLCH 94 to 114 degrees for the yellow,
#: 18 to 40 for the red, 128 to 160 for the green), for the largest smallest CIEDE2000 to the
#: other two, to every colour the view keeps for one meaning (:data:`RESERVED_SCENE_COLOURS`), to
#: the trench brown, the proposed trenches' colour, the licence boundary's line (red when they
#: were searched, black since 9 December 2026, :data:`LICENCE_BOUNDARY_SCENE_COLOUR`) and the
#: backdrop's two ends (the slate gradient the view drew then, #4a5868 and #1b222a), for normal
#: vision and for protan and deutan vision as Machado, Oliveira and Fernandes (2009) simulate it.
#: The red, the nearest to anything, was then searched again among the sRGB codes about it, since
#: rounding to a code moves a colour by a few tenths.
#:
#: Measured on sRGB under D65 in CIEDE2000: the yellow and the red 52.4 apart, the yellow and the
#: green 29.3, the red and the green 63.7; for protan vision 41.6, 14.1 and 35.2, for deutan
#: 33.0, 17.2 and 22.6 and for tritan 31.5, 43.3 and 63.3. Each lies 15 or more from everything
#: it was searched against: the yellow 29.0 from the trench brown, the red 15.2 from the
#: boundary's red, the green 17.9 from the proposed holes' aquamarine; for protan and deutan
#: vision 9.5 or more (the red and the barren grey for protan, the red and the relief for deutan
#: at 10.6), and for tritan 8.4 or more (the red and the trench brown). Each lies near its own
#: quantity's high end as a shell or section draws it (the yellow 1.7 from 70 mV/V, the red 5.3
#: from 0.04 SI), which is the intent, but also near some colours of the other scales, which take
#: every hue (the yellow 3.6 from 100,000 ohm m and 5.3 from 0.0025 SI, the green 7.0 from
#: 0.0003 SI and 7.5 from 4,000 ohm m). When the bodies are filled by deposit model, each
#: model's colour is drawn instead, so the fills and the model colours never share the screen
#: as fills; as a label's dot beside a fill, the yellow lies 12.4 from intrusion-related gold,
#: the red 8.4 from the Fe-Zn skarn and the green 3.0 from the Cu-Au skarn.
BODY_FILL_COLOURS = {
    "chargeability": "#f0d03c",
    "magnetic": "#b0545b",
    "resistivity": "#78d694",
}
#: The fill (:data:`BODY_FILL_COLOURS`) each quantity a body may be found in takes: the
#: quantities of the body inventory's models and of the shells.
BODY_FILL_OF = {
    "chargeability": "chargeability",
    "susceptibility": "magnetic",
    "magnetisation amplitude": "magnetic",
    "mvi_amplitude": "magnetic",
    "resistivity": "resistivity",
    "conductivity": "resistivity",
}


def body_fill(quantity: str) -> str:
    """The fill a body found in a model of ``quantity`` takes (a key of
    :data:`BODY_FILL_COLOURS`). A quantity the standard gives no fill is refused, so a body of a
    new kind of model is given one before anything draws it."""

    key = " ".join(str(quantity).strip().casefold().split())
    if key not in BODY_FILL_OF:
        raise ValueError(f"quantity {quantity!r} has no body fill in color_ramps.BODY_FILL_OF")
    return BODY_FILL_OF[key]


def body_fill_colour(quantity: str) -> str:
    """The colour a body found in a model of ``quantity`` is filled in (:func:`body_fill`)."""

    return BODY_FILL_COLOURS[body_fill(quantity)]


def hole_colour(historical: bool) -> str:
    """The colour a drilled hole is drawn in: :data:`HISTORICAL_HOLE_COLOUR` for a hole of the
    historical campaigns, :data:`DRILL_TRACE_COLOUR` for one of the current drilling."""

    return HISTORICAL_HOLE_COLOUR if historical else DRILL_TRACE_COLOUR


@dataclass(frozen=True)
class ShellScale:
    """The fixed scale an inversion's shells are coloured on by their level: ``palette`` (a key
    of :data:`PALETTES`) spread logarithmically from ``minimum`` to ``maximum`` in ``unit``, a
    level beyond either end taking that end's colour."""

    palette: str
    unit: str
    minimum: float
    maximum: float
    basis: str


#: The fixed scales every 3-D view and every QGIS body layer colours an inversion's shells on, by
#: the value of their level (the owner's decision of 4 December 2026): a 0.01 SI susceptibility
#: shell takes the colour 0.01 SI has on the susceptibility scale and a 0.05 SI shell that of
#: 0.05, whichever model, area or licence it comes from, as Seequent's Oasis montaj and Esri's
#: ArcGIS Pro colour an isosurface by its value on its volume's colour scheme. A shell's colour
#: therefore says its value, and two shells of one colour hold the same value.
#:
#: Each scale is the quantity's own palette in this standard. It is logarithmic because each of
#: these properties spans decades in rocks and the levels drawn are steps of a factor (the
#: magnetic levels 0.01, 0.02 and 0.05 SI; percentile levels that differ by a factor between
#: areas), so equal steps of colour are equal factors of the value, the rule ``_LOG`` already
#: applies to resistivity and concentrations. It also comes close to what Oasis montaj shows by
#: default, which spreads a volume's colours over equal areas of its histogram; for a property
#: distributed log-normally that is nearly a logarithmic scale. The limits are fixed, so no view
#: stretches them to its own shells:
#:
#: - susceptibility, magnetisation amplitude and their certainty shells, in SI, on the geophysics
#:   rainbow from 10^-5 to 10^-1 SI: from the weakest rocks (quartz, carbonate and most
#:   sediments lie near 10^-5 SI) to rock with a few per cent of magnetite (Hunt, Moskowitz and
#:   Banerjee 1995, AGU Reference Shelf 3; Clark and Emerson 1991, Exploration Geophysics 22,
#:   547-555), so the declared levels 0.01, 0.02 and 0.05 SI lie at 0.75, 0.83 and 0.93 of the
#:   rainbow, orange to red to crimson, hotter inwards, as the highs they sit under on the field
#:   maps;
#: - chargeability, in mV/V, on plasma from 1 to 100 mV/V: from a barely polarisable background
#:   to strongly sulphidic ground, two decades about the thresholds the IP fits find (5 to 17
#:   mV/V at Nudengiin Khar, 60 to 73 at Tsagaan Del's strongest), weak ground violet to magenta,
#:   moderate rose to coral and strong the IP sections' anomalous yellows;
#: - resistivity, in ohm m, on viridis from 1 to 100,000 ohm m, the span of the rocks in
#:   Palacky's (1987) chart (Electromagnetic Methods in Applied Geophysics 1, SEG, 53-129), and a
#:   joint IP model's conductors on the same scale by their resistivity (1000 over their
#:   conductivity in mS/m), so one colour is one resistivity whether its shell bounds a conductor
#:   or a resistor; the more conductive the darker, as on the resistivity sections.
#:
#: A 3-D view's IP sections are drawn on these scales too, unless the reader asks for each
#: section's own stretch, so a section's colour and a shell's say the same value; the 2-D
#: packages, their sections and every map image keep their own stretches. A shell, and a value
#: on a view's section, is drawn in its value's colour brought into the band the deposit bodies
#: share (:func:`solid_colour`, :func:`shell_scale_band`).
SHELL_SCALES = {
    "susceptibility": ShellScale(
        "susceptibility",
        "SI",
        1e-5,
        1e-1,
        "logarithmic, 10^-5 to 10^-1 SI: the weakest rocks to a few per cent magnetite "
        "(Hunt, Moskowitz and Banerjee 1995; Clark and Emerson 1991)",
    ),
    "chargeability": ShellScale(
        "chargeability",
        "mV/V",
        1.0,
        100.0,
        "logarithmic, 1 to 100 mV/V: a barely polarisable background to strongly sulphidic "
        "ground (judgement)",
    ),
    "resistivity": ShellScale(
        "resistivity",
        "ohm m",
        1.0,
        1e5,
        "logarithmic, 1 to 100,000 ohm m: the span of rock resistivities in Palacky (1987)",
    ),
}
#: The scale each shell quantity takes (:data:`SHELL_SCALES`).
SHELL_SCALE_OF = {
    "susceptibility": "susceptibility",
    "mvi_amplitude": "susceptibility",
    "chargeability": "chargeability",
    "resistivity": "resistivity",
    "conductivity": "resistivity",
}
#: The units a level may be stated in for each scale, and the factor that turns it into the
#: scale's unit. A conductivity is turned into its resistivity (``shell_scale_value``).
_SHELL_UNITS = {
    "susceptibility": {"si": 1.0},
    "chargeability": {"mv/v": 1.0},
    "resistivity": {"ohm m": 1.0, "ohm-m": 1.0, "ohm·m": 1.0, "ω·m": 1.0, "ohm_m": 1.0},
}
_CONDUCTIVITY_UNITS = {"ms/m": 1e-3, "s/m": 1.0}
#: Where on the chargeability's palette a joint IP model's two classes of chargeable ground are
#: drawn: the conductive kind deep violet, the resistive kind rose. They are classes, not values
#: (their level is one times the fit's chargeable threshold), so they keep these places whatever
#: the threshold; both are chargeable ground and so stay on the chargeability's palette.
SHELL_CLASS_POSITIONS = {"chargeable_conductive": 0.18, "chargeable_resistive": 0.56}


def shell_scale_value(quantity: str, level: float, unit: str | None) -> float:
    """``level`` in its scale's unit; a conductivity as the resistivity it is. A level that
    names no unit is in its quantity's usual one (mS/m for a conductivity, else its scale's)."""

    key = str(quantity).casefold()
    if unit is None:
        unit = "mS/m" if key == "conductivity" else SHELL_SCALES[SHELL_SCALE_OF[key]].unit
    stated = " ".join(str(unit).strip().casefold().split())
    if key == "conductivity":
        if stated not in _CONDUCTIVITY_UNITS:
            raise ValueError(f"a conductivity shell's level is in mS/m or S/m, not {unit!r}")
        siemens = float(level) * _CONDUCTIVITY_UNITS[stated]
        return 1.0 / siemens if siemens > 0 else math.inf
    units = _SHELL_UNITS[SHELL_SCALE_OF[key]]
    if stated not in units:
        scale_unit = SHELL_SCALES[SHELL_SCALE_OF[key]].unit
        raise ValueError(f"a {quantity} shell's level is in {scale_unit}, not {unit!r}")
    return float(level) * units[stated]


def shell_scale_position(quantity: str, level, unit: str | None = None) -> float:
    """Where ``level`` (in ``unit``) lies on its quantity's shell scale, 0 to 1, a level beyond
    either end at that end. A quantity without a shell scale, or a level that is no finite
    number, is refused."""

    key = str(quantity).casefold()
    if key not in SHELL_SCALE_OF:
        raise ValueError(f"{quantity!r} has no shell scale in color_ramps.SHELL_SCALES")
    if level is None or not math.isfinite(float(level)):
        raise ValueError(f"a {quantity} shell needs a finite level to be coloured by")
    scale = SHELL_SCALES[SHELL_SCALE_OF[key]]
    value = shell_scale_value(key, float(level), unit)
    if value <= 0:
        return 0.0
    if math.isinf(value):
        return 1.0
    low, high = math.log10(scale.minimum), math.log10(scale.maximum)
    return min(max((math.log10(value) - low) / (high - low), 0.0), 1.0)


def shell_scale_colour(quantity: str, level, unit: str | None = None) -> RGB:
    """The colour ``level`` has on its quantity's shell scale (:data:`SHELL_SCALES`), exactly as
    the scale's palette gives it."""

    scale = SHELL_SCALES[SHELL_SCALE_OF[str(quantity).casefold()]]
    return sample(scale.palette, shell_scale_position(quantity, level, unit))


#: How many colours a shell scale's band holds (:func:`shell_scale_band`), as many as the lookup
#: tables :func:`colourize` paints a stretched image with, so an image on a shell scale is
#: coloured as finely as one on its own stretch.
SHELL_BAND_SIZE = 257
#: How many of those colours a view's legend draws a shell scale's bar with, evenly along it.
SHELL_BAR_COLOURS = 33
_SUPERSCRIPT = str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹")


@lru_cache(maxsize=8)
def shell_scale_band(name: str) -> np.ndarray:
    """The shell scale ``name`` (:data:`SHELL_SCALES`) as the 3-D view draws values on it, a
    ``(257, 3)`` uint8 table: its palette at evenly spaced positions, each brought into the
    solids' band (:func:`solid_colour`), so a value on a section or a legend's bar has the colour
    a shell at that level is drawn in."""

    scale = SHELL_SCALES[name]
    colours = [solid_colour(colour) for colour in sample_colours(scale.palette, SHELL_BAND_SIZE)]
    return np.clip(np.round(np.asarray(colours, dtype=float) * 255.0), 0, 255).astype(np.uint8)


def shell_scale_positions(values, quantity: str, unit: str | None = None):
    """Where each of ``values`` (of ``quantity``, in ``unit``) lies on its quantity's shell
    scale, 0 to 1, as :func:`shell_scale_position` places one level: a value beyond either end
    at that end, zero and below at the low end (a chargeability of zero lies below the scale's
    1 mV/V as one of 0.5 does), and a value that is no finite number masked."""

    key = str(quantity).casefold()
    if key not in SHELL_SCALE_OF:
        raise ValueError(f"{quantity!r} has no shell scale in color_ramps.SHELL_SCALES")
    scale = SHELL_SCALES[SHELL_SCALE_OF[key]]
    array = np.ma.masked_invalid(np.ma.asarray(values, dtype=float))
    positive = np.ma.where(array > 0, array, 1.0)
    # A conductivity is drawn at the resistivity it is, the inverse of its value in S/m, so the
    # unit's factor is read from a level of one and applied before the inversion; a conductivity
    # of zero is an infinite resistivity, at the scale's high end.
    if key == "conductivity":
        scaled = shell_scale_value(key, 1.0, unit) / positive
    else:
        scaled = positive * shell_scale_value(key, 1.0, unit)
    low, high = math.log10(scale.minimum), math.log10(scale.maximum)
    positions = (np.ma.log10(scaled) - low) / (high - low)
    positions = np.ma.where(array > 0, positions, 1.0 if key == "conductivity" else 0.0)
    return np.ma.clip(positions, 0.0, 1.0)


def shell_scale_rgba(values, quantity: str, unit: str | None = None) -> np.ndarray:
    """``values`` (of ``quantity``, in ``unit``) coloured on the quantity's shell scale in the
    colours the view draws its shells in (:func:`shell_scale_band`), RGBA uint8 of the values'
    shape plus one axis; a value that is no finite number is transparent."""

    positions = shell_scale_positions(values, quantity, unit)
    band = shell_scale_band(SHELL_SCALE_OF[str(quantity).casefold()])
    rgb = band[np.round(positions.filled(0.0) * (SHELL_BAND_SIZE - 1)).astype(int)]
    alpha = np.where(np.ma.getmaskarray(positions), 0, 255).astype(np.uint8)
    return np.concatenate((rgb, alpha[..., None]), axis=-1)


def _decade_text(power: int) -> str:
    """A decade as a legend writes it: 1, 10, 100 and 1000 in full, others as a power of ten."""

    return str(10**power) if 0 <= power <= 3 else f"10{str(power).translate(_SUPERSCRIPT)}"


def shell_scale_legend(name: str) -> dict:
    """What a view's legend draws of the shell scale ``name``: its bar's colours as the solids
    draw them, evenly from its minimum to its maximum, its unit, limits, palette and basis, and a
    tick at each whole decade between them, with its value, its place along the bar (0 to 1) and
    its text. ``band`` is the whole band the view colours a value on the scale from
    (:func:`shell_scale_band`), its red, green and blue bytes as base64 text, which a section and
    a volume read as :func:`shell_scale_rgba` does."""

    scale = SHELL_SCALES[name]
    band = shell_scale_band(name)
    picked = np.round(np.linspace(0, SHELL_BAND_SIZE - 1, SHELL_BAR_COLOURS)).astype(int)
    low, high = math.log10(scale.minimum), math.log10(scale.maximum)
    return {
        "scale": name,
        "version": STYLE_VERSION,
        "palette": PALETTE_NAMES[scale.palette],
        "unit": scale.unit,
        "minimum": scale.minimum,
        "maximum": scale.maximum,
        "normalization": "log",
        "basis": scale.basis,
        "colours": ["#{:02x}{:02x}{:02x}".format(*band[index]) for index in picked],
        "band": base64.b64encode(band.tobytes()).decode("ascii"),
        "decades": [
            {
                "value": 10.0**power,
                "position": (power - low) / (high - low),
                "text": _decade_text(power),
            }
            for power in range(math.ceil(low - 1e-9), math.floor(high + 1e-9) + 1)
        ],
    }


#: Matplotlib's categorical palettes for classes without a legend of their own: the first up to
#: ten classes, the second beyond.
CATEGORICAL_PALETTES = ("tab10", "tab20")
#: The units of a licence's delivered geological maps, one fixed qualitative sequence of 60
#: colours (Matplotlib's tab20, tab20b and tab20c in turn) taken in the sorted order of the union
#: of the unit codes of every map declared for the licence (:func:`geology_unit_colours`), so a
#: code has one colour on every map, sheet, project and view and a rerun never reorders them.
#: Filled under the data at ``GEOLOGY_UNDERLAY_ALPHA``.
GEOLOGY_PALETTES = ("tab20", "tab20b", "tab20c")
GEOLOGY_UNDERLAY_ALPHA = 0.35


def _published_ramp(palette: Palette) -> tuple[Stop, ...]:
    from matplotlib.colors import LinearSegmentedColormap

    positions = np.linspace(0.0, 1.0, 257)
    source = (
        LinearSegmentedColormap.from_list(palette.colormap, list(palette.table))
        if palette.table
        else matplotlib.colormaps[palette.colormap]
    )
    low, high = palette.portion
    sampled = (
        source.resampled(257)(positions)
        if palette.portion == (0.0, 1.0)
        else source(low + (high - low) * positions)
    )
    encoded = [
        "#" + "".join(f"{round(channel * 255):02x}" for channel in row) for row in sampled[:, :3]
    ]
    if palette.cyclic:
        encoded[-1] = encoded[0]
    return tuple(
        (float(position), colour) for position, colour in zip(positions, encoded, strict=True)
    )


RAMPS = {key: _published_ramp(palette) for key, palette in PALETTES.items()}


#: The percentiles every data-driven display stretch spans.
STRETCH_PERCENTILES = (2.0, 98.0)


@dataclass(frozen=True)
class QuantityStyle:
    """How one quantity is coloured.

    ``symmetric`` centres a diverging palette on physical zero, the only centre a diverging
    palette is drawn about.
    """

    quantity: str
    ramp: str
    normalization: Literal["linear", "symmetric", "log", "cyclic"]
    unit: str = "unrecorded"

    def __post_init__(self):
        if not self.quantity or not self.unit or self.ramp not in RAMPS:
            raise ValueError("quantity, unit and a registered palette are required")
        if self.normalization not in {"linear", "symmetric", "log", "cyclic"}:
            raise ValueError("unsupported colour normalization")
        if (self.normalization == "symmetric") != PALETTES[self.ramp].diverging:
            raise ValueError("a diverging palette is drawn about a centre, and only it is")
        if (self.normalization == "cyclic") != PALETTES[self.ramp].cyclic:
            raise ValueError("a cyclic palette draws a cyclic quantity, and only it does")


#: Every quantity the products draw, by the palette of its kind of data. A quantity not listed
#: is a magnitude (probabilities, persistence, belief, kriging variances, satellite indices,
#: total fields, depths, counts) and takes ``magnitude``.
_QUANTITIES_BY_PALETTE: dict[str, tuple[str, ...]] = {
    # Signed about a physical zero: the magnetic derivatives, MVI components, inversion
    # residuals, kriged normal scores (zero at the population's declustered median) and the
    # zonation proximity index (their average, signed so that positive reads proximal).
    "signed_geophysics": (
        "signed",
        "magnetic_residual",
        "first_vertical_derivative",
        "vertical_derivative",
        "1vd",
        "second_vertical_derivative",
        "2vd",
        "tilt",
        "tilt_derivative",
        # Relative: zero-mean within its grid, positive over sources magnetised like the field.
        "pseudo_gravity",
        "mvi_x",
        "mvi_y",
        "mvi_z",
        # The signed projection of the magnetisation on the inducing field.
        "mvi_parallel",
        "residual",
        "residual_nt",
        "dc_normalised_residual",
        "ip_normalised_residual",
        "normal_score",
        "proximity_index",
    ),
    # Signed relief: elevation minus its neighbourhood mean (the topographic position index and
    # the local relief model), zero where a cell stands at that mean, and curvature, zero where
    # the surface does not bend in that direction. Neither zero means level ground.
    "signed_terrain": (
        "curvature",
        "profile_curvature",
        "plan_curvature",
        "local_relief",
        "topographic_position_index",
        "elevation_difference",
    ),
    "susceptibility": (
        "susceptibility",
        "magnetic_susceptibility",
        "susceptibility_si",
        "chi",
        "susceptibility_percentile",
        "mvi_amplitude",
        "mvi_amplitude_percentile",
        "magnetization_amplitude",
        "magnetization_amplitude_si",
        "magnetisation_amplitude",
        # The magnitude of the magnetisation across the inducing field.
        "mvi_perpendicular",
    ),
    # The magnetic field and its potential-field transforms, drawn as exploration maps are: the
    # total and residual field, its reduction to the pole and upward continuations, and the
    # analytic signal and horizontal gradient amplitudes. Their zero is a reference model's level
    # or none at all, so they take a sequential stretch, not a centre.
    "magnetic_field": (
        "total_magnetic_intensity",
        "tmi",
        "magnetic_anomaly",
        "residual_magnetic_field",
        "residual_magnetic_intensity",
        "total_field_anomaly",
        "tmi_anomaly",
        "anomaly_nt",
        "residual_tmi",
        "reduced_to_pole",
        "rtp",
        "rtp_anomaly",
        "upward_continuation",
        "analytic_signal",
        "horizontal_gradient",
    ),
    "chargeability": ("chargeability", "chargeability_mv_v", "apparent_chargeability"),
    # Chargeability over resistivity has the units of a conductivity and spans as many decades
    # as resistivity does, so the conductivity-scaled IP quantities are drawn with resistivity.
    "resistivity": (
        "resistivity",
        "conductivity",
        "electrical_resistivity",
        "electrical_conductivity",
        "apparent_resistivity",
        "resistivity_ohm_m",
        "rho_a_ohm_m",
        "rho_a_predicted_ohm_m",
        "conductivity_s_m",
        "conductivity_ms_m",
        "normalized_chargeability",
        "normalized_chargeability_ms_m",
        "metal_factor",
    ),
    # Laboratory and pXRF concentrations, element ratios and drilled composites.
    "geochemistry": ("concentration", "concentration_ppm", "element_ratio"),
    "elevation": ("elevation", "dem", "dsm", "dtm"),
    "hillshade": ("hillshade", "hillshade_intensity", "intensity"),
    "slope": (
        "slope",
        "slope_angle",
        "roughness",
        "terrain_roughness",
        "tri",
        "terrain_ruggedness",
    ),
    "direction": ("aspect", "aspect_angle", "azimuth", "direction"),
    "magnitude": (
        "probability",
        "exceedance_probability",
        "relative_kriging_variance",
        "persistence",
        "belief",
        "spectral_index",
    ),
}
QUANTITY_PALETTES: dict[str, str] = {
    quantity: palette
    for palette, quantities in _QUANTITIES_BY_PALETTE.items()
    for quantity in quantities
}

#: Quantities skewed over decades, drawn so that equal steps of colour are equal factors of the
#: value: the electrical properties, the conductivity-scaled IP quantities and geochemistry.
_LOG = frozenset((*_QUANTITIES_BY_PALETTE["resistivity"], *_QUANTITIES_BY_PALETTE["geochemistry"]))

#: Colours of the DC/IP resistivity-chargeability class section, keyed by the classes of
#: ``core/ip/section_products.IP_CLASSES``. They come from the same muted family as the
#: categorical geological legends (``core/geology/geology_legend.py``): the strongest class takes
#: the legends' coincidence red, the quiet classes their neutral greys, so a class reads as an
#: interpretation category beside the geology rather than as a value on a ramp.
IP_CLASS_COLOURS = {
    "chargeable_conductive": "#bd3b59",
    "chargeable_resistive": "#ed9b45",
    "weakly_chargeable": "#efc345",
    "low_chargeability": "#ddd8ca",
    "unconstrained": "#9e9e9e",
}


#: Quantities confined to a fixed interval by their definition, displayed on that interval
#: rather than on a stretch of their values so every sheet of one quantity reads alike: the
#: magnetic tilt derivative (an angle in degrees), a probability and a kriging variance relative
#: to its model's sill.
PHYSICAL_LIMITS: dict[str, tuple[float, float]] = {
    "tilt_derivative": (-90.0, 90.0),
    "exceedance_probability": (0.0, 1.0),
    "relative_kriging_variance": (0.0, 1.0),
}
PHYSICAL_LIMITS_BASIS = "fixed physical range of the quantity; outside values saturate"


def _quantity_key(quantity: str) -> str:
    return quantity.strip().casefold().replace(" ", "_")


def physical_limits(quantity: str) -> tuple[float, float] | None:
    """The fixed display interval of ``quantity``, or ``None`` when its values set the stretch."""

    return PHYSICAL_LIMITS.get(_quantity_key(quantity))


def quantity_style(
    quantity: str, *, unit: str = "unrecorded", signed: bool | None = None
) -> QuantityStyle:
    """How ``quantity`` is coloured: its kind's palette and the normalization that kind takes.

    ``signed`` overrides what the quantity's name says about its sign: ``True`` draws values of
    either sign about zero (on the signed geophysics palette unless the quantity has a diverging
    palette of its own), ``False`` draws a quantity whose name says signed as a magnitude.
    """

    key = _quantity_key(quantity)
    ramp = QUANTITY_PALETTES.get(key, "magnitude")
    diverging = PALETTES[ramp].diverging
    if signed is True and not diverging:
        ramp, diverging = "signed_geophysics", True
    elif signed is False and diverging:
        ramp, diverging = "magnitude", False
    if diverging:
        normalization = "symmetric"
    elif key in _LOG:
        normalization = "log"
    elif PALETTES[ramp].cyclic:
        normalization = "cyclic"
    else:
        normalization = "linear"
    return QuantityStyle(quantity, ramp, normalization, unit)


def palette_of(quantity: str, *, signed: bool | None = None) -> str:
    """The registered palette ``quantity`` is drawn with (see :func:`quantity_style`)."""

    return quantity_style(quantity, signed=signed).ramp


def colormap(quantity: str, *, signed: bool | None = None):
    """``quantity``'s palette as a Matplotlib colormap, built from the same stops QGIS and the map
    sheets sample, so a figure drawn with Matplotlib's own normalizations matches them."""

    from matplotlib.colors import ListedColormap

    ramp = palette_of(quantity, signed=signed)
    return ListedColormap(lut(ramp, 257) / 255.0, name=PALETTE_NAMES[ramp])


def categorical_colours(count: int) -> tuple[str, ...]:
    """``count`` colours for classes without a legend of their own, such as lithologies.

    Up to ten classes take Matplotlib's tab10; more take tab20, whose colours repeat beyond
    twenty classes.
    """

    from matplotlib.colors import to_hex

    if count < 0:
        raise ValueError("a class count cannot be negative")
    palette = matplotlib.colormaps[CATEGORICAL_PALETTES[1 if count > 10 else 0]]
    colours = palette(np.arange(palette.N))
    return tuple(to_hex(colours[index % palette.N]) for index in range(count))


def _geology_sequence() -> list[str]:
    from matplotlib.colors import to_hex

    return [
        to_hex(colour)
        for name in GEOLOGY_PALETTES
        for colour in matplotlib.colormaps[name](np.arange(matplotlib.colormaps[name].N))
    ]


def geology_unit_colours(units) -> dict[str, str]:
    """Each unit code and its colour: the codes (the union over every geological map declared
    for a licence) sorted and given :data:`GEOLOGY_PALETTES` in turn, repeating beyond sixty."""

    sequence = _geology_sequence()
    codes = sorted({str(unit) for unit in units})
    return {code: sequence[index % len(sequence)] for index, code in enumerate(codes)}


def logged_unit_colours(codes, mapped) -> dict[str, str]:
    """Colours for unit codes a log records that no declared map holds (``mapped``, the maps'
    codes): sorted and given the geology sequence continued past the maps' own codes, so a logged
    code takes no colour the sequence gives a mapped unit while the two number sixty or fewer.
    A unit its source map colours (``geology_map.unit_colours``) is not compared."""

    sequence = _geology_sequence()
    offset = len({str(unit) for unit in mapped})
    ordered = sorted({str(code) for code in codes})
    return {code: sequence[(offset + index) % len(sequence)] for index, code in enumerate(ordered)}


#: How far apart, in CIEDE2000, a geological unit's colour is set from every other colour a
#: specification's maps give or draw where its source map gives it the colour of another unit of
#: the map (``colour_difference.distinct_colour``). A judgement: Mokrzycki and Tatol (2011,
#: Machine Graphics and Vision 20(4), 383-411) class a colour difference of 5 or more as two
#: different colours to an observer, and the sheets fill the maps at ``GEOLOGY_UNDERLAY_ALPHA``
#: over the relief, which leaves about that share of a difference between two fills (5 / 0.35 is
#: 14.3); 15 is also the drawing standard's floor for two tones to read apart
#: (``tests/test_scene_drawing_standard.py``).
GEOLOGY_DISTINCT = 15.0


@dataclass(frozen=True)
class ColorScale:
    style: QuantityStyle
    minimum: float
    maximum: float
    source_minimum: float | None
    source_maximum: float | None
    limits_basis: str
    finite_count: int
    masked_count: int
    nonpositive_count: int = 0

    def __post_init__(self):
        if (
            not math.isfinite(self.minimum)
            or not math.isfinite(self.maximum)
            or self.maximum <= self.minimum
        ):
            raise ValueError("colour scale needs increasing finite limits")
        if self.normalization == "log" and self.minimum <= 0:
            raise ValueError("logarithmic colour limits must be positive")
        if self.normalization == "symmetric" and self.minimum != -self.maximum:
            raise ValueError("signed comparison limits must be symmetric about zero")
        if min(self.finite_count, self.masked_count, self.nonpositive_count) < 0:
            raise ValueError("colour scale counts cannot be negative")

    @property
    def normalization(self):
        return self.style.normalization

    @property
    def palette(self):
        return self.style.ramp

    @property
    def unit(self):
        return self.style.unit

    @property
    def quantity(self):
        return self.style.quantity

    def as_dict(self) -> dict:
        return {
            "version": STYLE_VERSION,
            "quantity": self.quantity,
            "unit": self.unit,
            "palette": self.palette,
            "palette_name": PALETTE_NAMES[self.palette],
            "palette_version": PALETTE_VERSION,
            "palette_reference": PALETTES[self.palette].reference,
            "normalization": self.normalization,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "center": 0.0 if self.normalization == "symmetric" else None,
            "source_minimum": self.source_minimum,
            "source_maximum": self.source_maximum,
            "limits_basis": self.limits_basis,
            "finite_count": self.finite_count,
            "masked_count": self.masked_count,
            "nonpositive_count": self.nonpositive_count,
            "statistics_scope": "values supplied for this display scale; not total dataset population",
            "nodata": "transparent; distinct from physical zero",
            "nonpositive_policy": "transparent display exclusion; physical values retained"
            if self.normalization == "log"
            else "preserved",
            "palette_stops": [[position, colour] for position, colour in stops(self.palette)],
        }


def color_scale_from_dict(record: dict) -> ColorScale:
    if record.get("version") != STYLE_VERSION or record.get("palette_version") != PALETTE_VERSION:
        raise ValueError(
            "colour scheme or palette version differs; regenerate delivery from unchanged scientific results"
        )
    style = QuantityStyle(
        record["quantity"], record["palette"], record["normalization"], record["unit"]
    )
    result = ColorScale(
        style,
        record["minimum"],
        record["maximum"],
        record.get("source_minimum"),
        record.get("source_maximum"),
        record["limits_basis"],
        record["finite_count"],
        record["masked_count"],
        record.get("nonpositive_count", 0),
    )
    if record != result.as_dict():
        raise ValueError("colour scale metadata differs from its declared palette or normalization")
    return result


def resolve_scale(
    style: QuantityStyle,
    values,
    *,
    comparison_values=(),
    limits: tuple[float, float] | None = None,
) -> ColorScale:
    """The colour scale of ``values`` (and any ``comparison_values``) under ``style``."""

    arrays = [
        np.ma.masked_invalid(np.ma.asarray(item, dtype=float)).ravel()
        for item in (values, *comparison_values)
    ]
    finite = np.concatenate([item.compressed() for item in arrays])
    masked = sum(item.size - item.count() for item in arrays)
    nonpositive = int(np.count_nonzero(finite <= 0)) if style.normalization == "log" else 0
    valid = finite[finite > 0] if style.normalization == "log" else finite
    fixed = physical_limits(style.quantity)
    if limits is not None:
        low, high = map(float, limits)
        basis = "explicit common physical limits; outside values saturate"
    elif fixed is not None:
        low, high = fixed
        basis = PHYSICAL_LIMITS_BASIS
    elif style.normalization == "cyclic":
        low, high = (
            (0.0, 2 * math.pi) if style.unit in {"rad", "radian", "radians"} else (0.0, 360.0)
        )
        basis = "one complete orientation cycle"
    elif not valid.size:
        low, high = (
            (-1.0, 1.0)
            if style.normalization == "symmetric"
            else (1.0, 10.0)
            if style.normalization == "log"
            else (0.0, 1.0)
        )
        basis = "empty valid support; placeholder limits only"
    else:
        low, high = stretch_limits(
            valid, "signed" if style.normalization == "symmetric" else "magnitude"
        )
        basis = (
            "shared finite-data 2nd–98th percentiles; outside values saturate"
            if comparison_values
            else "finite-data 2nd–98th percentiles; outside values saturate"
        )
    return ColorScale(
        style,
        low,
        high,
        float(valid.min()) if valid.size else None,
        float(valid.max()) if valid.size else None,
        basis,
        int(valid.size),
        int(masked),
        nonpositive,
    )


def normalize(values, scale: ColorScale):
    array = np.ma.masked_invalid(np.ma.asarray(values, dtype=float))
    if scale.normalization == "log":
        array = np.ma.masked_less_equal(array, 0)
        normalized = (np.ma.log10(array) - math.log10(scale.minimum)) / (
            math.log10(scale.maximum) - math.log10(scale.minimum)
        )
    elif scale.normalization == "cyclic":
        if scale.quantity.strip().casefold() in {"aspect", "aspect_angle"}:
            array = np.ma.masked_equal(array, -1)
        normalized = np.ma.mod(array - scale.minimum, scale.maximum - scale.minimum) / (
            scale.maximum - scale.minimum
        )
    else:
        normalized = (array - scale.minimum) / (scale.maximum - scale.minimum)
    return np.ma.clip(normalized, 0.0, 1.0)


def colourize(values, scale: ColorScale):
    positions = normalize(values, scale)
    indices = np.round(positions.filled(0) * 256).astype(int)
    rgb = lut(scale.palette, 257)[indices]
    alpha = np.where(np.ma.getmaskarray(positions), 0, 255).astype(np.uint8)
    return np.concatenate((rgb, alpha[..., None]), axis=-1)


def stretch_limits(values, role: str = "magnitude") -> tuple[float, float]:
    """Display limits for ``values``: a ``magnitude`` stretch for a sequential palette, or a
    ``signed`` one for a palette diverging about zero.

    Every role spans the 2nd-98th percentiles of the finite values, so a spike at a block seam or
    an interpolation overshoot cannot squeeze the real range into a couple of colours. A
    ``signed`` quantity then widens that span symmetrically about zero, out to the larger of the
    two percentile magnitudes: zero lands on the diverging ramp's neutral centre, a rise and a
    hollow of equal size get equally strong colours, and the limits always contain the span a
    magnitude stretch of the same values would show.

    With no finite value the limits are (0, 1), or (-1, 1) when signed. A span that collapses to
    a point (a flat field) is widened by a millionth of its value, or of one at zero, because a
    ramp needs a range to spread over.
    """

    array = np.ma.masked_invalid(np.ma.asarray(values, dtype=float))
    finite = array.compressed()
    signed = role == "signed"
    if not finite.size:
        return (-1.0, 1.0) if signed else (0.0, 1.0)
    low, high = (float(value) for value in np.percentile(finite, STRETCH_PERCENTILES))
    if signed:
        bound = max(abs(low), abs(high)) or 1.0
        return -bound, bound
    if high <= low:
        high = low + (abs(low) or 1.0) * 1e-6
    return low, high


def stretch_role(style: QuantityStyle) -> str:
    """The :func:`stretch_limits` role of a quantity drawn with ``style``."""

    return "signed" if style.normalization == "symmetric" else "magnitude"


def hex_to_rgb(colour: str) -> RGB:
    value = colour.lstrip("#")
    if len(value) != 6:
        raise ValueError(f"expected #rrggbb, got {colour!r}")
    return (
        int(value[0:2], 16) / 255.0,
        int(value[2:4], 16) / 255.0,
        int(value[4:6], 16) / 255.0,
    )


def stops(ramp: str | tuple[Stop, ...]) -> tuple[Stop, ...]:
    return RAMPS[ramp] if isinstance(ramp, str) else ramp


def sample(ramp: str | tuple[Stop, ...], position: float) -> RGB:
    """Linearly interpolate the ramp at ``position`` (clamped to 0-1), as it renders in QGIS."""

    if not math.isfinite(position):
        raise ValueError("ramp position must be finite")
    table = stops(ramp)
    position = max(table[0][0], min(table[-1][0], position))
    for (left_pos, left_hex), (right_pos, right_hex) in zip(table, table[1:], strict=False):
        if position <= right_pos:
            if right_pos == left_pos:
                return hex_to_rgb(right_hex)
            weight = (position - left_pos) / (right_pos - left_pos)
            left, right = hex_to_rgb(left_hex), hex_to_rgb(right_hex)
            return (
                left[0] + (right[0] - left[0]) * weight,
                left[1] + (right[1] - left[1]) * weight,
                left[2] + (right[2] - left[2]) * weight,
            )
    return hex_to_rgb(table[-1][1])


def class_colours(ramp: str, count: int) -> tuple[RGB, ...]:
    """One colour for each of ``count`` ordered classes: the ramp sampled at each class's
    middle, so the lowest class is not the ramp's very end (viridis' near-black purple, lost on a
    dark page) and the classes are evenly spaced along it."""

    if count < 2:
        raise ValueError("ordered classes need at least two colours")
    return tuple(sample(ramp, (index + 0.5) / count) for index in range(count))


@lru_cache(maxsize=64)
def sample_colours(ramp: str | tuple[Stop, ...], count: int) -> tuple[RGB, ...]:
    """``count`` evenly spaced samples, for legends that draw the ramp as a bar of segments."""

    if count < 2:
        raise ValueError("a ramp bar needs at least two samples")
    return tuple(sample(ramp, index / (count - 1)) for index in range(count))


def lut(ramp: str | tuple[Stop, ...], count: int = 256):
    """The ramp as a ``(count, 3)`` uint8 lookup table, for colouring arrays pixel by pixel."""

    colours = sample_colours(ramp, count)
    return np.clip(np.round(np.asarray(colours, dtype=float) * 255.0), 0, 255).astype(np.uint8)


#: sRGB (linear) to LMS and LMS (cube-rooted) to OKLab: Ottosson (2020), "A perceptual color
#: space for image processing", the space the colours of the 3-D view's solids are set in.
_OKLAB_LMS = np.array(
    [
        [0.4122214708, 0.5363325363, 0.0514459929],
        [0.2119034982, 0.6806995451, 0.1073969566],
        [0.0883024619, 0.2817188376, 0.6299787005],
    ]
)
_OKLAB_LAB = np.array(
    [
        [0.2104542553, 0.7936177850, -0.0040720468],
        [1.9779984951, -2.4285922050, 0.4505937099],
        [0.0259040371, 0.7827717662, -0.8086757660],
    ]
)


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _encoded(channel: float) -> float:
    channel = min(max(channel, 0.0), 1.0)
    return 12.92 * channel if channel <= 0.0031308 else 1.055 * channel ** (1 / 2.4) - 0.055


def oklch(colour: str | RGB) -> tuple[float, float, float]:
    """A colour's OKLCH: OKLab lightness 0 to 1, chroma, and hue in degrees."""

    rgb = hex_to_rgb(colour) if isinstance(colour, str) else colour
    lms = _OKLAB_LMS @ np.array([_linear(float(channel)) for channel in rgb])
    lightness, a, b = _OKLAB_LAB @ np.cbrt(lms)
    return float(lightness), float(math.hypot(a, b)), float(math.degrees(math.atan2(b, a)) % 360)


def _oklch_linear(lightness: float, chroma: float, hue: float) -> np.ndarray:
    radians = math.radians(hue)
    lab = np.array([lightness, chroma * math.cos(radians), chroma * math.sin(radians)])
    return np.linalg.solve(_OKLAB_LMS, np.linalg.solve(_OKLAB_LAB, lab) ** 3)


def from_oklch(lightness: float, chroma: float, hue: float) -> RGB:
    """The sRGB colour of an OKLCH one. One beyond sRGB keeps its lightness and hue and takes the
    most chroma sRGB holds there, so a hue is never shifted to fit."""

    def inside(c: float) -> bool:
        linear = _oklch_linear(lightness, c, hue)
        return bool(np.all(linear >= -1e-7) and np.all(linear <= 1 + 1e-7))

    if not inside(chroma):
        low, high = 0.0, chroma
        for _ in range(40):
            middle = (low + high) / 2
            low, high = (middle, high) if inside(middle) else (low, middle)
        chroma = low
    red, green, blue = (_encoded(float(value)) for value in _oklch_linear(lightness, chroma, hue))
    return red, green, blue


#: How a shell's colour is drawn on a solid of the 3-D view and on its QGIS layer
#: (:func:`solid_colour`): its OKLab lightness pulled a quarter of the way toward 0.70 and held
#: between 0.56 and 0.86, and its OKLCH chroma held at or below 0.16, the ceiling of the deposit
#: bodies' band (:data:`DEPOSIT_MODEL_COLOURS`). The hue is kept, so a shell still reads as its
#: value's colour on its scale, the hues keep the ramp's order and nested levels still step
#: clearly (0.01 to 0.02 SI 13.7 CIEDE2000, 0.02 to 0.05 SI 16.8). The ramps' darkest and most
#: saturated ends are what looks jarring on a large lit solid (the owner on the susceptibility's
#: red, 4 December 2026): at full chroma the rainbow's reds and plasma's violets outshout every
#: deposit body, and the darkest colours sink into the dark backdrop once shaded. So a shell is
#: not drawn in the exact colour its value has on a map; no map shares its scale anyway, since
#: maps keep their own stretches, and a view's section drawn on the shell scale takes the band's
#: colours too (:func:`shell_scale_band`), so its colours match the shells'.
SOLID_LIGHTNESS_CENTRE = 0.70
SOLID_LIGHTNESS_PULL = 0.25
SOLID_LIGHTNESS_RANGE = (0.56, 0.86)
SOLID_CHROMA_CEILING = 0.16


def solid_colour(colour: str | RGB) -> RGB:
    """``colour`` as a large lit solid of the 3-D view draws it: the same hue, its lightness
    brought toward the band the deposit bodies share and its chroma no higher than theirs
    (:data:`SOLID_LIGHTNESS_CENTRE`, :data:`SOLID_LIGHTNESS_PULL`, :data:`SOLID_LIGHTNESS_RANGE`,
    :data:`SOLID_CHROMA_CEILING`), so the order of a ramp's hues, low to high, is kept and its
    lightness keeps its order where the ramp's does."""

    lightness, chroma, hue = oklch(colour)
    pulled = lightness + SOLID_LIGHTNESS_PULL * (SOLID_LIGHTNESS_CENTRE - lightness)
    low, high = SOLID_LIGHTNESS_RANGE
    return from_oklch(min(max(pulled, low), high), min(chroma, SOLID_CHROMA_CEILING), hue)
