"""A licence's mapped geology in its 3-D view: the layers of the view's Geology group, drawn on the
ground as the sources deliver them (the owner's layers of 9 December 2026).

The group has five headings (:data:`GEOLOGY_GROUPS`):

* Lithology: each geological map the view declares (``geology_map.GeologyMap``), a layer named
  Rock units and the map's title (:data:`ROCK_UNITS`), its units as filled polygons, read as every
  package reads them (``geology_map.read_all``) and each named by its code, name, age and
  description as the packages' legends name it (``geology_map.unit_words``), each polygon's
  details giving its own words, its map and the map's scale. The units take the colours the
  licence's geology package drew them in, by map, where the view is given its run
  (:func:`lithology_maps`, ``geology_map.package_colours``), so a unit has one colour in the
  package and the view; else the colours the packages would give the view's own maps (their
  source maps' colours, ``geology_map.unit_colours``). A map is a geologist's interpretation of
  field mapping, and its layer is recorded as one.
* Structural geology: the mapped structures and the measured attitudes the licence's geology
  package read (its sealed run's GeoPackage, ``geology_package.layers``), each mapped type as a
  layer of its own (:data:`TRACE_LAYERS`), each set of traces named by what it is and the map it
  was traced on (:data:`MAPPED`, ``Mapped fault · Tsagaan Del 1:5,000 map lines``), the attitudes as the package's strike line and dip tick
  (``measurement_symbols``), and the terrain run's lineament draft, named as the unreviewed machine
  draft it is. A magnetic run's tilt-derivative zero lines (``magnetic edge``) are left out: they
  are drawn from an interpolated grid, which the view no longer outlines. Zones and fold axes the
  structure declaration has no type for come from the view's own declarations
  (:class:`GeologyLayerSpec`).
* Hydrothermal alteration and Mineralization: the zones, veins and occurrences the source maps
  record, as the view declares their layers (:class:`GeologyLayerSpec`, one kind for a layer or
  one for each value of a field). They are geological observations at surface, never resources.
  The satellite mineral-system groups are not read here: satellite evidence is not geology mapped
  on the ground.
* Structural controls: only what mapped data give by a stated rule, never lineaments. A fault
  intersection is a crossing of two mapped faults the geology package found at its minimum angle
  or more (``structural_analysis._crossings``); a dilation zone a fault bend the package found
  (``structural_analysis._bends``); a favourable contact a declared source's intrusive contact, or
  where a declared intrusive unit of a map meets another bedrock unit of it
  (:class:`IntrusiveContacts`).

Every layer is an overlay record of the page (``licence_scene.outline_overlay``'s form) with
``category`` ``geology`` and its heading as ``geology_group``. A layer of areas is ``fill``ed,
each ring its outer boundary with its ``holes``; a point is drawn as a filled circle of
:data:`POINT_RADIUS_M`, the page having no point mark for an overlay; lines are drawn as lines. A
kind whose sources hold both areas and lines makes two layers of one name, the areas' filled.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.geology.geology_maps import (
    AGE,
    DESCRIPTION,
    DESCRIPTION_EN,
    LICENCE_UNIT,
    NAME,
    source_colour,
)
from mining_pipeline.core.geology.structures import SourceLayer, ValueTypes
from mining_pipeline.products import color_ramps

__all__ = [
    "ALTERATION",
    "BEND_CLASSES",
    "CONTACT_TOLERANCE_M",
    "CONTROLS",
    "DILATION",
    "FAVOURABLE",
    "FAVOURABLE_CLASS",
    "GEOLOGY_GROUPS",
    "GEOLOGY_NOTES",
    "INTERSECTION",
    "INTERSECTION_CLASS",
    "LAYERS",
    "LINEAMENT",
    "LINEAMENT_CLASS",
    "LITHOLOGY",
    "MAPPED",
    "MEASURED",
    "MEASURED_CLASSES",
    "MINERALIZATION",
    "POINT_RADIUS_M",
    "REPORTING",
    "ROCK_UNITS",
    "STRUCTURAL",
    "TRACE_LAYERS",
    "GeologyKind",
    "GeologyLayerSpec",
    "IntrusiveContacts",
    "KindField",
    "check_declarations",
    "geology_overlays",
    "lithology_maps",
]

LITHOLOGY = "Lithology"
STRUCTURAL = "Structural geology"
ALTERATION = "Hydrothermal alteration"
MINERALIZATION = "Mineralization"
CONTROLS = "Structural controls"
#: The headings of the view's Geology group, in the order the page lists them.
GEOLOGY_GROUPS = (LITHOLOGY, STRUCTURAL, ALTERATION, MINERALIZATION, CONTROLS)

#: The kinds a declared source may draw (:class:`GeologyLayerSpec`), each a layer of the view.
GeologyKind = Literal[
    "Fault", "Fault zone", "Fracture", "Fracture zone", "Shear zone", "Crushed rock zone",
    "Breccia zone", "Fold", "Anticline", "Syncline", "Geological contact", "Vein", "Dyke",
    "Bedding", "Foliation", "Undifferentiated structure",
    "Alteration zone", "Silicification", "Sericitization", "Chloritization", "Argillic alteration",
    "Potassic alteration", "Propylitic alteration", "Iron-oxide alteration", "Greisen", "Skarn",
    "Mineralization zone", "Mineralized vein", "Mineral occurrence",
    "Favourable contact",
]  # fmt: skip
#: The layers only the geology package's results or a stated rule draw.
LINEAMENT = "Lineament (unreviewed draft)"
MEASURED = "Measured structures"
INTERSECTION = "Fault intersection"
DILATION = "Dilation zone"
FAVOURABLE = "Favourable contact"
#: The classes of the layers a rule draws.
LINEAMENT_CLASS = "Terrain lineament (unreviewed machine draft)"
INTERSECTION_CLASS = "Crossing of mapped faults"
BEND_CLASSES = {"dextral": "Opens under dextral slip", "sinistral": "Opens under sinistral slip"}
FAVOURABLE_CLASS = "Intrusive contact"

#: The layer each type of mapped structure the geology package read is drawn as. A joint's trace
#: is a fracture; veins, dykes, bedding and foliation form lines and undifferentiated structures,
#: which the owner's list does not name, keep layers of their own beside its names.
TRACE_LAYERS = {
    "fault": "Fault",
    "joint": "Fracture",
    "contact": "Geological contact",
    "vein": "Vein",
    "dyke": "Dyke",
    "bedding": "Bedding",
    "foliation": "Foliation",
    "undifferentiated": "Undifferentiated structure",
}
#: What a trace of each mapped type is, before the title of the map it was traced on in its
#: class's name: a structure a geologist drew on a map, not a measurement.
MAPPED = {name: f"Mapped {name.lower()}" for name in TRACE_LAYERS.values()}
#: The name of a geological map's layer, before the map's title: each of its colours is one rock
#: unit of that map.
ROCK_UNITS = "Rock units"
#: The class each type of measured attitude is listed as in Measured structures.
MEASURED_CLASSES = {
    "bedding": "Bedding",
    "foliation": "Foliation",
    "joint": "Joint",
    "vein": "Vein",
    "dyke": "Dyke",
    "fault": "Fault",
    "contact": "Geological contact",
    "undifferentiated": "Undifferentiated structure",
}
#: Every layer of the group but Lithology's maps, in the order the page lists them: its heading
#: and its colour. A mapped structure's layer takes the geology package's line style for its type
#: (``geology_sheets.LINE_STYLES``, its colour left blank here), an attitude its type's colour and
#: a fault bend its sense's, so a structure reads alike on the package's sheets, in its QGIS
#: project and in the view. The other kinds have no published standard; their colours are a
#: judgement after the hues alteration maps commonly use (potassic pink-red, sericitic yellow,
#: argillic pale blue-green, propylitic and chloritic greens, iron oxide orange-brown), each kind
#: one colour in every licence's view.
LAYERS: dict[str, tuple[str, str]] = {
    "Fault": (STRUCTURAL, ""),
    "Fault zone": (STRUCTURAL, "#525252"),
    "Fracture": (STRUCTURAL, ""),
    "Fracture zone": (STRUCTURAL, "#969696"),
    "Shear zone": (STRUCTURAL, "#8c510a"),
    "Crushed rock zone": (STRUCTURAL, "#a6761d"),
    "Breccia zone": (STRUCTURAL, "#b15928"),
    "Fold": (STRUCTURAL, "#c51b7d"),
    "Anticline": (STRUCTURAL, "#c51b7d"),
    "Syncline": (STRUCTURAL, "#4d9221"),
    LINEAMENT: (STRUCTURAL, ""),
    "Geological contact": (STRUCTURAL, ""),
    "Vein": (STRUCTURAL, ""),
    "Dyke": (STRUCTURAL, ""),
    "Bedding": (STRUCTURAL, ""),
    "Foliation": (STRUCTURAL, ""),
    "Undifferentiated structure": (STRUCTURAL, ""),
    MEASURED: (STRUCTURAL, ""),
    "Alteration zone": (ALTERATION, "#bf812d"),
    "Silicification": (ALTERATION, "#8073ac"),
    "Sericitization": (ALTERATION, "#fdd835"),
    "Chloritization": (ALTERATION, "#1b7837"),
    "Argillic alteration": (ALTERATION, "#80cdc1"),
    "Potassic alteration": (ALTERATION, "#e7298a"),
    "Propylitic alteration": (ALTERATION, "#7fbc41"),
    "Iron-oxide alteration": (ALTERATION, "#d95f0e"),
    "Greisen": (ALTERATION, "#984ea3"),
    "Skarn": (ALTERATION, "#35978f"),
    "Mineralization zone": (MINERALIZATION, "#e31a1c"),
    "Mineralized vein": (MINERALIZATION, "#b2182b"),
    "Mineral occurrence": (MINERALIZATION, "#67001f"),
    INTERSECTION: (CONTROLS, "#ffffff"),
    DILATION: (CONTROLS, ""),
    FAVOURABLE: (CONTROLS, "#f03b20"),
}
#: The radius of the circle a point feature is drawn as, in metres.
POINT_RADIUS_M = 8.0
#: How far apart two polygons' boundaries may lie and still be read as one contact, in metres: a
#: digitised map's neighbouring units rarely share their boundary exactly.
CONTACT_TOLERANCE_M = 2.0
_DECIMALS = 2

#: What the page says of the group, behind About.
GEOLOGY_NOTES = (
    "Geology draws the licence's mapped geology on the ground as its sources deliver it, nothing "
    "interpolated or smoothed: each declared geological map's units as polygons in the colour "
    "standard's geology colours (Lithology); the structures the geology package read, a layer "
    "for each type, and the attitudes measured, each a strike line with a tick towards its dip "
    "(Structural geology); the alteration and mineralization the source maps record (Hydrothermal "
    "alteration, Mineralization); and the structural controls derived from mapped structures by "
    "stated rules (Structural controls). A point is drawn as a small filled circle.",
    "Lineaments (unreviewed draft) are the terrain run's machine draft from the hillshades, which "
    "no geologist has reviewed: context, never a structural control. Lines drawn from a magnetic "
    "grid's tilt derivative are left out, being derived from an interpolated grid.",
    "Structural controls come from mapped structures alone, never from lineaments: a fault "
    "intersection is where two mapped faults cross at the geology package's minimum angle or "
    "more; a dilation zone is a piece of a mapped fault turned from the fault's own trend by the "
    "package's bend threshold or more, a candidate site that would open under the sense of slip "
    "named, which the map does not record; a favourable contact is an intrusive contact a source "
    "map records, or where a declared intrusive unit meets another bedrock unit of the same map. "
    "Each rule's numbers are in its layer's details.",
    "Alteration and mineralization zones are geological observations as their source maps record "
    "them, not Mineral Resources or Ore Reserves under the JORC Code: they say where alteration or "
    "mineralization was seen at surface, not how much metal lies there.",
)
#: What an alteration or mineralization layer's details say it is.
REPORTING = "a geological observation at surface, not a Mineral Resource or Ore Reserve (JORC Code)"


class KindField(ValueTypes[GeologyKind]):
    """The field holding each feature's kind and which of its values name each kind."""

    _named: ClassVar[str] = "geology layer"


