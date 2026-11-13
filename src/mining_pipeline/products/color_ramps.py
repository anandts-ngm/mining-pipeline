"""Shared scientific colour standard: one published palette per kind of data.

Every quantity a product draws is looked up by name in :data:`QUANTITY_PALETTES`, which gives
it the palette of its kind of data; a quantity not listed there is a magnitude and is drawn on
cividis. Callers ask by quantity (:func:`quantity_style`, :func:`palette_of`, :func:`colormap`),
never by palette name, so one kind of data looks the same on every map, section, QGIS project
and figure.

A diverging palette is used only where its midpoint means something: physical zero for a signed
field, or the median of what is drawn for a magnetic field that keeps a datum
(:data:`_DATUM_CENTRED`). No numerical observation is transformed by these display rules.
Classes with their own legends (alteration, mineralization, IP classes, mineral-system classes,
chronostratigraphic ages) keep them; lithological classes without one take
:func:`categorical_colours`. The units of a licence's delivered geological maps take
:func:`geology_unit_colours`, in the sorted order of the union of their codes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import matplotlib
import numpy as np

RGB = tuple[float, float, float]
Stop = tuple[float, str]

STYLE_VERSION = "3.0.0"
PALETTE_VERSION = f"matplotlib-{matplotlib.__version__}"
PALETTE_REFERENCE = "https://matplotlib.org/stable/users/explain/colors/colormaps.html"
COLORBREWER_REFERENCE = "https://colorbrewer2.org/"


@dataclass(frozen=True)
class Palette:
    """One registered palette: a Matplotlib colormap, or the stated ``portion`` of one.

    A ``diverging`` palette has a neutral middle and is drawn only about a meaningful centre; a
    ``cyclic`` palette ends where it starts.
    """

    colormap: str
    reference: str = PALETTE_REFERENCE
    portion: tuple[float, float] = (0.0, 1.0)
    diverging: bool = False
    cyclic: bool = False

    @property
    def name(self) -> str:
        low, high = self.portion
        return self.colormap if self.portion == (0.0, 1.0) else f"{self.colormap} {low:g}-{high:g}"


#: The registered palettes, keyed by the kind of data each one draws.
PALETTES = {
    "signed_geophysics": Palette("RdBu_r", COLORBREWER_REFERENCE, diverging=True),
    "signed_terrain": Palette("BrBG", COLORBREWER_REFERENCE, diverging=True),
    "susceptibility": Palette("inferno"),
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
    # for every element. Resistivity also takes viridis, so a view names the element and its
    # unit wherever it draws these classes.
    "element_classes": Palette("viridis"),
}
PALETTE_NAMES = {key: palette.name for key, palette in PALETTES.items()}

#: The colour of every drill-hole trace in every 3-D view: neon magenta, the sRGB red and blue
#: primaries at full strength. Of the neon colours compared it lies farthest (CIEDE2000) from
#: every palette a view draws data in: 36 from viridis, so a trace never reads as a pXRF class or
#: a resistivity; 20 from plasma (chargeability), 29 from inferno (susceptibility) and RdBu_r
#: (magnetic drapes), 39 from YlOrRd (surface samples), 32 from the terrain and hillshade greys
#: and 13 from the nearest geology unit colour (tab20b's pink). Neon blue lies 11 from RdBu_r and
#: 9 from the geology colours, neon green 11 from viridis.
DRILL_TRACE_COLOUR = "#ff00ff"
#: The thin dark rim a trace is drawn with, so it stays legible over bright shells and ground.
DRILL_TRACE_HALO = "#1a0420"
#: The holes a drill calculation proposes, in every 3-D view, by the class a hole-value run gives
#: them: a resource hole neon aquamarine, an exploration hole electric blue, and a hole no
#: hole-value run has classed amber. They are drawn dashed, so a planned path never reads as a
#: drilled one, and each lies far (CIEDE2000) from the drilled traces' magenta and from every
#: palette a view draws data in. Aquamarine: 58 from magenta, 22 from viridis (the pXRF classes
#: and resistivity), 37 from plasma (chargeability), 31 from inferno (susceptibility), 23 from
#: RdBu_r (magnetic drapes), 28 from YlOrRd (surface samples), 26 from the hillshade greys, 21
#: from the terrain palette and 18 from the nearest geology unit colour. Blue: 29, 15, 16, 23,
#: 16, 39, 32, 36 and 13. Amber: 63, 32, 17, 15, 23, 18, 26, 15 and 11. The three lie at least
#: 52 from one another. Only the aquamarine and blue hue families are this far from every data
#: palette, so the drill packages' green best hole is not kept here: green lies 12 from viridis
#: and 28 from the aquamarine; a view draws the best hole of each drill calculation wider
#: instead.
PROPOSED_HOLE_COLOURS = {"resource": "#00ffea", "exploration": "#3341ff", "unclassed": "#b27700"}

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
    positions = np.linspace(0.0, 1.0, 257)
    source = matplotlib.colormaps[palette.colormap]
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

    ``symmetric`` centres a diverging palette on physical zero. ``centred`` centres it on a
    stated value instead, the median of what is drawn, for a field whose zero is a reference
    model's level rather than the local background (see :data:`_DATUM_CENTRED`).
    """

    quantity: str
    ramp: str
    normalization: Literal["linear", "symmetric", "centred", "log", "cyclic"]
    unit: str = "unrecorded"

    def __post_init__(self):
        if not self.quantity or not self.unit or self.ramp not in RAMPS:
            raise ValueError("quantity, unit and a registered palette are required")
        if self.normalization not in {"linear", "symmetric", "centred", "log", "cyclic"}:
            raise ValueError("unsupported colour normalization")
        if (self.normalization in {"symmetric", "centred"}) != PALETTES[self.ramp].diverging:
            raise ValueError("a diverging palette is drawn about a centre, and only it is")
        if (self.normalization == "cyclic") != PALETTES[self.ramp].cyclic:
            raise ValueError("a cyclic palette draws a cyclic quantity, and only it does")


