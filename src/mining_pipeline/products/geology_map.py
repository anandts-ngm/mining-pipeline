"""A geological map drawn with a package's maps, in its QGIS project and in the 3-D view.

A map is the polygons of one vector layer, each holding the code of its rock unit. It is
declared by :class:`GeologyMap` in a package's, the licence project's or the 3-D view's
specification and read by :func:`read`. A map without an ``area`` is drawn on every sheet that is
not an area's own; an area's map is drawn on that area's sheets instead (:func:`for_sheet`), and
a specification whose map names none of its areas is refused (:func:`check_areas`). The units
take the colour standard's geology colours (``color_ramps.geology_unit_colours``) over the
sorted union of the unit codes of every map a specification declares (:func:`read_all`), so a
code has one colour on every map and sheet of a package; the 3-D view takes the colours the
licence's geology package drew its units in (:func:`package_colours`). A package's QGIS project
fills them beneath its points and lines, or draws their contacts above its grids
(``package_outputs.geology_layers``). Nothing here computes from the map; it is drawn as
delivered.

A unit's legend entry is its code and the words the map declares for it, its name, its age and
its description (:func:`unit_words`), the same on the sheets, in the QGIS project and in the 3-D
view. A unit whose polygons give one of these differently is never given their wordings joined as
one: its entry says the word differs between its polygons and lists each wording with the
polygons giving it (:data:`DIFFERS`), and each polygon keeps its own words.

A map may declare an overlay (:class:`MapOverlay`): polygons of classes that are not rock units
but lie over them, such as the alteration zones Tsagaan Del's 2026 map cuts out of the units they
alter while keeping each zone's unit in its own field. They are filled as their unit and hatched
over it by class (:data:`HATCHES`), so the map reads both the rock and its alteration.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mining_pipeline.core.geology.geology_maps import (
    AGE,
    CLASS,
    DESCRIPTION,
    NAME,
    UNIT,
    GeologyMap,
    MapOverlay,
    MapsOverDeclaredAreas,
    MapUnits,
    OverlayLayer,
    Wordings,
    check_areas,
    read_map,
    read_maps,
)
from mining_pipeline.products import color_ramps

__all__ = [
    "CONTACTS",
    "DIFFERS",
    "FILLED",
    "GROUP",
    "HATCHES",
    "STRUCTURES_GROUP",
    "UNDESCRIBED",
    "GeologyLayer",
    "GeologyMap",
    "MapOverlay",
    "MapsOverDeclaredAreas",
    "check_areas",
    "draw",
    "draw_sheet_maps",
    "for_sheet",
    "layer_name",
    "legend",
    "legend_label",
    "package_colours",
    "read",
    "read_all",
    "readable_code",
    "statement",
    "style",
    "unit_label",
    "unit_words",
]

#: The QGIS group a package's geology layers stand in, and the 3-D view's group of its drapes.
GROUP = "Geology"
#: The QGIS group a package's copy of the maps' faults and veins stands in. The geology package
#: draws them with their attitudes, so a licence project holding it files the copies as context.
STRUCTURES_GROUP = "Mapped structures"
#: How contacts are drawn over a grid, on the sheets and in the QGIS projects: colour, opacity
#: and line width in points.
CONTACT_COLOUR, CONTACT_ALPHA, CONTACT_WIDTH_PT = "#2b2b2b", 0.6, 0.3
#: How the Methods sheet says a package draws the maps: filled under its data, or as contacts
#: over its grids.
FILLED = (
    "each unit filled pale in the colour standard's geology colour for its code under the data, "
    "on the plans and in the QGIS project"
)
CONTACTS = "as their units' contacts over the grids, on the sheets and in the QGIS project"
#: The overlay classes' hatchings, in their sorted order, as matplotlib draws them and as the
#: QGIS brush style that draws the same lines; a seventh class takes the first again.
HATCHES = (
    ("////", "b_diagonal"), ("\\\\", "f_diagonal"), ("xxxx", "diagcross"), ("++", "cross"),
    ("----", "horizontal"), ("||||", "vertical"),
)  # fmt: skip
#: The colour an overlay is hatched in, on the sheets and in the QGIS project.
OVERLAY_COLOUR = "#7a1f1f"


@dataclass(frozen=True)
class GeologyLayer:
    """A map as read (``geology_maps.MapUnits``) with each unit's colour: its title and area, its
    polygons with their ``unit`` and words in the package's CRS, the words by unit for each field
    the map declares, its overlay and the source map's scale."""

    title: str
    area: str | None
    units: Any
    colours: dict[str, str]
    words: dict[str, Wordings] = field(default_factory=dict)
    overlay: OverlayLayer | None = None
    scale: str | None = None


