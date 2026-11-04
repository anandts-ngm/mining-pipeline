"""A geological map drawn with a package's maps, in its QGIS project and in the 3-D view.

A map is the polygons of one vector layer, each holding the code of its rock unit. It is
declared by :class:`GeologyMap` in a package's, the licence project's or the 3-D view's
specification and read by :func:`read`. A map without an ``area`` is drawn on every sheet that is
not an area's own; an area's map is drawn on that area's sheets instead (:func:`for_sheet`), and
a specification whose map names none of its areas is refused (:func:`check_areas`). The units
take the colour standard's geology colours (``color_ramps.geology_unit_colours``) over the
sorted union of the unit codes of every map a specification declares (:func:`read_all`), so a
code has one colour on every map, sheet, project and view of the licence. A package's QGIS
project fills them beneath its points and lines, or draws their contacts above its grids
(``package_outputs.geology_layers``). Nothing here computes from the map; it is drawn as
delivered.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.products import color_ramps

__all__ = [
    "CONTACTS",
    "FILLED",
    "GROUP",
    "GeologyLayer",
    "GeologyMap",
    "check_areas",
    "draw",
    "draw_sheet_maps",
    "for_sheet",
    "legend",
    "read",
    "read_all",
    "statement",
    "style",
]

#: The QGIS group a package's geology layers stand in, and the 3-D view's group of its drapes.
GROUP = "Geology"
#: The unit column of the layers a package writes.
UNIT = "unit"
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


class GeologyMap(BaseModel):
    """One geological map: the polygons of a vector layer, coloured by the unit code ``unit``
    names. ``area`` is the area on whose sheets it is drawn, the licence's other sheets when
    none. Layer and field names are matched with surrounding spaces ignored: Nudengiin Khar's
    Nogoon Tolgoi map ends its names in spaces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    unit: str = Field(min_length=1)
    area: str | None = None


@dataclass(frozen=True)
class GeologyLayer:
    """A map as read: its title and area, its polygons with their ``unit`` in the package's CRS,
    and each unit's colour."""

    title: str
    area: str | None
    units: Any
    colours: dict[str, str]


def check_areas(items: Sequence[GeologyMap], areas: Sequence[str]) -> None:
    """Refuse a map whose ``area`` is not one of ``areas``, the names of the areas the
    specification declares. An area's map is drawn only on that area's sheets, so a map naming
    an area that is misspelt, renamed or not declared would be drawn on no sheet at all."""

    names = list(areas)
    for item in items:
        if item.area is not None and item.area not in names:
            raise ValueError(
                f"the geological map {item.title!r} is declared for the area {item.area!r}, "
                f"which is not one of the areas the specification declares: {names}"
            )


def read(item: GeologyMap, path: Path, epsg: int) -> GeologyLayer:
    """The map ``item`` declares, from ``path`` (its file, resolved by the caller), in ``epsg``.

    The layer is read by ``vector_io.read_layer_in``, which opens a GeoPackage immutable and
    refuses a layer without a declared CRS. A named layer or field the file does not hold, and a
    map without one unit, are refused.
    """

    import pyogrio

    from mining_pipeline.core.spatial.vector_io import read_layer_in

    layer = None
    if item.layer is not None:
        names = [str(name) for name, _ in pyogrio.list_layers(path)]
        matches = [name for name in names if name.strip() == item.layer.strip()]
        if len(matches) != 1:
            raise ValueError(f"{path} holds no single layer named {item.layer!r}: {names}")
        layer = matches[0]
    frame = read_layer_in(path, layer, epsg)
    fields = [name for name in frame.columns if str(name).strip() == item.unit.strip()]
    if len(fields) != 1:
        raise ValueError(f"{path} ({item.layer or 'first layer'}) has no field {item.unit!r}")
    units = frame[fields[0]].astype("string").str.strip()
    keep = units.notna() & units.ne("") & frame.geometry.notna() & ~frame.geometry.is_empty
    if not keep.any():
        raise ValueError(f"{path} ({item.layer or 'first layer'}) holds no polygon with a unit")
    polygons = (
        frame.loc[keep, ["geometry"]]
        .assign(**{UNIT: units[keep].astype(str)})[[UNIT, "geometry"]]
        .reset_index(drop=True)
    )
    return GeologyLayer(
        item.title, item.area, polygons, color_ramps.geology_unit_colours(polygons[UNIT])
    )


