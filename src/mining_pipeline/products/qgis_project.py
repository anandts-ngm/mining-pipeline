"""Deterministic layered QGIS project (.qgz) generation — no PyQGIS required.

A .qgz is a zip archive holding a .qgs project XML. QGIS re-reads every layer from
its datasource on open, so a project file only needs: the project CRS, one
``<maplayer>`` entry per layer (OGR datasource + layer name), a matching
``<layer-tree-layer>`` in the layer tree (top-to-bottom render order), and an
optional embedded renderer for deterministic symbology. Datasource paths are
written *relative to the project file* so the whole output tree stays portable
(local folder, Drive copy, another machine).

This is Tier-1 deterministic work per the methodology: the master doc (§01) and the
Phase-2 basemap guide both deliver *layered* .qgz projects. Symbology defaults here
are a machine draft — cartographic refinement stays with the geologist.
"""

from __future__ import annotations

import io
import json
import math
import os
import uuid
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import color_ramps

#: config geometry vocab -> QGIS maplayer ``geometry`` attribute
#: The only symbol class that draws for each geometry class. QGIS pairs SimpleMarker with points,
#: SimpleLine with lines and SimpleFill with polygons; any other pairing renders nothing.
_SYMBOL_FOR_GEOMETRY = {"Point": "marker", "Line": "line", "Polygon": "fill"}

#: Providers whose layers are rasters rather than features. ``gdal`` is a file on disk; ``wms``
#: is how QGIS reaches a tile service, including an XYZ basemap. They differ in where the pixels
#: come from and in nothing else that the project file has to say, except that only a local raster
#: can serve as a 3D terrain source or carry a written colour stretch.
RASTER_PROVIDERS = frozenset({"gdal", "wms"})

GEOMETRY_ATTR = {
    "Point": "Point",
    "MultiPoint": "Point",
    "LineString": "Line",
    "MultiLineString": "Line",
    "Polygon": "Polygon",
    "MultiPolygon": "Polygon",
    "None": "No geometry",
    "Raster": "Raster",
}


#: Colour ramps live in :mod:`mining_pipeline.core.color_ramps` so the PDF renderer and
#: the QGIS shader sample the same stops. Kept under this name for existing callers.
RASTER_RAMPS = color_ramps.RAMPS


