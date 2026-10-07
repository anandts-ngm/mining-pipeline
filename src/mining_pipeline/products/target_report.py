"""The drill-target report: what an inversion can be asked for, on the page, with its bands.

A target table is the most persuasive document an exploration programme produces and the
easiest to misread. Every number in it is computable to arbitrary precision from a voxel
model, and none of it is a measurement of rock. So this report is built around the distinction
rather than around the numbers: the first page states what a 3-D inversion gives, what a
single 2.5-D section cannot give, and that the whole table is interpretation - and every sheet
after it repeats the band beside the value, because the band is the estimate.

Written with the repository's own PDF writer, with ReportLab's base-font metrics used
to keep emitted text within its printable region.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from mining_pipeline.products import pdf_map

__all__ = [
    "TargetReport",
    "write_target_report",
]

PAGE_WIDTH, PAGE_HEIGHT = 842.0, 595.0
FOOTER = "Interpreted geophysical estimates - not exact geological boundaries."

#: The headline, stated once at full size and never contradicted later. Ordered as a reader
#: needs it: what you get, what you do not, and what the whole thing is.
FROM_3D = (
    "Target coordinates - X, Y, Z",
    "Depth to top - ground surface to where the interpreted body starts",
    "Depth to bottom",
    "Length",
    "Width",
    "Thickness",
    "Dip / slope angle",
    "Strike / orientation",
    "Approximate 3-D volume",
    "Target centroid - centre point of the anomaly/body",
    "Overlap between MVI and IP anomalies",
)
FROM_2D = (
    "Depth to top and bottom, on the line",
    "Apparent width and apparent thickness, in the section plane",
    "Apparent dip, in the section plane",
)
FROM_MAP = (
    "X and Y of the anomaly",
    "Lateral extent - the footprint across the map",
    "Amplitude, polarity and the derivative that picked it",
)
NOT_FROM_MAP = (
    "Depth - a map anomaly has none; only an inversion does",
    "Thickness and volume - both need a model below the surface",
    "Dip - a plan position fixes no attitude",
)
NOT_FROM_2D = (
    "Length - the body continues off the line and one line cannot see it",
    "Strike - a single section fixes no orientation in plan",
    "3-D volume - there is no width perpendicular to the section to multiply by",
)
KEY_POINT = (
    "These are interpreted geophysical estimates, not exact geological boundaries. An "
    "inversion returns a smooth field; where the body ends is a threshold somebody chose, and "
    "every dimension in this report moves when that choice moves. The band beside each value "
    "is that movement, measured. Read the band, not the number."
)
MAGNETIC_LIMIT = (
    "Magnetic depth is weaker than electrical depth. Static potential-field data carry no "
    "inherent depth resolution - substantially different depth distributions reproduce the "
    "same observations (UBC-GIF). Depth weighting stops everything piling up at the surface; "
    "it does not make depth unique. DC/IP depth is constrained by electrode geometry, which is "
    "a real if imperfect constraint. The two are not the same kind of estimate."
)
#: A body whose volume grows by more than this across the bracketing thresholds is not
#: separable from its surroundings: at the looser level it has merged with neighbouring
#: ground, so its extent is a property of the threshold rather than of anything in the rock.
MERGE_RATIO = 10.0
MERGE_WARNING = (
    "Not separable at this threshold. Across the bracketing levels this body's volume spans "
    "{ratio:,.0f}x, which means that at the looser level it merges with the ground around it. "
    "Its centroid and peak are still where the model puts them; its extent, and therefore its "
    "length, width, thickness and volume, should be read as unresolved rather than as a range."
)
VECTOR_LIMIT = (
    "A magnetisation vector is not a geological dip. MVI recovers the direction of "
    "magnetisation in each cell; a body's attitude is a property of the shape of the recovered "
    "volume, and that is where every dip and strike here comes from."
)
DIAGNOSTIC_NOTE = (
    "* Diagnostic only: the inversion behind this target is not qualified for decision use. "
    "The recorded decision basis states the reason; this label does not imply a fit or "
    "depth-support failure. Shown for inspection; it is not a drill target."
)
UNASSESSED_NOTE = (
    "? Unassessed qualification: the source does not establish decision eligibility. "
    "Shown for inspection; no fit failure is inferred and no decision corroboration is claimed."
)


def _diagnostic(row: Mapping[str, Any]) -> bool:
    return row.get("decision_use") == "diagnostic_only"


def _target_label(row: Mapping[str, Any]) -> str:
    label = str(row.get("target_id") or "-")
    if _diagnostic(row):
        return f"{label} *"
    return label if row.get("decision_use") == "eligible" else f"{label} ?"


def _overlap_qualification(row: Mapping[str, Any]) -> str:
    use = row.get("decision_use")
    label = (
        "Diagnostic overlap - no decision corroboration."
        if use == "diagnostic_only"
        else "Qualified intersection."
        if use == "eligible"
        else "Overlap qualification not assessed - no decision corroboration."
    )
    relationship = row.get("acquisition_relationship")
    if relationship == "same_acquisition_consistency":
        label += " Same acquisition: model consistency, not independent corroboration."
    elif relationship == "independent_acquisitions":
        label += " Distinct acquisitions; agreement does not establish geological uniqueness."
    else:
        label += " Acquisition independence not recorded."
    return f"{label} {row.get('decision_basis') or ''}".strip()


@dataclass(frozen=True)
class TargetReport:
    """Where the report landed and what went onto its pages."""

    path: Path
    pages: int
    bodies: int
    zones: int
    overlaps: int
    picks: int = 0
    detail_sheets: tuple[str, ...] = field(default_factory=tuple)


def _header(title: str, subtitle: str, page_number: int) -> list[str]:
    return [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(48, 560, title, 15),
        pdf_map.pdf_text(48, 544, subtitle, 8),
        pdf_map.pdf_text(48, 30, FOOTER, 8),
        pdf_map.pdf_text(760, 30, f"Page {page_number}", 8),
    ]


def _rule(content: list[str], y: float, *, x0: float = 48.0, x1: float = 794.0) -> None:
    content.extend(["0.6 0.6 0.6 RG", "0.6 w", f"{x0:.1f} {y:.1f} m {x1:.1f} {y:.1f} l S"])


@lru_cache(maxsize=1)
def _helvetica_advances() -> tuple[float, ...]:
    from reportlab.pdfbase import pdfmetrics

    # pdf_map emits Latin-1 bytes with base Helvetica's implicit StandardEncoding.
    # Measure those emitted glyphs rather than the untransliterated Unicode input.
    encoding = pdfmetrics.getEncoding("StandardEncoding")
    widths = pdfmetrics.getTypeFace("Helvetica").glyphWidths
    return tuple(float(widths.get(encoding[code], 0)) / 1000 for code in range(256))


def _glyph_lines(text: str, *, width: float, size: float) -> list[str]:
    """Wrap emitted glyph advances, retaining every character and internal space."""
    if not math.isfinite(width) or width <= 0 or not math.isfinite(size) or size <= 0:
        raise ValueError("Text width and font size must be finite and positive")
    text = pdf_map.latin_text(text)
    advances = _helvetica_advances()
    lines = []
    while text:
        occupied = 0.0
        stop = 0
        word_break = 0
        for index, character in enumerate(text):
            advance = advances[ord(character)] * size
            if occupied + advance > width:
                break
            occupied += advance
            stop = index + 1
            if character.isspace():
                word_break = stop
        if not stop:
            raise ValueError("The text region is narrower than one emitted glyph")
        if stop < len(text) and word_break:
            stop = word_break
        lines.append(text[:stop])
        text = text[stop:]
    return lines or [""]


def _wrapped(content: list[str], x: float, y: float, text: str, *, width: float, size: float):
    for line in _glyph_lines(str(text), width=min(width, 804 - x), size=size):
        content.append(pdf_map.pdf_text(x, y, line, size))
        y -= size * 1.45
    return y


class PageFlow:
    """Keep text and rows above the footer, repeating headings on continuation pages."""

    def __init__(
        self,
        header: Callable[[int], list[str]],
        first_page: int,
        heading: str,
        *,
        columns: Sequence[tuple[str, float]] = (),
        intro: str = "",
        content: list[str] | None = None,
        y: float | None = None,
    ) -> None:
        self.header = header
        self.first_page = first_page
        self.heading = heading
        self.columns = columns
        self.intro = intro
        self.completed: list[pdf_map.PdfPage] = []
        self.content: list[str] = []
        self.y = 494.0
        self._rendering_intro = bool(self.intro)
        self._start()
        if self.intro:
            self.text(self.intro, size=7.5, gap=6)
            self._rendering_intro = False
            self._column_headings()
        if content is not None:
            self.content = content
        if y is not None:
            self.y = y

    def _start(self) -> None:
        self.content = self.header(self.first_page + len(self.completed))
        if self.heading:
            self.content.append(pdf_map.pdf_text(48, 516, self.heading, 11))
        self.y = 494.0
        if not self._rendering_intro:
            self._column_headings()

    def _column_headings(self) -> None:
        if self.columns:
            headings = [
                _glyph_lines(heading, width=self._column_width(index), size=7.5)
                for index, (heading, _x) in enumerate(self.columns)
            ]
            height = max(map(len, headings)) * 11
            if 494 - height < 100:
                raise ValueError("Repeated table headings leave no printable body region")
            if self.y - height < 100:
                self.completed.append(pdf_map.PdfPage(content="\n".join(self.content)))
                self._start()
                return
            for (_heading, x), lines in zip(self.columns, headings, strict=True):
                for index, line in enumerate(lines):
                    self.content.append(pdf_map.pdf_text(x, self.y - index * 11, line, 7.5))
            self.y -= height - 11
            _rule(self.content, self.y - 5)
            self.y -= 18

    def _column_width(self, index: int) -> float:
        right = self.columns[index + 1][1] if index + 1 < len(self.columns) else 804
        return right - self.columns[index][1] - 5

    def ensure(self, height: float) -> None:
        if self.y - height < 70:
            self.completed.append(pdf_map.PdfPage(content="\n".join(self.content)))
            self._start()

    def text(
        self,
        text: str,
        *,
        x: float = 48,
        width: float | None = None,
        size: float = 8,
        gap: float = 4,
    ) -> None:
        available = 804 - x if width is None else min(width, 804 - x)
        for paragraph in str(text).splitlines() or [""]:
            for line in _glyph_lines(paragraph, width=available, size=size):
                self.ensure(size * 1.45)
                self.content.append(pdf_map.pdf_text(x, self.y, line, size))
                self.y -= size * 1.45
        self.y -= gap

    def labelled(self, label: str, text: str) -> None:
        self.ensure(18)
        self.content.append(pdf_map.pdf_text(48, self.y, label, 9))
        self.text(text, x=190, size=7.5, gap=6)

    def row(self, values: Sequence[str], *, size: float = 6.8) -> None:
        if len(values) != len(self.columns) or not self.columns:
            raise ValueError("A table row must supply one value for each declared column")
        wrapped = []
        for index, value in enumerate(values):
            wrapped.append(_glyph_lines(str(value), width=self._column_width(index), size=size))
        for line_number in range(max(map(len, wrapped))):
            self.ensure(15)
            for (_heading, x), lines in zip(self.columns, wrapped, strict=True):
                if line_number < len(lines):
                    self.content.append(pdf_map.pdf_text(x, self.y, lines[line_number], size))
            self.y -= 15

    def pages(self) -> list[pdf_map.PdfPage]:
        return [*self.completed, pdf_map.PdfPage(content="\n".join(self.content))]


def ip_coverage_lines(processing: Mapping[str, Any] | None) -> list[str]:
    """Describe processing and local support without inferring field acquisition."""
    if processing is None or processing.get("status") == "unrecorded":
        return [
            "IP model coverage is unrecorded in this legacy document. Empty positive zones or "
            "overlaps do not establish absence of a field survey or model coverage."
        ]
    lines = list(processing.get("lines", []))
    if not lines:
        return [
            "IP inversion outputs are unavailable for this scope; model coverage cannot be "
            "assessed. This does not establish whether a field survey took place."
        ]
    return [_ip_line_statement(line) for line in lines]


def _ip_line_statement(line: Mapping[str, Any]) -> str:
    identifier = str(line.get("line_id") or "IP")
    if line.get("processing_status") == "ambiguous":
        return (
            f"IP line {identifier}: ambiguous line identity; source exports are retained, "
            "but model statistics, positive zones and spatial coverage are unassessed. "
            f"{line.get('decision_basis') or ''}"
        )
    if line.get("processing_status") != "loaded":
        status = "unrecorded" if line.get("processing_status") == "unrecorded" else "unavailable"
        return (
            f"IP line {identifier}: inversion coverage is {status}; this does not establish "
            "whether a field survey took place."
        )
    finite = int(line.get("finite_model_cells") or 0)
    supported = int(line.get("supported_model_cells") or 0)
    unknown_positive = line.get("positive_status") == "unassessed" or not math.isfinite(
        _as_float(line.get("threshold_mv_v"))
    )
    if line.get("decision_use") == "diagnostic_only":
        outcome = "diagnostic only; no decision corroboration"
        if unknown_positive:
            outcome += (
                "; positive threshold is unrecorded or invalid; positive zones are unassessed"
            )
    elif unknown_positive:
        outcome = "positive threshold is unrecorded or invalid; positive zones are unassessed"
    elif not supported:
        outcome = "local IP depth support is unassessed or unsupported; no decision corroboration"
    elif line.get("positive_status") == "below_threshold":
        outcome = "supported model cells are below the stored positive threshold"
    else:
        outcome = f"{int(line.get('positive_zone_count') or 0)} extracted positive zone(s)"
    bracket = line.get("threshold_bracket_mv_v")
    band = (
        f"{_number(bracket[0], 2)}-{_number(bracket[1], 2)}"
        if isinstance(bracket, list | tuple) and len(bracket) == 2
        else "unrecorded"
    )
    geometry = (
        "Model georeference or cell resolution is incomplete; spatial coverage is unassessed. "
        if line.get("model_geometry_status") == "incomplete"
        else ""
    )
    return (
        f"IP line {identifier}: loaded {finite} finite model cell(s), {supported} locally "
        f"supported; {outcome}. Threshold {_number(line.get('threshold_mv_v'), 2)} mV/V "
        f"(bracket {band}); "
        f"CRS {line.get('crs') or 'unrecorded'}; vertical datum {line.get('vertical_datum') or 'unrecorded'}. "
        f"{geometry}"
        f"{line.get('decision_basis') or ''}"
    )


def _number(value: Any, digits: int = 0, *, unit: str = "") -> str:
    """A value, or a dash. Never a zero standing in for a missing measurement."""

    number = _as_float(value)
    if not math.isfinite(number):
        return "-"
    text = f"{number:,.{digits}f}"
    return f"{text} {unit}".strip() if unit else text


def _as_float(value: Any) -> float:
    """A cell as a float, or NaN. A report row carries whatever its source table held."""

    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def _band(row: Mapping[str, Any], name: str, digits: int = 0) -> str:
    """``low-high`` from the row's own band columns, or blank when none was measured."""

    low = _as_float(row.get(f"{name}_low"))
    high = _as_float(row.get(f"{name}_high"))
    if not (math.isfinite(low) and math.isfinite(high)):
        return ""
    if abs(high - low) < 1e-9:
        return ""
    return f"{low:,.{digits}f}-{high:,.{digits}f}"