#: The index of a unit code written after an underscore (``Q_IV``, the Holocene of the
#: Quaternary), which a map sets below the line as the codes written with subscript digits
#: (``D₂``) already are.
_INDEX = re.compile(r"_([A-Za-z0-9.+-]+)")


#: A digitiser's mark that a code was read uncertainly from its source, written after it
#: (Heseg Uul's master writes ``δπJ [?]`` where its 1983 legend is partly illegible): a sheet
#: writes it as geological maps do, a query mark set against the code (``δπJ?``).
_UNCERTAIN = re.compile(r"\s*[\[(]\s*\?\s*[\])]\s*$")
#: The genetic index of a Quaternary deposit that a source writes after the code as the first
#: letter of the Russian or Mongolian word (``Q_IV э``, эоловые, the aeolian sands), with the
#: Latin index the Soviet and Mongolian map standards set before the age instead (``vQ_IV``;
#: the Russian legend instructions write the aeolian deposits ``v``). A letter not listed here
#: is written as recorded.
_GENETIC = {"э": "v"}


def readable_code(code: str) -> str:
    """A unit code as a reader of a geological map reads it: an uncertain reading's mark set as a
    query mark (:data:`_UNCERTAIN`) and a genetic index written in Cyrillic after the code set
    before it in its Latin letter (:data:`_GENETIC`), the rest as recorded. The map's own data
    keep the code as it was recorded; only a sheet's words change."""

    text = _UNCERTAIN.sub("?", " ".join(str(code).split()))
    head, _, tail = text.rpartition(" ")
    if head and tail.lower() in _GENETIC:
        text = _GENETIC[tail.lower()] + head
    return text


def unit_label(code: str) -> str:
    """A unit code as a sheet prints it (:func:`readable_code`): an index written after an
    underscore set as a subscript (matplotlib's mathtext in the regular font), the rest as
    recorded. A code whose index the source writes with subscript characters is unchanged."""

    text = readable_code(code)
    if not _INDEX.search(text):
        return text
    text = text.replace("$", r"\$")
    return _INDEX.sub(lambda found: rf"$_{{\mathregular{{{found.group(1)}}}}}$", text)


#: What a legend says of a code the source map leaves undescribed, where it describes the others.
UNDESCRIBED = "not described on the source map"
#: What a legend says of a unit whose polygons give its name, age or description differently,
#: before each wording with the polygons giving it.
DIFFERS = {
    NAME: "name differs between its polygons",
    AGE: "age differs between its polygons",
    DESCRIPTION: "description differs between its polygons",
}
#: The characters a legend entry's description is wrapped at.
DESCRIPTION_WIDTH = 46
#: The size of a units' legend's title, in points.
LEGEND_TITLE_SIZE = 5.5


def _wordings(layer: GeologyLayer | OverlayLayer) -> dict[str, Wordings]:
    """The words a map gives its units (an overlay its classes, by its description alone)."""

    if isinstance(layer, OverlayLayer):
        return {} if layer.descriptions is None else {DESCRIPTION: layer.descriptions}
    return layer.words


def unit_words(layer: GeologyLayer | OverlayLayer, unit: str) -> tuple[str, ...] | None:
    """What a legend says of ``unit`` after its code: its name, its age and its description, each
    where the map declares a field for it and as the source map gives it; :data:`UNDESCRIBED`
    for a description the source leaves blank, nothing for a blank name or age; and, where its
    polygons give one of them differently, :data:`DIFFERS` with each wording and the polygons
    giving it, most first. ``None`` where the map declares none of the three fields. Nothing is
    guessed for words the source does not give."""

    held = _wordings(layer)
    if not any(name in held for name in DIFFERS):
        return None
    words: list[str] = []
    for name in DIFFERS:
        if name not in held:
            continue
        differing = held[name].differing.get(unit)
        if differing:
            given = "; ".join(f"{text} ({count})" for text, count in differing)
            words.append(f"{DIFFERS[name]}: {given}")
        elif agreed := held[name].get(unit):
            words.append(agreed)
        elif name == DESCRIPTION:
            words.append(UNDESCRIBED)
    return tuple(words)


def _entry(code: str, words: tuple[str, ...] | None) -> str:
    """A legend entry on a sheet or in the QGIS project: the code and its words."""

    if words is None:
        return code
    if words == (UNDESCRIBED,):
        return f"{code} ({UNDESCRIBED})"
    return f"{code}: {' · '.join(words)}" if words else code