@dataclass(frozen=True)
class RasterStyle:
    """How one raster band maps to colour, written as an explicit stretch.

    A project that omits this leaves QGIS to build a renderer with no contrast enhancement,
    which stretches a float32 band across the whole float range: terrain spanning 200 m then
    renders as a single flat grey, and so does every derivative. The stretch is therefore
    computed from the data and written out, never left to the reader to discover.

    ``kind`` is ``gray`` (single band, black to white), ``pseudocolor`` (single band through
    ``ramp``), ``rgb`` (three bands as colour), or ``paletted`` (exact categorical codes).
    ``minimum``/``maximum`` bound the continuous stretch and
    ``opacity`` controls how much underlying context remains visible. ``band`` picks the band a
    single-band style reads, so one multi-band file can back several layers. A
    ``continuous_legend`` shows the ramp as one labelled gradient bar in the layer panel
    instead of a row per stop.
    """

    kind: str
    minimum: float = 0.0
    maximum: float = 255.0
    ramp: tuple[tuple[float, str], ...] = ()
    red_band: int = 1
    green_band: int = 2
    blue_band: int = 3
    opacity: float = 1.0
    #: Per-band (minimum, maximum) for an ``rgb`` style, red then green then blue. A float
    #: reflectance composite spans 0.02 to 0.36 with a different range per band; one shared
    #: 0 to 255 stretch renders it black, so each band gets its own limits when these are set.
    band_limits: tuple[tuple[float, float], ...] = ()
    band: int = 1
    continuous_legend: bool = False
    resampling: str = "nearest"
    color_scale: color_ramps.ColorScale | None = None
    categories: tuple[tuple[int, str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.color_scale is not None and (
            self.kind != "pseudocolor"
            or (self.minimum, self.maximum) != (self.color_scale.minimum, self.color_scale.maximum)
            or self.ramp != color_ramps.stops(self.color_scale.palette)
        ):
            raise ValueError("QGIS raster style differs from its shared physical colour scale")
        if self.resampling not in {"nearest", "bilinear"}:
            raise ValueError("raster resampling must be nearest or bilinear")
        if self.kind not in {"gray", "pseudocolor", "rgb", "paletted"}:
            raise ValueError(f"unknown raster style kind: {self.kind}")
        if self.kind == "paletted":
            codes = [code for code, _, _ in self.categories]
            if not codes or len(codes) != len(set(codes)) or self.resampling != "nearest":
                raise ValueError(
                    "categorical raster styles need unique codes and nearest resampling"
                )
            for _, label, colour in self.categories:
                if not label:
                    raise ValueError("categorical raster labels must be explicit")
                color_ramps.hex_to_rgb(colour)
        elif self.categories:
            raise ValueError("category entries belong to a paletted raster style")
        if self.band < 1:
            raise ValueError("raster style band numbers start at one")
        if self.continuous_legend and self.kind != "pseudocolor":
            raise ValueError("a continuous legend belongs to a pseudocolor style")
        if not (math.isfinite(self.minimum) and math.isfinite(self.maximum)):
            raise ValueError("raster style bounds must be finite")
        if self.maximum <= self.minimum:
            raise ValueError("raster style maximum must exceed its minimum")
        if self.band_limits:
            if self.kind != "rgb" or len(self.band_limits) != 3:
                raise ValueError("per-band limits belong to an rgb style and need three pairs")
            for low, high in self.band_limits:
                if not (math.isfinite(low) and math.isfinite(high)) or high <= low:
                    raise ValueError("each per-band limit needs finite maximum above minimum")
        if self.kind == "pseudocolor" and len(self.ramp) < 2:
            raise ValueError("a pseudocolor raster style needs at least two ramp stops")
        if not math.isfinite(self.opacity) or not 0.0 <= self.opacity <= 1.0:
            raise ValueError("raster style opacity must be between zero and one")


@dataclass(frozen=True)
class Point3DColorRule:
    """One mutually exclusive colour class in a rule-based QGIS 3D point renderer."""

    description: str
    filter_expression: str
    color: str

    def __post_init__(self) -> None:
        if not self.description.strip():
            raise ValueError("a QGIS 3D colour rule needs a description")
        if not self.filter_expression.strip():
            raise ValueError("a QGIS 3D colour rule needs a filter expression")
        _color_with_rgb(self.color)


@dataclass(frozen=True)
class Point3DStyle:
    """A QGIS 3D point symbol expressed in map units.

    PointZ layers do not draw in QGIS's 3D map unless the project carries a separate 3D
    renderer.  This style turns each point into a solid primitive at its stored elevation.
    ``size_*_m`` are the primitive dimensions in metres for projected project CRSs.
    """

    shape: str = "cube"
    size_x_m: float = 20.0
    size_y_m: float = 20.0
    size_z_m: float = 20.0
    ambient_color: str = "94,201,98,255"
    diffuse_color: str = "253,231,37,255"
    color_rules: tuple[Point3DColorRule, ...] = ()

    def __post_init__(self) -> None:
        if self.shape not in {"cube", "sphere"}:
            raise ValueError(f"unsupported QGIS 3D point shape: {self.shape}")
        sizes = (self.size_x_m, self.size_y_m, self.size_z_m)
        if not all(math.isfinite(value) and value > 0 for value in sizes):
            raise ValueError("QGIS 3D point dimensions must be positive finite values")
        _color_with_rgb(self.ambient_color)
        _color_with_rgb(self.diffuse_color)


@dataclass(frozen=True)
class Line3DStyle:
    """A screen-width line following stored XYZ vertices, without a physical tube."""

    color: str = "215,35,45,255"
    width_px: float = 1.5

    def __post_init__(self) -> None:
        _color_with_rgb(self.color)
        if not math.isfinite(self.width_px) or self.width_px <= 0:
            raise ValueError("QGIS 3D line width must be positive and finite")


@dataclass(frozen=True)
class Polygon3DStyle:
    """A QGIS 3D polygon symbol that draws MultiPolygon Z faces at their vertex elevations.

    Polygon Z layers, like PointZ layers, need a separate 3D renderer before they appear in a
    3D map. Clamping is absolute and binding is per vertex, so a triangulated body surface
    stored in a GeoPackage renders exactly where its coordinates say: no extrusion, and both
    faces of every triangle are drawn so a closed body looks solid from any angle.
    """

    diffuse_color: str = "220,80,40,255"
    ambient_color: str = "110,40,20,255"
    opacity: float = 1.0
    shininess: float = 10.0

    def __post_init__(self) -> None:
        _color_with_rgb(self.diffuse_color)
        _color_with_rgb(self.ambient_color)
        if not math.isfinite(self.opacity) or not 0.0 < self.opacity <= 1.0:
            raise ValueError("QGIS 3D polygon opacity must be above zero and at most one")
        if not math.isfinite(self.shininess) or self.shininess < 0.0:
            raise ValueError("QGIS 3D polygon shininess must be a non-negative finite value")


def gray_style(minimum: float, maximum: float) -> RasterStyle:
    """Black-to-white stretch - the right reading for a hillshade."""
    return RasterStyle(kind="gray", minimum=minimum, maximum=maximum)


def pseudocolor_style(
    minimum: float,
    maximum: float,
    *,
    ramp: str,
    opacity: float = 1.0,
    band: int = 1,
    continuous_legend: bool = False,
    resampling: str = "bilinear",
) -> RasterStyle:
    """Single band through a named ramp in :data:`RASTER_RAMPS`."""
    policy = (
        color_ramps.QuantityStyle(
            "signed" if ramp == "diverging" else "elevation" if ramp == "terrain" else "magnitude",
            ramp,
            "symmetric" if ramp == "diverging" and minimum == -maximum else "linear",
        )
        if ramp in RASTER_RAMPS
        else None
    )
    scale = color_ramps.resolve_scale(policy, [], limits=(minimum, maximum)) if policy else None
    return RasterStyle(
        kind="pseudocolor",
        minimum=minimum,
        maximum=maximum,
        ramp=RASTER_RAMPS[ramp],
        opacity=opacity,
        band=band,
        continuous_legend=continuous_legend,
        resampling=resampling,
        color_scale=scale,
    )


def diverging_style(magnitude: float) -> RasterStyle:
    """Signed residuals stretched symmetrically, so zero lands on the ramp's neutral centre.

    An asymmetric stretch would put zero off-centre and colour flat ground as though it
    were a consistent rise or hollow.
    """
    span = abs(magnitude) or 1.0
    return RasterStyle(
        kind="pseudocolor", minimum=-span, maximum=span, ramp=RASTER_RAMPS["diverging"]
    )


def style_from_scale(
    scale: color_ramps.ColorScale, *, opacity: float = 1.0, band: int = 1
) -> RasterStyle:
    """Serialize the same physical limits and palette used by browser and native views."""
    return RasterStyle(
        kind="pseudocolor",
        minimum=scale.minimum,
        maximum=scale.maximum,
        ramp=color_ramps.stops(scale.palette),
        opacity=opacity,
        band=band,
        continuous_legend=True,
        resampling="bilinear",
        color_scale=scale,
    )


def rgb_style(
    *,
    minimum: float = 0.0,
    maximum: float = 255.0,
    band_limits: tuple[tuple[float, float], ...] = (),
) -> RasterStyle:
    """Three-band natural colour, as an orthomosaic is meant to be read.

    Pass ``band_limits`` for anything that is not 8-bit: a float reflectance composite needs a
    stretch computed from each band's own values.
    """
    return RasterStyle(kind="rgb", minimum=minimum, maximum=maximum, band_limits=band_limits)


@dataclass(frozen=True)
class QgzLayer:
    """One vector layer entry in the generated project.

    ``source`` is the OGR datasource string relative to the .qgz location, e.g.
    ``../06_Master_GeoPackage_Schema/Master.gpkg|layername=license_boundary``.
    ``geometry`` uses the config vocabulary (keys of :data:`GEOMETRY_ATTR`).
    ``symbol`` is an optional ("fill"|"line", properties) pair for a deterministic
    single-symbol renderer; layers without one get QGIS defaults on open. ``raster_style``
    plays the same role for a GDAL raster and is not optional in practice - see
    :class:`RasterStyle`. ``point_3d_style`` supplies the separate renderer QGIS requires
    before a PointZ layer will appear in a 3D map, and ``polygon_3d_style`` does the same for
    a MultiPolygon Z surface layer. ``subset_string``
    provides an ordinary QGIS layer filter, ``epsg`` may override the project CRS for a
    source layer such as a georeferenced review preview. ``crs_wkt`` retains custom source CRS
    definitions, while ``crs_unknown`` prevents an undeclared source from inheriting the
    project CRS. ``visible_in_3d`` controls the saved 3D view independently of the 2D layer
    tree; its default inherits ``visible``. This allows qualified scenario Z geometry to be
    shown in a named 3D view while the ordinary map shows source observations.
    ``read_only`` prevents ordinary
    edits through the generated project. Read-only project metadata remains defense in depth;
    callers must still validate source bytes before consuming them.
    """

    name: str
    source: str
    geometry: str
    symbol: tuple[str, dict[str, str]] | None = None
    visible: bool = True
    group: str = "Layers"
    provider: str = "ogr"
    subset_string: str | None = None
    epsg: int | None = None
    read_only: bool = False
    raster_style: RasterStyle | None = None
    point_3d_style: Point3DStyle | None = None
    polygon_3d_style: Polygon3DStyle | None = None
    line_3d_style: Line3DStyle | None = None
    #: Scale denominator below which the layer stops drawing - i.e. it disappears as you zoom
    #: *in* past 1:this. Regional context set this so it does not sprawl across a licence-scale
    #: map, and reappears when the view is pulled out far enough for it to mean something.
    #:
    #: Named for what it does because QGIS's own vocabulary inverts: it stores this as
    #: ``maxScale``, the "maximum scale", which is the *smallest* denominator and the most
    #: zoomed-in bound. The pair below is written into those attributes at serialization.
    hide_when_closer_than: int | None = None
    #: Scale denominator above which the layer stops drawing - it disappears as you zoom *out*
    #: past 1:this. QGIS stores it as ``minScale``.
    hide_when_further_than: int | None = None
    #: HTML shown when the cursor rests on a feature, with ``[% "field" %]`` expressions. A
    #: scored cell can then be read without opening the attribute table.
    map_tip: str | None = None
    #: Complete QML for a value-graduated vector renderer, also usable outside this project.
    renderer_qml: str | None = None
    label_field: str | None = None
    crs_wkt: str | None = None
    crs_unknown: bool = False
    visible_in_3d: bool | None = None


@dataclass(frozen=True)
class QgzExtent:
    """Finite canvas bounds, optionally bound to the CRS they were read in.

    Legacy four-coordinate constructors declare project coordinates. Source adapters attach
    their CRS so the project writer can transform them before setting the canvas.
    """

    xmin: float
    ymin: float
    xmax: float
    ymax: float
    crs_wkt: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        values = (self.xmin, self.ymin, self.xmax, self.ymax)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("QGIS project extent must contain only finite coordinates")
        if self.xmax <= self.xmin or self.ymax <= self.ymin:
            raise ValueError("QGIS project extent must have positive width and height")


def polygon_outline(color_rgba: str, width_mm: float, *, dash: bool = False):
    """A no-fill polygon outline symbol spec (color as 'r,g,b,a')."""
    return (
        "fill",
        {
            "color": "255,255,255,0",
            "style": "no",
            "outline_color": color_rgba,
            "outline_style": "dash" if dash else "solid",
            "outline_width": str(width_mm),
            "outline_width_unit": "MM",
            "joinstyle": "bevel",
        },
    )


def polygon_fill(
    fill_rgba: str,
    outline_rgba: str,
    width_mm: float,
    *,
    dash: bool = False,
):
    """A solid polygon fill with a separately controlled high-contrast outline."""

    _color_with_rgb(fill_rgba)
    _color_with_rgb(outline_rgba)
    return (
        "fill",
        {
            "color": fill_rgba,
            "style": "solid",
            "outline_color": outline_rgba,
            "outline_style": "dash" if dash else "solid",
            "outline_width": str(width_mm),
            "outline_width_unit": "MM",
            "joinstyle": "round",
        },
    )


def line_symbol(color_rgba: str, width_mm: float, *, dash: bool = False):
    """A simple line symbol spec (color as 'r,g,b,a')."""
    return (
        "line",
        {
            "line_color": color_rgba,
            "line_style": "dash" if dash else "solid",
            "line_width": str(width_mm),
            "line_width_unit": "MM",
            "joinstyle": "bevel",
            "capstyle": "square",
        },
    )


def point_symbol(color_rgba: str, size_mm: float):
    """A simple deterministic circle marker symbol."""
    return (
        "marker",
        {
            "color": color_rgba,
            "name": "circle",
            "outline_color": "0,0,0,255",
            "outline_width": "0.2",
            "size": str(size_mm),
            "size_unit": "MM",
        },
    )


#: The class count :func:`graduated_symbols` uses when it is given no explicit edges.
_DEFAULT_CLASSES = 14


def graduated_symbols(
    ramp: str,
    minimum: float,
    maximum: float,
    *,
    geometry: str,
    classes: int = _DEFAULT_CLASSES,
    edges: Sequence[float] | None = None,
    width_mm: float = 0.5,
    size_mm: float = 1.0,
    outline: bool = True,
):
    """Symbol specs for a value-graduated vector layer, coloured by value.

    ``minimum`` and ``maximum`` are the *display stretch* - the same one the raster of this
    quantity is stretched over - and a class takes the ramp colour at its own midpoint within
    that stretch. Colour is therefore a function of value and nothing else, so a 400 nT contour
    is the same colour as a 400 nT pixel, which is the point of having one ramp per quantity.

    ``edges`` supplies class boundaries that are not evenly spaced - banded polygons carry wide
    tail classes, for instance. Passing them here rather than to :func:`graduated_qml` is what
    keeps the colours and the ranges describing the same numbers; supplying edges to the QML
    that the symbols never saw silently decouples them, and the map then lies about its legend.

    ``outline=False`` drops the stroke from fills, which is what a banded surface wants: with a
    stroke it reads as a contour plot, without one it reads as a continuous field.
    """

    if not (math.isfinite(minimum) and math.isfinite(maximum)) or maximum <= minimum:
        raise ValueError(f"graduated range must be finite and increasing, got {minimum}..{maximum}")
    if edges is not None and classes != _DEFAULT_CLASSES:
        # Silently honouring one and dropping the other is how a caller ends up believing it
        # asked for a class count it did not get.
        raise ValueError("pass either classes or edges, not both")
    if edges is None:
        if classes < 2:
            raise ValueError("a graduated renderer needs at least two classes")
        edges = [minimum + (maximum - minimum) * index / classes for index in range(classes + 1)]
    else:
        # Explicit edges may describe a single class: a banded surface whose field never
        # leaves one band still has to draw, and refusing it would fail on flat ground.
        edges = [float(value) for value in edges]
        if len(edges) < 2:
            raise ValueError("a graduated renderer needs at least one class")
        if any(high <= low for low, high in zip(edges, edges[1:], strict=False)):
            raise ValueError("graduated class edges must increase")
    specs = []
    for index in range(len(edges) - 1):
        midpoint = (edges[index] + edges[index + 1]) / 2.0
        position = min(1.0, max(0.0, (midpoint - minimum) / (maximum - minimum)))
        red, green, blue = color_ramps.sample(ramp, position)
        colour = f"{round(red * 255)},{round(green * 255)},{round(blue * 255)},255"
        if geometry == "line":
            specs.append(line_symbol(colour, width_mm))
        elif geometry == "marker":
            spec = point_symbol(colour, size_mm)
            if not outline:
                spec[1]["outline_style"] = "no"
            specs.append(spec)
        elif geometry == "fill":
            specs.append(
                polygon_fill(colour, colour, 0.0)
                if not outline
                else polygon_fill(colour, "0,0,0,255", width_mm)
            )
            if not outline:
                specs[-1][1]["outline_style"] = "no"
        else:
            raise ValueError(f"unsupported graduated geometry: {geometry}")
    return tuple(edges), tuple(specs)


def graduated_qml(
    attribute: str,
    edges: Sequence[float],
    symbols: Sequence[tuple[str, dict[str, str]]],
    *,
    geometry_type: int,
    label_precision: int = 0,
) -> str:
    """A standalone ``.qml`` document for a value-graduated vector layer."""

    if len(symbols) + 1 != len(edges):
        raise ValueError("a graduated renderer needs one more edge than it has symbols")
    renderer = ET.Element(
        "renderer-v2",
        {
            "type": "graduatedSymbol",
            "attr": attribute,
            "graduatedMethod": "GraduatedColor",
            "forceraster": "0",
            "symbollevels": "0",
            "enableorderby": "0",
        },
    )
    ranges = ET.SubElement(renderer, "ranges")
    for index in range(len(symbols)):
        low, high = edges[index], edges[index + 1]
        ET.SubElement(
            ranges,
            "range",
            {
                "lower": f"{low:.6f}",
                "upper": f"{high:.6f}",
                "symbol": str(index),
                "label": f"{low:,.{label_precision}f} - {high:,.{label_precision}f}",
                "render": "true",
            },
        )
    symbols_element = ET.SubElement(renderer, "symbols")
    for index, (sym_type, props) in enumerate(symbols):
        symbol = ET.SubElement(
            symbols_element,
            "symbol",
            {
                "type": sym_type,
                "name": str(index),
                "alpha": "1",
                "clip_to_extent": "1",
                "force_rhr": "0",
            },
        )
        cls = {"fill": "SimpleFill", "line": "SimpleLine", "marker": "SimpleMarker"}[sym_type]
        layer = ET.SubElement(
            symbol, "layer", {"class": cls, "enabled": "1", "locked": "0", "pass": "0"}
        )
        for key, value in sorted(props.items()):
            ET.SubElement(layer, "prop", {"k": key, "v": value})
    return _qml_document(renderer, geometry_type)


def single_symbol_qml(symbol: tuple[str, dict[str, str]], *, geometry_type: int) -> str:
    """A standalone ``.qml`` document carrying one symbol, for a layer that needs no classes."""

    return _qml_document(_renderer_element(symbol), geometry_type)


def categorized_qml(
    attribute: str,
    categories: Sequence[tuple[str, str, tuple[str, dict[str, str]]]],
    *,
    geometry_type: int,
) -> str:
    """Preserve named geological or other discrete classes without interpolating colours."""
    renderer = ET.Element(
        "renderer-v2",
        {"type": "categorizedSymbol", "attr": attribute, "symbollevels": "0", "forceraster": "0"},
    )
    items = ET.SubElement(renderer, "categories")
    symbols = ET.SubElement(renderer, "symbols")
    for i, (value, label, specification) in enumerate(categories):
        ET.SubElement(
            items, "category", {"value": value, "label": label, "symbol": str(i), "render": "true"}
        )
        symbol = _renderer_element(specification).find("symbols/symbol")
        if symbol is None:
            raise ValueError("category has no drawable symbol")
        symbol.set("name", str(i))
        symbols.append(symbol)
    return _qml_document(renderer, geometry_type)


def _qml_document(renderer: ET.Element, geometry_type: int) -> str:
    root = ET.Element("qgis", {"styleCategories": "Symbology", "version": "3.34.0"})
    root.append(renderer)
    ET.SubElement(root, "layerGeometryType").text = str(geometry_type)
    return "<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>\n" + ET.tostring(
        root, encoding="unicode"
    )


def raster_qml(style: RasterStyle) -> str:
    """A sidecar style using exactly the project's raster shader."""
    root = ET.Element("qgis", {"version": "3.34.0", "styleCategories": "Symbology"})
    root.append(_raster_pipe_element(style))
    return ET.tostring(root, encoding="unicode")


def write_geopackage_styles(path: Path, styles: Mapping[str, str]) -> int:
    """Embed ``.qml`` documents in a GeoPackage so QGIS styles its layers on load.

    Without this a GeoPackage opens with whatever fill QGIS felt like assigning, which for a
    value-carrying layer means a map that looks styled and says nothing. The styles live in the
    file, so they survive being emailed, and the reader needs no project.

    **The key is the table, not the layer.** QGIS applies a default style per table name, so
    where several project layers read one table and differ only by ``subset_string`` - the
    per-line IP layers, the magnetic body layers - they all take the same default. Those layers
    are styled per layer in the project itself and must not rely on this; use it for the
    standalone GeoPackages we hand over, where one table is one layer.
    """

    import sqlite3

    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"no GeoPackage at {path}")
    for table, document in styles.items():
        ET.fromstring(document.split("\n", 1)[-1])  # refuse to write a style QGIS cannot parse
        if not table:
            raise ValueError("a GeoPackage style needs a table name")
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    # sqlite3's context manager commits but does not close, and an open handle keeps the file
    # locked on Windows - so a caller that writes styles then moves the deliverable fails.
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS layer_styles ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, f_table_catalog TEXT(256),"
            " f_table_schema TEXT(256), f_table_name TEXT(256), f_geometry_column TEXT(256),"
            " styleName TEXT(30), styleQML TEXT, styleSLD TEXT, useAsDefault BOOLEAN,"
            " description TEXT, owner TEXT(30), ui TEXT(30), update_time DATETIME)"
        )
        for table, document in sorted(styles.items()):
            connection.execute("DELETE FROM layer_styles WHERE f_table_name = ?", (table,))
            connection.execute(
                "INSERT INTO layer_styles (f_table_catalog, f_table_schema, f_table_name,"
                " f_geometry_column, styleName, styleQML, styleSLD, useAsDefault, description,"
                " owner, ui, update_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "",
                    "",
                    table,
                    "geom",
                    table,
                    document,
                    None,
                    1,
                    "written by mining_pipeline",
                    "",
                    None,
                    stamp,
                ),
            )
        connection.commit()
    finally:
        connection.close()
    return len(styles)