def _value_with_band(row: Mapping[str, Any], name: str, digits: int = 0, *, unit: str = "") -> str:
    value = _number(row.get(name), digits, unit=unit)
    band = _band(row, name, digits)
    return f"{value}  ({band})" if band else value


def _million_m3(value: Any) -> str:
    number = _as_float(value)
    return "-" if not math.isfinite(number) else f"{number / 1e6:,.2f}"


def _million_band(row: Mapping[str, Any]) -> str:
    low = _as_float(row.get("volume_m3_low")) / 1e6
    high = _as_float(row.get("volume_m3_high")) / 1e6
    if not (math.isfinite(low) and math.isfinite(high)) or abs(high - low) < 1e-9:
        return ""
    return f"{low:,.2f}-{high:,.2f}"


def _merge_ratio(row: Mapping[str, Any]) -> float | None:
    """How many times the body's volume grows across the bracket, when that is worth saying."""

    low = _as_float(row.get("volume_m3_low"))
    high = _as_float(row.get("volume_m3_high"))
    if not (math.isfinite(low) and math.isfinite(high)) or low <= 0:
        return None
    ratio = high / low
    return ratio if ratio >= MERGE_RATIO else None


def _cover_pages(title: str, subtitle: str, summary: Sequence[str]) -> list[pdf_map.PdfPage]:
    """What this report gives, what it cannot, and what all of it is."""

    content = _header(title, subtitle, 1)
    y = 516.0
    content.append(pdf_map.pdf_text(48, y, "From 3-D MVI and 3-D IP inversion you can get", 11))
    y -= 18
    for item in FROM_3D:
        content.append(pdf_map.pdf_text(56, y, f"-  {item}", 8.5))
        y -= 13.5

    content.append(pdf_map.pdf_text(430, 516, "From a single 2.5-D section you can get", 11))
    y2 = 498.0
    for item in FROM_2D:
        y2 = _wrapped(content, 438, y2, f"-  {item}", width=356, size=8.5) - 3
    y2 -= 8
    content.append(pdf_map.pdf_text(430, y2, "and you cannot get", 11))
    y2 -= 18
    for item in NOT_FROM_2D:
        y2 = _wrapped(content, 438, y2, f"-  {item}", width=356, size=8.5) - 3

    boxed = min(y, y2) - 16
    height = 96.0
    content.extend(
        [
            "0.96 0.96 0.92 rg",
            f"48 {boxed - height:.1f} 746 {height:.1f} re f",
            "0.35 0.35 0.35 RG",
            "0.8 w",
            f"48 {boxed - height:.1f} 746 {height:.1f} re S",
            "0 0 0 rg",
            pdf_map.pdf_text(60, boxed - 20, "The key point", 11),
        ]
    )
    _wrapped(content, 60, boxed - 38, KEY_POINT, width=722, size=8.5)

    flow = PageFlow(
        lambda number: _header(title, subtitle, number),
        1,
        "Summary - continued",
        content=content,
        y=boxed - height - 20,
    )
    for line in summary:
        flow.text(line, size=8.5, gap=2)
    return flow.pages()


