"""The colours the drillhole package draws with, and its GeoPackage layers drawn in them.

The sheets (``products.drill_database_package``) and the layers share one vocabulary: the dark
trace, the logged lithologies in tab20's light colours first and, past its twenty colours, the
same colours again under a pattern (a dashed line in the layers), a logged feature's levels
light to dark on the shared magnitude ramp, and each alteration assemblage in its own colour.
The layers are what the sheets draw, as 3-D lines along each hole's trace
(``drill_database.interval_lines``, the database's own builder) or points on it, each table with
the style its sheet draws it in, so a QGIS user sees the colours of the paper.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from matplotlib.patheffects import withStroke
from matplotlib.text import Text

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.products import color_ramps, map_sheets, package_outputs
from mining_pipeline.products import drill_model_agreement as agreement

if TYPE_CHECKING:
    from mining_pipeline.products.drill_database_package import _Context

__all__ = [
    "AGREEMENT_COLOURS",
    "FEATURE_GROUPS",
    "LITHOLOGY_HATCHES",
    "TRACE_COLOUR",
    "IntervalName",
    "LithologyStyle",
    "assemblage_status",
    "element_ranges",
    "hole_rows",
    "layers",
    "level_colours",
    "lithology_column",
    "lithology_labels",
    "lithology_names",
    "lithology_styles",
    "rock_class_column",
]

#: A hole's trace and collar. The database holds the current drilling (its holes are the view's
#: ``current`` ones), so they take the current holes' colour everywhere they are drawn.
TRACE_COLOUR = color_ramps.hole_colour(False)
#: A structure measured down a hole: a dark mark ringed white over the trace.
STRUCTURE_COLOUR = "#222222"

#: The groups of logged features, in the order their columns are drawn.
FEATURE_GROUPS = ("state", "alteration", "mineral")

#: How a hole stands to its area's deposit hypothesis (``drill_model_agreement``): the model
#: check's green and orange for agreeing and not, purple between them for a related type, and
#: grey where there is no area to compare with.
AGREEMENT_COLOURS = {
    agreement.SAME: "#1b9e77",
    agreement.RELATED: "#7570b3",
    agreement.DIFFERENT: "#d95f02",
    agreement.BARREN: "#ffffff",
    agreement.NO_HYPOTHESIS: "#bdbdbd",
}


def hole_rows(table: pd.DataFrame, hole: str) -> pd.DataFrame:
    """The rows of ``table`` that belong to ``hole``; none where the table names no hole."""

    if table.empty or "hole_id" not in table:
        return table.iloc[0:0]
    return table[table.hole_id.astype(str) == hole]


def level_colours(top: int) -> dict[int, str]:
    """A colour per level of a logged scale: the lowest (none logged) pale grey, the others from
    light to dark on the shared magnitude ramp."""

    from matplotlib.colors import to_hex

    colours = {0: "#eeeeee"}
    if top >= 1:
        ramp = color_ramps.sample_colours("magnitude", max(top, 2))[::-1]
        colours |= {level: to_hex(ramp[level - 1]) for level in range(1, top + 1)}
    return colours


def lithology_labels(geology: pd.DataFrame) -> pd.Series:
    """Each logged interval's lithology as the run labels it, blank where it has none."""

    labels = geology.get("label", geology.get("text", pd.Series("", index=geology.index)))
    return labels.astype("string").fillna("").str.strip()


def lithology_names(geology: pd.DataFrame) -> list[str]:
    if geology.empty:
        return []
    return list(dict.fromkeys(label or "unrecorded" for label in lithology_labels(geology)))


#: The patterns over a strip log's lithology colours, one for each round of the palette: a log
#: of more lithologies than the palette has colours (Nergui Undur's ZHDH2601 logs 29) draws the
#: later ones in the palette's colours again under a pattern, so no two of its lithologies are
#: drawn alike.
LITHOLOGY_HATCHES = (None, "///", "...", "\\\\\\", "xxx")
#: The size of a lithology's name written in its interval, in points.
LITHOLOGY_NAME_PT = 5.0


@dataclass(frozen=True)
class LithologyStyle:
    """How one lithology of a strip log is drawn: its colour and the pattern over it, if any."""

    colour: str
    hatch: str | None = None