class GeologyLayerSpec(SourceLayer):
    """A source the view draws in its Geology group: a layer of areas, lines or points whose
    features are one kind (``type`` a kind) or a kind for each value of a field (``type`` a
    :class:`KindField`); a feature whose value no kind names is counted and not drawn.

    ``label`` names the field holding each feature's legend name, which labels its class (the
    type field's value where none); ``description`` the field describing each feature, which only
    its details give; ``colour`` the field holding the colour the source's legend draws each
    feature in (``#rrggbb`` or ``r,g,b``), which its class takes in place of its kind's (a class
    keeps the first colour its features give); ``area`` the area the page lists it under,
    licence-wide where none. ``instead_of`` names the trace sets of the
    geology package (their titles, as the structure declaration names them) this source draws in
    their place: a sheet's quartz veins its legend files under vein mineralisation are drawn as
    Mineralized vein, not again as Vein."""

    type: GeologyKind | KindField
    label: str | None = None
    description: str | None = None
    colour: str | None = None
    area: str | None = None
    instead_of: tuple[str, ...] = ()


class IntrusiveContacts(BaseModel):
    """The favourable contacts of one declared geological map (``map``, its title): where a
    polygon of one of its ``intrusive`` units meets, within :data:`CONTACT_TOLERANCE_M`, a polygon
    of any other of its units but its ``cover`` (the Quaternary deposits that hide a contact
    rather than make one). ``basis`` says why the units are intrusive."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    map: str = Field(min_length=1)
    intrusive: tuple[str, ...] = Field(min_length=1)
    cover: tuple[str, ...] = ()
    basis: str = ""


def check_declarations(
    maps: Sequence[Any],
    layers: Sequence[GeologyLayerSpec],
    contacts: Sequence[IntrusiveContacts],
    areas: Sequence[str],
) -> None:
    """Refuse a declared layer naming an area the specification does not declare, and favourable
    contacts naming no declared map (``maps``, its ``geology``)."""

    from mining_pipeline.products.geology_map import check_areas

    check_areas(layers, areas, what="geology layer")
    titles = {item.title for item in maps}
    for item in contacts:
        if item.map not in titles:
            raise ValueError(
                f"favourable contacts are declared for the map {item.map!r}, which is not one of "
                f"the geological maps the specification declares: {sorted(titles)}"
            )


@dataclass
class _Layer:
    """One layer being gathered: its rings, the features they draw, each class's label and colour,
    how it is drawn and the record of each source feeding it."""

    rings: list[dict[str, Any]] = field(default_factory=list)
    features: int = 0
    counts: Counter = field(default_factory=Counter)
    labels: dict[str, tuple[str, str]] = field(default_factory=dict)
    role: str = "interpretation"
    dashed: bool = False
    sources: list[dict[str, Any]] = field(default_factory=list)


#: The layers gathered, by name, then by area (None licence-wide) and whether they are filled.
_Gathered = dict[str, dict[tuple[str | None, bool], _Layer]]


def lithology_maps(
    maps: Sequence[Any], geology_run: Path | None, *, base: Path, epsg: int
) -> tuple[tuple[Any, ...], str]:
    """The view's geological maps (``geology_map.GeologyMap``, paths beside ``base``) read in
    ``epsg`` and coloured as the view draws them, and whose colours they are. The units take the
    colours the licence's geology package drew them in, by map, where the view is given its
    sealed run (``geology_run``): a unit's colour hangs on how a specification declares its maps
    (their unit and colour fields, and the other maps it declares), so the view's own maps would
    colour a unit unlike the package wherever the two declare them differently. Without the run
    they are coloured over the view's own maps (``geology_map.read_all``)."""

    from mining_pipeline.products.geology_map import package_colours, read_all

    if not maps:
        return (), "the view's own maps"
    colours, colours_of = None, "the view's own maps, as the packages colour maps"
    if geology_run is not None:
        path, _, run_id = _package(Path(geology_run))
        colours, colours_of = package_colours(path), f"the geology package {run_id}"
    return read_all(maps, base, epsg, colours=colours, colours_of=colours_of), colours_of


