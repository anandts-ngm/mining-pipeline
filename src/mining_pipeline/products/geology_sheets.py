"""The sheets of the geology package: structure maps on the hillshade, stereonets, roses and the
crossing density, for the licence and each detail area.

Everything drawn was computed by ``core.geology.structural_analysis``; the sheets project it onto
the lower-hemisphere equal-area net (``orientation_statistics.net_positions``) and the map, and
compute nothing. Each structure type keeps one colour on every sheet and in the QGIS project
(:data:`TYPE_COLOURS`), and each line set one style (:data:`LINE_STYLES`).
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.geology import orientation_statistics as stats
from mining_pipeline.core.geology.structural_analysis import LICENCE, StructuralAnalysis
from mining_pipeline.core.geology.structures import FABRIC_TYPES, TYPES
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    map_sheets,
    sheet_labels,
    sheet_package,
    sheet_tables,
)

__all__ = ["LINE_STYLES", "TYPE_COLOURS", "Drawing", "listed", "net_minimum", "sheets"]

#: One colour per structure type, on the sheets and in the QGIS project (Matplotlib's tab10).
TYPE_COLOURS = dict(zip(TYPES, color_ramps.categorical_colours(len(TYPES)), strict=True))
#: How each line set is drawn: colour, width in points and dashes.
LINE_STYLES: dict[str, tuple[str, float, tuple[float, float] | None]] = {
    "mapped fault": ("#111111", 1.3, None),
    "mapped vein": ("#d95f02", 1.1, None),
    "mapped dyke": ("#7b3294", 1.0, None),
    "mapped contact": ("#6e6e6e", 0.5, None),
    "mapped bedding": ("#8c6d31", 0.35, None),
    "mapped foliation": ("#8c6d31", 0.35, (3.0, 2.0)),
    "mapped joint": ("#4d4d4d", 0.35, (1.0, 2.0)),
    "mapped undifferentiated": ("#4d4d4d", 0.5, (4.0, 2.0)),
    "accepted lineament": ("#2c7fb8", 0.7, None),
    "terrain lineament": ("#7fa7c9", 0.45, (5.0, 3.0)),
    "magnetic edge": ("#3b528b", 0.45, (1.5, 1.5)),
}
#: Where the sheets say what each line set is.
LINE_WORDS = {
    "accepted lineament": "accepted lineament (terrain lineament a geologist accepted)",
    "terrain lineament": "terrain lineament (machine draft from the hillshades, not reviewed)",
    "magnetic edge": "magnetic edge (zero line of the tilt derivative)",
}
#: The line sets drawn across the whole licence by machine, which the areas' names are written
#: over rather than kept off (:data:`sheet_labels.WRITTEN_OVER`).
BACKGROUND_LINES = frozenset({"accepted lineament", "terrain lineament", "magnetic edge"})
#: The georeference of a trench whose wall logs were placed from a drawing no surveyed point
#: checks (``trench_logs``): its attitudes are drawn hollow.
UNVERIFIED = "unverified"
#: The summary's tables' type size: at 6.8 Nudengiin Khar's sources, types, fold axes and
#: roses left no room for the notes on the readings merged, replaced and corrected.
SUMMARY_SIZE = 6.0
BEND_COLOURS = {"dextral": "#e41a1c", "sinistral": "#377eb8"}
DENSITY_QUANTITY = "crossing_density"
_MAP = (0.05, 0.08, 0.56, 0.80)


@dataclass
class Drawing:
    """What the sheets draw, all in the package's CRS."""

    project: str
    epsg: int
    analysis: StructuralAnalysis
    measurements: Any
    lines: Any
    boundary: Any
    areas: Sequence[tuple[str, Any]]
    geology: Sequence[Any]
    terrain: Path | None
    sources: list[dict[str, Any]]
    set_aside: Any
    created: str
    #: The satellite background under the maps (``satellite_background.Background``), if any.
    background: Any = None
    shade: sheet_package.FrameShade = field(init=False)

    def __post_init__(self) -> None:
        self.shade = sheet_package.FrameShade(self.terrain, self.epsg, self.background)

    def frame(self, area: str | None = None) -> tuple[float, float, float, float]:
        """The (west, east, south, north) frame of the licence or an area, to the map's shape."""

        if area is None:
            west, south, east, north = self.boundary.total_bounds
            share = 0.03
        else:
            geometry = dict(self.areas)[area]
            west, south, east, north = geometry.bounds
            share = 0.08
        return sheet_package.to_panel(sheet_package.padded((west, east, south, north), share), _MAP)


def sheets(d: Drawing) -> list[sheet_package.Sheet]:
    """Every sheet of the package before its Methods and Sources, in order."""

    found = [
        sheet_package.Sheet("Summary", lambda: _summary(d)),
        sheet_package.Sheet("Structure_map", lambda: _map_sheet(d, None)),
    ]
    if d.analysis.density is not None:
        name = "Crossings_and_bends" if _bends_drawn(d) else "Crossings"
        found.append(sheet_package.Sheet(name, lambda: _density_sheet(d)))
    found += _area_sheets(d, LICENCE)
    for name, _ in d.areas:
        if _has_data(d, name):
            label = sheet_package.safe_name(name, "area")
            found.append(sheet_package.Sheet(f"{label}_map", lambda n=name: _map_sheet(d, n)))
            found += _area_sheets(d, name)
    found += _table_sheets(d)
    return found