#: Column layout of the register table: (heading, x, width in characters).
_REGISTER_COLUMNS = (
    ("Target", 48),
    ("Easting", 118),
    ("Northing", 170),
    ("RL", 228),
    ("Top m", 268),
    ("Bottom m", 330),
    ("Length m", 396),
    ("Width m", 462),
    ("Thick m", 524),
    ("Dip", 580),
    ("Strike", 616),
    ("Volume Mm3", 660),
    ("Shape", 730),
)


def _register_pages(
    title: str, subtitle: str, bodies: Sequence[Mapping[str, Any]], first_page: int
) -> list[pdf_map.PdfPage]:
    """Every interpreted body, value and band, in one table a reader can scan."""

    pages: list[pdf_map.PdfPage] = []
    rows_per_page = 13
    for start in range(0, max(len(bodies), 1), rows_per_page):
        chunk = list(bodies[start : start + rows_per_page])
        number = first_page + len(pages)
        content = _header(title, subtitle, number)
        content.append(pdf_map.pdf_text(48, 516, "Target register - 3-D inversion bodies", 11))
        content.append(
            pdf_map.pdf_text(
                48, 503, "Each cell reads value (low-high across the bracketing thresholds).", 7.5
            )
        )
        y = 486.0
        for heading, x in _REGISTER_COLUMNS:
            content.append(pdf_map.pdf_text(x, y, heading, 7.5))
        _rule(content, y - 5)
        y -= 18
        if not chunk:
            content.append(
                pdf_map.pdf_text(48, y, "No interpreted body meets the reporting threshold.", 8.5)
            )
        for row in chunk:
            cells = (
                _target_label(row),
                _number(row.get("centroid_easting_m")),
                _number(row.get("centroid_northing_m")),
                _number(row.get("centroid_elevation_m")),
                _value_with_band(row, "depth_to_top_m"),
                _value_with_band(row, "depth_to_bottom_m"),
                _value_with_band(row, "length_m"),
                _value_with_band(row, "width_m"),
                _value_with_band(row, "true_thickness_m"),
                _number(row.get("dip_deg")),
                _number(row.get("strike_deg")),
                (
                    f"{_million_m3(row.get('volume_m3'))}  ({_million_band(row)})"
                    if _million_band(row)
                    else _million_m3(row.get("volume_m3"))
                ),
                str(row.get("shape_class") or "-").split(" (")[0],
            )
            for (_heading, x), text in zip(_REGISTER_COLUMNS, cells, strict=True):
                content.append(pdf_map.pdf_text(x, y, text, 6.6))
            y -= 15
        _rule(content, y + 6)
        y = _wrapped(
            content,
            48,
            y - 8,
            "Dip and strike are read from the shape of the recovered volume. Where the shape "
            "class is not tabular they are arithmetic on a body that does not support them, "
            "and the detail sheets say so per target.",
            width=746,
            size=7.5,
        )
        if any(_diagnostic(row) for row in chunk):
            y = _wrapped(content, 48, y - 4, DIAGNOSTIC_NOTE, width=746, size=7.5)
        if any(row.get("decision_use") != "eligible" and not _diagnostic(row) for row in chunk):
            _wrapped(content, 48, y - 4, UNASSESSED_NOTE, width=746, size=7.5)
        pages.append(pdf_map.PdfPage(content="\n".join(content)))
    return pages