def geology_overlays(
    maps: Sequence[Any],
    layers: Sequence[GeologyLayerSpec],
    geology_run: Path | None,
    *,
    base: Path,
    epsg: int,
    extent: tuple[float, float, float, float] | None = None,
    intrusive_contacts: Sequence[IntrusiveContacts] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """The overlay records of the view's Geology group, what the view records of them and the
    notes behind About.

    ``maps`` are the view's geological maps (``geology_map.GeologyMap``) and ``layers`` its
    declared geology sources, their paths beside ``base`` (the specification's folder);
    ``geology_run`` the scientific folder of the licence's sealed ``geology.package`` run, whose
    GeoPackage gives the mapped structures, attitudes, lineaments, crossings and bends (none drawn
    where it is ``None``); ``intrusive_contacts`` the maps' intrusive units. Every coordinate is
    in ``epsg``, and each geometry is cut to ``extent`` (west, south, east, north) where given.

    The facts give, under each heading, every layer with the features it draws (none for what the
    sources lack, listed again under ``lacking``), the geology run, each declared source's rows
    read, features drawn and values no kind names, and each rule with its numbers."""

    gathered: _Gathered = {}
    facts: dict[str, Any] = {"geology_run": None, "rules": {}, "sources": []}
    maps_read, colours_of = lithology_maps(maps, geology_run, base=base, epsg=epsg)
    lithology = [(layer.title, _lithology(layer, extent, colours_of)) for layer in maps_read]
    facts["unit_colours"] = colours_of if maps_read else None
    facts["differing_words"] = {
        layer.title: {
            name: {unit: [list(given) for given in found] for unit, found in held.differing.items()}
            for name, held in layer.words.items()
            if held.differing
        }
        for layer in maps_read
        if any(held.differing for held in layer.words.values())
    }
    facts["source_english"] = _source_english(maps_read)
    replaced = {title for item in layers for title in item.instead_of}
    if geology_run is not None:
        _package_layers(Path(geology_run), epsg, extent, replaced, gathered, facts)
    for item in layers:
        facts["sources"].append(_declared(item, base, epsg, extent, gathered))
    for item in intrusive_contacts:
        layer = next(layer for layer in maps_read if layer.title == item.map)
        _favourable(layer, item, extent, gathered, facts)
    overlays = [record for _, (record, _) in lithology if record is not None]
    counts: dict[str, dict[str, int]] = {LITHOLOGY: {t: n for t, (_, n) in lithology}}
    for name, (group, _) in LAYERS.items():
        found = gathered.get(name, {})
        for (area, fill), layer in sorted(
            found.items(), key=lambda item: (item[0][0] or "", not item[0][1])
        ):
            overlays.append(_record(name, group, layer, fill=fill, area=area))
        counts.setdefault(group, {})[name] = sum(layer.features for layer in found.values())
    facts["layers"] = counts
    facts["lacking"] = {
        group: [name for name, count in counts[group].items() if not count]
        for group in GEOLOGY_GROUPS
    }
    if not maps_read:
        facts["lacking"][LITHOLOGY] = ["no geological map is declared"]
    facts["replaced_traces"] = sorted(replaced)
    return overlays, facts, list(GEOLOGY_NOTES) if overlays else []


# ---- drawing ------------------------------------------------------------------------------------
def _rgb(colour: str) -> list[float]:
    """A colour as the page's overlays hold it: red, green and blue from 0 to 1."""

    return list(color_ramps.hex_to_rgb(colour))


def _xy(coords) -> list[list[float]]:
    return [[round(float(x), _DECIMALS), round(float(y), _DECIMALS)] for x, y in coords]


def _clipped(geometry, extent):
    """``geometry`` cut to ``extent``; ``None`` where nothing of it is left."""

    from shapely import box, clip_by_rect

    if geometry is None or geometry.is_empty:
        return None
    if extent is not None:
        geometry = (
            geometry.intersection(box(*extent))
            if geometry.geom_type in ("Point", "MultiPoint", "GeometryCollection")
            else clip_by_rect(geometry, *extent)
        )
    return None if geometry.is_empty else geometry


def _rings(geometry, extent, **ring) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``geometry`` as the page's rings, the filled (its areas, each with its holes, and its
    points as circles of :data:`POINT_RADIUS_M`) apart from its lines, each ring carrying
    ``ring``'s fields."""

    from mining_pipeline.products.scene_compose import outline_rings

    geometry = _clipped(geometry, extent)
    filled: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    if geometry is None:
        return filled, lines
    for part in getattr(geometry, "geoms", [geometry]):
        if part.geom_type in ("Point", "Polygon"):
            shape = part.buffer(POINT_RADIUS_M, quad_segs=4) if part.geom_type == "Point" else part
            holes = [_xy(outline_rings(hole)[0]) for hole in shape.interiors]
            filled.append(
                {
                    "pts": _xy(outline_rings(shape.exterior)[0]),
                    **({"holes": holes} if holes else {}),
                    **ring,
                }
            )
        elif part.geom_type in ("MultiPoint", "MultiPolygon", "GeometryCollection"):
            areas, paths = _rings(part, None, **ring)
            filled += areas
            lines += paths
        else:
            lines += [{"pts": _xy(path), **ring} for path in outline_rings(part) if len(path) > 1]
    return filled, lines