def _has_data(d: Drawing, area: str) -> bool:
    """Whether ``area`` holds a measured attitude or a mapped structure: its own structure map
    and nets are drawn only then. The machine-drawn line sets (lineaments, magnetic edges) cross
    every area, so an area with nothing else would have a page of them alone (Nudengiin Khar's
    Shar Aarag, Khar Aarag and Ulaan Del)."""

    a = d.analysis
    measured = len(a.orientations) and (a.orientations["area"] == area).any()
    summary = a.rose_summary
    mapped = (
        len(summary)
        and ((summary["area"] == area) & summary["set"].astype(str).str.startswith("mapped ")).any()
    )
    return bool(measured or mapped)


def _area_sheets(d: Drawing, area: str) -> list[sheet_package.Sheet]:
    label = "Licence" if area == LICENCE else sheet_package.safe_name(area, "area")
    found = []
    kinds = _types_in(d, area)
    for start in range(0, len(kinds), 6):
        part = kinds[start : start + 6]
        suffix = "" if len(kinds) <= 6 else f"_{start // 6 + 1}"
        found.append(
            sheet_package.Sheet(f"{label}_stereonets{suffix}", lambda p=part: _nets(d, area, p))
        )
    sets = _rose_sets(d, area)
    for start in range(0, len(sets), 8):
        part = sets[start : start + 8]
        suffix = "" if len(sets) <= 8 else f"_{start // 8 + 1}"
        found.append(
            sheet_package.Sheet(f"{label}_roses{suffix}", lambda p=part: _roses(d, area, p))
        )
    return found


def net_minimum(d: Drawing) -> int:
    """The measurements a structure type needs in the licence or an area, and the straight
    pieces a line set needs, for its stereonet and its rose: the analysis's Kamb minimum
    (``AnalysisSettings.kamb_minimum``). Kamb's counting cone, sized so that uniform poles read
    k standard deviations, covers k^2 / (n + k^2) of the net for n poles (Kamb 1959, Journal of
    Geophysical Research 64, 1891-1909): at k = 3, half the net or more below 10 poles, so a net
    or a rose of fewer says little that the map, which writes each measurement's dip, does
    not."""

    return d.analysis.settings.kamb_minimum


def _types_in(d: Drawing, area: str) -> list[str]:
    """The structure types of ``area`` with a stereonet: those measured at least
    :func:`net_minimum` times there."""

    table = d.analysis.orientations
    if not len(table):
        return []
    enough = (table["area"] == area) & (table["count"] >= net_minimum(d))
    present = set(table.loc[enough, "type"])
    return [kind for kind in TYPES if kind in present]


def _rose_sets(d: Drawing, area: str) -> list[str]:
    """The strike sets of ``area`` with a rose: measured types and line sets of at least
    :func:`net_minimum` measurements or pieces there."""

    table = d.analysis.rose_summary
    if not len(table):
        return []
    return list(table.loc[(table["area"] == area) & (table["count"] >= net_minimum(d)), "set"])


def _map_only(d: Drawing, area: str) -> list[str]:
    """The structure types and line sets of ``area`` too few for a stereonet or a rose
    (:func:`net_minimum`), each with how many there are: shown on its structure map alone."""

    table = d.analysis.rose_summary
    if not len(table):
        return []
    few = table[(table["area"] == area) & (table["count"] < net_minimum(d))]
    return [
        f"{row['set']} ({row['length_km']:,.1f} km)"
        if row["kind"] == "lines"
        else f"{row['set'].removeprefix('measured ')} ({row['count']:,})"
        for row in few.to_dict("records")
    ]


# ---- maps -----------------------------------------------------------------------------------
def _in_frame(frame, table):
    west, east, south, north = frame
    return table.cx[west:east, south:north] if len(table) else table


def _draw_lines(axes, lines, frame) -> list:
    from matplotlib.lines import Line2D

    handles = []
    shown = _in_frame(frame, lines)
    for source, (colour, width, dashes) in LINE_STYLES.items():
        part = shown[shown["source"] == source] if len(shown) else shown
        if not len(part):
            continue
        for geometry in part.geometry:
            xs, ys = geometry.xy
            line = axes.plot(xs, ys, color=colour, lw=width, zorder=4)[0]
            if source in BACKGROUND_LINES:
                line.set_gid(sheet_labels.WRITTEN_OVER)
            if dashes:
                line.set_dashes(dashes)
        handle = Line2D(
            [], [], color=colour, lw=max(width, 0.8), label=LINE_WORDS.get(source, source)
        )
        if dashes:
            handle.set_dashes(dashes)
        handles.append(handle)
    return handles