def legend_label(
    layer: GeologyLayer | OverlayLayer, unit: str, *, width: int | None = DESCRIPTION_WIDTH
) -> str:
    """A unit's or an overlay class's legend entry on a sheet: its code (:func:`unit_label`) and
    its words (:func:`unit_words`), wrapped at ``width`` characters (unwrapped where ``None``)."""

    label = unit_label(unit)
    words = unit_words(layer, unit)
    if width is None:
        return _entry(label, words)
    # Wrapped with the code as written (:func:`readable_code`), about as wide as it is drawn (its
    # mathtext source is many times longer), and its spaces made unbreakable so that the code
    # stays on one line and can be set as drawn afterwards.
    code = readable_code(unit).replace(" ", "\xa0")
    text = _entry(code, words)
    wrapped = "\n".join(textwrap.wrap(text, width, break_long_words=False)) or text
    return wrapped.replace(code, label, 1)


def colour(read: MapUnits, colours: dict[str, str] | None = None) -> GeologyLayer:
    """The map ``read`` with each unit's colour: from ``colours`` where given, else the colour
    standard's geology colours over its own unit codes."""

    own = color_ramps.geology_unit_colours(read.units[UNIT])
    shared = own if colours is None else colours
    return GeologyLayer(
        read.title,
        read.area,
        read.units,
        {unit: shared[unit] for unit in own},
        read.words,
        read.overlay,
        read.scale,
    )


def read(item: GeologyMap, path: Path, epsg: int) -> GeologyLayer:
    """The map ``item`` declares, from ``path`` (its file, resolved by the caller), in ``epsg``,
    read by ``geology_maps.read_map`` and coloured by its own unit codes."""

    return colour(read_map(item, path, epsg))


def read_all(
    items: Sequence[GeologyMap],
    base: Path,
    epsg: int,
    *,
    colours: Mapping[str, str] | None = None,
    colours_of: str = "",
) -> tuple[GeologyLayer, ...]:
    """Every map ``items`` declare, their paths resolved beside ``base``, coloured together: the
    colours are assigned once over the sorted union of every map's unit codes, so a code two
    maps share takes one colour on both. Where ``colours`` are given (another product's, named
    ``colours_of``: :func:`package_colours`), each unit takes its colour there instead, and a map
    holding a unit they lack is refused, as it would be drawn in a colour that product never
    gave it."""

    maps = read_maps(items, base, epsg)
    codes = {str(unit) for read in maps for unit in read.units[UNIT]}
    if colours is None:
        colours = color_ramps.geology_unit_colours(codes)
    elif missing := sorted(codes - set(colours)):
        raise ValueError(
            f"the geological maps hold units {colours_of or 'the colours given'} has no colour "
            f"for: {missing}. Declare the maps by the unit fields it reads, or remake it with "
            "these maps."
        )
    return tuple(colour(read, dict(colours)) for read in maps)


def layer_name(number: int) -> str:
    """The layer a package's GeoPackage holds its ``number``-th map's units in (from 1)."""

    return f"geology_{number}"


#: The layers of a package's GeoPackage holding its maps' units (:func:`layer_name`).
_LAYER = re.compile(r"geology_\d+")


def package_colours(path: Path) -> dict[str, str]:
    """The colour each unit takes in the package whose GeoPackage is ``path``: the colour
    standard's geology colours over the sorted union of the units its maps' layers
    (:func:`layer_name`) hold, as :func:`read_all` coloured them when the package was made."""

    from mining_pipeline.core.spatial.vector_io import layer_names, read_attributes

    codes = {
        str(unit)
        for name in layer_names(path)
        if _LAYER.fullmatch(name)
        for unit in read_attributes(path, name, columns=[UNIT])[UNIT].dropna()
    }
    return color_ramps.geology_unit_colours(codes)


def for_sheet(layers: Sequence[GeologyLayer], area: str | None = None) -> tuple[GeologyLayer, ...]:
    """The maps a sheet draws: an area's own maps on its sheets where it has any, else the maps
    that belong to no area."""

    own = tuple(layer for layer in layers if area is not None and layer.area == area)
    return own or tuple(layer for layer in layers if layer.area is None)