def _gather(
    gathered: _Gathered,
    name: str,
    rings: tuple[list[dict[str, Any]], list[dict[str, Any]]],
    labels: dict[str, tuple[str, str]],
    source: dict[str, Any],
    *,
    area: str | None = None,
    role: str = "interpretation",
    dashed: bool = False,
) -> None:
    """Add one feature's ``rings`` (filled, lines, all of one class) to the layers of ``name`` in
    ``area``, with the classes they use (``labels``, each key's label and colour; a class keeps
    its first) and their source."""

    for found, fill in zip(rings, (True, False), strict=True):
        if not found:
            continue
        layer = gathered.setdefault(name, {}).setdefault((area, fill), _Layer(role=role))
        layer.rings += found
        layer.features += 1
        layer.counts[found[0]["cls"]] += 1
        layer.dashed = dashed
        for key, value in labels.items():
            layer.labels.setdefault(key, value)
        if source not in layer.sources:
            layer.sources.append(source)


def _record(
    name: str, group: str, layer: _Layer, *, fill: bool, area: str | None
) -> dict[str, Any]:
    """A gathered layer as the page's overlay record."""

    counts = layer.counts
    sources = layer.sources
    return {
        "name": name,
        "title": name,
        "category": "geology",
        "geology_group": group,
        "role": layer.role,
        "label_role": "feature",
        **({"fill": True} if fill else {}),
        **({"line_style": "dashed"} if layer.dashed and not fill else {}),
        **({"area": area} if area else {}),
        "classes": [
            {"key": key, "label": label, "colour": _rgb(colour), "count": counts[key]}
            for key, (label, colour) in layer.labels.items()
            if counts[key]
        ],
        "rings": layer.rings,
        # Geology opens hidden, each layer one tick away (the owner's decision of 10 December
        # 2026); everything else still opens shown.
        "visible_default": False,
        "scientific_metadata": sources[0] if len(sources) == 1 else {"sources": sources},
    }