def _detail_pages(
    title: str,
    subtitle: str,
    row: Mapping[str, Any],
    page_number: int,
    overlaps: Sequence[Mapping[str, Any]],
    ip_processing: Mapping[str, Any] | None,
) -> list[pdf_map.PdfPage]:
    """One target in full, laid out as a geologist would write it down."""

    content = _header(title, subtitle, page_number)
    target_id = str(row.get("target_id") or "target")
    content.append(pdf_map.pdf_text(48, 516, target_id, 13))
    content.append(
        pdf_map.pdf_text(48, 502, f"{row.get('source', '')} - {row.get('dimensionality', '')}", 8)
    )

    left = (
        ("Centroid easting", _number(row.get("centroid_easting_m"), unit="m")),
        ("Centroid northing", _number(row.get("centroid_northing_m"), unit="m")),
        ("Centroid elevation", _number(row.get("centroid_elevation_m"), unit="m RL")),
        ("Peak easting", _number(row.get("peak_easting_m"), unit="m")),
        ("Peak northing", _number(row.get("peak_northing_m"), unit="m")),
        ("Peak elevation", _number(row.get("peak_elevation_m"), unit="m RL")),
        ("Ground elevation", _number(row.get("ground_elevation_m"), unit="m RL")),
        ("Top elevation", _number(row.get("elevation_top_m"), unit="m RL")),
        ("Bottom elevation", _number(row.get("elevation_bottom_m"), unit="m RL")),
        ("Depth to top", _value_with_band(row, "depth_to_top_m", unit="m")),
        ("Depth to bottom", _value_with_band(row, "depth_to_bottom_m", unit="m")),
    )
    right = (
        ("Length", _value_with_band(row, "length_m", unit="m")),
        ("Width", _value_with_band(row, "width_m", unit="m")),
        ("True thickness", _value_with_band(row, "true_thickness_m", unit="m")),
        ("Vertical extent", _value_with_band(row, "vertical_extent_m", unit="m")),
        (
            "Volume",
            (
                f"{_million_m3(row.get('volume_m3'))} Mm3  ({_million_band(row)})"
                if _million_band(row)
                else f"{_million_m3(row.get('volume_m3'))} Mm3"
            ),
        ),
        ("Strike", _number(row.get("strike_deg"), unit="deg")),
        ("Dip", _number(row.get("dip_deg"), unit="deg")),
        ("Dip azimuth", _number(row.get("dip_azimuth_deg"), unit="deg")),
        ("Long-axis plunge", _number(row.get("long_axis_plunge_deg"), unit="deg")),
        ("Shape class", str(row.get("shape_class") or "-")),
        (
            "Data-constrained share",
            (
                f"{float(row['doi_constrained_fraction']):.0%}"
                if isinstance(row.get("doi_constrained_fraction"), int | float)
                and math.isfinite(float(row["doi_constrained_fraction"]))
                else "-"
            ),
        ),
    )
    y = 478.0
    for label, value in left:
        content.append(pdf_map.pdf_text(56, y, label, 8))
        content.append(pdf_map.pdf_text(190, y, value, 8))
        y -= 15
    y = 478.0
    for label, value in right:
        content.append(pdf_map.pdf_text(430, y, label, 8))
        content.append(pdf_map.pdf_text(560, y, value, 8))
        y -= 15

    _rule(content, 312)
    flow = PageFlow(
        lambda number: _header(title, subtitle, number),
        page_number,
        f"{target_id} - detail continued",
        content=content,
        y=300,
    )
    flow.labelled(
        "Peak and mean value",
        f"max {_number(row.get('value_max'), 4)} / mean {_number(row.get('value_mean'), 4)} "
        f"{row.get('unit', '')}  ({row.get('quantity', '')})",
    )
    flow.labelled("Where the body ends", str(row.get("level_basis") or "-"))
    flow.labelled("Band basis", str(row.get("band_basis") or "-"))

    mine = [item for item in overlaps if item.get("volume_target_id") == target_id]
    coverage = [
        item
        for item in (ip_processing or {}).get("body_coverage", [])
        if item.get("volume_target_id") == target_id
    ]
    if coverage:
        for item in coverage:
            flow.labelled("IP model coverage", _body_coverage_statement(item))
    elif not mine:
        flow.labelled(
            "IP model coverage",
            "No recorded model-domain assessment for this body. "
            + " ".join(ip_coverage_lines(ip_processing)),
        )
    for item in mine:
        flow.labelled(
            "IP agreement",
            f"{item.get('section_target_id')} on line {item.get('line_id')}: "
            f"{item.get('shared_cells')} shared cell(s) over "
            f"{_number(item.get('along_from_m'))}-{_number(item.get('along_to_m'))} m along the "
            f"line at {_number(item.get('depth_from_m'))}-{_number(item.get('depth_to_m'))} m "
            f"depth; body centroid "
            f"{_number(item.get('body_centroid_distance_to_line_m'), 1)} m from the line. "
            f"{_overlap_qualification(item)}",
        )
    flow.labelled("Depth caveat", str(row.get("depth_caveat") or MAGNETIC_LIMIT))
    warnings = []
    if _diagnostic(row):
        warnings.append(
            f"Diagnostic only, not a drill target. {row.get('decision_basis') or ''}".strip()
        )
    elif row.get("decision_use") != "eligible":
        warnings.append(f"Unassessed qualification. {row.get('decision_basis') or UNASSESSED_NOTE}")
    ratio = _merge_ratio(row)
    if ratio is not None:
        warnings.append(MERGE_WARNING.format(ratio=ratio))
    for warning in warnings:
        flow.labelled("Qualification", warning)
    return flow.pages()