def layers_from_geopackages(
    project_path: Path,
    packages: Iterable[tuple[Path, str]],
    *,
    project_epsg: int | None = None,
) -> tuple[list[QgzLayer], QgzExtent | None]:
    """Portable native-CRS layers and a CRS-bound combined extent.

    Without an explicit project CRS, the extent uses the first known spatial CRS and the
    project writer transforms it to its requested CRS. Unknown-CRS layers remain inspectable
    without contributing coordinates to a georeferenced extent.
    """

    import sqlite3

    import fiona
    from pyproj import CRS, Transformer

    project_path = Path(project_path)
    extent_crs = CRS.from_epsg(project_epsg) if project_epsg is not None else None
    layers: list[QgzLayer] = []
    bounds: list[tuple[float, float, float, float]] = []
    used_names: set[str] = set()
    colours = (
        "31,119,180,255",
        "255,127,14,255",
        "44,160,44,255",
        "214,39,40,255",
        "148,103,189,255",
        "140,86,75,255",
    )
    for package_index, (package, group) in enumerate(packages):
        package = Path(package).resolve(strict=True)
        relative = os.path.relpath(package, project_path.parent.resolve()).replace("\\", "/")
        connection = sqlite3.connect(package.as_uri() + "?mode=ro", uri=True)
        try:
            # GeoPackage reserves these identifiers for undefined CRS, regardless of names.
            undefined_layers = {
                row[0]
                for row in connection.execute(
                    "SELECT table_name FROM gpkg_contents WHERE srs_id IN (0, -1)"
                )
            }
        finally:
            connection.close()
        for layer_name in fiona.listlayers(package):
            if layer_name == "layer_styles":
                continue
            with fiona.open(package, layer=layer_name) as source:
                geometry = _qgis_geometry(source.schema.get("geometry", ""))
                native_crs = (
                    CRS.from_user_input(source.crs_wkt or source.crs)
                    if (source.crs_wkt or source.crs) and layer_name not in undefined_layers
                    else None
                )
                if native_crs is not None and (
                    not native_crs.axis_info
                    or any(
                        not math.isfinite(axis.unit_conversion_factor)
                        or axis.unit_conversion_factor <= 0
                        for axis in native_crs.axis_info
                    )
                ):
                    native_crs = None
                if len(source) > 0 and geometry != "None" and native_crs is not None:
                    try:
                        source_bounds = source.bounds
                    except fiona.errors.DriverError:
                        source_bounds = None
                    if source_bounds is not None:
                        layer_bounds = tuple(float(value) for value in source_bounds)
                        if (
                            len(layer_bounds) == 4
                            and all(math.isfinite(value) for value in layer_bounds)
                            and layer_bounds[2] > layer_bounds[0]
                            and layer_bounds[3] > layer_bounds[1]
                        ):
                            if extent_crs is None:
                                extent_crs = native_crs
                            if not native_crs.equals(extent_crs):
                                layer_bounds = Transformer.from_crs(
                                    native_crs, extent_crs, always_xy=True
                                ).transform_bounds(*layer_bounds, densify_pts=21, errcheck=True)
                            bounds.append(layer_bounds)
            display_name = layer_name.replace("_", " ").title()
            if display_name in used_names:
                display_name = f"{package.stem}: {display_name}"
            used_names.add(display_name)
            colour = colours[(package_index + len(layers)) % len(colours)]
            symbol = (
                point_symbol(colour, 2.4)
                if geometry == "Point"
                else line_symbol(colour, 0.45)
                if geometry == "LineString"
                else polygon_outline(colour, 0.5)
                if geometry == "MultiPolygon"
                else None
            )
            layers.append(
                QgzLayer(
                    display_name,
                    f"{relative}|layername={layer_name}",
                    geometry,
                    symbol=symbol,
                    group=group,
                    epsg=native_crs.to_epsg() if native_crs is not None else None,
                    crs_wkt=native_crs.to_wkt() if native_crs is not None else None,
                    crs_unknown=native_crs is None,
                )
            )
    extent = None
    if bounds:
        extent = QgzExtent(
            min(item[0] for item in bounds),
            min(item[1] for item in bounds),
            max(item[2] for item in bounds),
            max(item[3] for item in bounds),
            crs_wkt=extent_crs.to_wkt() if extent_crs is not None else None,
        )
    return layers, extent