# ---- lithology ----------------------------------------------------------------------------------
#: The words of a polygon its details give, by the column the map reader puts them in, under the
#: names the details show them by.
_POLYGON_WORDS = (
    (NAME, "name"), (AGE, "age"), (DESCRIPTION, "description"),
    (DESCRIPTION_EN, "description_in_English"), (LICENCE_UNIT, "licence_unit"),
)  # fmt: skip


def _lithology(layer, extent, colours_of: str) -> tuple[dict[str, Any] | None, int]:
    """A geological map's units as filled polygons in their colours, each class its code and the
    words the packages' legends give it (``geology_map.unit_words``), each polygon's details its
    own words, its map and the map's scale; and the polygons drawn."""

    from mining_pipeline.products.geology_map import (
        UNDESCRIBED,
        UNIT,
        readable_code,
        unit_words,
    )

    gathered: _Gathered = {}
    labels = {
        unit: (" · ".join((readable_code(unit), *(unit_words(layer, unit) or ()))), colour)
        for unit, colour in sorted(layer.colours.items())
    }
    name = f"{ROCK_UNITS} · {layer.title}"
    scale = f" ({layer.scale})" if layer.scale else ""
    source = {
        "source": f"geological map {layer.title}{scale}, drawn as delivered",
        "what": "a geologist's interpretation of field mapping: each colour one rock unit of the map",
        "colours": colours_of,
    }
    shown = [(column, key) for column, key in _POLYGON_WORDS if column in layer.words]
    for row in layer.units.to_dict("records"):
        unit = row[UNIT]
        attributes = {"unit": readable_code(unit)}
        for column, key in shown:
            if isinstance(row[column], str):
                attributes[key] = row[column]
            elif column == DESCRIPTION:
                attributes[key] = UNDESCRIBED
        attributes["map"] = layer.title
        if layer.scale:
            attributes["map_scale"] = layer.scale
        filled, _ = _rings(row["geometry"], extent, cls=unit, attributes=attributes)
        _gather(gathered, name, (filled, []), labels, source, area=layer.area)
    found = gathered.get(name, {}).get((layer.area, True))
    if found is None:
        return None, 0
    return _record(name, LITHOLOGY, found, fill=True, area=layer.area), found.features