def draw(axes, layers: Sequence[GeologyLayer], frame, *, fill: bool = True) -> list:
    """Draw ``layers`` on ``axes`` over ``frame`` (west, east, south, north): each unit filled in
    its colour at the standard's underlay opacity under everything else, or, without ``fill``,
    the units' outlines over a grid that would hide an underlay. Returns the legend handles of
    the units drawn, in their sorted order."""

    from matplotlib.patches import Patch, PathPatch

    west, east, south, north = frame
    alpha = color_ramps.GEOLOGY_UNDERLAY_ALPHA
    handles = []
    for layer in layers:
        clipped = layer.units.clip_by_rect(west, south, east, north)
        present = layer.units.assign(geometry=clipped)
        present = present[~present.geometry.is_empty]
        for unit in sorted(present[UNIT].unique()):
            path = _path(present.loc[present[UNIT] == unit, "geometry"])
            if path is None:
                continue
            colour = layer.colours[unit]
            if fill:
                axes.add_patch(PathPatch(path, facecolor=colour, alpha=alpha, edgecolor="#6e6e6e",
                                         linewidth=0.2, zorder=0.5))  # fmt: skip
                handles.append(Patch(facecolor=colour, alpha=alpha, edgecolor="#6e6e6e",
                                     linewidth=0.3, label=legend_label(layer, unit)))  # fmt: skip
            else:
                axes.add_patch(PathPatch(path, facecolor="none", edgecolor=CONTACT_COLOUR,
                                         linewidth=CONTACT_WIDTH_PT, alpha=CONTACT_ALPHA,
                                         zorder=2.5))  # fmt: skip
        if not fill and len(present):
            handles.append(contact_handle(layer))
        if fill and layer.overlay is not None:
            handles += _draw_overlay(axes, layer.overlay, frame)
    return handles


def _hatch(code: str, codes) -> tuple[str, str]:
    """The hatching (matplotlib's and QGIS's) of overlay class ``code`` among ``codes``."""

    return HATCHES[sorted(set(codes)).index(code) % len(HATCHES)]


def _draw_overlay(axes, overlay: OverlayLayer, frame) -> list:
    """An overlay's classes hatched over the units in ``frame``, and their legend handles."""

    from matplotlib.patches import Patch, PathPatch

    west, east, south, north = frame
    zones = overlay.zones.assign(geometry=overlay.zones.clip_by_rect(west, south, east, north))
    zones = zones[~zones.geometry.is_empty]
    handles = []
    for code in sorted(zones[CLASS].unique()):
        path = _path(zones.loc[zones[CLASS] == code, "geometry"])
        if path is None:
            continue
        hatch = _hatch(code, overlay.zones[CLASS])[0]
        axes.add_patch(PathPatch(path, facecolor="none", edgecolor=OVERLAY_COLOUR, hatch=hatch,
                                 linewidth=0.3, zorder=0.6))  # fmt: skip
        handles.append(Patch(facecolor="none", edgecolor=OVERLAY_COLOUR, hatch=hatch,
                             linewidth=0.3, label=f"{overlay.title}: "
                             f"{legend_label(overlay, code)}"))  # fmt: skip
    return handles


def contact_handle(layer: GeologyLayer, width: int | None = None):
    """The key's entry of ``layer`` drawn as its units' contacts (:func:`draw` without fill),
    for a map's legend or, under small panels that carry none, their sheet's key, its words
    wrapped at ``width`` characters where a narrow key needs it."""

    import textwrap

    from matplotlib.lines import Line2D

    label = f"Geological contacts: {layer.title}"
    return Line2D(
        [], [], color=CONTACT_COLOUR, linewidth=0.6,
        label=label if width is None else textwrap.fill(label, width),
    )  # fmt: skip


def _path(geometries):
    """One matplotlib path of every polygon in ``geometries``, holes kept; None when none is a
    polygon (a clip can leave only an edge)."""

    import numpy as np
    from matplotlib.path import Path as Outline

    vertices, codes = [], []
    for geometry in geometries:
        for part in getattr(geometry, "geoms", (geometry,)):
            if part.geom_type == "MultiPolygon":
                polygons = list(part.geoms)
            elif part.geom_type == "Polygon":
                polygons = [part]
            else:
                continue
            for polygon in polygons:
                for ring in (polygon.exterior, *polygon.interiors):
                    xy = np.asarray(ring.coords, float)[:, :2]
                    if len(xy) < 4:
                        continue
                    vertices.append(xy)
                    codes.append(
                        [Outline.MOVETO] + [Outline.LINETO] * (len(xy) - 2) + [Outline.CLOSEPOLY]
                    )
    if not vertices:
        return None
    return Outline(np.concatenate(vertices), np.concatenate(codes))


def draw_sheet_maps(axes, layers, frame, *, area: str | None = None, fill: bool = True) -> None:
    """Draw the maps of ``layers`` a sheet of ``area`` takes (:func:`for_sheet`) with their
    legend: filled under the data, or as contacts over a grid where not ``fill``."""

    drawn = for_sheet(layers, area)
    legend(axes, draw(axes, drawn, frame, fill=fill), drawn)


