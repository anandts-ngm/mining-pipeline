"""A geological map as data: the polygons of one vector layer, each holding the code of its rock
unit, with each unit's description and the classes drawn over the units where the map declares
them.

A map is declared by :class:`GeologyMap` in a specification and read by :func:`read_map`; a
specification's maps by :func:`read_maps`. The deposit scoring reads a map's units here, and
``products.geology_map`` draws the same reading in the colour standard's geology colours, so how
a map is drawn never changes what the scoring reads.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.spatial.vector_io import layer_named, read_layer_in

__all__ = [
    "CLASS",
    "UNIT",
    "GeologyMap",
    "MapOverlay",
    "MapUnits",
    "MapsOverDeclaredAreas",
    "OverlayLayer",
    "check_areas",
    "read_map",
    "read_maps",
]

#: The unit column of the layers a package writes.
UNIT = "unit"
#: The class column of an overlay's layer.
CLASS = "overlay"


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
    names. ``description`` names the field in which the source map describes each unit, where
    it has one; the legends then give each code its description. ``area`` is the area on whose
    sheets it is drawn, the licence's other sheets when none; ``overlay`` the classes drawn over
    the units (:class:`MapOverlay`). Layer and field names are matched with surrounding spaces
    ignored: Nudengiin Khar's Nogoon Tolgoi map ends its names in spaces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None
    unit: str = Field(min_length=1)
    description: str | None = None
    area: str | None = None
    overlay: MapOverlay | None = None


@dataclass(frozen=True)
class OverlayLayer:
    """A map's overlay as read: its heading, its polygons with their class (:data:`CLASS`) and
    each class's description where the overlay declares a description field."""

    title: str
    zones: Any
    descriptions: dict[str, str] | None = None


@dataclass(frozen=True)
class MapUnits:
    """A map as read: its title and area, its polygons with their ``unit`` in the requested CRS
    and, where the map declares a description field, each unit's description as the source map
    gives it (``None`` where it declares none, so a unit missing from ``descriptions`` is one the
    source map leaves undescribed)."""

    title: str
    area: str | None
    units: Any
    descriptions: dict[str, str] | None = None
    overlay: OverlayLayer | None = None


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
    polygons = (
        frame.loc[keep, ["geometry"]]
        .assign(**{UNIT: units[keep].astype(str)})[[UNIT, "geometry"]]
        .reset_index(drop=True)
    )
    descriptions = None
    if item.description is not None:
        described = column(item.description)[keep].reset_index(drop=True)
        descriptions = {
            unit: words
            for unit, values in described.groupby(polygons[UNIT])
            if (words := _description(unit, values))
        }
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
            words = column(item.overlay.description)[chosen].reset_index(drop=True)
            described = {
                code: text
                for code, values in words.groupby(zones[CLASS])
                if (text := _description(code, values))
            }
        overlay = OverlayLayer(item.overlay.title, zones, described)
    return MapUnits(item.title, item.area, polygons, descriptions, overlay)


def _description(unit: str, values) -> str:
    """A unit's description from its polygons' ``values``: each distinct wording once, most
    polygons first, joined by semicolons, and without the unit's own code where a wording
    begins with it before a dash (Nergui Undur's 1:50,000 map writes 'D₂ — Дунд девоны ...')."""

    counts: dict[str, int] = {}
    for value in values.dropna():
        words = " ".join(str(value).split())
        for dash in ("—", "–", "-", ":"):
            head, found, rest = words.partition(f" {dash} ")
            if found and head == unit:
                words = rest.strip()
                break
        if words:
            counts[words] = counts.get(words, 0) + 1
    return "; ".join(sorted(counts, key=lambda words: -counts[words]))


def read_maps(items: Sequence[GeologyMap], base: Path, epsg: int) -> tuple[MapUnits, ...]:
    """Every map ``items`` declare, their paths resolved beside ``base``."""

    return tuple(read_map(item, beside(item.path, base), epsg) for item in items)