#: Every quantity the products draw, by the palette of its kind of data. A quantity not listed
#: is a magnitude (probabilities, persistence, belief, kriging variances, satellite indices,
#: total fields, depths, counts) and takes ``magnitude``.
_QUANTITIES_BY_PALETTE: dict[str, tuple[str, ...]] = {
    # Signed about zero: magnetic anomalies and their derivatives, MVI components, inversion
    # residuals, kriged normal scores (zero at the population's declustered median) and the
    # zonation proximity index (their average, signed so that positive reads proximal).
    "signed_geophysics": (
        "signed",
        "magnetic_anomaly",
        "magnetic_residual",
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
    # Above or below the surrounding ground, with zero as level ground.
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

#: Magnetic fields that keep a datum: the residual after IGRF removal, its reduction to the pole
#: and its upward continuations. Their zero is the reference model's level, and the regional
#: field it leaves can put a whole block tens of nanotesla below it, so a zero-centred palette
#: would draw the block in one half of the ramp. They are centred on the median of what is
#: drawn instead; the values are unchanged and the centre is stated with the scale.
_DATUM_CENTRED = frozenset({"residual_tmi", "reduced_to_pole", "upward_continuation"})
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
        normalization = "centred" if signed is None and key in _DATUM_CENTRED else "symmetric"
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


def geology_unit_colours(units) -> dict[str, str]:
    """Each unit code and its colour: the codes (the union over every geological map declared
    for a licence) sorted and given :data:`GEOLOGY_PALETTES` in turn, repeating beyond sixty."""

    from matplotlib.colors import to_hex

    sequence = [
        to_hex(colour)
        for name in GEOLOGY_PALETTES
        for colour in matplotlib.colormaps[name](np.arange(matplotlib.colormaps[name].N))
    ]
    codes = sorted({str(unit) for unit in units})
    return {code: sequence[index % len(sequence)] for index, code in enumerate(codes)}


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
    #: The value the diverging palette's neutral middle stands for, on a ``centred`` scale.
    center: float | None = None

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
        if self.normalization == "centred":
            if self.center is None or not math.isfinite(self.center):
                raise ValueError("a centred colour scale needs a finite centre")
            middle = (self.minimum + self.maximum) / 2.0
            if abs(middle - self.center) > 1e-9 * max(1.0, abs(self.maximum - self.minimum)):
                raise ValueError("centred colour limits must be symmetric about the centre")
        elif self.center is not None:
            raise ValueError("only a centred colour scale records a centre")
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
            "center": 0.0 if self.normalization == "symmetric" else self.center,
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
        record.get("center") if record["normalization"] == "centred" else None,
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
    center: float | None = None,
) -> ColorScale:
    """The colour scale of ``values`` (and any ``comparison_values``) under ``style``.

    A ``centred`` style is centred on ``center`` when given and otherwise on the median of the
    finite values, and spans the 2nd-98th percentiles widened to be symmetric about it.
    """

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
            if style.normalization in {"symmetric", "centred"}
            else (1.0, 10.0)
            if style.normalization == "log"
            else (0.0, 1.0)
        )
        basis = "empty valid support; placeholder limits only"
    elif style.normalization == "centred":
        middle = float(np.median(valid)) if center is None else float(center)
        p_low, p_high = (float(v) for v in np.percentile(valid, STRETCH_PERCENTILES))
        half = max(abs(p_low - middle), abs(p_high - middle)) or max(abs(middle), 1.0) * 1e-6
        low, high = middle - half, middle + half
        basis = (
            f"2nd-98th percentiles widened to be symmetric about the "
            f"{'median' if center is None else 'stated centre'} ({middle:.4g} {style.unit}); "
            "outside values saturate"
        )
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
        (low + high) / 2.0 if style.normalization == "centred" else None,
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