def lithology_styles(names: Sequence[str]) -> dict[str, LithologyStyle]:
    """A style per lithology of a strip log, in the order logged: tab20's light colours, then its
    strong ones, then the same colours again under each pattern of :data:`LITHOLOGY_HATCHES`
    in turn, so every lithology of the log is drawn unlike every other."""

    palette = color_ramps.categorical_colours(20)
    light_first = [*palette[1::2], *palette[0::2]]
    return {
        name: LithologyStyle(
            light_first[index % len(light_first)],
            LITHOLOGY_HATCHES[index // len(light_first) % len(LITHOLOGY_HATCHES)],
        )
        for index, name in enumerate(names)
    }


# ---- columns --------------------------------------------------------------------------------
def lithology_column(axes, geology: pd.DataFrame, names: list[str], length: float) -> list:
    """A hole's logged intervals in their lithology's style (:func:`lithology_styles`), each
    named in full inside its interval where the interval, as finally drawn, holds every line of
    the name; returns the legend's patches, each with the lithology's whole name, for a key that
    wraps them (:func:`map_sheets.key_under`): two names cut alike would read as one."""

    from matplotlib.patches import Patch

    from mining_pipeline.products import package_frame

    labels = lithology_labels(geology)
    styles = lithology_styles(names)
    axes.set_xlim(0, 1)
    # The names are wrapped to the column's width less a margin either side.
    room = 0.92 * axes.get_position().width * axes.figure.get_figwidth()
    for (start, end), label in zip(
        geology[["from_m", "to_m"]].to_numpy(float), labels, strict=True
    ):
        name = label or "unrecorded"
        style = styles[name]
        # The fill is given as ``fc``, not ``color``: a colour given as ``color`` also colours
        # the pattern, which would vanish into its ground.
        axes.fill_between([0, 1], start, end, fc=style.colour, ec="black", lw=0.25,
                          hatch=style.hatch, hatch_linewidth=0.4)  # fmt: skip
        text = package_frame.wrap(name, room, LITHOLOGY_NAME_PT)
        axes.add_artist(IntervalName(0.04, start, end, text))
    axes.set_xticks([])
    axes.set_title("Logged lithology", fontsize=7)
    return [
        Patch(fc=style.colour, ec="black", lw=0.25, hatch=style.hatch, label=name)
        for name, style in styles.items()
    ]


class IntervalName(Text):
    """A lithology's name written across the middle of its interval of a strip log, drawn only
    where the interval holds all of it. The room is measured as the sheet is drawn, not as the
    name is written: a key set under the panels later can still raise them and so shorten every
    interval (``map_sheets.key_under``)."""

    def __init__(self, x: float, start: float, end: float, text: str):
        super().__init__(
            x, (start + end) / 2, text, fontsize=LITHOLOGY_NAME_PT, va="center", linespacing=1.1,
            clip_on=True, path_effects=[withStroke(linewidth=1.4, foreground="white")],
        )  # fmt: skip
        self.interval = (start, end)

    def fits(self, renderer) -> bool:
        """Whether the interval, as now laid out, is as tall as the name's lines."""

        axes = self.axes
        if axes is None:
            return False
        top, bottom = axes.transData.transform([(0.0, value) for value in self.interval])
        return self.get_window_extent(renderer).height <= abs(top[1] - bottom[1])

    def draw(self, renderer) -> None:
        if self.fits(renderer):
            super().draw(renderer)


def rock_class_column(axes, classified: pd.DataFrame, colours: dict[str, str]) -> None:
    """Each composite's rock class read from core pXRF chemistry in its colour, the bar's
    width its probability."""

    for row in classified.to_dict("records"):
        name = str(row["rock_class"])
        axes.fill_betweenx([row["from_m"], row["to_m"]], 0, finite_float(row.get(f"p_{name}")),
                           color=colours.get(name, "white"), lw=0)  # fmt: skip
    axes.set_xlim(0, 1)
    axes.set_xticks([0, 0.5, 1], ["0", "0.5", "1"])
    axes.tick_params(axis="x", labelsize=5)
    axes.set_title("Rock class\n(core pXRF)", fontsize=6.5)


def element_ranges(composites: pd.DataFrame, elements) -> dict[str, tuple[float, float]]:
    """Each element's stretch over every hole, so one element reads alike on every strip log."""

    ranges = {}
    for element in elements:
        rows = composites[composites.element == element] if len(composites) else composites
        if rows.empty:
            continue
        detected = rows[rows.censored.to_numpy(float) < 1.0].value_ppm.to_numpy(float)
        detected = detected[np.isfinite(detected) & (detected > 0)]
        if not len(detected):
            continue
        low = max(float(np.percentile(detected, 1)), float(detected.min()))
        high = float(np.percentile(detected, 99.5))
        ranges[element] = (low, high if high > low * 1.5 else low * 10.0)
    return ranges


# ---- layers ----------------------------------------------------------------------------------
#: Line widths in the QGIS project (mm): a trace as thin as on the plan, a rock class as wide as
#: the plan draws it, and every other interval as a strip log's bar seen from above.
TRACE_WIDTH_MM = 0.35
CLASS_WIDTH_MM = 1.4
INTERVAL_WIDTH_MM = 1.0


@dataclass
class _Drawn:
    """The GeoPackage's tables and the project's layers drawing them, in the order added."""

    epsg: int
    layers: list[package_outputs.Layer] = field(default_factory=list)
    views: list[package_outputs.View] = field(default_factory=list)

    def add(self, name, frame, geometry, group, styles, *, visible=False, label=None) -> None:
        """One table, drawn as one project layer per ``(title, style)`` in ``styles``; the first
        style is also the table's own, and each layer is labelled with the field ``label``. A row
        without a place on a trace is left out."""

        import geopandas as gpd

        if not styles:
            return
        located = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            frame.reset_index(drop=True), geometry=list(geometry), crs=f"EPSG:{self.epsg}"
        )
        located = located[located.geometry.notna()]
        if located.empty:
            return
        title, style = styles[0]
        self.layers.append(package_outputs.Layer(name, located, title, group, style, label=label))
        self.views += [
            package_outputs.View(name, title, group, style, visible and index == 0, label=label)
            for index, (title, style) in enumerate(styles)
        ]


