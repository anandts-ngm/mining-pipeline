"""A geological map as data: the polygons of one vector layer, each holding the code of its rock
unit, with each unit's name, age and description, the colour the source map fills it with and the
classes drawn over the units where the map declares them.

A map is declared by :class:`GeologyMap` in a specification and read by :func:`read_map`; a
specification's maps by :func:`read_maps`. The deposit scoring reads a map's units here, and
``products.geology_map`` draws the same reading in the colours its source maps give the units, so
how a map is drawn never changes what the scoring reads.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Self

from pandas import NA
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.spatial.vector_io import layer_named, read_layer_in

__all__ = [
    "AGE",
    "CLASS",
    "DESCRIPTION",
    "DESCRIPTION_EN",
    "LICENCE_UNIT",
    "NAME",
    "UNIT",
    "WORDS",
    "GeologyMap",
    "MapOverlay",
    "MapUnits",
    "MapsOverDeclaredAreas",
    "OverlayLayer",
    "Wordings",
    "check_areas",
    "read_map",
    "read_maps",
    "source_colour",
]

#: The unit column of the layers a package writes.
UNIT = "unit"
#: The class column of an overlay's layer.
CLASS = "overlay"
#: The words a map may give each of its polygons, each read from the field the map declares under
#: the same name (:class:`GeologyMap`) into a column of that name beside :data:`UNIT`: the unit's
#: name (a formation or complex), its age, its description (the rocks), the description in
#: English where the source writes one, and the licence map's unit the polygon belongs to where a
#: detailed area map classes its rocks more finely than the licence map does.
NAME, AGE, DESCRIPTION, DESCRIPTION_EN, LICENCE_UNIT = (
    "name", "age", "description", "description_en", "licence_unit"
)  # fmt: skip
WORDS = (NAME, AGE, DESCRIPTION, DESCRIPTION_EN, LICENCE_UNIT)


class MapOverlay(BaseModel):
    """The polygons of a map drawn hatched over its units: those whose ``field`` holds one of
    ``values`` (matched with surrounding spaces ignored), each class described by the source's
    ``description`` field where one is declared, under the legend heading ``title``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    field: str = Field(min_length=1)
    values: tuple[str, ...] = Field(min_length=1)
    description: str | None = None