def _body_coverage_statement(item: Mapping[str, Any]) -> str:
    if item.get("spatial_assessment") == "unassessed":
        return (
            f"Line {item.get('line_id')}: model/body alignment is unassessed; "
            "intersecting model-cell counts are unknown. No coverage conclusion is supported. "
            f"{item.get('decision_basis') or ''}"
        )
    count = int(item.get("model_cells_inside_body") or 0)
    supported = int(item.get("supported_cells_inside_body") or 0)
    unknown_positive = item.get("positive_status") == "unassessed" or not math.isfinite(
        _as_float(item.get("threshold_mv_v"))
    )
    if item.get("decision_use") == "diagnostic_only":
        outcome = "diagnostic only; no decision corroboration"
        if unknown_positive:
            outcome += (
                "; positive threshold is unrecorded or invalid; positive coincidence is unassessed"
            )
    elif unknown_positive:
        outcome = "positive threshold is unrecorded or invalid; positive coincidence is unassessed"
    elif not count:
        outcome = "no finite model-cell centre intersects this body's voxel set"
    elif not supported:
        outcome = "local IP depth support is unassessed or unsupported; no decision corroboration"
    elif (
        item.get("positive_zone_count", 0) == 0
        and item.get("above_threshold_cells_inside_body", 0) == 0
    ):
        outcome = "covered model cells are below the stored positive threshold"
    elif not item.get("qualifying_overlap_count", 0):
        outcome = "no qualifying positive coincidence with this body"
    else:
        outcome = f"{int(item['qualifying_overlap_count'])} qualified positive intersection(s)"
    return (
        f"Line {item.get('line_id')}: {count} finite model cell(s) inside this body, "
        f"{supported} locally supported; {outcome}. "
        f"{item.get('decision_basis') or ''} Coverage describes a 2.5-D model plane; "
        f"vertical datum {item.get('vertical_datum') or 'unrecorded'}. "
        "It does not establish a surveyed volume or absence of mineralisation."
    )