def _source_english(layers) -> dict[str, str]:
    """The English the maps' sources give beside their own descriptions, by the words they give
    them for: a description its polygons give two Englishes for is left out."""

    pairs: dict[str, set[str]] = {}
    for layer in layers:
        if DESCRIPTION not in layer.words or DESCRIPTION_EN not in layer.words:
            continue
        for own, english in zip(layer.units[DESCRIPTION], layer.units[DESCRIPTION_EN], strict=True):
            if isinstance(own, str) and isinstance(english, str) and own != english:
                pairs.setdefault(own, set()).add(english)
    return {own: next(iter(found)) for own, found in sorted(pairs.items()) if len(found) == 1}


# ---- the geology package's results --------------------------------------------------------------
def _package(run: Path) -> tuple[Path, dict[str, Any], str]:
    """The GeoPackage of a sealed ``geology.package`` run's scientific folder, its facts and the
    run's id."""

    found = sorted((run / "package").glob("*_Geology.gpkg"))
    if len(found) != 1:
        raise ValueError(f"{run} holds no single geology package GeoPackage: {found}")
    facts_path = found[0].with_name(f"{found[0].stem}_Facts.json")
    facts = json.loads(facts_path.read_text(encoding="utf-8")) if facts_path.is_file() else {}
    parents = run.parents
    run_id = parents[2].name if len(parents) >= 3 and parents[1].name == "phases" else run.name
    return found[0], facts, run_id