class GeologyMap(BaseModel):
    """One geological map: the polygons of a vector layer, coloured by the unit code ``unit``
    names. ``name``, ``age`` and ``description`` name the fields in which the source map gives
    each unit's name, its age and its description (the rocks), where it has them; the legends
    then give each code these words (:data:`WORDS`). ``description_en`` names the field holding
    the description in English where the source writes one beside its own words, and
    ``licence_unit`` the field holding the licence map's unit of each polygon where the map is an
    area's detailed map classing its rocks more finely; both are given in a polygon's details,
    not in the legend. ``colour`` names the field in which the source map gives each polygon the
    colour it is filled with (``#C09070`` or ``192,144,112``), where it records one; the
    packages and the 3-D view then fill each unit in it (``products.geology_map``). ``scale`` is
    the source map's scale as published (``1:30,000``), where it is known. ``area`` is the area
    on whose sheets it is drawn, the licence's other sheets when none; ``overlay`` the classes
    drawn over the units (:class:`MapOverlay`). Layer and field names are matched with
    surrounding spaces ignored: Nudengiin Khar's Nogoon Tolgoi map ends its names in spaces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    unit: str = Field(min_length=1)
    name: str | None = None
    age: str | None = None
    description: str | None = None
    description_en: str | None = None
    licence_unit: str | None = None
    colour: str | None = None
    scale: str | None = None
    area: str | None = None
    overlay: MapOverlay | None = None


@dataclass(frozen=True)
class Wordings:
    """The words one field of a map gives its units (or an overlay's classes): ``agreed`` holds
    each unit whose polygons give one wording, ``differing`` each unit whose polygons give more
    than one, with every wording and the polygons giving it, most first. A unit in neither is
    one the source leaves blank. A unit is never given its polygons' wordings joined as if they
    were one: Altan Jim's map classed by the licence's units gave its basalts' unit the words of
    the granite, gabbro and sand its polygons also hold (the owner's review of 14 December
    2026)."""

    agreed: dict[str, str]
    differing: dict[str, tuple[tuple[str, int], ...]]

    def get(self, unit: str) -> str | None:
        """The one wording of ``unit``; ``None`` where its polygons give none or differ."""

        return self.agreed.get(unit)


@dataclass(frozen=True)
class OverlayLayer:
    """A map's overlay as read: its heading, its polygons with their class (:data:`CLASS`) and
    each class's description where the overlay declares a description field."""

    title: str
    zones: Any
    descriptions: Wordings | None = None


@dataclass(frozen=True)
class MapUnits:
    """A map as read: its title and area, its polygons with their ``unit`` in the requested CRS,
    each with the words the map declares fields for (:data:`WORDS`, a column each), and those
    words by unit (``words``, a :class:`Wordings` for each field declared, none for a field it
    does not declare), the source map's scale where declared and its overlay. Where the map
    declares its ``colour`` field (``colour_field``), ``colours`` holds the colours its polygons
    give each unit, each as ``#rrggbb`` (a :class:`Wordings`: one colour, or several with the
    polygons giving each)."""

    title: str
    area: str | None
    units: Any
    words: dict[str, Wordings] = field(default_factory=dict)
    overlay: OverlayLayer | None = None
    scale: str | None = None
    colours: Wordings | None = None
    colour_field: str | None = None


def check_areas(
    items: Sequence[Any], areas: Sequence[str], *, what: str = "geological map"
) -> None:
    """Refuse a map (or another declared layer with a ``title`` and an ``area``, named ``what``)
    whose ``area`` is not one of ``areas``, the names of the areas the specification declares.
    An area's map is drawn only on that area's sheets, so a map naming an area that is misspelt,
    renamed or not declared would be drawn on no sheet at all."""

    names = list(areas)
    for item in items:
        if item.area is not None and item.area not in names:
            raise ValueError(
                f"the {what} {item.title!r} is declared for the area {item.area!r}, "
                f"which is not one of the areas the specification declares: {names}"
            )


class MapsOverDeclaredAreas(BaseModel):
    """A specification that names geological maps (its field ``MAPS``) and declares the areas
    they are drawn over (its field ``AREAS``, each with a ``name``): a map naming an area it does
    not declare is refused (:func:`check_areas`). The specification declares both fields; this
    holds the one check every such specification makes."""

    MAPS: ClassVar[str] = "geology"
    AREAS: ClassVar[str] = "areas"

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        check_areas(getattr(self, self.MAPS), [area.name for area in getattr(self, self.AREAS)])
        return self


def read_map(item: GeologyMap, path: Path, epsg: int) -> MapUnits:
    """The map ``item`` declares, from ``path`` (its file, resolved by the caller), in ``epsg``.

    The layer is read by ``vector_io.read_layer_in``, which opens a GeoPackage immutable and
    refuses a layer without a declared CRS. A named layer or field the file does not hold, and a
    map without one unit, are refused.
    """

    layer = None if item.layer is None else layer_named(path, item.layer)
    frame = read_layer_in(path, layer, epsg)

    def column(name: str):
        fields = [field for field in frame.columns if str(field).strip() == name.strip()]
        if len(fields) != 1:
            raise ValueError(f"{path} ({item.layer or 'first layer'}) has no field {name!r}")
        return frame[fields[0]].astype("string").str.strip()

    units = column(item.unit)
    keep = units.notna() & units.ne("") & frame.geometry.notna() & ~frame.geometry.is_empty
    if not keep.any():
        raise ValueError(f"{path} ({item.layer or 'first layer'}) holds no polygon with a unit")
    codes = units[keep].astype(str).reset_index(drop=True)
    declared = {name: getattr(item, name) for name in WORDS if getattr(item, name) is not None}
    given = {
        name: [
            _wording(code, value) for code, value in zip(codes, column(source)[keep], strict=True)
        ]
        for name, source in declared.items()
    }
    polygons = (
        frame.loc[keep, ["geometry"]]
        .reset_index(drop=True)
        .assign(**{UNIT: codes}, **given)[[UNIT, *given, "geometry"]]
    )
    words = {name: _wordings(codes, values) for name, values in given.items()}
    colours = None
    if item.colour is not None:
        place = f"{path} ({item.layer or 'first layer'}) field {item.colour!r}"
        colours = _wordings(codes, [_colour(value, place) for value in column(item.colour)[keep]])
    overlay = None
    if item.overlay is not None:
        classes = column(item.overlay.field)
        chosen = keep & classes.isin([value.strip() for value in item.overlay.values])
        zones = (
            frame.loc[chosen, ["geometry"]]
            .assign(**{CLASS: classes[chosen].astype(str)})[[CLASS, "geometry"]]
            .reset_index(drop=True)
        )
        described = None
        if item.overlay.description is not None:
            values = column(item.overlay.description)[chosen]
            described = _wordings(
                zones[CLASS],
                [_wording(code, value) for code, value in zip(zones[CLASS], values, strict=True)],
            )
        overlay = OverlayLayer(item.overlay.title, zones, described)
    return MapUnits(
        item.title, item.area, polygons, words, overlay, item.scale, colours, item.colour
    )


def _blank(value) -> bool:
    return (
        value is None
        or value is NA
        or (isinstance(value, float) and not math.isfinite(value))
        or not str(value).strip()
    )


def source_colour(value) -> str | None:
    """A colour as a source writes it, ``#RRGGBB`` or red, green and blue from 0 to 255 between
    commas (Tsagaan Del's ``ongo_rgb`` writes ``228,172,77``), as ``#rrggbb``; ``None`` for a
    blank or anything else."""

    if _blank(value):
        return None
    text = " ".join(str(value).split())
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", text):
        return text.lower()
    parts = text.split(",")
    if len(parts) == 3:
        try:
            channels = [int(float(part)) for part in parts]
        except ValueError:
            return None
        if all(0 <= channel <= 255 for channel in channels):
            return "#" + "".join(f"{channel:02x}" for channel in channels)
    return None


def _colour(value, place: str) -> str | None:
    """A polygon's colour (:func:`source_colour`); ``None`` where blank. A value that is not a
    colour is refused, naming the map and field (``place``): a field declared by mistake would
    otherwise colour nothing and say nothing."""

    colour = source_colour(value)
    if colour is None and not _blank(value):
        raise ValueError(f"{place} holds {str(value)!r}, which is not a colour (#RRGGBB or R,G,B)")
    return colour


def _wording(unit: str, value) -> str | None:
    """A polygon's words: spaces collapsed, and without the unit's own code where they begin
    with it before a dash (Nergui Undur's 1:50,000 map writes 'D₂ — Дунд девоны ...'); ``None``
    where blank."""

    if value is None or value is NA:
        return None
    words = " ".join(str(value).split())
    for dash in ("—", "–", "-", ":"):
        head, found, rest = words.partition(f" {dash} ")
        if found and head == unit:
            words = rest.strip()
            break
    return words or None


def _wordings(units, values) -> Wordings:
    """The words ``values`` (one per polygon, ``None`` where blank) give the ``units`` of their
    polygons (:class:`Wordings`)."""

    counts: dict[str, dict[str, int]] = {}
    for unit, words in zip(units, values, strict=True):
        if words is not None:
            held = counts.setdefault(str(unit), {})
            held[words] = held.get(words, 0) + 1
    agreed = {unit: next(iter(held)) for unit, held in counts.items() if len(held) == 1}
    differing = {
        unit: tuple(sorted(held.items(), key=lambda item: -item[1]))
        for unit, held in counts.items()
        if len(held) > 1
    }
    return Wordings(agreed, differing)


def read_maps(items: Sequence[GeologyMap], base: Path, epsg: int) -> tuple[MapUnits, ...]:
    """Every map ``items`` declare, their paths resolved beside ``base``."""

    return tuple(read_map(item, beside(item.path, base), epsg) for item in items)