def _draw_attitudes(
    axes, measurements, frame, elsewhere=(), within=None
) -> tuple[list, list[sheet_labels.Label], int]:
    """Each measurement as a strike line with a tick towards its dip, in its type's colour, and
    its dip as a label to write beside its symbol towards its dip where few enough are drawn to
    read them. A measurement placed by a trench's unverified georeference (:data:`UNVERIFIED`)
    is drawn hollow. A measurement within one of the frames ``elsewhere`` (the areas drawn on
    their own structure maps) has its dip written on that map alone: on the licence's map a
    cluster a few millimetres across would fan its dips out on leaders too long to tell which
    symbol each belongs to. The legend counts the symbols drawn and, where an area's outline
    ``within`` is given and fewer lie inside it than the map's window shows, those within it.
    Returns the legend entries, the dips to write and how many were left to those maps."""

    from matplotlib import patheffects
    from matplotlib.collections import LineCollection
    from matplotlib.lines import Line2D

    shown = _in_frame(frame, measurements)
    if not len(shown):
        return [], [], 0
    span = max(frame[1] - frame[0], frame[3] - frame[2])
    half, tick = span * 0.007, span * 0.0035
    handles = []
    dips: list[sheet_labels.Label] = []
    deferred = 0
    hollow = _unverified(shown)
    for kind in TYPES:
        chosen = (shown["type"] == kind).to_numpy()
        if not chosen.any():
            continue
        part = shown[chosen]
        x, y = part["easting"].to_numpy(float), part["northing"].to_numpy(float)
        strike = np.radians(part["strike_deg"].to_numpy(float))
        toward = np.radians(part["dip_direction_deg"].to_numpy(float))
        segments = [
            [[(xi - half * math.sin(s), yi - half * math.cos(s)), (xi + half * math.sin(s), yi + half * math.cos(s))],
             [(xi, yi), (xi + tick * math.sin(t), yi + tick * math.cos(t))]]
            for xi, yi, s, t in zip(x, y, strike, toward, strict=True)
        ]  # fmt: skip
        colour = TYPE_COLOURS[kind]
        empty = hollow[chosen]
        solid = [line for symbol, open_ in zip(segments, empty, strict=True) if not open_
                 for line in symbol]  # fmt: skip
        outlined = [line for symbol, open_ in zip(segments, empty, strict=True) if open_
                    for line in symbol]  # fmt: skip
        if solid:
            axes.add_collection(LineCollection(solid, colors=colour, linewidths=0.9, zorder=6))
        if outlined:
            axes.add_collection(
                LineCollection(outlined, colors="white", linewidths=0.7, zorder=6,
                               path_effects=[patheffects.Stroke(linewidth=2.1, foreground=colour),
                                             patheffects.Normal()])
            )  # fmt: skip
        if len(shown) <= 150:
            mapped = np.zeros(len(x), dtype=bool)
            for west, east, south, north in elsewhere:
                mapped |= (x >= west) & (x <= east) & (y >= south) & (y <= north)
            deferred += int(mapped.sum())
            dips += [
                sheet_labels.Label(xi, yi, f"{dip:.0f}", {"color": colour},
                                 toward=(math.sin(t), math.cos(t)))
                for xi, yi, t, dip, there in zip(x, y, toward, part["dip_deg"], mapped, strict=True)
                if not there
            ]  # fmt: skip
        count = f"{len(part)}"
        if within is not None:
            inside = int(part.within(within).sum())
            if inside != len(part):
                count = f"{len(part)} drawn, {inside} within the area"
        handles.append(
            Line2D([], [], color=colour, lw=0.9, marker="|", ms=5,
                   label=f"{kind}: strike, tick to the dip ({count})")
        )  # fmt: skip
    if hollow.any():
        handles.append(
            Line2D([], [], color="white", lw=0.7, marker="|", ms=5,
                   path_effects=[patheffects.Stroke(linewidth=2.1, foreground="#555555"),
                                 patheffects.Normal()],
                   label="hollow: placed by an unverified trench georeference")
        )  # fmt: skip
    return handles, dips, deferred


def _base(figure, d: Drawing, frame, area: str | None):
    rect = _MAP
    return map_sheets.base_map(
        figure, rect, frame, epsg=d.epsg, relief=d.shade(frame),
        boundary=list(d.boundary.geometry), areas=d.areas, labels=False,
        geology=geology_map.for_sheet(d.geology, area),
    )  # fmt: skip


def _map_sheet(d: Drawing, area: str | None):
    figure = map_sheets.new_sheet()
    title = "Structure map" if area is None else f"{area}: structure map"
    map_sheets.titles(figure, d.project, title)
    frame = d.frame(area)
    axes = _base(figure, d, frame, area)
    handles = _draw_lines(axes, d.lines, frame)
    elsewhere = [] if area is not None else [d.frame(n) for n, _ in d.areas if _has_data(d, n)]
    within = None if area is None else dict(d.areas)[area]
    attitudes, dips, deferred = _draw_attitudes(axes, d.measurements, frame, elsewhere, within)
    handles += attitudes
    # The areas' names are written once the traces and symbols are drawn, so they keep off
    # them, and before the dips, which then keep off the names.
    if area is None:
        sheet_labels.name_areas(axes, d.areas, colour=map_sheets.AREA_COLOUR)
    # A symbol's strike line reaches about three points either side of its centre on the sheet.
    sheet_labels.place(axes, dips, size=4.2, marker_pt=3.0, zorder=6)
    map_sheets.north_arrow(figure, x=0.655, y=0.80)
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.66, 0.78), fontsize=6.4,
                  frameon=False, title="Structures", title_fontsize=7.2, alignment="left")  # fmt: skip
    notes = [
        "Mapped traces and measured attitudes as delivered; the dip direction is measured from "
        f"grid north of EPSG:{d.epsg} after each layer's declared azimuth reference.",
    ]
    drawn = _sources_in(d.lines, frame)
    if "terrain lineament" in drawn:
        notes.append("Terrain lineaments are machine drafts for geological review.")
    if "accepted lineament" in drawn:
        notes.append("Accepted lineaments are terrain lineaments a geologist's review accepted.")
    unverified = _unverified_words(_in_frame(frame, d.measurements))
    if unverified:
        notes.append(unverified)
    if "magnetic edge" in drawn:
        notes.append(
            "Magnetic edges are the zero lines of the tilt derivative, the edges of magnetised "
            "bodies."
        )
    few = _map_only(d, LICENCE if area is None else area)
    if few:
        within = "across the licence" if area is None else f"within {area}"
        notes.append(
            f"Too few {within} for a stereonet or a rose (fewer than {net_minimum(d)} "
            f"measurements or pieces of line), so shown on this map only: {listed(few)}."
        )
    if deferred:
        which = (
            "dip of the one measurement within an area that has its own structure map is"
            if deferred == 1
            else f"dips of the {deferred} measurements within an area that has its own "
            "structure map are"
        )
        notes.append(
            f"The {which} written on that map, at a scale where each can be read beside its symbol."
        )
    map_sheets.wrapped(figure, notes, x=0.66, y=0.30, width=62, bottom=0.06, size=6.6)
    return figure