def _qgis_geometry(value: str) -> str:
    normalized = value.casefold().replace("3d ", "")
    if "point" in normalized:
        return "Point"
    if "line" in normalized:
        return "LineString"
    if "polygon" in normalized:
        return "MultiPolygon"
    return "None"


#: Suffix that makes a layer id unique to this engine without naming any one project. It was the
#: project name until the engine ran a second exploration area, at which point every Nergui Undur
#: layer carried a Buduunkhad id.
_LAYER_ID_SUFFIX = "mining_pipeline"


def _layer_id(name: str) -> str:
    """Deterministic QGIS layer id (uuid-free so re-runs produce identical XML)."""
    return f"{name}_{_LAYER_ID_SUFFIX}"


def _srs_element(definition: int | str) -> ET.Element:
    """Full spatialrefsys block - QGIS needs the WKT/proj4 definition to reconstruct
    the CRS on load (authid alone reads back as an invalid/empty CRS)."""
    from pyproj import CRS as PyCRS

    crs = PyCRS.from_user_input(definition)
    authority = crs.to_authority()
    epsg = crs.to_epsg()
    srs = ET.Element("spatialrefsys", {"nativeFormat": "Wkt"})
    ET.SubElement(srs, "wkt").text = crs.to_wkt()
    ET.SubElement(srs, "proj4").text = crs.to_proj4()
    ET.SubElement(srs, "srid").text = str(epsg or 0)
    ET.SubElement(srs, "authid").text = ":".join(authority) if authority else ""
    ET.SubElement(srs, "description").text = crs.name
    ET.SubElement(srs, "geographicflag").text = "true" if crs.is_geographic else "false"
    return srs


def _renderer_element(symbol: tuple[str, dict[str, str]]) -> ET.Element:
    sym_type, props = symbol
    renderer = ET.Element(
        "renderer-v2",
        {"type": "singleSymbol", "forceraster": "0", "symbollevels": "0", "enableorderby": "0"},
    )
    symbols = ET.SubElement(renderer, "symbols")
    sym = ET.SubElement(
        symbols,
        "symbol",
        {"type": sym_type, "name": "0", "alpha": "1", "clip_to_extent": "1", "force_rhr": "0"},
    )
    cls = {"fill": "SimpleFill", "line": "SimpleLine", "marker": "SimpleMarker"}[sym_type]
    layer = ET.SubElement(sym, "layer", {"class": cls, "enabled": "1", "locked": "0", "pass": "0"})
    for k, v in sorted(props.items()):
        ET.SubElement(layer, "prop", {"k": k, "v": v})
    ET.SubElement(renderer, "rotation")
    ET.SubElement(renderer, "sizescale")
    return renderer


def _color_with_rgb(color_rgba: str) -> str:
    """Return the colour encoding written by current QGIS project serializers."""

    try:
        channels = tuple(int(value.strip()) for value in color_rgba.split(","))
    except ValueError as exc:
        raise ValueError(f"invalid QGIS RGBA colour: {color_rgba}") from exc
    if len(channels) != 4 or any(value < 0 or value > 255 for value in channels):
        raise ValueError(f"invalid QGIS RGBA colour: {color_rgba}")
    normalized = ",".join(f"{value / 255:.7f}".rstrip("0").rstrip(".") for value in channels)
    return f"{','.join(str(value) for value in channels)},rgb:{normalized}"


def _empty_property_collection(parent: ET.Element, tag: str) -> None:
    properties = ET.SubElement(parent, tag)
    option = ET.SubElement(properties, "Option", {"type": "Map"})
    ET.SubElement(option, "Option", {"name": "name", "type": "QString", "value": ""})
    ET.SubElement(option, "Option", {"name": "properties"})
    ET.SubElement(
        option,
        "Option",
        {"name": "type", "type": "QString", "value": "collection"},
    )


def _point_3d_renderer_element(layer_id: str, style: Point3DStyle) -> ET.Element:
    """Create the vector renderer QGIS needs to draw a PointZ layer in a 3D scene."""

    renderer = ET.Element(
        "renderer-3d",
        {"layer": layer_id, "type": "rulebased" if style.color_rules else "vector"},
    )
    ET.SubElement(
        renderer,
        "vector-layer-3d-tiling",
        {
            "max-chunk-features": "1000",
            "show-bounding-boxes": "0",
            "zoom-levels-count": "3",
        },
    )
    if style.color_rules:
        rules = ET.SubElement(
            renderer,
            "rules",
            {"key": _qgis_3d_rule_key(layer_id, "root")},
        )
        for index, rule in enumerate(style.color_rules):
            rule_element = ET.SubElement(
                rules,
                "rule",
                {
                    "description": rule.description,
                    "filter": rule.filter_expression,
                    "key": _qgis_3d_rule_key(layer_id, str(index), rule.description),
                },
            )
            rule_element.append(
                _point_3d_symbol_element(
                    style,
                    ambient_color=rule.color,
                    diffuse_color=rule.color,
                )
            )
    else:
        renderer.append(
            _point_3d_symbol_element(
                style,
                ambient_color=style.ambient_color,
                diffuse_color=style.diffuse_color,
            )
        )
    return renderer


def _qgis_3d_rule_key(*parts: str) -> str:
    value = uuid.uuid5(uuid.NAMESPACE_URL, "mining-pipeline:qgis-3d:" + ":".join(parts))
    return f"{{{value}}}"


def _line_3d_renderer_element(layer_id: str, style: Line3DStyle) -> ET.Element:
    renderer = ET.Element("renderer-3d", {"layer": layer_id, "type": "vector"})
    ET.SubElement(
        renderer,
        "vector-layer-3d-tiling",
        {"max-chunk-features": "1000", "show-bounding-boxes": "0", "zoom-levels-count": "3"},
    )
    # Simple lines use an unlit pixel-width material. Phong does not support that
    # native rendering technique, and QGIS otherwise replaces it with a default colour.
    symbol = ET.SubElement(renderer, "symbol", {"material_type": "simpleline", "type": "line"})
    ET.SubElement(
        symbol,
        "data",
        {
            "alt-binding": "vertex",
            "alt-clamping": "absolute",
            "extrusion-height": "0",
            "height": "0",
            "offset": "0",
            "simple-lines": "1",
            "width": f"{style.width_px:g}",
        },
    )
    material = ET.SubElement(
        symbol,
        "material",
        {
            "ambient": _color_with_rgb(style.color),
        },
    )
    _empty_property_collection(material, "data-defined-properties")
    return renderer