def layers(c: _Context, holes: pd.DataFrame) -> tuple[list, list]:
    """The GeoPackage's tables and the project's layers, top to bottom as the sheets draw them:
    the plan, the strip logs, the logged features and the outlines. Every interval is a 3-D line
    along its hole's trace. ``holes`` is the summary's table of holes, given to the collars."""

    from mining_pipeline.products.drill_database import depth_points, interval_lines, layer_frame
    from mining_pipeline.products.qgis_project import categorized_qml, single_symbol_qml

    collars = pd.DataFrame(list(c.collars.values())).assign(hole_id=list(c.collars))
    drawn = _Drawn(c.spec.epsg)
    bases = _present(collars, ("hole_id", "position_basis", "elevation_basis", "length_basis"))
    collar_style = categorized_qml(
        "if(\"collar_sheet_depth_m\" IS NULL, 'not given', 'given')",
        [
            ("given", "collar, depth in the collar sheet", _point(TRACE_COLOUR)),
            ("not given", "collar, depth from the shift reports", _point("#ffffff")),
        ],
        geometry_type=0,
    )
    drawn.add(
        "collars",
        holes.merge(collars[bases], on="hole_id", how="left"),
        map(_collar_point, c.collars.values()),
        "Plan",
        [("Collars", collar_style)],
        visible=True,
    )
    classified = _within_holes(c, c.run.table("pXRF_Rock_Classes"))
    if len(classified):
        kept = ["hole_id", "from_m", "to_m", "rock_class", "logged_code", "held_out"]
        kept[4:4] = [f"p_{name}" for name in c.classes]
        style = categorized_qml(
            "rock_class",
            [
                (name, f"{name} (rock class from core pXRF)", _line(colour, CLASS_WIDTH_MM))
                for name, colour in c.class_colours.items()
            ],
            geometry_type=1,
        )
        drawn.add(
            "rock_classes",
            classified[_present(classified, kept)],
            interval_lines(classified, collars),
            "Plan",
            [("Rock class (core pXRF)", style)],
            visible=True,
        )
    traces = collars[_present(collars, ("hole_id", "length_m", "azimuth_deg", "dip_deg"))]
    drawn.add(
        "traces",
        traces.assign(trace_basis=collars.get("trace_basis", "")),
        interval_lines(traces.assign(from_m=0.0, to_m=traces.length_m), collars),
        "Plan",
        [("Traces", single_symbol_qml(_line(TRACE_COLOUR, TRACE_WIDTH_MM), geometry_type=1))],
        visible=True,
    )

    geology = c.run.table("Geology_Intervals")
    if len(geology):
        frame = geology[["hole_id", "from_m", "to_m"]].assign(
            hole_id=geology.hole_id.astype(str),
            lithology=lithology_labels(geology).replace("", "unrecorded"),
            text=geology.get("text", ""),
            source_file=geology.get("source_file", ""),
        )
        # Each strip log styles the lithologies of its own hole, so a style is keyed by hole and
        # lithology here as on the sheets; a line cannot carry a sheet's pattern, so a
        # lithology drawn under one is a dashed line of its colour.
        categories = [
            (f"{hole}: {name}", f"{hole}: {name}", _line(style.colour, dash=bool(style.hatch)))
            for hole in c.collars
            for name, style in lithology_styles(lithology_names(hole_rows(geology, hole))).items()
        ]
        style = categorized_qml('"hole_id" || \': \' || "lithology"', categories, geometry_type=1)
        drawn.add(
            "lithology",
            frame,
            interval_lines(frame, collars),
            "Strip logs",
            [("Lithology (logged)", style)],
        )
    composites, scales = _composite_layer(c)
    drawn.add(
        "core_pxrf_composites",
        composites,
        interval_lines(composites, collars) if len(composites) else [],
        "Strip logs",
        [(f"{element} (ppm), core pXRF composites", style) for element, style in scales.items()],
    )
    sampling = c.run.table("Sampling_Intervals")
    if len(sampling):
        sampling = sampling[sampling.from_m.notna() & sampling.to_m.notna()]
        drawn.add(
            "samples",
            layer_frame(sampling),
            interval_lines(sampling, collars),
            "Strip logs",
            [("Samples", single_symbol_qml(_line("#6f6f6f"), geometry_type=1))],
        )
    geotech = c.run.table("Geotechnical_Intervals")
    if len(geotech) and {"recovery_pct", "rqd_pct"} <= set(geotech.columns):
        geotech = geotech[geotech.from_m.notna() & geotech.to_m.notna()]
        drawn.add(
            "geotechnical_runs",
            layer_frame(geotech),
            interval_lines(geotech, collars),
            "Strip logs",
            [("Recovery and RQD", single_symbol_qml(_line("#9ecae1"), geometry_type=1))],
        )

    for name, (frame, styles) in (
        ("alteration_assemblages", _assemblage_layer(c)),
        ("logged_features", _feature_layer(c)),
    ):
        lines = interval_lines(frame, collars) if len(frame) else []
        drawn.add(name, frame, lines, "Logged features", styles)
    structures = c.run.table("Log_Structures")
    if len(structures):
        frame = structures[["hole_id", "from_m", "to_m", "angle_to_core_axis_deg"]].assign(
            hole_id=structures.hole_id.astype(str),
            depth_m=(structures.from_m.astype(float) + structures.to_m.astype(float)) / 2,
        )
        marker = _point(STRUCTURE_COLOUR, 1.0, outline="#ffffff", ring_mm=0.1)
        style = single_symbol_qml(marker, geometry_type=0)
        drawn.add(
            "structure_angles",
            frame,
            depth_points(frame, collars),
            "Logged features",
            [("Structure angle to the core axis", style)],
        )

    if c.deposit_models is not None:
        _deposit_model_layers(c, c.deposit_models, drawn, collars)
    if c.areas:
        drawn.add(
            "areas",
            pd.DataFrame({"name": [name for name, _ in c.areas]}),
            (geometry for _, geometry in c.areas),
            package_outputs.OUTLINES,
            [("Areas", _outline(map_sheets.AREA_COLOUR, dash=False))],
            visible=True,
        )
    if c.boundary:
        drawn.add(
            "licence",
            pd.DataFrame(index=range(len(c.boundary))),
            c.boundary,
            package_outputs.OUTLINES,
            [("Licence", _outline(map_sheets.BOUNDARY_COLOUR, dash=True))],
            visible=True,
        )
    return drawn.layers, drawn.views