def _unverified(measurements) -> np.ndarray:
    """Which ``measurements`` a trench's unverified georeference placed (:data:`UNVERIFIED`)."""

    if "georeference" not in measurements.columns:
        return np.zeros(len(measurements), dtype=bool)
    return measurements["georeference"].astype(str).eq(UNVERIFIED).to_numpy()


def _unverified_words(shown) -> str:
    """The map's note on the attitudes it draws hollow (:data:`UNVERIFIED`), with how far their
    trench logs record they may lie from where they are drawn; empty where none is drawn."""

    if not len(shown):
        return ""
    open_ = shown[_unverified(shown)]
    if not len(open_):
        return ""
    spread = open_["position_sd_m"].astype(float)
    spread = spread[np.isfinite(spread)]
    uncertain = (
        f", within about {spread.median():.1f} m (standard deviation; up to {spread.max():.1f} m) "
        "of where they are drawn"
        if len(spread)
        else ""
    )
    return (
        f"The {len(open_)} attitude{'' if len(open_) == 1 else 's'} drawn hollow come from trench "
        "logs placed by a georeference no surveyed point checks: each lies at its chainage along "
        f"the trench as drawn{uncertain}."
    )


def _density_sheet(d: Drawing):
    from matplotlib.lines import Line2D

    a = d.analysis
    density = a.density
    assert density is not None
    figure = map_sheets.new_sheet()
    frame = d.frame(None)
    bends = _bends_in(frame, a.bends)
    title = "Crossings of faults and lineaments" + (", and fault bends" if len(bends) else "")
    map_sheets.titles(figure, d.project, title)
    axes = map_sheets.base_map(
        figure, _MAP, frame, epsg=d.epsg, relief=d.shade(frame),
        boundary=list(d.boundary.geometry), areas=d.areas,
    )  # fmt: skip
    array = density["array"]
    scale = density_scale(array)
    rows, columns = array.shape
    transform = density["transform"]
    extent = (transform.c, transform.c + transform.a * columns,
              transform.f + transform.e * rows, transform.f)  # fmt: skip
    shown = np.ma.masked_less_equal(array, 0.0)
    map_sheets.draw_cells(axes, color_ramps.colourize(shown, scale), extent, alpha=0.75, zorder=1)
    present = _sources_in(d.lines, frame)
    sources = [source for source in a.settings.density_sources if source in present]
    handles = _draw_lines(axes, d.lines[d.lines["source"].isin(sources)], frame)
    crossings = _in_frame(frame, a.intersections)
    if len(crossings):
        # Thousands of crossings drawn at one size covered the density they make and the area
        # names; the marks shrink with their number and lie under the names.
        size = crossing_marker_size(len(crossings))
        axes.plot(crossings.geometry.x, crossings.geometry.y, "o", ms=size, mfc="white",
                  mec="black", mew=0.3 * size / 1.6, ls="", zorder=3.5)  # fmt: skip
        handles.append(Line2D([], [], marker="o", ls="", ms=3, mfc="white", mec="black",
                              label=f"crossing ({len(a.intersections):,})"))  # fmt: skip
    for sense, colour in BEND_COLOURS.items():
        part = bends[bends["opens_under"] == sense] if len(bends) else bends
        for geometry in part.geometry:
            xs, ys = geometry.xy
            axes.plot(xs, ys, color=colour, lw=3.2, alpha=0.75, solid_capstyle="round", zorder=5)
        if len(part):
            handles.append(Line2D([], [], color=colour, lw=3.2, alpha=0.75,
                                  label=f"fault bend opening under {sense} slip ({len(part)})"))  # fmt: skip
    map_sheets.north_arrow(figure, x=0.655, y=0.80)
    map_sheets.ramp_bar(figure, scale, (0.68, 0.62, 0.22, 0.025), horizontal=True,
                        title=f"Crossings per km² within {density['radius_m']:g} m")  # fmt: skip
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.66, 0.56), fontsize=6.4,
                  frameon=False, alignment="left")  # fmt: skip
    s = a.settings
    notes = [
        f"Crossings counted between {listed([f'{source}s' for source in sources])}, each pair "
        f"of lines once where they meet at {s.crossing_minimum_angle_deg:g} degrees or more; the "
        f"count within {s.density_radius_m:g} m of each {s.density_cell_m:g} m cell is divided by "
        "the circle's area. Near the frame's edge part of each circle lies outside the data.",
    ]
    pairs = a.crossing_pairs
    if len(pairs):
        notes.append(
            "By pair of line sets: "
            + "; ".join(
                f"{row['source_a']} with {row['source_b']} {row['crossings']:,} "
                f"({row['share']:.0%}, at most {row['peak_per_km2']:.1f} per km²)"
                + (" — an unreviewed draft" if row["draft"] else "")
                for row in pairs.sort_values("crossings", ascending=False).to_dict("records")
            )
            + "."
            + (
                " The segments of an unreviewed lineament draft are not counted crossing each "
                "other: one pass of edge detection breaks one relief edge into many segments."
                if pairs["draft"].astype(bool).any()
                else ""
            )
        )
    if len(bends):
        notes.append(
            f"A fault piece ({s.piece_m:g} m) turned at least {s.bend_threshold_deg:g} degrees "
            "from its fault's length-weighted trend is a bend: turned clockwise it would open "
            "under dextral slip, anticlockwise under sinistral. No slip sense is mapped, so each "
            "bend is a candidate dilational site under one sense only. Faults shorter than "
            f"{s.bend_minimum_length_m:g} m are not measured."
        )
    map_sheets.wrapped(figure, notes, x=0.66, y=0.30, width=62, bottom=0.06, size=6.6)
    return figure