def _polygon_3d_renderer_element(layer_id: str, style: Polygon3DStyle) -> ET.Element:
    """Create the vector renderer QGIS needs to draw a MultiPolygon Z layer in a 3D scene.

    The element mirrors what QGIS 4.0 itself serialises for a polygon symbol; the attributes
    QGIS 3 spelled differently (``height`` for the vertical offset, an integer facade) are
    written alongside so either generation reads the same surface.
    """

    renderer = ET.Element("renderer-3d", {"layer": layer_id, "type": "vector"})
    ET.SubElement(
        renderer,
        "vector-layer-3d-tiling",
        {
            "max-chunk-features": "1000",
            "show-bounding-boxes": "0",
            "zoom-levels-count": "3",
        },
    )
    symbol = ET.SubElement(renderer, "symbol", {"material_type": "phong", "type": "polygon"})
    # Opposite-winding copies give each side its own outward normal. Cull the back-facing
    # copy so a transparent source face contributes once instead of blending twice.
    ET.SubElement(
        symbol,
        "data",
        {
            "add-back-faces": "1",
            "alt-binding": "vertex",
            "alt-clamping": "absolute",
            "culling-mode": "back",
            "extrusion-height": "0",
            "height": "0",
            "invert-normals": "0",
            "offset": "0",
            "rendered-facade": "3",
        },
    )
    material = ET.SubElement(
        symbol,
        "material",
        {
            "ambient": _color_with_rgb(style.ambient_color),
            "diffuse": _color_with_rgb(style.diffuse_color),
            "ka": "1",
            "kd": "1",
            "ks": "1",
            "opacity": f"{style.opacity:g}",
            "shininess": f"{style.shininess:g}",
            "specular": _color_with_rgb("255,255,255,255"),
        },
    )
    _empty_property_collection(material, "data-defined-properties")
    _empty_property_collection(symbol, "data-defined-properties")
    ET.SubElement(
        symbol,
        "edges",
        {"color": _color_with_rgb("0,0,0,255"), "enabled": "0", "width": "1"},
    )
    return renderer


def _point_3d_symbol_element(
    style: Point3DStyle,
    *,
    ambient_color: str,
    diffuse_color: str,
) -> ET.Element:
    symbol = ET.Element(
        "symbol",
        {"material_type": "phong", "shape": style.shape, "type": "point"},
    )
    ET.SubElement(symbol, "data", {"alt-clamping": "absolute"})
    material = ET.SubElement(
        symbol,
        "material",
        {
            "ambient": _color_with_rgb(ambient_color),
            "diffuse": _color_with_rgb(diffuse_color),
            "ka": "1",
            "kd": "1",
            "ks": "1",
            "opacity": "1",
            "shininess": "0",
            "specular": _color_with_rgb("255,255,255,255"),
        },
    )
    _empty_property_collection(material, "data-defined-properties")
    shape_properties = ET.SubElement(symbol, "shape-properties")
    shape_options = ET.SubElement(shape_properties, "Option", {"type": "Map"})
    ET.SubElement(
        shape_options,
        "Option",
        {"name": "model", "type": "QString", "value": ""},
    )
    # QGIS defaults to a cube side of 10 or a sphere radius of 10. Normalize the
    # primitive to unit full dimensions so the transform alone sets the declared metres.
    ET.SubElement(
        shape_options,
        "Option",
        {
            "name": "size" if style.shape == "cube" else "radius",
            "type": "double",
            "value": "1" if style.shape == "cube" else "0.5",
        },
    )
    ET.SubElement(
        symbol,
        "transform",
        {
            "matrix": (
                f"{style.size_x_m:g} 0 0 0 "
                f"0 {style.size_y_m:g} 0 0 "
                f"0 0 {style.size_z_m:g} 0 0 0 0 1"
            )
        },
    )

    marker = ET.SubElement(
        symbol,
        "symbol",
        {
            "alpha": "1",
            "clip_to_extent": "1",
            "force_rhr": "0",
            "frame_rate": "10",
            "is_animated": "0",
            "name": "symbol",
            "type": "marker",
        },
    )
    _empty_property_collection(marker, "data_defined_properties")
    marker_layer = ET.SubElement(
        marker,
        "layer",
        {"class": "SimpleMarker", "enabled": "1", "locked": "0", "pass": "0"},
    )
    marker_options = ET.SubElement(marker_layer, "Option", {"type": "Map"})
    marker_properties = {
        "angle": "0",
        "cap_style": "square",
        "color": _color_with_rgb(diffuse_color),
        "horizontal_anchor_point": "1",
        "joinstyle": "bevel",
        "name": "circle",
        "offset": "0,0",
        "offset_map_unit_scale": "3x:0,0,0,0,0,0",
        "offset_unit": "MM",
        "outline_color": _color_with_rgb("35,35,35,255"),
        "outline_style": "solid",
        "outline_width": "0",
        "outline_width_map_unit_scale": "3x:0,0,0,0,0,0",
        "outline_width_unit": "MM",
        "scale_method": "diameter",
        "size": "2",
        "size_map_unit_scale": "3x:0,0,0,0,0,0",
        "size_unit": "MM",
        "vertical_anchor_point": "1",
    }
    for name, value in marker_properties.items():
        ET.SubElement(
            marker_options,
            "Option",
            {"name": name, "type": "QString", "value": value},
        )
    _empty_property_collection(marker_layer, "data_defined_properties")
    return symbol


def _min_max_origin() -> ET.Element:
    element = ET.Element("minMaxOrigin")
    ET.SubElement(element, "limits").text = "MinMax"
    ET.SubElement(element, "extent").text = "WholeRaster"
    ET.SubElement(element, "statAccuracy").text = "Estimated"
    ET.SubElement(element, "cumulativeCutLower").text = "0.02"
    ET.SubElement(element, "cumulativeCutUpper").text = "0.98"
    ET.SubElement(element, "stdDevFactor").text = "2"
    return element


def _contrast_enhancement(tag: str, minimum: float, maximum: float) -> ET.Element:
    element = ET.Element(tag)
    ET.SubElement(element, "minValue").text = f"{minimum:.6f}"
    ET.SubElement(element, "maxValue").text = f"{maximum:.6f}"
    ET.SubElement(element, "algorithm").text = "StretchToMinimumMaximum"
    return element


def _qgis_rgba(colour: str) -> str:
    red, green, blue = (round(channel * 255) for channel in color_ramps.hex_to_rgb(colour))
    return f"{red},{green},{blue},255"


def _gradient_colorramp_element(stops: tuple[tuple[float, str], ...]) -> ET.Element:
    """The shader's source gradient, which QGIS needs before it will draw a continuous legend.

    Stops use the legacy ``r,g,b,a`` colour form: it carries no colon, so the ``:``-separated
    stop list parses in every QGIS from 3.x on.
    """

    element = ET.Element("colorramp", {"type": "gradient", "name": "[source]"})
    options = ET.SubElement(element, "Option", {"type": "Map"})

    def option(name: str, value: str) -> None:
        ET.SubElement(options, "Option", {"type": "QString", "name": name, "value": value})

    option("color1", _qgis_rgba(stops[0][1]))
    option("color2", _qgis_rgba(stops[-1][1]))
    option("direction", "ccw")
    option("discrete", "0")
    option("rampType", "gradient")
    option("spec", "rgb")
    option(
        "stops",
        ":".join(f"{position:g};{_qgis_rgba(colour)}" for position, colour in stops[1:-1]),
    )
    return element


def _ramp_legend_settings_element() -> ET.Element:
    element = ET.Element(
        "rampLegendSettings",
        {
            "direction": "0",
            "maximumLabel": "",
            "minimumLabel": "",
            "orientation": "2",
            "prefix": "",
            "suffix": "",
            "useContinuousLegend": "1",
        },
    )
    numeric = ET.SubElement(element, "numericFormat", {"id": "basic"})
    options = ET.SubElement(numeric, "Option", {"type": "Map"})
    ET.SubElement(options, "Option", {"type": "int", "name": "decimals", "value": "0"})
    ET.SubElement(options, "Option", {"type": "int", "name": "rounding_type", "value": "0"})
    ET.SubElement(options, "Option", {"type": "bool", "name": "show_plus", "value": "false"})
    ET.SubElement(
        options, "Option", {"type": "bool", "name": "show_thousand_separator", "value": "false"}
    )
    ET.SubElement(
        options, "Option", {"type": "bool", "name": "show_trailing_zeros", "value": "false"}
    )
    return element