def _deposit_model_layers(
    c: _Context, models: agreement.DepositModels, drawn: _Drawn, collars: pd.DataFrame
) -> None:
    """The core pXRF pages' layers: each collar with how the hole stands to the hypothesis its
    summary row sets it against, and every reading the check found above its fence, at its
    depth on the trace."""

    from mining_pipeline.products.drill_database import depth_points
    from mining_pipeline.products.qgis_project import categorized_qml

    # The area row of a hole comes before its body rows, as on the summary page.
    rows = agreement.agreement_table(models).drop_duplicates("hole_id", keep="first")
    kept = [
        "hole_id", "before_drilling_kind", "before_drilling", "favoured_label",
        "favoured_bayes_factor", "licence_verdict", "leading_label", "leading_bayes_factor",
        "barren_weight_before", "first_weight_before", "first_weight_after", "agreement",
        "movement", "statement",
    ]  # fmt: skip
    rows = rows.loc[rows.hole_id.isin(list(c.collars)), kept]
    style = categorized_qml(
        "agreement",
        [(name, name, _point(colour, 2.4)) for name, colour in AGREEMENT_COLOURS.items()],
        geometry_type=0,
    )
    drawn.add(
        "deposit_model_agreement",
        rows,
        [_collar_point(c.collars[hole]) for hole in rows.hole_id],
        "Deposit models",
        [("Holes against their area's deposit hypothesis", style)],
        label="hole_id",
    )
    readings = models.readings
    above = readings[readings.anomalous.fillna(False).astype(bool)]
    above = above[above.hole_id.isin(list(c.collars))]
    if above.empty:
        return
    frame = above[["hole_id", "depth_m", "element", "value_ppm", "fence_ppm"]].assign(
        population=models.population
    )
    elements = [element for element in models.elements if element in set(frame.element)]
    hues = color_ramps.categorical_colours(len(elements))
    style = categorized_qml(
        "element",
        [
            (element, f"{element} above the fence", _point(hue, 1.4, ring_mm=0.1))
            for element, hue in zip(elements, hues, strict=True)
        ],
        geometry_type=0,
    )
    drawn.add(
        "core_pxrf_above_fence",
        frame.reset_index(drop=True),
        depth_points(frame, collars),
        "Deposit models",
        [("Core pXRF readings above the deposit check's fence", style)],
    )