def _sources_in(lines, frame) -> set[str]:
    """The line sets (``source``) with a line in ``frame``: the ones its map draws."""

    shown = _in_frame(frame, lines)
    return set(shown["source"]) if len(shown) else set()


def _bends_in(frame, pieces):
    """The fault pieces in ``frame`` that are bends: the analysis keeps every piece it measured,
    a bend flagged with the slip that would open it."""

    shown = _in_frame(frame, pieces)
    return shown[shown["bend"].astype(bool)] if len(shown) else shown


def _bends_drawn(d: Drawing) -> bool:
    """Whether the crossing density's sheet draws a fault bend, within the licence's frame."""

    return bool(len(_bends_in(d.frame(None), d.analysis.bends)))


def listed(words: Sequence[str]) -> str:
    """``words`` as a list in a sentence: "a", "a and b", "a, b and c"."""

    return " and ".join(words) if len(words) < 3 else f"{', '.join(words[:-1])} and {words[-1]}"


def crossing_marker_size(count: int) -> float:
    """The size, in points, of the mark of each of ``count`` crossings on a map: 1.6 up to 1,500
    of them, smaller in proportion to the square root of their number beyond, so their marks
    cover about as much of the map however many there are, and never below 0.5."""

    return float(np.clip(1.6 * math.sqrt(1500 / max(count, 1)), 0.5, 1.6))


def density_scale(array) -> color_ramps.ColorScale:
    """The colour scale of the crossing density: the magnitude ramp from zero to its 98th
    percentile of the cells holding any crossing."""

    values = np.asarray(array, float)
    positive = values[values > 0]
    high = float(np.percentile(positive, 98.0)) if positive.size else 1.0
    style = color_ramps.quantity_style(DENSITY_QUANTITY, unit="crossings per km2")
    return color_ramps.resolve_scale(style, values, limits=(0.0, max(high, 1e-6)))


# ---- nets and roses ---------------------------------------------------------------------------
def _net(axes, title: str) -> None:
    circle = np.linspace(0.0, 2.0 * np.pi, 361)
    axes.plot(np.cos(circle), np.sin(circle), color="black", lw=0.8, zorder=5)
    for angle in range(0, 360, 90):
        x, y = math.sin(math.radians(angle)), math.cos(math.radians(angle))
        axes.plot([x, 1.05 * x], [y, 1.05 * y], color="black", lw=0.8)
    axes.text(0, 1.08, "N", ha="center", va="bottom", fontsize=7, fontweight="bold")
    axes.plot(0, 0, "+", color="grey", ms=5, mew=0.6)
    axes.set_xlim(-1.15, 1.15)
    axes.set_ylim(-1.15, 1.22)
    axes.set_aspect("equal")
    axes.axis("off")
    axes.set_title(title, fontsize=6.8, pad=2)


def _project(vectors):
    trends, plunges = zip(*(stats.line_from_vector(v) for v in vectors), strict=True)
    return stats.net_positions(trends, plunges)


def _form_words(stat: Mapping[Any, Any]) -> str:
    """What a structure type's poles are on its net's title: a cluster's Fisher mean, or, for
    any other form, the form and the orientation tensor's axis that describes it, flagged."""

    count = f"{stat['count']} plane{'' if stat['count'] == 1 else 's'}"
    form = stat["form"]
    if form == stats.CLUSTER:
        alpha = stat["alpha95_deg"]
        return (
            f"{count}, mean {stat['mean_dip_direction_deg']:03.0f}/{stat['mean_dip_deg']:.0f}"
            + (f", a95 {alpha:.0f}, k {stat['k']:.0f}" if _finite(alpha) else "")
        )
    if form == stats.GIRDLE:
        return (
            f"{count} on a girdle (K {stat['woodcock_k']:.2f}), no mean; girdle pole "
            f"{stat['e3_plunge_deg']:.0f} towards {stat['e3_trend_deg']:03.0f}"
        )
    if form == stats.UNIFORM:
        return f"{count}, no preferred orientation (Bingham p {stat['bingham_p']:.2f}), no mean"
    return (
        f"{count}, too few to tell a cluster from a girdle, no mean; principal pole "
        f"{stat['e1_plunge_deg']:.0f} towards {stat['e1_trend_deg']:03.0f}"
    )


