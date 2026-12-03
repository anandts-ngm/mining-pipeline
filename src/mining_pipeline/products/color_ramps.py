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
:func:`categorical_colours`. The units of a licence's delivered geological maps take
:func:`geology_unit_colours`, in the sorted order of the union of their codes.
"""

from __future__ import annotations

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

STYLE_VERSION = "5.0.0"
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
#: vanish there. It lies 58 from the current holes' magenta; 18.8 from the nearest deposit-model
#: colour (the Cu skarn's green, since greisen's sand became a lavender on 3 December 2026; a
#: hole's stretch inside a deposit body is drawn in that body's colour) and 21 from the barren
#: grey; 27 from the proposed holes' aquamarine; 50 from the proposed
#: trenches' blue; 31 from the coincidence blue, 32 from the trench brown, 50 from the licence
#: boundary's red and 30 from the areas' green; and 27 from YlOrRd, 14 from viridis, 32 from
#: plasma, 15 from the geophysics rainbow, 23 from RdBu_r, 18 from the terrain palette and 14
#: from the hillshade greys and the nearest geology unit colour (tab20c's grey). Every bright colour lies 11 or less from some palette
#: (neon green 10 from viridis and the rainbow's green); the sage gives up saturation for 14 from
#: everything, so it reads quieter than the current holes and is never read as a value.
HISTORICAL_HOLE_COLOUR = "#88a08a"
#: The thin dark rim a trace is drawn with, so it stays legible over bright shells and ground.
DRILL_TRACE_HALO = "#1a0420"
#: The trenches of the record (a drilling specification's trench centre-lines) and the rim of
#: every trench channel a 3-D view cuts into the ground, in every view, sheet and QGIS project:
#: a burnt orange-brown, 32 CIEDE2000 from the historical holes' sage. A trench's logged zones
#: and lithologies keep their own colours.
TRENCH_COLOUR = "#bf731a"
#: Every hole a drill calculation proposes, in every 3-D view, whatever class a hole-value run
#: gives it (resource, exploration or none), which the view names in words: neon aquamarine
#: (the owner's request of 1 December 2026). A proposed hole is drawn as a continuous line, not
#: dashed, so its colour alone tells a planned hole from a drilled one. A search over the sRGB
#: cube on 1 December 2026, against everything a view draws, found it the bright colour farthest
#: (CIEDE2000) from all of it: 58 from the current holes' magenta and 27 from the historical
#: holes' sage; 55 from the trench brown and 66 from a dug trench's unlogged walls and floor; 65
#: from the proposed trenches' blue; 27 from the coincidence blue, 27 from the nearest
#: deposit-model colour, 42 from the barren grey and 26 from the white glow; 78 from the licence
#: boundary's red and 50 from the areas' green; 22 from viridis (resistivity), 37 from plasma
#: (chargeability), 17 from the geophysics rainbow (magnetic drapes and susceptibility), 22 from
#: RdBu_r (magnetic derivatives), 28 from YlOrRd (samples and pXRF classes), 35 from cividis, 25
#: from the hillshade greys, 21 from the terrain palette, 18 from the nearest geology unit colour
#: and 23 from the nearest 3-D shell colour; the rainbow, which spans nearly every hue, and the
#: geology colours are its nearest. The amber an unclassed hole took before lay 6 from the
#: trench brown, and the periwinkle of an exploration hole 10 from the geology colours. The
#: drill packages' green best hole is not kept here: green lies 12 from viridis; a view draws
#: the best hole of each drill calculation wider instead.
PROPOSED_HOLE_COLOUR = "#00ffea"
#: The trenches a drill calculation proposes (``06_designs/Trench_Designs.csv``), in its trench
#: package and every 3-D view, where each is cut into the ground as a channel: every programme
#: trench one electric blue (the owner's request of 30 November 2026; each trench is labelled
#: with its id, so no colour of its own is needed). Searched over the sRGB cube among saturated
#: colours (CIELAB chroma 60 and more, every 8 levels, then every 3 about the best), it lies
#: farthest (CIEDE2000) from everything else a view or sheet draws: 30 from the current holes'
#: magenta and 50 from the historical holes' sage; 65 from the proposed holes' aquamarine; 61
#: from the trench brown that rims a dug trench and 40 from a dug trench's unlogged walls and
#: floor, so a planned trench never reads as a dug one; 32 from
#: the nearest deposit-model colour, 25 from the barren grey and 60 from the white glow; 46 from
#: the coincidence blue; 40, 54 and 55 from the maroon, jade and salmon surveys; 46 from the
#: licence boundary's red and 47 from the areas' green; 37 from YlOrRd, 16 from viridis, 13
#: from plasma and the geophysics rainbow (their blue ends), 18 from RdBu_r, 20 from cividis, 33
#: from the hillshade greys, 37 from the terrain palette, 15 from the nearest geology unit colour
#: and 13 from the nearest 3-D shell colour; 13 from the drill packages' slate blue, their
#: seventh programme hole. Every saturated colour lies 14 or less from something (crimson, drawn
#: before, 8 from YlOrRd, the rainbow, RdBu_r and the geology colours, and for a deuteranope 2 in
#: OKLab x 100 from the trench brown); a trench is labelled with its id wherever it is drawn, so
#: it is never read as a value.
PROPOSED_TRENCH_COLOUR = "#3028ff"
#: The surveys a drill calculation values over the ground that came close to a target
#: (``06_designs/Survey_Options.csv``), in its drill package (the 3-D view proposes no survey),
#: by kind: an IP line maroon, magnetic infill jade and soil infill salmon. They are drawn over
#: the near-miss shading in the persistence palette and the hillshade greys, beside the
#: packages' programme and drilled holes, area outline and historical trenches, so they are
#: kept far (CIEDE2000) from all of these. Maroon: 49 from the current holes' magenta and 57
#: from the historical holes' sage, 94 from the proposed holes' aquamarine, 40 from the proposed
#: trenches' blue, 42 from the trench brown, 78 from the coincidence blue, at least 27 from every
#: other package hole, option, volume and outline colour, 31 from the persistence palette and 23
#: from the greys. Jade: 52 and 16; 29; 54; 44; 39; 22 (the area's dark green outline); 23 and
#: 25. Salmon: 37 and 38; 54; 55; 26; 48; 23 (chocolate); 27 and 22. The three lie at least 54
#: from one another; a recommended survey is labelled with its id, so none is read as a value.
PROPOSED_SURVEY_COLOURS = {"ip": "#550011", "magnetics": "#119966", "soil": "#ffaa99"}
#: The ground a magnetic body and a chargeable body both hold, in every 3-D view: sky blue, far
#: (CIEDE2000) from both kinds of body it joins and from every hole and trench colour: 65 from
#: the susceptibility shells' red, 61 from the magnetisation amplitude's magenta, 59 from the
#: chargeability shells' yellow, 61 and 60 from the chargeable ground's violet and
#: rose, 35 from the conductors' blues and 42 from the resistors' greens; 55 from the current
#: holes' magenta, 31 from the historical holes' sage and 27 from the proposed holes'
#: aquamarine; 46 from the proposed trenches' blue, 53 from the trench brown and 63 from the
#: licence boundary's red. It lies nearer the ground images' palettes (8 from RdBu_r's blues, 14
#: from the geophysics rainbow), which are drawn on the ground and not as solids.
COINCIDENCE_COLOUR = "#40c8ff"
#: Each deposit model's colour on every view, sheet and QGIS project (:func:`deposit_colour`):
#: the bodies a deposit-hypotheses run ranks, in every 3-D view, each in the colour of its
#: leading deposit model whatever its evidence (the owner's requests of 24 and 30 November 2026:
#: the colour says the deposit type, a white glow how strong the evidence is,
#: ``scene_deposits.GLOW_RULE``), and the model ranked first, favoured or top on the deposit
#: maps, hypotheses and checks. Eight of Kelly's (1965, Color Engineering 3(6): 26-27) twenty-two
#: colours of maximum contrast, the light ones (CIELAB L* 45 and above) so that each glows, and
#: three found by search, at least 15.0 CIEDE2000 apart (15.9 the nearest pair, the porphyry's
#: orange and the VMS's red orange). Intrusion-related gold is a pale yellow
#: (the owner, 30 November 2026): Kelly's white, which it took from 27 November, lay 2.5 from the
#: white glow and vanished in it, and his orange yellow 11.8 from the porphyry's orange. Searched
#: over the sRGB cube (every 2 levels) among light yellows (L* 85 and above, hue no greener than
#: the sRGB yellow primary's), it lies farthest from everything a deposit body is drawn beside:
#: 24.3 or more from every other model colour (the Fe-Zn skarn's the nearest), 18.1 from the white
#: glow, 16.3 or more from the chargeability shells' yellows, 42.3 from the barren grey, 67.4
#: from the current holes' magenta, 26.6 from the historical holes' sage, 36.2 from the trench
#: brown and 59 from the proposed trenches' blue. The epithermal's colour is a dark mustard, not
#: Kelly's greenish yellow (#dcd300), which lay 6 to 9 from the chargeability shells' yellows
#: once those took the IP sections' anomalous yellows on 30 November 2026: searched every 3
#: levels among yellows (hue 70 to 115, L* 45 and above), the smallest move (17.7) that keeps it
#: 15.0 from every model colour (16.2 from the Fe-Zn skarn, its nearest) and puts it 15.0 or more
#: from each of those yellows (18.0 from the nearest, plasma's 0.88). Greisen is a lavender, not
#: Kelly's buff (#c2b280), which read as grey beside the shells and the relief (the owner's
#: decision of 3 December 2026: no body is ever grey; its chroma C*ab was 27.7). No Kelly colour
#: left is fit (his purple, red, blue and violet lie below L* 45, his yellow 2.4 and orange yellow
#: 10.0 from the chargeability shells' yellows). Searched every 3 levels over the sRGB cube, then
#: every level about the best, among the colours light enough to glow (L* 45 and above), clearly
#: chromatic (C*ab 45 and above) and keeping 15.0 from every other model colour and 25.5 from the
#: barren grey, it lies farthest from everything a deposit body is drawn beside: 19.4 from the
#: buried intrusion's pink, 19.5 from the porphyry Mo's light blue and from the current holes'
#: magenta, 32.5 or more from every other model colour, 28.4 from the barren grey, 29.3 from the
#: magnetisation amplitude's magenta shells, 30.0 from the white glow, 34.0 from the relief grey
#: and 35 or more from every other shell, hole and trench colour. Without the barren grey's 25.5
#: a violet (#8377ff) lies 21.5 from everything but 21.9 from that grey; the lavender keeps the
#: grey as far from every model colour as before. No hue is left that
#: no shell, hole, trench or line of the view takes, so several lie close to a shell colour
#: (cu_zn_vms 2.9 and the replacement 3.2 from the susceptibility shells' reds, the porphyry 5.1
#: from the IP lines' orange), and the gold lies 0.6 from YlOrRd's pale end, the faintest
#: samples on the ground: a deposit body is told from a shell by its glow, its unlit colour and
#: halo against the shells' matte light and by its label, and the view opens with the shells of
#: its inversion off.
DEPOSIT_MODEL_COLOURS = {
    "porphyry_cu_mo": "#f38400",
    "porphyry_mo": "#a1caf1",
    "buried_intrusion": "#e68fac",
    "cu_au_skarn": "#008856",
    "fe_zn_skarn": "#8db600",
    "polymetallic_vein": "#b3446c",
    "epithermal_ag_au": "#a89300",
    "greisen": "#d0a1fe",
    "intrusion_related_gold": "#fef6bc",
    "cu_zn_vms": "#e25822",
    "pyritic_silicified_replacement": "#f99379",
}
#: Barren ground wherever a deposit model's colour is drawn on the maps and checks: barren
#: ground ranked first, favoured or top on the deposit maps, the hypotheses package's areas and
#: bodies and the deposit check's collars. A dim, cool grey, so it never reads as a target; 25.5
#: CIEDE2000 from every model colour and 12.5 from the terrain's relief grey. The 3-D view draws
#: no body in it, nor in any grey (the owner's decision of 3 December 2026: grey is the relief's
#: alone): a body its run ranks barren ground first for keeps its leading deposit model's colour
#: and is drawn solid like the rest (``scene_deposits.GLOW_RULE``).
DEPOSIT_BARREN_COLOUR = "#6e7276"
#: The glow of a deposit-hypothesis body in the 3-D view, one for every body whatever its colour
#: (the owner's request of 30 November 2026), so the glow says only how strong the evidence is:
#: white, lightening the body toward its silhouette and in a halo around it, as strongly as its
#: band of evidence. The page draws it (``scene_page.ts``, ``GLOW_RGB``).
DEPOSIT_GLOW_COLOUR = "#ffffff"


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


def hole_colour(historical: bool) -> str:
    """The colour a drilled hole is drawn in: :data:`HISTORICAL_HOLE_COLOUR` for a hole of the
    historical campaigns, :data:`DRILL_TRACE_COLOUR` for one of the current drilling."""

    return HISTORICAL_HOLE_COLOUR if historical else DRILL_TRACE_COLOUR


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
    "low_barren": "#ddd8ca",
    "unconstrained": "#9e9e9e",
}


#: Quantities confined to a fixed interval by their definition, displayed on that interval
#: rather than on a stretch of their values so every sheet of one quantity reads alike: the
#: three magnetic edge detectors (angles in degrees, and a cosine), a probability and a
#: kriging variance relative to its model's sill.
PHYSICAL_LIMITS: dict[str, tuple[float, float]] = {
    "tilt_derivative": (-90.0, 90.0),
    "horizontal_tilt_angle": (0.0, 90.0),
    "theta_map": (0.0, 1.0),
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
    code takes no mapped unit's colour while the two number sixty or fewer."""

    sequence = _geology_sequence()
    offset = len({str(unit) for unit in mapped})
    ordered = sorted({str(code) for code in codes})
    return {code: sequence[(offset + index) % len(sequence)] for index, code in enumerate(ordered)}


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
