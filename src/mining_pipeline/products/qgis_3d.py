"""The 3-D renderers of a QGIS project: the solid primitives a PointZ layer draws and the faces
a Polygon Z layer draws in QGIS's 3D map view, and the colour encoding QGIS writes.

A PointZ or Polygon Z layer does not draw in a 3D map unless the project carries a 3D renderer
of its own beside the 2-D one. The module builds that XML only; ``qgis_project.write_layered_qgz``
adds it to the layers it writes, and its 2-D fills share the colour encoding
(:func:`color_with_rgb`), which is why it imports nothing from that module.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from xml.etree import ElementTree as ET

__all__ = [
    "Point3DColorRule",
    "Point3DStyle",
    "Polygon3DStyle",
    "color_with_rgb",
    "point_3d_renderer_element",
    "polygon_3d_renderer_element",
]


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
        color_with_rgb(self.color)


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
        color_with_rgb(self.ambient_color)
        color_with_rgb(self.diffuse_color)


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
        color_with_rgb(self.diffuse_color)
        color_with_rgb(self.ambient_color)
        if not math.isfinite(self.opacity) or not 0.0 < self.opacity <= 1.0:
            raise ValueError("QGIS 3D polygon opacity must be above zero and at most one")
        if not math.isfinite(self.shininess) or self.shininess < 0.0:
            raise ValueError("QGIS 3D polygon shininess must be a non-negative finite value")


def color_with_rgb(color_rgba: str) -> str:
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


def point_3d_renderer_element(layer_id: str, style: Point3DStyle) -> ET.Element:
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


def polygon_3d_renderer_element(layer_id: str, style: Polygon3DStyle) -> ET.Element:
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
            "ambient": color_with_rgb(style.ambient_color),
            "diffuse": color_with_rgb(style.diffuse_color),
            "ka": "1",
            "kd": "1",
            "ks": "1",
            "opacity": f"{style.opacity:g}",
            "shininess": f"{style.shininess:g}",
            "specular": color_with_rgb("255,255,255,255"),
        },
    )
    _empty_property_collection(material, "data-defined-properties")
    _empty_property_collection(symbol, "data-defined-properties")
    ET.SubElement(
        symbol,
        "edges",
        {"color": color_with_rgb("0,0,0,255"), "enabled": "0", "width": "1"},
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
            "ambient": color_with_rgb(ambient_color),
            "diffuse": color_with_rgb(diffuse_color),
            "ka": "1",
            "kd": "1",
            "ks": "1",
            "opacity": "1",
            "shininess": "0",
            "specular": color_with_rgb("255,255,255,255"),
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
        "color": color_with_rgb(diffuse_color),
        "horizontal_anchor_point": "1",
        "joinstyle": "bevel",
        "name": "circle",
        "offset": "0,0",
        "offset_map_unit_scale": "3x:0,0,0,0,0,0",
        "offset_unit": "MM",
        "outline_color": color_with_rgb("35,35,35,255"),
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