def _nets(d: Drawing, area: str, kinds: Sequence[str]):
    a = d.analysis
    figure = map_sheets.new_sheet()
    subject = "Licence" if area == LICENCE else area
    map_sheets.titles(figure, d.project, f"{subject}: poles, great circles and Kamb density")
    rows = {row["type"]: row for row in a.orientations.to_dict("records") if row["area"] == area}
    folds = {row["fabric"]: row for row in a.fold_axes.to_dict("records") if row["area"] == area}
    inside = d.measurements
    if area != LICENCE:
        inside = inside[inside.within(dict(d.areas)[area])]
    sigma = a.settings.kamb_sigma
    peaks = [float(np.nanmax(a.densities[(area, k)][2])) for k in kinds if (area, k) in a.densities]
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("kamb_density", unit="standard deviations"), [],
        limits=(0.0, max([*peaks, sigma + 4.0])),
    )  # fmt: skip
    for index, kind in enumerate(kinds):
        column, row = index % 3, index // 3
        axes = figure.add_axes((0.04 + 0.31 * column, 0.50 - 0.40 * row, 0.27, 0.34))
        part = inside[inside["type"] == kind]
        stat = rows[kind]
        _net(axes, "\n".join(textwrap.wrap(f"{kind}: {_form_words(stat)}", 60)))
        if (area, kind) in a.densities:
            _contours(axes, a.densities[(area, kind)], scale, sigma)
        else:
            axes.text(0.0, -1.06, f"not contoured: fewer than {a.settings.kamb_minimum} poles",
                      ha="center", va="top", fontsize=5.4, color="#555555")  # fmt: skip
        colour = TYPE_COLOURS[kind]
        if len(part) <= 80:
            for direction, dip in zip(part["dip_direction_deg"], part["dip_deg"], strict=True):
                gx, gy = _project(stats.great_circle(direction, dip))
                axes.plot(gx, gy, color=colour, lw=0.35, alpha=0.5, zorder=2)
        px, py = stats.net_positions(
            (part["dip_direction_deg"] + 180.0) % 360.0, 90.0 - part["dip_deg"]
        )
        axes.plot(px, py, "o", ms=2.4, mfc=colour, mec="black", mew=0.25, ls="", zorder=3)
        if stat["form"] == stats.CLUSTER:
            mx, my = stats.net_positions([stat["pole_trend_deg"]], [stat["pole_plunge_deg"]])
            axes.plot(mx, my, "s", ms=5, mfc="white", mec="black", mew=0.8, zorder=4)
        elif stat["form"] == stats.GIRDLE and kind not in FABRIC_TYPES:
            gx, gy = stats.net_positions([stat["e3_trend_deg"]], [stat["e3_plunge_deg"]])
            axes.plot(gx, gy, "^", ms=5, mfc="white", mec="black", mew=0.8, zorder=4)
        if kind in FABRIC_TYPES and _finite(folds.get(kind, {}).get("trend_deg")):
            _fold(axes, folds[kind])
    map_sheets.ramp_bar(figure, scale, (0.52, 0.90, 0.2, 0.018), horizontal=True,
                        title=f"Kamb density, standard deviations: lines every 2, filled above "
                              f"{sigma + 2:g} (uniform poles read {sigma:g})", size=6)  # fmt: skip
    _net_key(figure)
    return figure


def _net_key(figure) -> None:
    """What the nets' symbols are: lower-hemisphere equal-area projections of poles and planes."""

    from matplotlib.lines import Line2D

    handles = [
        Line2D([], [], marker="o", ls="", ms=3, mfc="#999999", mec="black", mew=0.25),
        Line2D([], [], color="#999999", lw=0.6),
        Line2D([], [], marker="s", ls="", ms=5, mfc="white", mec="black", mew=0.8),
        Line2D([], [], marker="^", ls="", ms=5, mfc="white", mec="black", mew=0.8),
        Line2D([], [], marker="*", ls="", ms=9, mfc="gold", mec="black", mew=0.6),
        Line2D([], [], marker="*", ls="", ms=9, mfc="white", mec="black", mew=0.6),
        Line2D([], [], color="black", lw=0.9, ls="--"),
    ]
    labels = [
        "pole to a plane",
        "the plane (great circle)",
        "mean pole, where the poles cluster",
        "pole of the girdle, where the poles girdle",
        "fold axis: the pole of the best-fit girdle",
        "fold axis undetermined",
        "best-fit girdle of the poles",
    ]
    figure.legend(handles, labels, loc="lower right", bbox_to_anchor=(0.96, 0.035), ncol=3,
                  fontsize=5.8, frameon=False,
                  title="Lower-hemisphere equal-area nets", title_fontsize=6)  # fmt: skip


def _contours(axes, density, scale, sigma: float) -> None:
    """Kamb contour lines every two standard deviations, and fill where the density lies two
    standard deviations above what uniform poles would give, so only a real concentration is
    shaded."""

    x, y, values, _cone = density
    grid = np.ma.masked_invalid(values)
    peak = float(np.nanmax(values)) if np.isfinite(values).any() else 0.0
    lines = np.arange(2.0, peak + 1e-9, 2.0)
    if len(lines):
        axes.contour(x, y, grid, levels=lines, colors="#333333", linewidths=0.35, zorder=1.5)
    filled = np.arange(sigma + 2.0, peak + 2.0, 2.0)
    if len(filled) > 1:
        fills = color_ramps.colourize((filled[:-1] + filled[1:]) / 2, scale) / 255.0
        axes.contourf(x, y, grid, levels=filled, colors=[tuple(c) for c in fills], alpha=0.8,
                      zorder=1)  # fmt: skip


def _finite(value) -> bool:
    return value is not None and isinstance(value, int | float) and math.isfinite(value)


def _fold(axes, fold: Mapping[Any, Any]) -> None:
    gx, gy = _project(stats.great_circle(fold["girdle_dip_direction_deg"], fold["girdle_dip_deg"]))
    axes.plot(gx, gy, color="black", lw=0.9, ls="--", zorder=4)
    fx, fy = stats.net_positions([fold["trend_deg"]], [fold["plunge_deg"]])
    face = "gold" if fold["determined"] else "white"
    axes.plot(fx, fy, "*", ms=9, mfc=face, mec="black", mew=0.6, zorder=5)
    words = "\n".join(textwrap.wrap(_fold_words(fold), 80))
    axes.text(0.0, -1.14, words, ha="center", va="top", fontsize=5.6)


def _fold_words(fold: Mapping[Any, Any]) -> str:
    return (
        f"Fold axis ({fold['fabric']}, {fold['count']} poles): plunge {fold['plunge_deg']:.0f} "
        f"towards {fold['trend_deg']:03.0f}, cone {fold['cone_deg']:.0f} deg"
        + ("" if fold["determined"] else f"; {fold['status']}")
    )