_ZONE_COLUMNS = (
    ("Zone", 48),
    ("Line", 116),
    ("From m", 170),
    ("To m", 226),
    ("Depth top m", 282),
    ("Depth base m", 362),
    ("App. width m", 444),
    ("App. dip", 520),
    ("Max mV/V", 580),
    ("Res. ohm.m", 648),
    ("In DOI", 730),
)


def _zone_pages(
    title: str,
    subtitle: str,
    zones: Sequence[Mapping[str, Any]],
    page_number: int,
    ip_processing: Mapping[str, Any] | None,
) -> list[pdf_map.PdfPage]:
    """The 2.5-D lines, with the three fields they cannot supply named as such."""

    flow = PageFlow(
        lambda number: _header(title, subtitle, number),
        page_number,
        "IP chargeable zones - 2.5-D sections",
        columns=_ZONE_COLUMNS,
        intro=(
            "One line resolves its own vertical plane. Length, strike and volume are absent "
            "below because they are not estimable from it."
        ),
    )
    if not zones:
        flow.text(
            "No positive IP zone is reported. Processing and model coverage are stated separately."
        )
    for row in zones:
        cells = (
            _target_label(row),
            str(row.get("line_id") or "-"),
            _number(row.get("along_from_m")),
            _number(row.get("along_to_m")),
            _value_with_band(row, "depth_to_top_m"),
            _value_with_band(row, "depth_to_bottom_m"),
            _value_with_band(row, "apparent_width_m"),
            _number(row.get("apparent_dip_deg"), 1),
            _number(row.get("value_max"), 2),
            _number(row.get("resistivity_median_ohm_m")),
            (
                f"{float(row['doi_constrained_fraction']):.0%}"
                if isinstance(row.get("doi_constrained_fraction"), int | float)
                and math.isfinite(float(row["doi_constrained_fraction"]))
                else "-"
            ),
        )
        flow.row(cells, size=6.6)
    if any(_diagnostic(row) for row in zones):
        flow.text(DIAGNOSTIC_NOTE, size=7.5)
    if any(row.get("decision_use") != "eligible" and not _diagnostic(row) for row in zones):
        flow.text(UNASSESSED_NOTE, size=7.5)
    for statement in ip_coverage_lines(ip_processing):
        flow.text(statement, size=7.5)
    flow.text("Not estimable from one line", size=10)
    for item in NOT_FROM_2D:
        flow.text(f"-  {item}", x=56, size=8, gap=2)
    return flow.pages()