def _package_layers(
    run: Path, epsg: int, extent, replaced: set[str], gathered: _Gathered, facts
) -> None:
    """The mapped structures, attitudes, terrain lineaments, fault crossings and fault bends of a
    sealed geology package run, each in its layer; the trace sets ``replaced`` by a declared
    source are left to it. The rules' numbers are the package's own settings, as its facts
    record them."""

    from mining_pipeline.core.geology.structural_analysis import (
        TERRAIN_LINEAMENT,
        AnalysisSettings,
    )
    from mining_pipeline.core.spatial.vector_io import layer_names, read_layer_in
    from mining_pipeline.products.geology_package import DIP_TICK_M, STRIKE_HALF_M
    from mining_pipeline.products.geology_sheets import (
        BEND_COLOURS,
        LINE_STYLES,
        LINE_WORDS,
        TYPE_COLOURS,
    )

    path, package, run_id = _package(run)
    held = set(layer_names(path))
    settings = AnalysisSettings.model_validate(package.get("settings") or {})
    facts["geology_run"] = run_id
    origin = {"geology_run": run_id, "file": path.name}

    def read(layer: str):
        return read_layer_in(path, layer, epsg) if layer in held else None

    traces = read("traces")
    unknown = replaced - (set(traces["title"]) if traces is not None else set())
    if unknown:
        raise ValueError(
            f"a geology layer is declared instead of trace sets the geology package "
            f"{run_id} did not read: {sorted(unknown)}"
        )
    for kind, name in TRACE_LAYERS.items():
        if traces is None:
            break
        colour, _, dashes = LINE_STYLES[f"mapped {kind}"]
        chosen = traces[(traces["source"] == f"mapped {kind}") & ~traces["title"].isin(replaced)]
        source = {**origin, "layer": "traces", "set": f"mapped {kind}"}
        for title, geometry in zip(chosen["title"], chosen.geometry, strict=True):
            title = _text(title) or name
            rings = _rings(geometry, extent, cls=title, attributes={"kind": name, "source": title})
            label = f"{MAPPED[name]} · {title}"
            _gather(gathered, name, rings, {title: (label, colour)}, source, dashed=bool(dashes))
    lineaments = read("lineaments")
    if lineaments is not None:
        words = LINE_WORDS[TERRAIN_LINEAMENT]
        labels = {"draft": (LINEAMENT_CLASS, LINE_STYLES[TERRAIN_LINEAMENT][0])}
        source = {**origin, "layer": "lineaments", "set": TERRAIN_LINEAMENT, "status": words}
        for geometry in lineaments.geometry[lineaments["source"] == TERRAIN_LINEAMENT]:
            rings = _rings(geometry, extent, cls="draft", attributes={"status": words})
            _gather(gathered, LINEAMENT, rings, labels, source, dashed=True)
    symbols = read("measurement_symbols")
    if symbols is not None:
        labels = {kind: (label, TYPE_COLOURS[kind]) for kind, label in MEASURED_CLASSES.items()}
        source = {
            **origin,
            "layer": "measurement_symbols",
            "drawn": (
                f"a strike line {2 * STRIKE_HALF_M:g} m long through each reading and a "
                f"{DIP_TICK_M:g} m tick towards its dip"
            ),
        }
        for row in symbols.itertuples(index=False):
            attributes = {
                "type": MEASURED_CLASSES.get(str(row.type), str(row.type)),
                "dip_direction_deg": round(float(row.dip_direction_deg), 1),
                "dip_deg": round(float(row.dip_deg), 1),
                "identifier": _text(row.identifier),
                "source": _text(row.source_title),
            }
            rings = _rings(row.geometry, extent, cls=str(row.type), attributes=attributes)
            _gather(gathered, MEASURED, rings, labels, source, role="observation")
    counted = "mapped fault" in settings.density_sources
    rule = (
        f"two mapped faults crossing at {settings.crossing_minimum_angle_deg:g} degrees or more "
        "(the geology package's crossings of mapped faults with mapped faults; never lineaments)"
    )
    facts["rules"][INTERSECTION] = (
        rule if counted else "the geology package counted no crossings of mapped faults"
    )
    crossings = read("crossings")
    if crossings is not None and counted:
        faults = crossings[
            (crossings["source_a"] == "mapped fault") & (crossings["source_b"] == "mapped fault")
        ]
        labels = {"crossing": (INTERSECTION_CLASS, LAYERS[INTERSECTION][1])}
        source = {**origin, "layer": "crossings", "rule": rule}
        for row in faults.itertuples(index=False):
            attributes = {
                "angle_deg": round(float(row.angle_deg), 1),
                "faults": f"{row.line_a} × {row.line_b}",
            }
            rings = _rings(row.geometry, extent, cls="crossing", attributes=attributes)
            _gather(gathered, INTERSECTION, rings, labels, source)
    rule = (
        f"pieces of about {settings.piece_m:g} m of mapped faults at least "
        f"{settings.bend_minimum_length_m:g} m long turned {settings.bend_threshold_deg:g} "
        "degrees or more from the fault's own trend: a candidate dilational site under the sense "
        "of slip named, which the map does not record"
    )
    facts["rules"][DILATION] = rule
    bends = read("fault_bends")
    if bends is not None:
        labels = {sense: (BEND_CLASSES[sense], hue) for sense, hue in BEND_COLOURS.items()}
        source = {**origin, "layer": "fault_bends", "rule": rule}
        for row in bends[bends["bend"].astype(bool)].itertuples(index=False):
            attributes = {
                "opens_under": f"{row.opens_under} slip",
                "turn_from_trend_deg": round(float(row.turn_from_trend_deg), 1),
                "fault_trend_deg": round(float(row.fault_trend_deg), 1),
                "source": _text(row.title),
            }
            sense = str(row.opens_under)
            rings = _rings(row.geometry, extent, cls=sense, attributes=attributes)
            _gather(gathered, DILATION, rings, labels, source)