def _roses(d: Drawing, area: str, sets: Sequence[str]):
    a = d.analysis
    figure = map_sheets.new_sheet()
    subject = "Licence" if area == LICENCE else area
    map_sheets.titles(figure, d.project, f"{subject}: rose diagrams of strike")
    summary = {row["set"]: row for row in a.rose_summary.to_dict("records") if row["area"] == area}
    bins = a.roses[a.roses["area"] == area]
    width = math.radians(a.settings.rose_bin_deg)
    for index, name in enumerate(sets):
        column, row = index % 4, index // 4
        axes = figure.add_axes((0.04 + 0.24 * column, 0.52 - 0.40 * row, 0.19, 0.28),
                               projection="polar")  # fmt: skip
        part = bins[bins["set"] == name]
        part = part[(part["length_m"] if summary[name]["kind"] == "lines" else part["count"]) > 0]
        weights = part["length_m"] if summary[name]["kind"] == "lines" else part["count"]
        total = float(weights.sum()) or 1.0
        # Equal-area petals: the radius grows with the square root of the share.
        radius = np.sqrt(weights.to_numpy(float) / total)
        centres = np.radians(part["bin_from_deg"].to_numpy(float) + a.settings.rose_bin_deg / 2)
        colour = _set_colour(name)
        for offset in (0.0, math.pi):
            axes.bar(centres + offset, radius, width=width, bottom=0.0, color=colour,
                     edgecolor="black", linewidth=0.3, alpha=0.85)  # fmt: skip
        axes.set_theta_zero_location("N")
        axes.set_theta_direction(-1)
        axes.set_yticklabels([])
        axes.tick_params(labelsize=5.5)
        s = summary[name]
        amount = (
            f"{s['length_km']:,.1f} km"
            if s["kind"] == "lines"
            else f"{s['count']:,} plane{'' if s['count'] == 1 else 's'}"
        )
        axes.set_title(f"{name} ({amount})\nmean strike {s['axial_mean_strike_deg']:03.0f}, "
                       f"R {s['mean_resultant_length']:.2f}", fontsize=6.4, pad=8)  # fmt: skip
    notes = [
        f"Strikes in {a.settings.rose_bin_deg:g}-degree bins over 0-180, drawn on both ends; the "
        "petal's radius is the square root of its share, so its area is the share. Measured "
        "planes count one each; mapped traces and lineaments count by their length in "
        f"{a.settings.piece_m:g} m straight pieces. The mean strike is the axial mean on doubled "
        "angles, R its mean resultant length (1 all parallel, 0 no preferred strike).",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=0.07, width=230, bottom=0.03, size=6.6)
    return figure


def _set_colour(name: str) -> str:
    if name.startswith("measured "):
        return TYPE_COLOURS[name.removeprefix("measured ")]
    return LINE_STYLES.get(name, ("#4d4d4d", 0.0, None))[0]


# ---- tables -------------------------------------------------------------------------------------
def _reading_notes(sources: Sequence[Mapping[str, Any]]) -> list[str]:
    """What the summary says of each source's readings counted once though recorded more than
    once, and of those read by a stated correction: one note a source."""

    notes = []
    for s in sources:
        parts = []
        merged = s.get("repeats_merged", 0)
        if merged:
            parts.append(
                f"{merged:,} drawn planes repeat a reading of their trench and are counted with "
                "it, once"
            )
        replaced = [v for v in s.get("versions_replaced", [])
                    if v.get("replaced_identifier") not in (None, "", v.get("identifier"))]  # fmt: skip
        if replaced:
            parts.append(
                "a reading recorded under two identifiers is counted once, as its later version ("
                + ", ".join(f"{v['replaced_identifier']} as {v['identifier']}" for v in replaced)
                + ")"
            )
        if s.get("corrected"):
            parts.append(
                "read with the dip and strike entered in each other's fields swapped back: "
                + ", ".join(s["corrected"])
            )
        if parts:
            notes.append(f"{s['title']}: {'; '.join(parts)}.")
    return notes