def _present(frame: pd.DataFrame, columns: Sequence[str]) -> list[str]:
    return [column for column in columns if column in frame]


def _within_holes(c: _Context, table: pd.DataFrame) -> pd.DataFrame:
    """Fixed-length composites ended at their hole's length, as the plan draws them: the last
    composite of a hole can reach past its bottom."""

    if table.empty:
        return table
    lengths = (
        table.hole_id.astype(str)
        .map({hole: finite_float(collar["length_m"]) for hole, collar in c.collars.items()})
        .to_numpy(float)
    )
    kept = table.from_m.to_numpy(float) < lengths
    return table[kept].assign(
        hole_id=table.hole_id[kept].astype(str),
        to_m=np.minimum(table.to_m[kept].to_numpy(float), lengths[kept]),
    )


def _composite_layer(c: _Context) -> tuple[pd.DataFrame, dict[str, str]]:
    """The reference-scale composites of the strip logs' elements, one row per composite with
    each element's value (empty where every reading was below detection), the share of it below
    detection and, where all of it was, the limit; and each element's style on the colours its
    strip-log column uses."""

    elements = [element for element in c.spec.elements if element in c.element_ranges]
    rows = _within_holes(c, c.composites)
    if rows.empty or not elements:
        return pd.DataFrame(), {}
    key = ["hole_id", "from_m", "to_m"]
    wide = rows[key].drop_duplicates().sort_values(key)
    styles = {}
    for element in elements:
        block = rows[rows.element == element].drop_duplicates(key)
        below = block.censored.to_numpy(float) >= 1.0
        part = block[key].assign(
            **{
                f"{element}_ppm": np.where(below, np.nan, block.value_ppm.to_numpy(float)),
                f"{element}_censored": block.censored.to_numpy(float),
                f"{element}_limit_ppm": np.where(
                    below, block.censored_bound_ppm.to_numpy(float), np.nan
                ),
            }
        )
        wide = wide.merge(part, on=key, how="left")
        values = part[f"{element}_ppm"].to_numpy(float)
        values = values[np.isfinite(values) & (values > 0)]
        scale = color_ramps.resolve_scale(
            color_ramps.quantity_style("concentration_ppm", unit="ppm"),
            values,
            limits=c.element_ranges[element],
        )
        styles[element] = package_outputs.scale_qml(
            f"{element}_ppm", scale, values, size_mm=INTERVAL_WIDTH_MM, geometry="line"
        )
    return wide, styles