_OVERLAP_COLUMNS = (
    ("3-D body", 48),
    ("IP zone", 150),
    ("Line", 250),
    ("Shared cells", 310),
    ("Along from m", 400),
    ("Along to m", 490),
    ("Depth from m", 578),
    ("Depth to m", 666),
    ("Centroid to line m", 748),
)


def _overlap_pages(
    title: str, subtitle: str, overlaps: Sequence[Mapping[str, Any]], page_number: int
) -> list[pdf_map.PdfPage]:
    """Where a magnetic body and a chargeable zone describe the same ground."""

    flow = PageFlow(
        lambda number: _header(title, subtitle, number),
        page_number,
        "MVI / IP overlap",
        columns=_OVERLAP_COLUMNS,
        intro=(
            "Reported as the part of the section that falls inside the body, never as a shared "
            "volume: a 2.5-D section has no width to share, so an intersection volume would be "
            "manufactured. Source fit and local depth support qualify each intersection. Different "
            "inversions of the same readings provide consistency, not independent corroboration."
        ),
    )
    if not overlaps:
        flow.text(
            "No positive body/IP-zone coincidence is reported. This does not establish model or survey coverage."
        )
    for row in overlaps:
        cells = (
            str(row.get("volume_target_id") or "-"),
            str(row.get("section_target_id") or "-"),
            str(row.get("line_id") or "-"),
            _number(row.get("shared_cells")),
            _number(row.get("along_from_m")),
            _number(row.get("along_to_m")),
            _number(row.get("depth_from_m")),
            _number(row.get("depth_to_m")),
            _number(row.get("body_centroid_distance_to_line_m"), 1),
        )
        flow.row(cells)
        flow.text(_overlap_qualification(row), size=6.8, gap=6)
    return flow.pages()


_PICK_COLUMNS = (
    ("Anomaly", 48),
    ("Rank", 120),
    ("Easting", 170),
    ("Northing", 240),
    ("Footprint m", 320),
    ("Residual nT", 404),
    ("Analytic signal", 486),
    ("Polarity", 590),
    ("Strength", 660),
    ("Block", 730),
)