def _summary(d: Drawing):
    a = d.analysis
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, d.project, "Geology: structural measurements and mapped structures")
    rows = [("Source", "Kind", "Files", "Rows", "Kept", "Set aside", "No attitude",
             "Type not declared")]  # fmt: skip
    for s in d.sources:
        undeclared = sum(s.get("undeclared_type_values", {}).values())
        set_aside = s.get("set_aside")
        rows.append((s["title"], s["kind"], f"{s['files']:,}", f"{s['rows']:,}",
                     f"{s['kept']:,}", "-" if set_aside is None else f"{set_aside:,}",
                     f"{sum(s.get('no_attitude', {}).values()):,}", f"{undeclared:,}"))  # fmt: skip
    y = sheet_tables.table(figure, rows, x=0.04, y=0.86, widths=(0.36, 0.08, 0.05, 0.05, 0.05,
                           0.07, 0.08, 0.1), size=SUMMARY_SIZE)  # fmt: skip
    licence = [r for r in a.orientations.to_dict("records") if r["area"] == LICENCE]
    rows = [("Type (licence)", "Planes", "Form", "Mean dip dir/dip", "Principal pole", "k", "a95",
             "Woodcock K")]  # fmt: skip
    rows += [
        (r["type"], f"{r['count']:,}", r["form"], _mean_plane(r),
         f"{r['e1_trend_deg']:03.0f}/{r['e1_plunge_deg']:.0f}", _number(r["k"]),
         _number(r["alpha95_deg"]), _number(r["woodcock_k"]))
        for r in licence
    ]  # fmt: skip
    y = sheet_tables.table(figure, rows, x=0.04, y=y - 0.025, widths=(0.14, 0.07, 0.07, 0.12, 0.1,
                           0.06, 0.06, 0.08), size=SUMMARY_SIZE)  # fmt: skip
    folds = [r for r in a.fold_axes.to_dict("records") if r["area"] == LICENCE]
    rows = [("Fold axis (licence)", "Poles", "Plunge/trend", "Cone", "Status")]
    rows += [
        (r["fabric"], f"{r['count']:,}",
         f"{r['plunge_deg']:.0f}/{r['trend_deg']:03.0f}" if _finite(r.get("trend_deg")) else "-",
         _number(r.get("cone_deg")), r["status"])
        for r in folds
    ]  # fmt: skip
    y = sheet_tables.table(figure, rows, x=0.04, y=y - 0.025,
                           widths=(0.13, 0.05, 0.08, 0.05, 0.65), size=SUMMARY_SIZE)  # fmt: skip
    roses = [r for r in a.rose_summary.to_dict("records") if r["area"] == LICENCE]
    rows = [("Rose (licence)", "Planes or km", "Mean strike", "R", "Strongest bins")]
    rows += [
        (r["set"],
         f"{r['count']:,}" if r["kind"] == "measurements" else f"{r['length_km']:,.1f} km",
         f"{r['axial_mean_strike_deg']:03.0f}", f"{r['mean_resultant_length']:.2f}",
         r["strongest_bins"])
        for r in roses
    ]  # fmt: skip
    y = sheet_tables.table(figure, rows, x=0.04, y=y - 0.025, widths=(0.2, 0.1, 0.08, 0.05, 0.5),
                           size=SUMMARY_SIZE)  # fmt: skip
    notes = [*a.notes, *_reading_notes(d.sources)]
    if len(d.set_aside):
        counts = d.set_aside["check"].value_counts()
        notes.append(
            f"{len(d.set_aside):,} rows set aside: "
            + "; ".join(f"{reason} ({count})" for reason, count in counts.items())
            + " (tables/set_aside.csv lists each with its values)."
        )
    # The notes go below the last table however long it runs; the footer sits under 0.05.
    map_sheets.wrapped(figure, notes, x=0.04, y=max(y - 0.02, 0.08), width=220, bottom=0.05,
                       size=6.6)  # fmt: skip
    return figure


def _mean_plane(row: Mapping[Any, Any]) -> str:
    """A type's mean plane where its poles cluster, a dash where they have no mean."""

    if row["form"] != stats.CLUSTER:
        return "-"
    return f"{row['mean_dip_direction_deg']:03.0f}/{row['mean_dip_deg']:.0f}"


def _number(value) -> str:
    return f"{value:.0f}" if _finite(value) and abs(value) >= 10 else (
        f"{value:.2f}" if _finite(value) else map_sheets.MISSING
    )  # fmt: skip


#: The orientation table: its type, its columns' widths as shares of the sheet's width, its
#: heading, and the height a sheet gives it, as a share of the sheet's: what 44 rows of one line
#: take under a heading of one.
_TABLE_SIZE = 6.8
_TABLE_WIDTHS = (0.15, 0.11, 0.05, 0.07, 0.08, 0.08, 0.08, 0.05, 0.05, 0.05, 0.05, 0.07)
_TABLE_HEADER = ("Area", "Type", "Planes", "Form", "Mean plane", "Principal pole", "Girdle pole",
                 "k", "a95", "S1", "S3", "Woodcock K")  # fmt: skip
_TABLE_ROOM = sheet_tables.table_line(_TABLE_SIZE) * (1 + sheet_tables.HEADING_GAP + 44)


def _table_sheets(d: Drawing) -> list[sheet_package.Sheet]:
    table = d.analysis.orientations
    if not len(table):
        return []
    sets = d.analysis.sets
    rows = []
    for r in table.to_dict("records"):
        rows.append(
            (r["area"], r["type"], str(r["count"]), r["form"], _mean_plane(r),
             f"{r['e1_trend_deg']:03.0f}/{r['e1_plunge_deg']:.0f}",
             f"{r['e3_trend_deg']:03.0f}/{r['e3_plunge_deg']:.0f}", _number(r["k"]),
             _number(r["alpha95_deg"]), _number(r["s1"]), _number(r["s3"]),
             _number(r["woodcock_k"]))
        )  # fmt: skip
        own = sets[(sets["area"] == r["area"]) & (sets["type"] == r["type"])] if len(sets) else sets
        rows += [
            (r["area"], f"{r['type']} set {s['set']}", str(s["count"]),
             f"silhouette {s['silhouette']:.2f}",
             f"{s['mean_dip_direction_deg']:03.0f}/{s['mean_dip_deg']:.0f}", "-", "-",
             _number(s["k"]), _number(s["alpha95_deg"]), "", "", "")
            for s in own.to_dict("records")
        ]  # fmt: skip
    pages = sheet_tables.table_pages(
        [_TABLE_HEADER, *rows], widths=_TABLE_WIDTHS, size=_TABLE_SIZE, room=_TABLE_ROOM
    )
    return [
        sheet_package.Sheet(
            "Orientations" if len(pages) == 1 else f"Orientations_{n}",
            lambda part=part: _orientation_table(d, part),
        )
        for n, part in enumerate(pages, start=1)
    ]


def _orientation_table(d: Drawing, rows):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, d.project, "Orientation of each structure type, by area")
    sheet_tables.table(figure, [_TABLE_HEADER, *rows], x=0.04, y=0.86, widths=_TABLE_WIDTHS,
                       size=_TABLE_SIZE)  # fmt: skip
    return figure
