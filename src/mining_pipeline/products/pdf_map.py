"""Deterministic PDF pages, map frames and figure bundles for the run report.

The production environment does not require PyQGIS, matplotlib, or ReportLab.  This module writes
PDF content streams directly so the report and its figures remain available in the base
installation. It renders only geometry already accepted by the caller; it never discovers or
interprets evidence.
"""

from __future__ import annotations

import json
import math
import zlib
from collections.abc import Iterator, Mapping, Sequence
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


def write_figure_bundle(
    path: Path, pages: Sequence[PdfPage], *, qualifications: Sequence[str] = ()
) -> tuple[Path, ...]:
    """Persist already rendered figures for the single run report, without writing a PDF."""
    from PIL import Image

    from mining_pipeline.core.datasets.atomic import atomic_bytes

    path = Path(path)
    assets = path.parent / (path.stem + "_assets")
    records, outputs = [], []
    for number, page in enumerate(pages, 1):
        images = {}
        for index, (name, image) in enumerate(page.images.items(), 1):
            destination = assets / f"page-{number:03}-image-{index:03}.png"
            destination.parent.mkdir(parents=True, exist_ok=True)
            pixels = Image.frombytes("RGB", (image.width, image.height), image.rgb)
            if image.alpha is not None:
                pixels.putalpha(Image.frombytes("L", pixels.size, image.alpha))
            pixels.save(destination)
            images[name] = destination.relative_to(path.parent).as_posix()
            outputs.append(destination)
        records.append({"content": page.content, "images": images})
    atomic_bytes(
        path,
        json.dumps(
            {
                "format": "scientific-figures/1",
                "qualifications": list(qualifications),
                "pages": records,
            },
            ensure_ascii=False,
        ).encode("utf8"),
    )
    return path, *outputs


def _figure_bundle(path: Path) -> dict:
    value = json.loads(Path(path).read_text(encoding="utf8"))
    if not isinstance(value, dict) or value.get("format") != "scientific-figures/1":
        raise ValueError("Unsupported scientific figure bundle")
    if not isinstance(value.get("pages"), list) or any(
        not isinstance(page, dict)
        or not isinstance(page.get("content"), str)
        or not isinstance(page.get("images"), dict)
        for page in value["pages"]
    ):
        raise ValueError("Malformed scientific figure pages")
    if not isinstance(value.get("qualifications"), list) or not all(
        isinstance(note, str) for note in value["qualifications"]
    ):
        raise ValueError("Malformed scientific figure qualifications")
    return value


def figure_bundle_dependencies(path: Path) -> tuple[Path, ...]:
    """Exact portable image dependencies, relative to the verified bundle's own directory."""
    path = Path(path)
    outputs = []
    for page in _figure_bundle(path)["pages"]:
        for relative in page["images"].values():
            if not isinstance(relative, str):
                raise ValueError("Scientific figure image path must be a string")
            reference = Path(relative)
            if reference.is_absolute() or ".." in reference.parts:
                raise ValueError("Scientific figures must use portable parent-relative paths")
            resolved = (path.parent / reference).resolve(strict=True)
            if not resolved.is_relative_to(path.parent.resolve()):
                raise ValueError("Scientific figure image escapes its bundle")
            outputs.append(resolved)
    return tuple(dict.fromkeys(outputs))


def read_figure_bundle(path: Path) -> tuple[tuple[PdfPage, ...], tuple[str, ...]]:
    """Load presentation assets; numerical results and scientific qualification remain unchanged."""
    from PIL import Image

    path = Path(path)
    document = _figure_bundle(path)
    figure_bundle_dependencies(path)
    pages = []
    for record in document["pages"]:
        images = {}
        for name, relative in record["images"].items():
            with Image.open(path.parent / relative) as original:
                rgba = original.convert("RGBA")
                alpha = rgba.getchannel("A").tobytes()
                images[name] = PdfImage(
                    rgba.width,
                    rgba.height,
                    rgba.convert("RGB").tobytes(),
                    alpha if alpha != b"\xff" * (rgba.width * rgba.height) else None,
                )
        pages.append(PdfPage(record["content"], images))
    return tuple(pages), tuple(document["qualifications"])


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


def pdf_text(x: float, y: float, text: str, size: float) -> str:
    return f"BT /F1 {size:g} Tf {x:.2f} {y:.2f} Td ({_escape_text(text)}) Tj ET"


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


def _format_distance(distance_metres: float) -> str:
    if distance_metres >= 1000:
        return f"{distance_metres / 1000:g} km"
    return f"{distance_metres:g} m"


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