def _pick_pages(
    title: str, subtitle: str, picks: Sequence[Mapping[str, Any]], page_number: int
) -> list[pdf_map.PdfPage]:
    """2-D map anomalies: position and footprint, and nothing about depth.

    This is the weakest of the three tiers and the one most often quoted as though it were the
    strongest. A pick is a place on a map where a field is anomalous; it has no depth, no
    thickness and no volume, and the page says so beside the table rather than after it.
    """

    flow = PageFlow(
        lambda number: _header(title, subtitle, number),
        page_number,
        "2-D map anomalies - picks from the gridded field",
        columns=_PICK_COLUMNS,
        intro=(
            "Position and lateral extent only. No depth, thickness, dip or volume is claimed for "
            "any row here - those require a model of the ground below the surface, and a picked "
            "map anomaly is not one."
        ),
    )
    if not picks:
        flow.text("No anomaly pick covers this area.", size=8.5)
    for row in picks:
        cells = (
            str(row.get("anomaly_id") or "-"),
            _number(row.get("rank")),
            _number(row.get("easting_m")),
            _number(row.get("northing_m")),
            _number(row.get("footprint_m")),
            _number(row.get("residual_tmi_nt"), 1),
            _number(row.get("analytic_signal_nt_m"), 3),
            str(row.get("polarity") or "-"),
            str(row.get("strength") or "-"),
            str(row.get("block_id") or "-"),
        )
        flow.row(cells)
    flow.text("A map pick cannot give you", size=10)
    for item in NOT_FROM_MAP:
        flow.text(f"-  {item}", x=56, size=8, gap=2)
    return flow.pages()


def _basis_pages(
    title: str, subtitle: str, page_number: int, basis: Sequence[str]
) -> list[pdf_map.PdfPage]:
    """How every number was arrived at, and the two limits that bound all of them."""

    flow = PageFlow(
        lambda number: _header(title, subtitle, number), page_number, "Basis and limits"
    )
    for heading, body in (
        ("Magnetic depth is not electrical depth", MAGNETIC_LIMIT),
        ("A magnetisation vector is not a geological dip", VECTOR_LIMIT),
    ):
        flow.text(heading, size=9.5)
        flow.text(body, size=8, gap=12)
    if basis:
        flow.text("How this area's numbers were cut", size=9.5)
        for line in basis:
            flow.text(line, size=8)
    return flow.pages()


def write_target_report(
    path: str | Path,
    *,
    title: str,
    subtitle: str,
    bodies: Sequence[Mapping[str, Any]] = (),
    zones: Sequence[Mapping[str, Any]] = (),
    overlaps: Sequence[Mapping[str, Any]] = (),
    picks: Sequence[Mapping[str, Any]] = (),
    summary: Sequence[str] = (),
    basis: Sequence[str] = (),
    detail_limit: int = 12,
    ip_processing: Mapping[str, Any] | None = None,
) -> TargetReport:
    """Write one target report: the cover, the register, a sheet per target, and the limits.

    ``bodies`` and ``zones`` are the rows produced by :mod:`mining_pipeline.core.target_geometry`
    flattened to plain mappings - the product takes data and a path, so the same writer serves
    the licence and each area without knowing which it is looking at.
    """

    # Diagnostic-only bodies sort after every usable one, so the detail sheets go to targets
    # a decision can rest on before they go to a failed model's largest blob.
    ordered = sorted(
        bodies,
        key=lambda row: (
            _diagnostic(row),
            -(
                float(row.get("volume_m3") or 0.0)
                if isinstance(row.get("volume_m3"), int | float)
                else 0.0
            ),
        ),
    )
    pages = _cover_pages(title, subtitle, summary)
    pages.extend(_register_pages(title, subtitle, ordered, len(pages) + 1))
    detailed: list[str] = []
    for row in ordered[: max(int(detail_limit), 0)]:
        pages.extend(_detail_pages(title, subtitle, row, len(pages) + 1, overlaps, ip_processing))
        detailed.append(str(row.get("target_id") or ""))
    pages.extend(_zone_pages(title, subtitle, zones, len(pages) + 1, ip_processing))
    pages.extend(_pick_pages(title, subtitle, picks, len(pages) + 1))
    pages.extend(_overlap_pages(title, subtitle, overlaps, len(pages) + 1))
    pages.extend(_basis_pages(title, subtitle, len(pages) + 1, basis))

    written = pdf_map.write_pdf_document(
        Path(path), pages, page_width=PAGE_WIDTH, page_height=PAGE_HEIGHT
    )
    return TargetReport(
        path=written,
        pages=len(pages),
        bodies=len(ordered),
        zones=len(zones),
        overlaps=len(overlaps),
        picks=len(picks),
        detail_sheets=tuple(detailed),
    )