def _raster_pipe_element(style: RasterStyle) -> ET.Element:
    """The ``<pipe>`` QGIS expects on a raster layer, carrying an explicit stretch."""

    pipe = ET.Element("pipe")
    if style.kind == "paletted":
        renderer = ET.SubElement(
            pipe,
            "rasterrenderer",
            {
                "type": "paletted",
                "band": str(style.band),
                "opacity": f"{style.opacity:g}",
                "alphaBand": "-1",
                "nodataColor": "",
            },
        )
        palette = ET.SubElement(renderer, "colorPalette")
        for code, label, colour in style.categories:
            ET.SubElement(
                palette,
                "paletteEntry",
                {"value": str(code), "label": label, "color": colour, "alpha": "255"},
            )
    elif style.kind == "gray":
        renderer = ET.SubElement(
            pipe,
            "rasterrenderer",
            {
                "alphaBand": "-1",
                "gradient": "BlackToWhite",
                "grayBand": str(style.band),
                "nodataColor": "",
                "opacity": f"{style.opacity:g}",
                "type": "singlebandgray",
            },
        )
        renderer.append(_min_max_origin())
        renderer.append(_contrast_enhancement("contrastEnhancement", style.minimum, style.maximum))
    elif style.kind == "pseudocolor":
        renderer = ET.SubElement(
            pipe,
            "rasterrenderer",
            {
                "alphaBand": "-1",
                "band": str(style.band),
                "classificationMax": f"{style.maximum:.6f}",
                "classificationMin": f"{style.minimum:.6f}",
                "nodataColor": "",
                "opacity": f"{style.opacity:g}",
                "type": "singlebandpseudocolor",
            },
        )
        renderer.append(_min_max_origin())
        shader = ET.SubElement(renderer, "rastershader")
        ramp = ET.SubElement(
            shader,
            "colorrampshader",
            {
                "classificationMode": "1",
                "clip": "0",
                "colorRampType": "INTERPOLATED",
                "labelPrecision": "2",
                "maximumValue": f"{style.maximum:.6f}",
                "minimumValue": f"{style.minimum:.6f}",
            },
        )
        log_scale = style.color_scale is not None and style.color_scale.normalization == "log"
        if style.color_scale is not None:
            renderer.set(
                "scientificColorScale",
                json.dumps(style.color_scale.as_dict(), separators=(",", ":")),
            )
        if log_scale:
            transparent = ET.SubElement(renderer, "rasterTransparency")
            excluded = ET.SubElement(transparent, "singleValuePixelList")
            ET.SubElement(
                excluded, "pixelListEntry", {"min": "-inf", "max": "0", "percentTransparent": "100"}
            )
        elif style.color_scale is not None and style.color_scale.quantity.casefold() in {
            "aspect",
            "aspect_angle",
        }:
            transparent = ET.SubElement(renderer, "rasterTransparency")
            excluded = ET.SubElement(transparent, "singleValuePixelList")
            ET.SubElement(
                excluded, "pixelListEntry", {"min": "-1", "max": "-1", "percentTransparent": "100"}
            )
        if style.continuous_legend:
            legend_stops = (
                tuple(
                    (
                        (
                            10
                            ** (
                                math.log10(style.minimum)
                                + position * (math.log10(style.maximum) - math.log10(style.minimum))
                            )
                            - style.minimum
                        )
                        / (style.maximum - style.minimum),
                        colour,
                    )
                    for position, colour in style.ramp
                )
                if log_scale
                else style.ramp
            )
            ramp.append(_gradient_colorramp_element(legend_stops))
        span = style.maximum - style.minimum
        for position, colour in style.ramp:
            value = (
                10
                ** (
                    math.log10(style.minimum)
                    + position * (math.log10(style.maximum) - math.log10(style.minimum))
                )
                if log_scale
                else style.minimum + position * span
            )
            ET.SubElement(
                ramp,
                "item",
                {
                    "alpha": "255",
                    "color": colour,
                    "label": f"{value:g}"
                    + (f" {style.color_scale.unit}" if style.color_scale else ""),
                    "value": f"{value:.12g}",
                },
            )
        if style.continuous_legend:
            ramp.append(_ramp_legend_settings_element())
    else:
        renderer = ET.SubElement(
            pipe,
            "rasterrenderer",
            {
                "alphaBand": "-1",
                "blueBand": str(style.blue_band),
                "greenBand": str(style.green_band),
                "nodataColor": "",
                "opacity": f"{style.opacity:g}",
                "redBand": str(style.red_band),
                "type": "multibandcolor",
            },
        )
        renderer.append(_min_max_origin())
        limits = style.band_limits or ((style.minimum, style.maximum),) * 3
        for tag, (low, high) in zip(("red", "green", "blue"), limits, strict=True):
            renderer.append(_contrast_enhancement(f"{tag}ContrastEnhancement", low, high))
    ET.SubElement(pipe, "brightnesscontrast", {"brightness": "0", "contrast": "0", "gamma": "1"})
    ET.SubElement(
        pipe,
        "huesaturation",
        {
            "colorizeBlue": "128",
            "colorizeGreen": "128",
            "colorizeOn": "0",
            "colorizeRed": "255",
            "colorizeStrength": "100",
            "grayscaleMode": "0",
            "invertColors": "0",
            "saturation": "0",
        },
    )
    resampler = {"maxOversampling": "2"}
    if style.resampling == "bilinear":
        resampler.update(zoomedInResampler="bilinear", zoomedOutResampler="bilinear")
    ET.SubElement(pipe, "rasterresampler", resampler)
    ET.SubElement(pipe, "resamplingStage").text = "resamplingFilter"
    return pipe