def _feature_layer(c: _Context) -> tuple[pd.DataFrame, list[tuple[str, str]]]:
    """Each logged interval with the intensity of every feature its log writes, and one style
    per feature, ordered and coloured as the logged-feature sheets draw them."""

    from mining_pipeline.products.qgis_project import categorized_qml

    features = c.run.table("Log_Features")
    if features.empty:
        return features, []
    features = features.assign(hole_id=features.hole_id.astype(str))
    order = [
        name
        for group in FEATURE_GROUPS
        for name in dict.fromkeys(features[features.group == group].feature)
    ]
    key = ["hole_id", "from_m", "to_m"]
    wide = features.pivot_table(index=key, columns="feature", values="intensity", aggfunc="first")
    wide = wide.reindex(columns=order).astype("Int64").reset_index()
    wide.columns.name = None
    declared = ((c.run.summary.get("log_features") or {}).get("levels")) or {}
    pairs = declared.items() or features[["intensity", "level"]].drop_duplicates().to_numpy()
    levels = sorted({int(level): str(label) for level, label in pairs}.items())
    colours = level_colours(c.log_top)
    categories = [
        (str(level), f"{level} {label}", _line(colours[level]))
        for level, label in levels
        if level in colours
    ]
    styles = [
        (
            f"{name.replace('_', ' ')} (logged intensity)",
            categorized_qml(name, categories, geometry_type=1),
        )
        for name in order
    ]
    return wide, styles


def assemblage_status(rows: pd.DataFrame) -> pd.Series:
    """Each interval's status of an assemblage. A database run written before assemblages had a
    status says present or not."""

    if "status" in rows:
        return rows.status.astype(str)
    present = rows.get("present", pd.Series("", index=rows.index)).astype(str).str.casefold()
    return present.map({"true": "present"}).fillna("absent")


def _assemblage_layer(c: _Context) -> tuple[pd.DataFrame, list[tuple[str, str]]]:
    """Each logged interval with its status of every declared assemblage, and one style per
    assemblage: filled in its colour on the logged-feature sheets where present, grey where the
    log does not write the minerals that decide it."""

    from mining_pipeline.products.qgis_project import categorized_qml

    declared = list(((c.run.summary.get("log_features") or {}).get("assemblages")) or [])
    assemblages = c.run.table("Log_Assemblages")
    if assemblages.empty or not declared:
        return pd.DataFrame(), []
    key = ["hole_id", "from_m", "to_m"]
    frame = assemblages.assign(
        hole_id=assemblages.hole_id.astype(str), status=assemblage_status(assemblages)
    )
    names = [str(rule["name"]) for rule in declared]
    wide = frame.pivot_table(index=key, columns="assemblage", values="status", aggfunc="first")
    wide = wide.reindex(columns=names).reset_index()
    wide.columns.name = None
    hues = color_ramps.categorical_colours(len(declared))
    unlogged = ("not_logged", "deciding minerals not logged", _line("#bbbbbb", dash=True))
    styles = [
        (
            map_sheets.shortened(str(rule["label"]), 46),
            categorized_qml(
                str(rule["name"]),
                [("present", "present", _line(hue)), unlogged],
                geometry_type=1,
            ),
        )
        for rule, hue in zip(declared, hues, strict=True)
    ]
    return wide, styles


def _rgba(colour: str) -> str:
    red, green, blue = (round(value * 255) for value in color_ramps.hex_to_rgb(colour))
    return f"{red},{green},{blue},255"


def _line(colour: str, width_mm: float = INTERVAL_WIDTH_MM, *, dash: bool = False):
    from mining_pipeline.products.qgis_project import line_symbol

    return line_symbol(_rgba(colour), width_mm, dash=dash)


def _point(fill: str, size_mm: float = 1.8, *, outline: str = TRACE_COLOUR, ring_mm=0.35):
    """A circle as the plan draws a collar: ``fill`` inside a ring of ``outline``."""

    from mining_pipeline.products.qgis_project import point_symbol

    kind, properties = point_symbol(_rgba(fill), size_mm)
    return kind, {**properties, "outline_color": _rgba(outline), "outline_width": str(ring_mm)}


def _outline(colour: str, *, dash: bool) -> str:
    from mining_pipeline.products.qgis_project import polygon_outline, single_symbol_qml

    return single_symbol_qml(polygon_outline(_rgba(colour), 0.5, dash=dash), geometry_type=2)


def _collar_point(collar: dict[str, Any]):
    from shapely.geometry import Point

    return Point(
        finite_float(collar["easting"]),
        finite_float(collar["northing"]),
        finite_float(collar["elevation_m"]),
    )