#: The narrowest a units' legend wraps its maps' titles to, in inches: a legend of a few short
#: codes is narrower than a title can be read in.
LEGEND_TITLE_MIN_IN = 1.5


def legend(axes, handles: Sequence[Any], layers: Sequence[GeologyLayer]) -> None:
    """The units' legend in the map, as small as its entries: each map's title on lines of its
    own, wrapped to the entries' width, and the box placed as the map is drawn where it covers
    the least of the lines, marks and names drawn (``sheet_labels.ClearLegend``), in the lower
    right where that is as clear as anywhere. It is kept beside any legend drawn later."""

    from mining_pipeline.products import package_frame, sheet_labels

    if not handles:
        return
    # Counted in lines: an entry carrying its unit's description takes one line or more.
    lines = sum(str(handle.get_label()).count("\n") + 1 for handle in handles)
    columns = 1 if lines <= 12 else 2 if lines <= 30 else 3
    box = sheet_labels.ClearLegend(
        axes, list(handles), [handle.get_label() for handle in handles],
        loc=sheet_labels.LEGEND_PLACES[0], fontsize=4.5, ncol=columns, title="",
        title_fontsize=LEGEND_TITLE_SIZE, framealpha=0.85, handlelength=1.2,
    )  # fmt: skip
    box.set_zorder(6)
    axes.add_artist(box)
    # Two maps' titles joined on one line made a box four times as wide as its two short columns
    # of codes (Nergui Undur's Zuun map, documents audit of 5 December 2026).
    figure = axes.figure
    entries = box.get_window_extent(figure.canvas.get_renderer()).width / figure.dpi
    width = max(entries, LEGEND_TITLE_MIN_IN)
    box.set_title(
        "\n".join(package_frame.wrap(layer.title, width, LEGEND_TITLE_SIZE) for layer in layers)
    )


def style(layer: GeologyLayer, *, fill: bool = True) -> str:
    """The QGIS style of a map's layer: its units categorised in the colours the sheets fill
    them with, at the same opacity, or, without ``fill``, its units' contacts as the sheets draw
    them over a grid."""

    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        polygon_fill,
        polygon_outline,
        qgis_rgba,
        single_symbol_qml,
    )

    if not fill:
        width_mm = round(CONTACT_WIDTH_PT * 25.4 / 72.0, 3)
        colour = qgis_rgba(CONTACT_COLOUR, CONTACT_ALPHA)
        return single_symbol_qml(polygon_outline(colour, width_mm), geometry_type=2)
    categories = []
    for unit in sorted(layer.colours):
        rgba = qgis_rgba(layer.colours[unit], color_ramps.GEOLOGY_UNDERLAY_ALPHA)
        label = _entry(unit, unit_words(layer, unit))
        categories.append((unit, label, polygon_fill(rgba, "110,110,110,255", 0.1)))
    return categorized_qml(UNIT, categories, geometry_type=2)


def overlay_style(overlay: OverlayLayer) -> str:
    """The QGIS style of a map's overlay: each class hatched as the sheets hatch it."""

    from mining_pipeline.products.qgis_project import categorized_qml, polygon_fill, qgis_rgba

    colour = qgis_rgba(OVERLAY_COLOUR)
    categories = []
    for code in sorted(set(overlay.zones[CLASS])):
        label = _entry(code, unit_words(overlay, code))
        style = _hatch(code, overlay.zones[CLASS])[1]
        categories.append((code, label, polygon_fill(colour, colour, 0.1, style=style)))
    return categorized_qml(CLASS, categories, geometry_type=2)


def statement(layers: Sequence[GeologyLayer], *, drawn: str = FILLED) -> tuple[str, ...]:
    """The Methods sentence of the maps, ``drawn`` saying how the sheets and the QGIS project
    show them (:data:`FILLED`, :data:`CONTACTS`); nothing without a map."""

    if not layers:
        return ()
    maps = "; ".join(
        f"{layer.title} ({len(layer.colours)} units"
        f"{'' if layer.area is None else ', on the sheets of ' + layer.area}"
        + (
            ""
            if layer.overlay is None
            else f", with {layer.overlay.title.lower()} ({len(set(layer.overlay.zones[CLASS]))} "
            "classes) hatched over the units"
        )
        + ")"
        for layer in layers
    )
    return (f"Geology: the declared geological maps are drawn as delivered, {drawn}: {maps}.",)