def write_layered_qgz(
    path: Path,
    *,
    epsg: int,
    title: str,
    layers: list[QgzLayer],
    initial_extent: QgzExtent | None = None,
    terrain_layer_name: str | None = None,
    terrain_exaggeration: float = 2.0,
    terrain_view_name: str = "Drone terrain 3D",
    terrain_offset_m: float = 0.0,
    qgis_version: str = "3.34.0",
    terrain_view_center_z_m: float = 0.0,
) -> Path:
    """Write a .qgz whose project contains ``layers`` top-to-bottom in tree order.

    When ``terrain_layer_name`` identifies a raster layer, the project also contains a named
    3D view (``terrain_view_name``) whose terrain generator uses that layer.  The ordinary 2D
    project remains complete for QGIS builds that ignore the 3D-view metadata.
    ``terrain_offset_m`` lifts the terrain by a constant, for a DEM whose datum sits below the
    survey's GNSS heights; ``terrain_exaggeration`` must stay 1 when vector Z layers (bodies,
    voxels) share the scene, because QGIS exaggerates terrain only.
    ``terrain_view_center_z_m`` frames the display at an explicit elevation instead of zero;
    it changes only the camera pose and does not shift geometry or establish a vertical datum.
    """
    if not math.isfinite(terrain_offset_m):
        raise ValueError("QGIS 3D terrain offset must be finite")
    if not math.isfinite(terrain_view_center_z_m):
        raise ValueError("QGIS 3D camera display elevation must be finite")
    from pyproj import CRS, Transformer

    target_crs = CRS.from_epsg(epsg)
    if initial_extent is not None and initial_extent.crs_wkt:
        source_crs = CRS.from_wkt(initial_extent.crs_wkt)
        if not source_crs.equals(target_crs):
            bounds = Transformer.from_crs(source_crs, target_crs, always_xy=True).transform_bounds(
                initial_extent.xmin,
                initial_extent.ymin,
                initial_extent.xmax,
                initial_extent.ymax,
                densify_pts=21,
                errcheck=True,
            )
            initial_extent = QgzExtent(*bounds, crs_wkt=target_crs.to_wkt())
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    qgis = ET.Element("qgis", {"version": qgis_version, "projectname": title})
    ET.SubElement(qgis, "homePath", {"path": ""})
    ET.SubElement(qgis, "title").text = title
    project_crs = ET.SubElement(qgis, "projectCrs")
    project_crs.append(_srs_element(epsg))
    # QGIS only honours the <projectCrs> node when the legacy ProjectionsEnabled
    # property is set - without it the project opens with an unknown CRS.
    properties = ET.SubElement(qgis, "properties")
    spatial = ET.SubElement(properties, "SpatialRefSys")
    ET.SubElement(spatial, "ProjectionsEnabled", {"type": "int"}).text = "1"
    if initial_extent is not None:
        # Native project view settings do not inherit the legacy canvas extent. Save the
        # same local bounds in both places so API consumers keep the intended view even
        # when the project also contains distant regional layers.
        view_settings = ET.SubElement(
            qgis, "ProjectViewSettings", {"UseProjectScales": "0", "rotation": "0"}
        )
        ET.SubElement(view_settings, "Scales")
        default_view = ET.SubElement(
            view_settings,
            "DefaultViewExtent",
            {
                "xmin": str(initial_extent.xmin),
                "ymin": str(initial_extent.ymin),
                "xmax": str(initial_extent.xmax),
                "ymax": str(initial_extent.ymax),
            },
        )
        default_view.append(_srs_element(epsg))
        map_canvas = ET.SubElement(
            qgis,
            "mapcanvas",
            {"name": "theMapCanvas", "annotationsVisible": "1"},
        )
        canvas_units = {
            "metre": "meters",
            "kilometre": "km",
            "foot": "feet",
            "us survey foot": "feet",
            "degree": "degrees",
            "yard": "yd",
            "mile": "mi",
            "nautical mile": "nautical miles",
            "centimetre": "cm",
            "millimetre": "mm",
            "inch": "in",
        }
        ET.SubElement(map_canvas, "units").text = canvas_units.get(
            target_crs.axis_info[0].unit_name.casefold(), "<unknown>"
        )
        extent = ET.SubElement(map_canvas, "extent")
        ET.SubElement(extent, "xmin").text = str(initial_extent.xmin)
        ET.SubElement(extent, "ymin").text = str(initial_extent.ymin)
        ET.SubElement(extent, "xmax").text = str(initial_extent.xmax)
        ET.SubElement(extent, "ymax").text = str(initial_extent.ymax)
        ET.SubElement(map_canvas, "rotation").text = "0"
        destination = ET.SubElement(map_canvas, "destinationsrs")
        destination.append(_srs_element(epsg))

    tree_group = ET.SubElement(qgis, "layer-tree-group")
    project_layers = ET.SubElement(qgis, "projectlayers")
    layer_order = ET.SubElement(qgis, "layerorder")
    groups: dict[str, ET.Element] = {}
    terrain_layer_id: str | None = None
    terrain_layer_source: str = ""
    scene_layer_ids: list[str] = []
    identifiers: set[str] = set()

    for lyr in layers:
        geometry_attr = GEOMETRY_ATTR[lyr.geometry]
        lid = _layer_id(lyr.name)
        occurrence = 1
        while lid in identifiers:
            occurrence += 1
            lid = _layer_id(f"{lyr.name}_{occurrence}")
        identifiers.add(lid)
        layer_source = lyr.source
        if lyr.subset_string is not None and lyr.provider not in RASTER_PROVIDERS:
            layer_source = f"{layer_source}|subset={lyr.subset_string}"
        if lyr.name == terrain_layer_name:
            if lyr.provider != "gdal":
                raise ValueError("QGIS 3D terrain layer must be a GDAL raster")
            if lyr.crs_unknown:
                raise ValueError("QGIS 3D terrain layer requires a declared CRS")
            terrain_layer_id = lid
            terrain_layer_source = lyr.source
        scene_visible = lyr.visible if lyr.visible_in_3d is None else lyr.visible_in_3d
        if (
            scene_visible
            and not lyr.crs_unknown
            and (
                lyr.provider == "gdal"
                or lyr.point_3d_style is not None
                or lyr.polygon_3d_style is not None
                or lyr.line_3d_style is not None
            )
        ):
            # A registered 3D renderer alone does not put a layer in a saved view. Compose only
            # explicitly selected rasters and 3D vectors, and keep undeclared coordinates out of
            # the spatial scene even when their native layer remains available for inspection.
            scene_layer_ids.append(lid)
        layer_group = groups.get(lyr.group)
        if layer_group is None:
            layer_group = ET.SubElement(
                tree_group,
                "layer-tree-group",
                {"name": lyr.group, "checked": "Qt::Checked", "expanded": "1"},
            )
            groups[lyr.group] = layer_group
        ET.SubElement(
            layer_group,
            "layer-tree-layer",
            {
                "name": lyr.name,
                "id": lid,
                "source": layer_source,
                "providerKey": lyr.provider,
                "checked": "Qt::Checked" if lyr.visible else "Qt::Unchecked",
                "expanded": "1",
            },
        )
        attributes = {
            "type": "raster" if lyr.provider in RASTER_PROVIDERS else "vector",
            "autoRefreshEnabled": "0",
            "styleCategories": "AllStyleCategories",
        }
        if lyr.hide_when_closer_than is not None or lyr.hide_when_further_than is not None:
            attributes["hasScaleBasedVisibilityFlag"] = "1"
            # QGIS reads maxScale as the zoomed-in bound and minScale as the zoomed-out bound.
            # Zero and a very large number are its own "no limit" sentinels.
            attributes["maxScale"] = str(lyr.hide_when_closer_than or 0)
            attributes["minScale"] = str(lyr.hide_when_further_than or 100000000)
        if lyr.provider not in RASTER_PROVIDERS:
            attributes["geometry"] = geometry_attr
            attributes["layerType"] = "Vector"
            attributes["readOnly"] = "1" if lyr.read_only else "0"
            if lyr.point_3d_style is not None:
                attributes["wkbType"] = "PointZ"
            elif lyr.polygon_3d_style is not None:
                attributes["wkbType"] = "MultiPolygonZ"
            elif lyr.line_3d_style is not None:
                attributes["wkbType"] = lyr.geometry.removesuffix("Z") + "Z"
        maplayer = ET.SubElement(project_layers, "maplayer", attributes)
        ET.SubElement(maplayer, "id").text = lid
        ET.SubElement(maplayer, "datasource").text = layer_source
        ET.SubElement(maplayer, "layername").text = lyr.name
        if lyr.label_field is not None:
            maplayer.set("labelsEnabled", "1")
            labeling = ET.SubElement(maplayer, "labeling", {"type": "simple"})
            label_settings = ET.SubElement(labeling, "settings")
            text_style = ET.SubElement(
                label_settings,
                "text-style",
                {
                    "fieldName": lyr.label_field,
                    "isExpression": "0",
                    "fontFamily": "Arial",
                    "fontSize": "10",
                    "fontWeight": "75",
                    "textColor": "25,25,25,255",
                },
            )
            ET.SubElement(
                text_style,
                "text-buffer",
                {"bufferDraw": "1", "bufferSize": "1", "bufferColor": "255,255,255,255"},
            )
            ET.SubElement(label_settings, "placement", {"placement": "0", "dist": "2"})
        if lyr.map_tip is not None:
            if lyr.provider in RASTER_PROVIDERS:
                raise ValueError("a map tip belongs to a vector layer")
            ET.SubElement(maplayer, "mapTip", {"enabled": "1"}).text = lyr.map_tip
        if lyr.subset_string is not None:
            ET.SubElement(maplayer, "subsetString").text = lyr.subset_string
        ET.SubElement(maplayer, "readOnly").text = "1" if lyr.read_only else "0"
        srs = ET.SubElement(maplayer, "srs")
        if lyr.crs_unknown:
            srs.append(ET.Element("spatialrefsys", {"nativeFormat": "Wkt"}))
        else:
            srs.append(_srs_element(lyr.epsg or lyr.crs_wkt or epsg))
        ET.SubElement(maplayer, "provider", {"encoding": "UTF-8"}).text = lyr.provider
        if lyr.point_3d_style is not None:
            if lyr.provider in RASTER_PROVIDERS or geometry_attr != "Point":
                raise ValueError("a QGIS 3D point style belongs to a vector point layer")
            maplayer.append(_point_3d_renderer_element(lid, lyr.point_3d_style))
        if lyr.polygon_3d_style is not None:
            if lyr.provider in RASTER_PROVIDERS or geometry_attr != "Polygon":
                raise ValueError("a QGIS 3D polygon style belongs to a vector polygon layer")
            maplayer.append(_polygon_3d_renderer_element(lid, lyr.polygon_3d_style))
        if lyr.line_3d_style is not None:
            if lyr.provider in RASTER_PROVIDERS or geometry_attr != "Line":
                raise ValueError("a QGIS 3D line style belongs to a vector line layer")
            maplayer.append(_line_3d_renderer_element(lid, lyr.line_3d_style))
        if lyr.renderer_qml is not None:
            if lyr.symbol is not None or geometry_attr in {"No geometry", "Raster"}:
                raise ValueError("vector QML requires a vector layer without a single symbol")
            document = ET.fromstring(lyr.renderer_qml)
            renderer = document.find("renderer-v2")
            if renderer is None:
                raise ValueError("vector QML has no renderer")
            maplayer.append(renderer)
        elif lyr.symbol is not None and geometry_attr not in {"No geometry", "Raster"}:
            # A symbol whose class does not match the geometry renders nothing: QGIS loads the
            # layer, counts its features and draws empty space, which is indistinguishable from
            # data that failed to load. Refuse it here rather than ship an invisible layer.
            wanted = _SYMBOL_FOR_GEOMETRY[geometry_attr]
            if lyr.symbol[0] != wanted:
                raise ValueError(
                    f"layer {lyr.name!r} is {geometry_attr} geometry and needs a {wanted!r} "
                    f"symbol, not {lyr.symbol[0]!r}; a mismatched symbol draws nothing"
                )
            maplayer.append(_renderer_element(lyr.symbol))
        if lyr.raster_style is not None:
            if lyr.provider != "gdal":
                raise ValueError("a raster style belongs to a GDAL raster layer")
            maplayer.append(_raster_pipe_element(lyr.raster_style))
        ET.SubElement(layer_order, "layer", {"id": lid})

    if terrain_layer_name is not None:
        if terrain_layer_id is None:
            raise ValueError("QGIS 3D terrain layer is not present in the project")
        # The project's elevation model, which drives the profile tool and any 3D view created
        # later. A restored 3D view does *not* take its terrain from here - it keeps whatever its
        # own scene element holds - so the scene below must name the DEM as well.
        elevation = ET.SubElement(qgis, "ElevationProperties", {"FilterInvertSlider": "0"})
        provider = ET.SubElement(elevation, "terrainProvider", {"type": "raster"})
        ET.SubElement(
            provider,
            "TerrainProvider",
            {
                "layer": terrain_layer_id,
                "layerName": terrain_layer_name,
                "layerProvider": "gdal",
                "layerSource": terrain_layer_source,
                "offset": f"{terrain_offset_m:g}",
                # True metres. The 3D view exaggerates for legibility below; the project's
                # elevation model must stay honest so the profile tool reports real heights.
                "scale": "1",
            },
        )

        centre_x = centre_y = 0.0
        span = 1.0
        if initial_extent is not None:
            centre_x = (initial_extent.xmin + initial_extent.xmax) / 2.0
            centre_y = (initial_extent.ymin + initial_extent.ymax) / 2.0
            span = max(
                initial_extent.xmax - initial_extent.xmin,
                initial_extent.ymax - initial_extent.ymin,
                1.0,
            )

        views = ET.SubElement(qgis, "mapViewDocks3D")
        view = ET.SubElement(views, "view", {"name": terrain_view_name})
        scene = ET.SubElement(view, "qgis3d")
        # A scene origin keeps rendering maths near zero; UTM eastings and northings are large
        # enough that using them directly costs visible precision.
        ET.SubElement(scene, "origin", {"x": f"{centre_x:.3f}", "y": f"{centre_y:.3f}", "z": "0"})
        if initial_extent is not None:
            ET.SubElement(
                scene,
                "extent",
                {
                    "showIn2dView": "0",
                    "xMin": f"{initial_extent.xmin:.3f}",
                    "xMax": f"{initial_extent.xmax:.3f}",
                    "yMin": f"{initial_extent.ymin:.3f}",
                    "yMax": f"{initial_extent.ymax:.3f}",
                },
            )
        ET.SubElement(
            scene,
            "camera",
            {
                "camera-movement-speed": "5",
                "camera-navigation-mode": "terrain-based-navigation",
                "field-of-view": "45",
                "projection-type": "1",
            },
        )
        crs_element = ET.SubElement(scene, "crs")
        crs_element.append(_srs_element(epsg))
        # The scene carries its own terrain, and the DEM is named by an attribute here rather than
        # on the generator - the QGIS 3 arrangement, where the generator held the layer, loads as
        # flat ground. A drone survey also spans kilometres while rising tens of metres, so at
        # true scale the relief the survey was flown for is invisible.
        terrain = ET.SubElement(
            scene,
            "terrain",
            {
                "elevation-offset": f"{terrain_offset_m:g}",
                "exaggeration": f"{terrain_exaggeration:g}",
                "layer": terrain_layer_id,
                "map-theme": "",
                "max-ground-error": "1",
                "max-terrain-error": "3",
                "resolution": "16",
                "shading-enabled": "0",
                "show-labels": "0",
                "skirt-height": "10",
                "terrain-rendering-enabled": "1",
                "texture-size": "512",
            },
        )
        # QGIS keeps the scene's layer list inside <terrain>, and it holds every layer the view
        # draws - rasters and 3D vectors alike - not only the ones draped on the ground.
        scene_layers = ET.SubElement(terrain, "layers")
        for layer_id in scene_layer_ids:
            ET.SubElement(scene_layers, "layer", {"id": layer_id})
        ET.SubElement(terrain, "generator", {"type": "dem"})
        # Without a saved pose QGIS opens the scene looking straight down, which is the one view a
        # 3D panel adds nothing over the 2D canvas. Orbit the scene origin, raised and tilted, so
        # relief is legible the moment the view opens. The camera target is origin-relative;
        # QGIS 4 retains map Z as world Z, and the scene origin's elevation remains zero.
        ET.SubElement(
            view,
            "camera-pose",
            {
                "x": "0",
                "y": "0",
                "z": f"{terrain_view_center_z_m:g}",
                "dist": f"{span * 0.9:.3f}",
                "pitch": "60",
                "heading": "0",
            },
        )

    ET.indent(qgis)
    _write_qgz(
        path, {f"{path.stem}.qgs": ET.tostring(qgis, encoding="utf-8", xml_declaration=True)}
    )
    return path