# ---- declared sources ---------------------------------------------------------------------------
def _text(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    return " ".join(str(value).split())


def _declared(
    item: GeologyLayerSpec, base: Path, epsg: int, extent, gathered: _Gathered
) -> dict[str, Any]:
    """A declared source's features, each in the layer of its kind, a class for each value of its
    type field and legend name (labelled by the legend name where it declares one, coloured as
    the first of its features' legend colours where it declares a colour field, else in its
    kind's colour), and what was read of it."""

    from mining_pipeline.core.geology.structures import (
        _column,
        declared_types,
        read_source,
        undeclared_values,
    )

    frame, files, _ = read_source(item, base, epsg)
    kinds, raw = declared_types(item.type, frame)
    undeclared = undeclared_values(kinds, raw)
    named = [_text(value) for value in frame[_column(frame, item.label)]] if item.label else None
    described = (
        [_text(value) for value in frame[_column(frame, item.description)]]
        if item.description
        else None
    )
    coloured = (
        [source_colour(value) for value in frame[_column(frame, item.colour)]]
        if item.colour
        else None
    )
    source = {"source": item.title, "basis": item.basis, "file": files[0].name if files else ""}
    drawn: Counter = Counter()
    for position, kind in enumerate(kinds):
        if not kind:
            continue
        value = str(raw.iloc[position]) or kind
        name = named[position] if named is not None else ""
        words = described[position] if described is not None else ""
        colour = coloured[position] if coloured is not None else None
        key = f"{kind}: {value}: {name}" if name else f"{kind}: {value}"
        attributes = {
            "kind": kind,
            "recorded_as": value,
            **({"legend": name} if name else {}),
            **({"description": words} if words else {}),
            "source": item.title,
        }
        rings = _rings(frame.geometry.iloc[position], extent, cls=key, attributes=attributes)
        drawn[kind] += bool(rings[0] or rings[1])
        observed = LAYERS[kind][0] in (ALTERATION, MINERALIZATION)
        _gather(
            gathered,
            kind,
            rings,
            {key: (name or value, colour or _kind_colour(kind))},
            {**source, "reporting": REPORTING} if observed else source,
            area=item.area,
            role="observation" if observed else "interpretation",
            dashed=_dashed(kind),
        )
    return {
        "title": item.title,
        "rows": len(frame),
        "drawn": dict(drawn),
        "undeclared_values": dict(sorted(undeclared.items())),
    }


def _structure_type(name: str) -> str | None:
    return next((kind for kind, layer in TRACE_LAYERS.items() if layer == name), None)


def _kind_colour(name: str) -> str:
    """A layer's colour: its mapped structure type's line colour, else its own."""

    from mining_pipeline.products.geology_sheets import LINE_STYLES

    kind = _structure_type(name)
    return LINE_STYLES[f"mapped {kind}"][0] if kind else LAYERS[name][1]


def _dashed(name: str) -> bool:
    from mining_pipeline.products.geology_sheets import LINE_STYLES

    kind = _structure_type(name)
    return bool(kind and LINE_STYLES[f"mapped {kind}"][2] is not None)


def _favourable(layer, item: IntrusiveContacts, extent, gathered: _Gathered, facts) -> None:
    """The contacts of ``layer`` (a map read) where a polygon of one of ``item``'s intrusive units
    meets a polygon of another of its units but its cover, within :data:`CONTACT_TOLERANCE_M`,
    each a feature."""

    from shapely import line_merge

    from mining_pipeline.products.geology_map import UNIT, readable_code

    units = layer.units
    intrusive = units[units[UNIT].isin(item.intrusive)]
    host = units[~units[UNIT].isin(item.intrusive) & ~units[UNIT].isin(item.cover)]
    rule = (
        f"where a polygon of an intrusive unit of {layer.title} "
        f"({', '.join(readable_code(code) for code in item.intrusive)}) meets, within "
        f"{CONTACT_TOLERANCE_M:g} m, a polygon of another of its units but its cover "
        f"({', '.join(readable_code(code) for code in item.cover) or 'none declared'})"
    )
    facts["rules"].setdefault(FAVOURABLE, []).append(
        {
            "map": layer.title,
            "rule": rule,
            "basis": item.basis,
            "units_not_on_the_map": sorted({*item.intrusive, *item.cover} - set(units[UNIT])),
        }
    )
    if not len(intrusive) or not len(host):
        return
    contact = intrusive.geometry.union_all().boundary.intersection(
        host.geometry.union_all().buffer(CONTACT_TOLERANCE_M)
    )
    if contact.geom_type in ("MultiLineString", "GeometryCollection"):
        contact = line_merge(contact) if contact.geom_type == "MultiLineString" else contact
    labels = {"intrusive": (FAVOURABLE_CLASS, LAYERS[FAVOURABLE][1])}
    source = {"rule": rule, "basis": item.basis}
    attributes = {"map": layer.title}
    for part in getattr(contact, "geoms", [contact]):
        if part.length <= CONTACT_TOLERANCE_M:
            continue
        lines = _rings(part, extent, cls="intrusive", attributes=attributes)[1]
        _gather(gathered, FAVOURABLE, ([], lines), labels, source, area=layer.area)
