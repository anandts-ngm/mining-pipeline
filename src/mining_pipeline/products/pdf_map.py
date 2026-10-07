"""Small deterministic PDF maps for sealed phase handoff packages.

The production environment does not require PyQGIS, matplotlib, or ReportLab.  This module writes
simple vector PDF maps directly so required review maps remain available in the base installation.
It renders only geometry already accepted by the caller; it never discovers or interprets evidence.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPoint,
    MultiPolygon,
    Point,
    Polygon,
)
from shapely.geometry.base import BaseGeometry

RGB = tuple[float, float, float]


@dataclass(frozen=True)
class MapLayer:
    """One caller-selected geometry set and its display-only map style."""

    name: str
    geometries: tuple[BaseGeometry, ...]
    stroke: RGB
    fill: RGB | None = None
    line_width: float = 1.0
    dashed: bool = False
    show_in_legend: bool = True


def decision_area_layer(geometries: Iterable[BaseGeometry]) -> MapLayer:
    return MapLayer(
        name="Decision area",
        geometries=tuple(geometries),
        stroke=(0.2, 0.5, 0.2),
        line_width=1.8,
        dashed=True,
    )


@dataclass(frozen=True)
class MapColorRamp:
    """A continuous colour bar for layers whose fill encodes one value.

    ``colours`` are equally spaced stops, interpolated across ``segments`` thin slices so the
    bar reads as a gradient rather than a row of blocks. ``ticks`` label fixed positions such
    as decision thresholds; ``marks`` point at where this map's own values actually fall.
    """

    name: str
    colours: tuple[RGB, ...]
    ticks: tuple[tuple[float, str], ...]
    segments: int = 64
    marks: tuple[tuple[float, str], ...] = ()


@dataclass(frozen=True)
class MapLabel:
    x: float
    y: float
    text: str


@dataclass(frozen=True)
class PdfImage:
    """An 8-bit RGB raster embedded as an image XObject (top row first, 3 bytes per pixel)."""

    width: int
    height: int
    rgb: bytes
    #: Optional 8-bit opacity per pixel (soft mask); ``None`` draws the image fully opaque.
    alpha: bytes | None = None

    def __post_init__(self) -> None:
        if self.width < 1 or self.height < 1:
            raise ValueError("PDF image dimensions must be positive")
        if len(self.rgb) != self.width * self.height * 3:
            raise ValueError("PDF image bytes must be width * height * 3")
        if self.alpha is not None and len(self.alpha) != self.width * self.height:
            raise ValueError("PDF image alpha must be width * height bytes")


@dataclass(frozen=True)
class PdfPage:
    """One page: an ASCII content stream plus the images it references by resource name."""

    content: str
    images: Mapping[str, PdfImage] = field(default_factory=dict)


@dataclass(frozen=True)
class MapFrame:
    """World-to-page geometry of one map panel, shared by every page of an atlas.

    ``open_commands`` paints the panel and starts the clip; drawing then happens in world
    coordinates through ``transform``; ``close_commands`` ends the clip and adds the frame,
    graticule labels, scale bar and north arrow so every page carries the same furniture.
    """

    xmin: float
    ymin: float
    xmax: float
    ymax: float
    map_left: float
    map_bottom: float
    map_width: float
    map_height: float
    scale: float
    draw_left: float
    draw_bottom: float
    grid_interval: float

    def transform(self, x: float, y: float) -> tuple[float, float]:
        return (
            self.draw_left + (x - self.xmin) * self.scale,
            self.draw_bottom + (y - self.ymin) * self.scale,
        )

    def open_commands(self) -> list[str]:
        commands = [
            "1 J 1 j",
            "0.97 0.97 0.97 rg",
            f"{self.map_left:.2f} {self.map_bottom:.2f} {self.map_width:.2f} "
            f"{self.map_height:.2f} re f",
            "q",
            f"{self.map_left:.2f} {self.map_bottom:.2f} {self.map_width:.2f} "
            f"{self.map_height:.2f} re W n",
        ]
        return commands

    def graticule_commands(self) -> list[str]:
        return _grid_commands(
            self.xmin, self.ymin, self.xmax, self.ymax, self.grid_interval, self.transform
        )

    def close_commands(self, *, north_arrow: tuple[float, float] = (785.0, 485.0)) -> list[str]:
        commands = ["Q", "0 0 0 RG", "0 0 0 rg", "0.8 w"]
        commands.append(
            f"{self.map_left:.2f} {self.map_bottom:.2f} {self.map_width:.2f} "
            f"{self.map_height:.2f} re S"
        )
        commands.extend(
            _coordinate_labels(
                self.xmin,
                self.ymin,
                self.xmax,
                self.ymax,
                self.grid_interval,
                self.transform,
                self.map_left,
                self.map_bottom,
                self.map_width,
                self.map_height,
            )
        )
        commands.extend(
            _scale_bar(
                self.map_left + 20,
                self.map_bottom + 18,
                max(self.xmax - self.xmin, self.ymax - self.ymin),
                self.scale,
            )
        )
        commands.extend(_north_arrow(*north_arrow))
        return commands

    def image_commands(
        self, name: str, xmin: float, ymin: float, xmax: float, ymax: float
    ) -> list[str]:
        """Place image ``name`` so it covers the world rectangle given in map units."""

        x, y = self.transform(xmin, ymin)
        width = (xmax - xmin) * self.scale
        height = (ymax - ymin) * self.scale
        return ["q", f"{width:.3f} 0 0 {height:.3f} {x:.3f} {y:.3f} cm", f"/{name} Do", "Q"]

    def geometry_commands(self, geometry: BaseGeometry, *, fill: bool = False) -> list[str]:
        tolerance = max(self.xmax - self.xmin, self.ymax - self.ymin) / 3000
        rendered = geometry.simplify(tolerance, preserve_topology=True)
        return _geometry_commands(rendered, self.transform, fill=fill)


def map_frame(
    bounds: tuple[float, float, float, float],
    *,
    map_left: float = 48.0,
    map_bottom: float = 70.0,
    map_width: float = 590.0,
    map_height: float = 455.0,
    padding_fraction: float = 0.025,
) -> MapFrame:
    """Fit world ``bounds`` into a page panel, preserving aspect ratio."""

    xmin, ymin, xmax, ymax = (float(value) for value in bounds)
    if not all(math.isfinite(value) for value in (xmin, ymin, xmax, ymax)):
        raise ValueError("map bounds must be finite")
    base_span = max(xmax - xmin, ymax - ymin, 1.0)
    padding = base_span * padding_fraction
    xmin, xmax = xmin - padding, xmax + padding
    ymin, ymax = ymin - padding, ymax + padding
    span_x, span_y = xmax - xmin, ymax - ymin
    scale = min(map_width / span_x, map_height / span_y)
    draw_width, draw_height = span_x * scale, span_y * scale
    return MapFrame(
        xmin=xmin,
        ymin=ymin,
        xmax=xmax,
        ymax=ymax,
        map_left=map_left,
        map_bottom=map_bottom,
        map_width=map_width,
        map_height=map_height,
        scale=scale,
        draw_left=map_left + (map_width - draw_width) / 2,
        draw_bottom=map_bottom + (map_height - draw_height) / 2,
        grid_interval=_nice_distance(max(span_x, span_y) / 6),
    )


def circle_commands(x: float, y: float, radius: float, *, fill: bool = False) -> list[str]:
    """A 16-segment circle in page units (PDF has no native circle operator)."""

    points = [
        (
            x + radius * math.cos(2 * math.pi * index / 16),
            y + radius * math.sin(2 * math.pi * index / 16),
        )
        for index in range(16)
    ]
    commands = [f"{points[0][0]:.2f} {points[0][1]:.2f} m"]
    commands.extend(f"{px:.2f} {py:.2f} l" for px, py in points[1:])
    commands.append("h B" if fill else "h S")
    return commands


def write_map_pdf(
    path: Path,
    *,
    title: str,
    subtitle: str,
    crs_label: str,
    run_id: str,
    layers: tuple[MapLayer, ...],
    labels: tuple[MapLabel, ...] = (),
    color_ramps: tuple[MapColorRamp, ...] = (),
    notes: tuple[str, ...] = (),
    footer: str,
    empty_message: str = "No spatial geometry was available for this map.",
    clip_boundary: BaseGeometry | tuple[BaseGeometry, ...] | None = None,
) -> Path:
    """Write one landscape vector map without optional rendering dependencies."""

    _validate_layers(layers)
    _validate_color_ramps(color_ramps)
    boundary = _map_boundary(clip_boundary)
    visible_layers = tuple(
        (layer, _clip_geometries(layer.geometries, boundary)) for layer in layers
    )
    render_layers = tuple(
        item for item in visible_layers if "boundary" not in item[0].name.casefold()
    ) + tuple(item for item in visible_layers if "boundary" in item[0].name.casefold())
    usable = tuple(geometry for _layer, geometries in visible_layers for geometry in geometries)
    if not usable:
        return write_text_pdf(
            path,
            [title, subtitle, empty_message, crs_label, f"Run: {run_id}", *notes, footer],
        )

    page_width, page_height = 842.0, 595.0
    map_left, map_bottom, map_width, map_height = 48.0, 70.0, 590.0, 455.0
    xmin, ymin, xmax, ymax = _combined_bounds((boundary,) if boundary is not None else usable)
    span_x, span_y = xmax - xmin, ymax - ymin
    base_span = max(span_x, span_y, 1.0)
    padding = base_span * 0.025
    if span_x <= 0:
        xmin -= padding
        xmax += padding
    else:
        xmin -= padding
        xmax += padding
    if span_y <= 0:
        ymin -= padding
        ymax += padding
    else:
        ymin -= padding
        ymax += padding
    span_x, span_y = xmax - xmin, ymax - ymin
    scale = min(map_width / span_x, map_height / span_y)
    draw_width, draw_height = span_x * scale, span_y * scale
    draw_left = map_left + (map_width - draw_width) / 2
    draw_bottom = map_bottom + (map_height - draw_height) / 2

    def transform(x: float, y: float) -> tuple[float, float]:
        return draw_left + (x - xmin) * scale, draw_bottom + (y - ymin) * scale

    content = [
        "1 1 1 rg",
        f"0 0 {page_width:.2f} {page_height:.2f} re f",
        "1 J 1 j",
        "0.97 0.97 0.97 rg",
        f"{map_left:.2f} {map_bottom:.2f} {map_width:.2f} {map_height:.2f} re f",
        "q",
        f"{map_left:.2f} {map_bottom:.2f} {map_width:.2f} {map_height:.2f} re W n",
    ]
    grid_interval = _nice_distance(max(span_x, span_y) / 6)
    content.extend(_grid_commands(xmin, ymin, xmax, ymax, grid_interval, transform))
    simplify_tolerance = max(span_x, span_y) / 3000
    for layer, geometries in render_layers:
        if not geometries:
            continue
        content.extend(_style_commands(layer))
        for geometry in geometries:
            rendered = geometry.simplify(simplify_tolerance, preserve_topology=True)
            content.extend(_geometry_commands(rendered, transform, fill=layer.fill is not None))
    content.extend(("0 0 0 RG", "0 0 0 rg"))
    occupied_labels: list[tuple[float, float, float, float]] = []
    for label in labels:
        if not all(math.isfinite(value) for value in (label.x, label.y)):
            continue
        inside_boundary = boundary is None or boundary.covers(Point(label.x, label.y))
        if inside_boundary and xmin <= label.x <= xmax and ymin <= label.y <= ymax:
            x, y = transform(label.x, label.y)
            text_x, text_y, occupied = _label_position(
                x,
                y,
                label.text,
                map_left=map_left,
                map_bottom=map_bottom,
                map_width=map_width,
                map_height=map_height,
                occupied=occupied_labels,
            )
            occupied_labels.append(occupied)
            content.extend(pdf_text_halo(text_x, text_y, label.text, 6))
    content.extend(["Q", "0 0 0 RG", "0 0 0 rg", "0.8 w"])
    content.append(f"{map_left:.2f} {map_bottom:.2f} {map_width:.2f} {map_height:.2f} re S")
    content.extend(
        _coordinate_labels(
            xmin,
            ymin,
            xmax,
            ymax,
            grid_interval,
            transform,
            map_left,
            map_bottom,
            map_width,
            map_height,
        )
    )
    content.extend(_scale_bar(map_left + 20, map_bottom + 18, max(span_x, span_y), scale))
    content.extend(_north_arrow(785, 485))
    content.extend(
        [
            pdf_text(48, 560, title, 18),
            pdf_text(48, 542, subtitle, 9),
            pdf_text(664, 455, "Legend", 12),
        ]
    )
    legend_y = 432.0
    for layer, geometries in visible_layers:
        if not geometries or not layer.show_in_legend:
            continue
        content.extend(_legend_commands(layer, 664, legend_y))
        legend_y -= 22
    for ramp in color_ramps:
        content.extend(_color_ramp_legend_commands(ramp, 664, legend_y))
        legend_y -= 52
    content.extend(("0 0 0 RG", "0 0 0 rg"))
    content.extend(
        [
            pdf_text(664, legend_y - 6, "Coordinate reference", 10),
            pdf_text(664, legend_y - 22, crs_label, 8),
            pdf_text(664, legend_y - 50, "Run identity", 10),
            pdf_text(664, legend_y - 66, run_id, 7),
        ]
    )
    note_y = legend_y - 96
    for note in notes:
        for line in _wrap_text(note, width=31):
            content.append(pdf_text(664, note_y, line, 6))
            note_y -= 9
    content.append(pdf_text(48, 30, footer, 8))
    return write_pdf_stream(
        path,
        "\n".join(content).encode("ascii", errors="replace"),
        page_width=page_width,
        page_height=page_height,
    )


def layers_from_geopackages(packages: Iterable[Path]) -> tuple[MapLayer, ...]:
    """Load non-empty GeoPackage layers into a compact deterministic map palette."""

    import fiona

    from mining_pipeline.core.spatial import vector_io

    colours: tuple[RGB, ...] = (
        (0.00, 0.35, 0.70),
        (0.90, 0.35, 0.00),
        (0.00, 0.55, 0.30),
        (0.75, 0.00, 0.35),
        (0.80, 0.60, 0.00),
        (0.20, 0.55, 0.85),
    )
    layers: list[MapLayer] = []
    used_names: set[str] = set()
    for package in packages:
        package = Path(package)
        for layer_name in fiona.listlayers(package):
            frame = vector_io.read_layer(package, layer_name)
            if not hasattr(frame, "geometry"):
                continue
            geometries = tuple(
                geometry for geometry in frame.geometry if _usable_geometry(geometry)
            )
            if not geometries:
                continue
            name = layer_name.replace("_", " ").title()
            if name in used_names:
                name = f"{package.stem}: {name}"
            used_names.add(name)
            colour = colours[len(layers) % len(colours)]
            polygonal = any(
                isinstance(geometry, (Polygon, MultiPolygon)) for geometry in geometries
            )
            layers.append(
                MapLayer(
                    name=name,
                    geometries=geometries,
                    stroke=colour,
                    fill=None,
                    line_width=1.8 if polygonal else 1.6,
                )
            )
    return tuple(layers)


def write_text_pdf(path: Path, lines: Iterable[str]) -> Path:
    commands = ["BT", "/F1 12 Tf", "72 760 Td"]
    for index, line in enumerate(lines):
        if index:
            commands.append("0 -20 Td")
        commands.append(f"({_escape_text(line)}) Tj")
    commands.append("ET")
    return write_pdf_stream(
        path,
        "\n".join(commands).encode("ascii", errors="replace"),
        page_width=612,
        page_height=792,
    )


def pdf_text(x: float, y: float, text: str, size: float) -> str:
    return f"BT /F1 {size:g} Tf {x:.2f} {y:.2f} Td ({_escape_text(text)}) Tj ET"


def pdf_text_halo(x: float, y: float, text: str, size: float) -> list[str]:
    """Text with a white casing, so a label stays legible over dark or saturated fills."""

    escaped = _escape_text(text)
    return [
        f"1 1 1 RG {size * 0.18:.2f} w 1 J 1 j",
        f"BT /F1 {size:g} Tf 1 Tr {x:.2f} {y:.2f} Td ({escaped}) Tj ET",
        "0 0 0 RG",
        f"BT /F1 {size:g} Tf 0 Tr {x:.2f} {y:.2f} Td ({escaped}) Tj ET",
    ]


def write_pdf_stream(
    path: Path,
    stream: bytes,
    *,
    page_width: float,
    page_height: float,
) -> Path:
    return write_pdf_document(
        path,
        (PdfPage(stream.decode("latin-1")),),
        page_width=page_width,
        page_height=page_height,
    )


def write_pdf_document(
    path: Path,
    pages: Sequence[PdfPage],
    *,
    page_width: float,
    page_height: float,
) -> Path:
    """Write a multi-page PDF whose pages may embed Flate-compressed RGB images.

    Object layout: 1 catalog, 2 page tree, 3 Helvetica, then per page the page object, its
    content stream and its image XObjects. Everything is written deterministically so the file
    hash depends only on the content.
    """

    if not pages:
        raise ValueError("a PDF document needs at least one page")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    objects: list[bytes] = [
        b"",  # 1 catalog - filled once the page ids are known
        b"",  # 2 pages
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    page_ids: list[int] = []
    for page in pages:
        page_id = len(objects) + 1
        content_id = page_id + 1
        image_ids: dict[str, int] = {}
        next_id = content_id + 1
        for name, image in page.images.items():
            image_ids[name] = next_id
            next_id += 2 if image.alpha is not None else 1  # a soft mask follows its image
        xobjects = "".join(f"/{name} {ident} 0 R " for name, ident in image_ids.items())
        resources = f"/Resources << /Font << /F1 3 0 R >> /XObject << {xobjects}>> >>"
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_width:g} {page_height:g}] "
                f"{resources} /Contents {content_id} 0 R >>"
            ).encode("ascii")
        )
        stream = page.content.encode("latin-1", errors="replace")
        objects.append(
            b"<< /Length "
            + str(len(stream)).encode("ascii")
            + b" >>\nstream\n"
            + stream
            + b"\nendstream"
        )
        for name, image in page.images.items():
            data = zlib.compress(image.rgb, 6)
            smask = f" /SMask {image_ids[name] + 1} 0 R" if image.alpha is not None else ""
            objects.append(
                (
                    f"<< /Type /XObject /Subtype /Image /Width {image.width} /Height {image.height} "
                    f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode{smask} "
                    f"/Length {len(data)} >>\nstream\n"
                ).encode("ascii")
                + data
                + b"\nendstream"
            )
            if image.alpha is not None:
                mask = zlib.compress(image.alpha, 6)
                objects.append(
                    (
                        f"<< /Type /XObject /Subtype /Image /Width {image.width} "
                        f"/Height {image.height} /ColorSpace /DeviceGray /BitsPerComponent 8 "
                        f"/Filter /FlateDecode /Length {len(mask)} >>\nstream\n"
                    ).encode("ascii")
                    + mask
                    + b"\nendstream"
                )
        page_ids.append(page_id)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = (
        "<< /Type /Pages /Kids ["
        + " ".join(f"{ident} 0 R" for ident in page_ids)
        + f"] /Count {len(page_ids)} >>"
    ).encode("ascii")
    chunks = [b"%PDF-1.4\n"]
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(sum(len(chunk) for chunk in chunks))
        chunks.extend((f"{index} 0 obj\n".encode("ascii"), obj, b"\nendobj\n"))
    xref_offset = sum(len(chunk) for chunk in chunks)
    chunks.extend(
        (
            f"xref\n0 {len(objects) + 1}\n".encode("ascii"),
            b"0000000000 65535 f \n",
        )
    )
    chunks.extend(f"{offset:010d} 00000 n \n".encode("ascii") for offset in offsets)
    chunks.append(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    path.write_bytes(b"".join(chunks))
    return path


def _validate_layers(layers: tuple[MapLayer, ...]) -> None:
    if len({layer.name for layer in layers}) != len(layers):
        raise ValueError("map layer names must be unique")
    for layer in layers:
        if not layer.name.strip():
            raise ValueError("map layer name must not be empty")
        if layer.line_width <= 0 or not math.isfinite(layer.line_width):
            raise ValueError("map layer line width must be positive")
        for colour in (layer.stroke, layer.fill):
            if colour is not None and (
                len(colour) != 3
                or not all(math.isfinite(value) and 0 <= value <= 1 for value in colour)
            ):
                raise ValueError("map colours must contain three values between zero and one")


def _validate_color_ramps(ramps: tuple[MapColorRamp, ...]) -> None:
    if len({ramp.name for ramp in ramps}) != len(ramps):
        raise ValueError("map colour-ramp names must be unique")
    for ramp in ramps:
        if not ramp.name.strip():
            raise ValueError("map colour-ramp name must not be empty")
        if len(ramp.colours) < 2:
            raise ValueError("map colour ramp needs at least two colours")
        for colour in ramp.colours:
            if len(colour) != 3 or not all(
                math.isfinite(value) and 0 <= value <= 1 for value in colour
            ):
                raise ValueError("map colour-ramp colours must be RGB values between zero and one")
        if not ramp.ticks:
            raise ValueError("map colour ramp needs at least one labelled tick")
        previous = -1.0
        for position, label in ramp.ticks:
            if not math.isfinite(position) or not 0.0 <= position <= 1.0:
                raise ValueError("map colour-ramp tick positions must be between zero and one")
            if position < previous:
                raise ValueError("map colour-ramp ticks must be ordered")
            if not str(label).strip():
                raise ValueError("map colour-ramp tick labels must not be empty")
            previous = position
        if ramp.segments < 2:
            raise ValueError("map colour ramp needs at least two segments")
        for position, label in ramp.marks:
            if not math.isfinite(position) or not 0.0 <= position <= 1.0:
                raise ValueError("map colour-ramp mark positions must be between zero and one")
            if not str(label).strip():
                raise ValueError("map colour-ramp mark labels must not be empty")


def _usable_geometry(geometry: BaseGeometry) -> bool:
    return (
        isinstance(geometry, BaseGeometry)
        and not geometry.is_empty
        and all(math.isfinite(value) for value in geometry.bounds)
    )


def _map_boundary(
    boundary: BaseGeometry | tuple[BaseGeometry, ...] | None,
) -> BaseGeometry | None:
    if boundary is None:
        return None
    from shapely import make_valid
    from shapely.ops import unary_union

    geometries = (boundary,) if isinstance(boundary, BaseGeometry) else boundary
    valid = tuple(make_valid(geometry) for geometry in geometries if _usable_geometry(geometry))
    merged = make_valid(unary_union(valid)) if valid else None
    if merged is None or not _usable_geometry(merged):
        raise ValueError("map clip boundary must contain usable geometry")
    return merged


def _clip_geometries(
    geometries: tuple[BaseGeometry, ...], boundary: BaseGeometry | None
) -> tuple[BaseGeometry, ...]:
    from shapely import make_valid

    visible = []
    for geometry in geometries:
        if not _usable_geometry(geometry):
            continue
        candidate = make_valid(geometry)
        if boundary is not None:
            candidate = make_valid(candidate.intersection(boundary))
        if _usable_geometry(candidate):
            visible.append(candidate)
    return tuple(visible)


def _label_position(
    x: float,
    y: float,
    text: str,
    *,
    map_left: float,
    map_bottom: float,
    map_width: float,
    map_height: float,
    occupied: list[tuple[float, float, float, float]],
) -> tuple[float, float, tuple[float, float, float, float]]:
    width = max(8.0, len(text) * 4.0)
    candidates = (
        (3.0, 3.0),
        (-width - 3.0, 3.0),
        (3.0, -10.0),
        (-width - 3.0, -10.0),
        (-width / 2.0, 11.0),
        (-width / 2.0, -17.0),
    )
    fallback = None
    for offset_x, offset_y in candidates:
        text_x, text_y = x + offset_x, y + offset_y
        bounds = (text_x - 1, text_y - 2, text_x + width + 1, text_y + 7)
        inside = (
            bounds[0] >= map_left
            and bounds[1] >= map_bottom
            and bounds[2] <= map_left + map_width
            and bounds[3] <= map_bottom + map_height
        )
        if not inside:
            continue
        fallback = fallback or (text_x, text_y, bounds)
        if not any(_boxes_overlap(bounds, placed) for placed in occupied):
            return text_x, text_y, bounds
    if fallback is not None:
        return fallback
    text_x = min(max(x + 3, map_left + 1), map_left + map_width - width - 1)
    text_y = min(max(y + 3, map_bottom + 2), map_bottom + map_height - 7)
    return text_x, text_y, (text_x - 1, text_y - 2, text_x + width + 1, text_y + 7)


def _boxes_overlap(left, right) -> bool:
    return not (
        left[2] <= right[0] or left[0] >= right[2] or left[3] <= right[1] or left[1] >= right[3]
    )


def _combined_bounds(geometries: tuple[BaseGeometry, ...]) -> tuple[float, float, float, float]:
    bounds = [geometry.bounds for geometry in geometries]
    return (
        min(value[0] for value in bounds),
        min(value[1] for value in bounds),
        max(value[2] for value in bounds),
        max(value[3] for value in bounds),
    )


def _style_commands(layer: MapLayer) -> list[str]:
    stroke = " ".join(f"{value:g}" for value in layer.stroke)
    commands = [f"{stroke} RG", f"{layer.line_width:g} w"]
    if layer.fill is not None:
        commands.append(" ".join(f"{value:g}" for value in layer.fill) + " rg")
    commands.append("[4 3] 0 d" if layer.dashed else "[] 0 d")
    return commands


def _geometry_commands(
    geometry: BaseGeometry,
    transform,
    *,
    fill: bool,
) -> list[str]:
    if isinstance(geometry, Polygon):
        commands: list[str] = []
        for ring in (geometry.exterior, *geometry.interiors):
            coordinates = list(ring.coords)
            if not coordinates:
                continue
            x, y = transform(float(coordinates[0][0]), float(coordinates[0][1]))
            commands.append(f"{x:.2f} {y:.2f} m")
            for coordinate in coordinates[1:]:
                x, y = transform(float(coordinate[0]), float(coordinate[1]))
                commands.append(f"{x:.2f} {y:.2f} l")
            commands.append("h")
        commands.append("B*" if fill else "S")
        return commands
    if isinstance(geometry, LineString):
        coordinates = list(geometry.coords)
        if not coordinates:
            return []
        x, y = transform(float(coordinates[0][0]), float(coordinates[0][1]))
        commands = [f"{x:.2f} {y:.2f} m"]
        for coordinate in coordinates[1:]:
            x, y = transform(float(coordinate[0]), float(coordinate[1]))
            commands.append(f"{x:.2f} {y:.2f} l")
        commands.append("S")
        return commands
    if isinstance(geometry, Point):
        x, y = transform(float(geometry.x), float(geometry.y))
        return [f"{x - 2:.2f} {y - 2:.2f} 4 4 re B"]
    if isinstance(
        geometry,
        (MultiPolygon, MultiLineString, MultiPoint, GeometryCollection),
    ):
        return [
            command
            for part in geometry.geoms
            for command in _geometry_commands(part, transform, fill=fill)
        ]
    return []


def _nice_distance(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError("map grid distance must be positive")
    exponent = math.floor(math.log10(value))
    fraction = value / (10**exponent)
    nice = 1.0 if fraction < 1.5 else 2.0 if fraction < 3.5 else 5.0 if fraction < 7.5 else 10.0
    return nice * (10**exponent)


def _grid_values(minimum: float, maximum: float, interval: float) -> Iterator[float]:
    current = math.ceil(minimum / interval) * interval
    while current <= maximum:
        yield current
        current += interval


def _grid_commands(xmin, ymin, xmax, ymax, interval, transform) -> list[str]:
    commands = ["0.84 0.84 0.84 RG", "0.35 w"]
    for value in _grid_values(xmin, xmax, interval):
        x1, y1 = transform(value, ymin)
        x2, y2 = transform(value, ymax)
        commands.append(f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")
    for value in _grid_values(ymin, ymax, interval):
        x1, y1 = transform(xmin, value)
        x2, y2 = transform(xmax, value)
        commands.append(f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")
    return commands


def _coordinate_labels(
    xmin,
    ymin,
    xmax,
    ymax,
    interval,
    transform,
    map_left,
    map_bottom,
    map_width,
    map_height,
) -> list[str]:
    commands: list[str] = []
    for value in _grid_values(xmin, xmax, interval):
        x, _ = transform(value, ymin)
        if map_left <= x <= map_left + map_width:
            commands.append(pdf_text(x - 14, map_bottom - 12, f"{value:.0f} E", 6))
    for value in _grid_values(ymin, ymax, interval):
        _, y = transform(xmin, value)
        if map_bottom <= y <= map_bottom + map_height:
            commands.append(pdf_text(map_left + 3, y + 2, f"{value:.0f} N", 6))
    return commands


def _scale_bar(x: float, y: float, map_span: float, scale: float) -> list[str]:
    distance = _nice_distance(map_span / 5)
    width = distance * scale
    segment_width = width / 4
    commands = ["0 0 0 RG", "0.5 w"]
    for index in range(4):
        fill = "0 0 0 rg" if index % 2 == 0 else "1 1 1 rg"
        commands.append(
            f"{fill} {x + index * segment_width:.2f} {y:.2f} {segment_width:.2f} 7 re B"
        )
    commands.extend(
        (
            "0 0 0 rg",
            pdf_text(x, y - 10, "0", 6),
            pdf_text(x + width - 10, y - 10, _format_distance(distance), 6),
        )
    )
    return commands


def _north_arrow(x: float, y: float) -> list[str]:
    return [
        "0 0 0 rg",
        pdf_text(x - 4, y + 34, "N", 12),
        "0 0 0 rg 0 0 0 RG",
        f"{x:.2f} {y + 28:.2f} m {x - 7:.2f} {y:.2f} l {x:.2f} {y + 7:.2f} l "
        f"{x + 7:.2f} {y:.2f} l h f",
    ]


def _legend_commands(layer: MapLayer, x: float, y: float) -> list[str]:
    commands = _style_commands(layer)
    if layer.fill is None:
        commands.append(f"{x:.2f} {y:.2f} m {x + 38:.2f} {y:.2f} l S")
    else:
        commands.append(f"{x:.2f} {y - 5:.2f} 38 10 re B")
    commands.extend(("0 0 0 RG", "0 0 0 rg"))
    commands.append(pdf_text(x + 48, y - 4, layer.name, 8))
    return commands


def _interpolate_colour(colours: tuple[RGB, ...], position: float) -> RGB:
    """Linear interpolation across equally spaced stops, as a raster shader would draw them."""

    position = min(1.0, max(0.0, position))
    scaled = position * (len(colours) - 1)
    index = min(int(scaled), len(colours) - 2)
    weight = scaled - index
    left, right = colours[index], colours[index + 1]
    return (
        left[0] + (right[0] - left[0]) * weight,
        left[1] + (right[1] - left[1]) * weight,
        left[2] + (right[2] - left[2]) * weight,
    )


def _color_ramp_legend_commands(
    ramp: MapColorRamp,
    x: float,
    y: float,
    *,
    width: float = 150.0,
) -> list[str]:
    """Draw a labelled gradient bar without consuming one legend row per value.

    Layout below the title at ``y``: the map's own value marks and their labels, then the bar,
    then the fixed ticks. Mark labels are laid out left to right so two close values (a narrow
    score range) do not print over each other.
    """

    bar_height = 10.0
    bar_top = y - 15.0
    bar_y = bar_top - bar_height
    commands = [pdf_text(x, y, ramp.name, 8)]
    segment_width = width / ramp.segments
    for index in range(ramp.segments):
        colour = _interpolate_colour(ramp.colours, index / (ramp.segments - 1))
        fill = " ".join(f"{value:.4f}" for value in colour)
        commands.append(
            f"{fill} rg {x + index * segment_width:.2f} {bar_y:.2f} "
            f"{segment_width + 0.1:.2f} {bar_height:g} re f"
        )
    commands.extend(
        ("0 0 0 RG", "0.45 w", "[] 0 d", f"{x:.2f} {bar_y:.2f} {width:.2f} {bar_height:g} re S")
    )
    for position, label in ramp.ticks:
        tick_x = x + position * width
        commands.append(f"{tick_x:.2f} {bar_y:.2f} m {tick_x:.2f} {bar_y - 3:.2f} l S")
        label_width = max(3.0, len(label) * 1.5)
        commands.append(pdf_text(tick_x - label_width, bar_y - 11, label, 5))
    commands.append("0 0 0 rg")
    label_end = x - 4.0
    for position, label in sorted(ramp.marks):
        mark_x = x + position * width
        commands.append(
            f"{mark_x:.2f} {bar_top:.2f} m {mark_x - 2.5:.2f} {bar_top + 4:.2f} l "
            f"{mark_x + 2.5:.2f} {bar_top + 4:.2f} l h f"
        )
        text_width = max(6.0, len(label) * 2.6)
        label_x = max(mark_x - text_width / 2, label_end + 3.0)
        label_x = min(label_x, x + width - text_width)
        commands.append(pdf_text(label_x, bar_top + 5.5, label, 5))
        label_end = label_x + text_width
    commands.extend(("0 0 0 RG", "0 0 0 rg"))
    return commands


def _format_distance(distance_metres: float) -> str:
    if distance_metres >= 1000:
        return f"{distance_metres / 1000:g} km"
    return f"{distance_metres:g} m"


def _wrap_text(text: str, *, width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


#: The base font is Latin-1 only. Greek unit-code letters, sub- and superscripts, Cyrillic
#: names and typographic punctuation are written in Latin letters rather than as "?".
_TRANSLITERATION: dict[str, str] = {
    **dict(
        zip(
            "αβγδεζηθικλμνξοπρστυφχψω",
            [
                "a",
                "b",
                "g",
                "d",
                "e",
                "z",
                "h",
                "th",
                "i",
                "k",
                "l",
                "m",
                "n",
                "x",
                "o",
                "p",
                "r",
                "s",
                "t",
                "u",
                "f",
                "ch",
                "ps",
                "w",
            ],
            strict=True,
        )
    ),
    **dict(
        zip(
            "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ",
            [
                "A",
                "B",
                "G",
                "D",
                "E",
                "Z",
                "H",
                "Th",
                "I",
                "K",
                "L",
                "M",
                "N",
                "X",
                "O",
                "P",
                "R",
                "S",
                "T",
                "U",
                "F",
                "Ch",
                "Ps",
                "W",
            ],
            strict=True,
        )
    ),
    **dict(zip("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-", strict=True)),
    **dict(zip("⁰⁴⁵⁶⁷⁸⁹⁺⁻", "0456789+-", strict=True)),
    **dict(
        zip(
            "абвгдеёжзийклмнопрстуфхцчшщъыьэюяөү",
            [
                "a",
                "b",
                "v",
                "g",
                "d",
                "e",
                "yo",
                "zh",
                "z",
                "i",
                "i",
                "k",
                "l",
                "m",
                "n",
                "o",
                "p",
                "r",
                "s",
                "t",
                "u",
                "f",
                "kh",
                "ts",
                "ch",
                "sh",
                "sh",
                "",
                "y",
                "",
                "e",
                "yu",
                "ya",
                "o",
                "u",
            ],
            strict=True,
        )
    ),
    **dict(
        zip(
            "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯӨҮ",
            [
                "A",
                "B",
                "V",
                "G",
                "D",
                "E",
                "Yo",
                "Zh",
                "Z",
                "I",
                "I",
                "K",
                "L",
                "M",
                "N",
                "O",
                "P",
                "R",
                "S",
                "T",
                "U",
                "F",
                "Kh",
                "Ts",
                "Ch",
                "Sh",
                "Sh",
                "",
                "Y",
                "",
                "E",
                "Yu",
                "Ya",
                "O",
                "U",
            ],
            strict=True,
        )
    ),
    "–": "-",
    "—": "-",
    "―": "-",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "…": "...",
    "×": "x",
    "≥": ">=",
    "≤": "<=",
    "≈": "~",
    "→": "->",
    "•": "-",
    "№": "No.",
    "′": "'",
    "″": '"',
}


def latin_text(text) -> str:
    """``text`` with every character the base font lacks written in Latin letters."""

    out = []
    for char in str(text):
        if ord(char) < 256:
            out.append(char)
        else:
            out.append(_TRANSLITERATION.get(char, "?"))
    return "".join(out)


def _escape_text(text: str) -> str:
    return latin_text(text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