def read_all(items: Sequence[GeologyMap], base: Path, epsg: int) -> tuple[GeologyLayer, ...]:
    """Every map ``items`` declare, their paths resolved beside ``base``, coloured together: the
    colours are assigned once over the sorted union of every map's unit codes, so a code two
    maps share takes one colour on both."""

    from dataclasses import replace

    from mining_pipeline.core.datasets.paths import beside

    layers = tuple(read(item, beside(item.path, base), epsg) for item in items)
    shared = color_ramps.geology_unit_colours(unit for layer in layers for unit in layer.colours)
    return tuple(
        replace(layer, colours={unit: shared[unit] for unit in layer.colours}) for layer in layers
    )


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

    from matplotlib.lines import Line2D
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
                                     linewidth=0.3, label=unit))  # fmt: skip
            else:
                axes.add_patch(PathPatch(path, facecolor="none", edgecolor=CONTACT_COLOUR,
                                         linewidth=CONTACT_WIDTH_PT, alpha=CONTACT_ALPHA,
                                         zorder=2.5))  # fmt: skip
        if not fill and len(present):
            handles.append(Line2D([], [], color=CONTACT_COLOUR, linewidth=0.6,
                                  label=f"Geological contacts: {layer.title}"))  # fmt: skip
    return handles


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


def legend(axes, handles: Sequence[Any], layers: Sequence[GeologyLayer]) -> None:
    """The units' legend in the map's lower right, clear of the scale bar in its lower left, kept
    beside any legend drawn later."""

    if not handles:
        return
    title = "; ".join(layer.title for layer in layers)
    columns = 1 if len(handles) <= 12 else 2 if len(handles) <= 30 else 3
    box = axes.legend(handles=list(handles), loc="lower right", fontsize=4.5, ncol=columns,
                      title=title, title_fontsize=5.5, framealpha=0.85, handlelength=1.2)  # fmt: skip
    box.set_zorder(6)
    axes.add_artist(box)


def style(layer: GeologyLayer, *, fill: bool = True) -> str:
    """The QGIS style of a map's layer: its units categorised in the colours the sheets fill
    them with, at the same opacity, or, without ``fill``, its units' contacts as the sheets draw
    them over a grid."""

    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        polygon_fill,
        polygon_outline,
        single_symbol_qml,
    )

    if not fill:
        red, green, blue = (round(255 * value) for value in color_ramps.hex_to_rgb(CONTACT_COLOUR))
        width_mm = round(CONTACT_WIDTH_PT * 25.4 / 72.0, 3)
        colour = f"{red},{green},{blue},{round(255 * CONTACT_ALPHA)}"
        return single_symbol_qml(polygon_outline(colour, width_mm), geometry_type=2)
    alpha = round(255 * color_ramps.GEOLOGY_UNDERLAY_ALPHA)
    categories = []
    for unit in sorted(layer.colours):
        red, green, blue = color_ramps.hex_to_rgb(layer.colours[unit])
        rgba = f"{round(red * 255)},{round(green * 255)},{round(blue * 255)},{alpha}"
        categories.append((unit, unit, polygon_fill(rgba, "110,110,110,255", 0.1)))
    return categorized_qml(UNIT, categories, geometry_type=2)


def statement(layers: Sequence[GeologyLayer], *, drawn: str = FILLED) -> tuple[str, ...]:
    """The Methods sentence of the maps, ``drawn`` saying how the sheets and the QGIS project
    show them (:data:`FILLED`, :data:`CONTACTS`); nothing without a map."""

    if not layers:
        return ()
    maps = "; ".join(
        f"{layer.title} ({len(layer.colours)} units{'' if layer.area is None else ', on the sheets of ' + layer.area})"
        for layer in layers
    )
    return (f"Geology: the declared geological maps are drawn as delivered, {drawn}: {maps}.",)