def read_qgz_layers(path: Path) -> list[dict[str, str]]:
    """Parse a .qgz and return its maplayer entries.

    Each entry carries id / name / datasource / geometry / subset, plus the ``group`` the layer
    sits in on the layer tree and whether it is ``checked`` on open. The tree placement is as much
    a deliverable as the layer list once a project carries dozens of layers, so QA can assert it
    without QGIS.
    """
    path = Path(path)
    _, _, root = _read_qgz(path)
    placement: dict[str, tuple[str, str]] = {}
    for group in root.iter("layer-tree-group"):
        name = group.get("name") or ""
        for entry in group.findall("layer-tree-layer"):
            placement[entry.get("id") or ""] = (name, entry.get("checked") or "")
    out: list[dict[str, str]] = []
    for ml in root.iter("maplayer"):
        lid = ml.findtext("id") or ""
        group_name, checked = placement.get(lid, ("", ""))
        out.append(
            {
                "id": lid,
                "name": ml.findtext("layername") or "",
                "datasource": ml.findtext("datasource") or "",
                "geometry": ml.get("geometry") or ("Raster" if ml.get("type") == "raster" else ""),
                "subset": ml.findtext("subsetString") or "",
                "group": group_name,
                "checked": checked,
            }
        )
    return out


def _read_qgz(path):
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ValueError("QGIS project archive contains duplicate members")
            if any(
                PurePosixPath(name).is_absolute()
                or ".." in PurePosixPath(name).parts
                or "\\" in name
                for name in names
            ):
                raise ValueError("QGIS project archive contains an unsafe member path")
            projects = [name for name in names if name.casefold().endswith(".qgs")]
            if len(projects) != 1:
                raise ValueError("QGIS project archive must contain exactly one .qgs project")
            members = {name: archive.read(name) for name in names if not name.endswith("/")}
        return projects[0], members, ET.fromstring(members[projects[0]])
    except (ET.ParseError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError("QGIS project archive is invalid") from exc


def _write_qgz(path, members):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, payload in sorted(members.items()):
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.compress_type = zipfile.ZIP_DEFLATED
            member.external_attr = 0o600 << 16
            archive.writestr(member, payload)
    payload = stream.getvalue()
    atomic_bytes(path, payload)
    return payload


def _rebase_source(value, source, target, *, copied_sources=None, require_mapped_sources=False):
    path_part, separator, layer_part = value.partition("|")
    if not path_part:
        raise ValueError("QGIS project contains an empty datasource")
    resolved = (source.parent / path_part).resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"QGIS datasource is not a regular file: {resolved}")
    mappings = copied_sources or {}
    if require_mapped_sources and resolved not in mappings:
        raise ValueError(f"QGIS datasource has no curated copy: {resolved}")
    destination = mappings.get(resolved, resolved)
    relative = os.path.relpath(destination, target.parent.resolve()).replace("\\", "/")
    return f"{relative}{separator}{layer_part}"


def _remove_layer_references(root, removed):
    # Only QGIS layer-reference fields are retired; scientific text may contain an identical ID.
    attributes = ("id", "layerid", "layerId", "layer", "referencingLayer", "referencedLayer")
    for parent in list(root.iter()):
        for child in list(parent):
            if (
                child.tag == "maplayer"
                and child.findtext("id") in removed
                or any(child.get(key) in removed for key in attributes)
                or child.tag in {"item", "layer"}
                and child.text in removed
            ):
                parent.remove(child)


def copy_qgz_rebased(
    source: Path,
    target: Path,
    *,
    copied_sources: Mapping[Path, Path] | None = None,
    require_mapped_sources: bool = False,
) -> Path:
    """Copy a generated QGIS project while preserving every datasource relationship.

    A curated view may relocate declared deliverables while leaving large internal or editable
    review artifacts in their run directories. Exact mapped sources follow their curated copies;
    all other sources remain linked to their original bytes using a new relative path.
    """

    source = Path(source).resolve(strict=True)
    target = Path(target)
    if source == target.resolve(strict=False):
        raise ValueError("QGIS project copy target must differ from its source")
    target.parent.mkdir(parents=True, exist_ok=True)
    mappings = {
        Path(original).resolve(strict=True): Path(copied).resolve(strict=False)
        for original, copied in (copied_sources or {}).items()
    }
    qgs_name, members, root = _read_qgz(source)
    options = {"copied_sources": mappings, "require_mapped_sources": require_mapped_sources}

    for node in root.iter("layer-tree-layer"):
        value = node.get("source")
        if value:
            node.set("source", _rebase_source(value, source, target, **options))
    for datasource in root.iter("datasource"):
        if datasource.text:
            datasource.text = _rebase_source(datasource.text, source, target, **options)

    ET.indent(root)
    members[qgs_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    _write_qgz(target, members)
    return target


#: GeoPandas geometry names -> the ``layerGeometryType`` QGIS writes in a .qml.
_QML_GEOMETRY = {
    "Point": 0,
    "MultiPoint": 0,
    "LineString": 1,
    "MultiLineString": 1,
    "Polygon": 2,
    "MultiPolygon": 2,
}
#: ...and -> the symbol kind a graduated renderer needs for it.
_QML_SYMBOL = {0: "marker", 1: "line", 2: "fill"}


def value_style(
    gdf,
    column: str,
    *,
    role: str = "magnitude",
    minimum: float | None = None,
    maximum: float | None = None,
    classes: int = 14,
    outline: bool = True,
) -> str:
    """A graduated ``.qml`` colouring ``column`` with the project ramp for ``role``.

    ``minimum``/``maximum`` should be the display stretch this quantity is shown on elsewhere -
    the raster's stretch, typically - so the vector and the raster agree. They default to the
    column's own :func:`color_ramps.stretch_limits` for ``role``, which is right for a layer
    standing on its own and wrong for one drawn over a raster of the same quantity.
    """

    import numpy as np

    from mining_pipeline.products import color_ramps

    if column not in gdf:
        raise KeyError(f"{column!r} is not a column of this layer")
    geometry_names = set(gdf.geom_type.dropna().unique())
    kinds = {_QML_GEOMETRY[name] for name in geometry_names if name in _QML_GEOMETRY}
    if len(kinds) != 1:
        raise ValueError(f"cannot style a layer of mixed geometry: {sorted(geometry_names)}")
    geometry_type = kinds.pop()
    values = np.asarray(gdf[column], dtype=float)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise ValueError(f"{column!r} holds no finite values to colour")
    stretched = color_ramps.stretch_limits(finite, role)
    low = stretched[0] if minimum is None else float(minimum)
    high = stretched[1] if maximum is None else float(maximum)
    if high <= low:
        high = low + (abs(low) or 1.0) * 1e-6
    edges, symbols = graduated_symbols(
        color_ramps.ROLES.get(role, "spectral"),
        low,
        high,
        geometry=_QML_SYMBOL[geometry_type],
        classes=classes,
        outline=outline,
    )
    return graduated_qml(column, edges, symbols, geometry_type=geometry_type)


def write_styled_layer(gdf, path: Path, layer: str, mode: str = "w", *, style: str) -> Path:
    """Publish scientific vector data with its explicit delivery style."""
    from mining_pipeline.core.spatial.vector_io import write_layer

    path = write_layer(gdf, path, layer, mode)
    write_geopackage_styles(path, {layer: style})
    return path
