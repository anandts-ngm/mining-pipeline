"""Shared PDF presentation of verified scientific results and their qualifications.

The caller verifies and selects canonical results. Rendering never performs a domain
calculation or changes a scientific artifact.
"""

from __future__ import annotations

import math
import re
import textwrap
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from mining_pipeline.products import pdf_map


@dataclass(frozen=True)
class Paragraph:
    text: str


@dataclass(frozen=True)
class Bullets:
    items: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]

    def __post_init__(self) -> None:
        if not self.header or any(len(row) != len(self.header) for row in self.rows):
            raise ValueError("A table needs a header and rows of the same width")


@dataclass(frozen=True)
class Figure:
    image: pdf_map.PdfImage
    caption: str


@dataclass(frozen=True)
class PageBreak:
    pass


Block = Paragraph | Bullets | Table | Figure | PageBreak | pdf_map.PdfPage


@dataclass(frozen=True)
class Section:
    heading: str
    blocks: tuple[Block, ...] = ()


@dataclass(frozen=True)
class Report:
    title: str
    subtitle: tuple[str, ...] = ()
    sections: tuple[Section, ...] = field(default_factory=tuple)


def _header(report: Report, page: int) -> list[str]:
    return [
        "1 1 1 rg 0 0 842 595 re f 0 0 0 rg",
        pdf_map.pdf_text(48, 560, report.title, 14),
        pdf_map.pdf_text(48, 541, " | ".join(report.subtitle), 7.5),
        pdf_map.pdf_text(48, 30, "Scientific results retain their recorded qualification.", 8),
        pdf_map.pdf_text(750, 30, f"Page {page}", 8),
    ]


def write_report(report: Report, path: str | Path) -> Path:
    """Render a report using the same pagination and PDF primitives as map products."""
    destination = Path(path)
    if destination.suffix.lower() != ".pdf":
        raise ValueError("The shared scientific report must be a PDF")
    pages: list[pdf_map.PdfPage] = []
    sections = report.sections or (Section("Results", (Paragraph("No results were supplied."),)),)
    for section in sections:
        if any(isinstance(block, pdf_map.PdfPage) for block in section.blocks):
            if not all(isinstance(block, pdf_map.PdfPage) for block in section.blocks):
                raise ValueError("Existing scientific figure pages require a dedicated section")
            for block in section.blocks:
                if isinstance(block, pdf_map.PdfPage):
                    content = re.sub(
                        r"\(Page \d+\) Tj", f"(Page {len(pages) + 1}) Tj", block.content
                    )
                    pages.append(pdf_map.PdfPage(content, block.images))
            continue
        flow = PageFlow(lambda page: _header(report, page), len(pages) + 1, section.heading)
        for block in section.blocks:
            match block:
                case Paragraph(text=text):
                    flow.text(text)
                case Bullets(items=items):
                    for item in items:
                        flow.text(f"- {item}")
                case Table(header=header, rows=rows):
                    width = 756 / len(header)
                    flow.columns = tuple(
                        (label, 48 + index * width) for index, label in enumerate(header)
                    )
                    flow.ensure(40)
                    flow._column_headings()
                    for row in rows:
                        flow.row(row)
                    flow.columns = ()
                    flow.y -= 8
                case Figure(image=image, caption=caption):
                    width = min(746.0, float(image.width))
                    height = width * image.height / image.width
                    if height > 350:
                        width *= 350 / height
                        height = 350
                    flow.ensure(height + 35)
                    name = f"Figure{len(flow.images)}"
                    flow.images = {**flow.images, name: image}
                    flow.content.extend(
                        [
                            "q",
                            f"{width:.3f} 0 0 {height:.3f} 48 {flow.y - height:.3f} cm",
                            f"/{name} Do",
                            "Q",
                        ]
                    )
                    flow.y -= height + 12
                    flow.text(caption, size=7.5)
                case PageBreak():
                    flow.new_page()
                case _:
                    raise TypeError(f"Unsupported report block: {type(block).__name__}")
        pages.extend(flow.pages())
    destination.parent.mkdir(parents=True, exist_ok=True)
    pdf_map.write_pdf_document(destination, pages, page_width=842, page_height=595)
    return destination


def _recorded(value: Any) -> str:
    if value is None:
        return "unrecorded"
    if isinstance(value, float) and not math.isfinite(value):
        return "non-finite; unresolved"
    return str(value)


#: Fields rendered as bullets above each fact table rather than as table rows.
_BULLET_FIELDS = frozenset({"limitations", "qualifications"})

#: Row lists whose every row states its own decision qualification.
_QUALIFIED_ROWS = ("bodies", "zones", "ip_zones", "targets")

#: Long edge, in pixels, of a figure embedded in the report. The printable width of the
#: landscape page is about 10 inches, so this keeps roughly 150 dpi; the delivered package
#: retains the full-resolution file.
REPORT_FIGURE_LONG_EDGE = 1600


def _fact_rows(
    value: Any,
    label: str = "",
    *,
    limit: int = 12,
    location: str = "the referenced canonical artifact",
    omit: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """Show recorded fields without interpreting quantities or deriving conclusions."""
    if isinstance(value, Mapping):
        if not value:
            return [(label, "No records supplied")]
        return [
            row
            for key, child in value.items()
            if key not in omit
            for row in _fact_rows(
                child, f"{label}.{key}".strip("."), limit=limit, location=location, omit=omit
            )
        ]
    if isinstance(value, list | tuple):
        count = len(value) if all(isinstance(child, str) for child in value) else limit
        rows = [
            row
            for index, child in enumerate(value[:count])
            for row in _fact_rows(
                child, f"{label}[{index + 1}]", limit=limit, location=location, omit=omit
            )
        ]
        if len(value) > count:
            rows.append(
                (
                    label,
                    f"Showing {count} of {len(value)} records; {len(value) - count} further "
                    f"records remain in {location} under {label}.",
                )
            )
        return rows or [(label, "No records supplied")]
    return [(label, _recorded(value))]


def _text_items(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list | tuple):
        return [str(item) for item in value if isinstance(item, str) and item.strip()]
    return []


def _row_identifier(row: Mapping[str, Any]) -> str:
    for key in ("target_id", "body_id", "zone_id", "id", "name", "label"):
        if row.get(key) not in (None, ""):
            return str(row[key])
    return "Target"


def _row_qualification(row: Mapping[str, Any]) -> str:
    """One row's decision use, model support, IP line relation and recorded qualification."""
    use = row.get("decision_use")
    if use == "diagnostic_only":
        parts = [
            "Diagnostic only; not a drill target.",
            str(row.get("decision_basis") or "The source excludes decision use."),
        ]
    elif use == "eligible":
        parts = [
            "Eligible for decision use.",
            str(row.get("decision_basis") or "The decision basis is unrecorded."),
        ]
    else:
        parts = [
            "decision qualification is unassessed; inspection does not establish eligibility "
            "for drilling."
        ]
    if row.get("fit_status") is not None or row.get("doi_state") is not None:
        parts.append(
            f"Fit {_recorded(row.get('fit_status'))}; DOI {_recorded(row.get('doi_state'))}."
        )
    relation = row.get("ip_line_relation")
    if relation is not None:
        distance = _as_float(row.get("ip_line_distance_m"))
        text = f"IP line relation {relation}"
        if math.isfinite(distance):
            text += f" at {_number(distance, 0)} m"
        note = row.get("ip_line_relation_note")
        parts.append(f"{text}: {note}" if note else f"{text}.")
    parts.extend(_text_items(row.get("qualification")))
    return f"{_row_identifier(row)}: " + " ".join(parts)


def _model_support_statement(index: int, item: Mapping[str, Any]) -> str:
    return (
        f"Model qualification {index}: fit {_recorded(item.get('fit_status'))}; "
        f"DOI {_recorded(item.get('doi_state'))}; decision use "
        f"{_recorded(item.get('decision_use'))}. {item.get('decision_basis') or ''}"
    ).strip()


def _qualifications(
    value: Any, *, location: str = "the referenced canonical artifact"
) -> list[str]:
    if isinstance(value, list | tuple):
        return [line for child in value for line in _qualifications(child, location=location)]
    if not isinstance(value, Mapping):
        return []
    lines: list[str] = []
    if "ip_processing" in value:
        processing = value.get("ip_processing")
        if processing is None or isinstance(processing, Mapping):
            lines.extend(ip_coverage_lines(processing))
        for coverage in _mapping_rows(processing, "body_coverage"):
            lines.append(_body_coverage_statement(coverage))
    for overlap in _mapping_rows(value, "overlaps"):
        lines.append(_overlap_qualification(overlap))
    for key in _QUALIFIED_ROWS:
        rows = _mapping_rows(value, key)
        lines.extend(_row_qualification(row) for row in rows)
        # Depth to top is one convention shared by every body, so it is stated once per list.
        lines.extend(
            f"Depth to top: {meaning}"
            for meaning in dict.fromkeys(
                text for row in rows for text in _text_items(row.get("depth_to_top_meaning"))
            )
        )
        summary = value.get(key)
        if isinstance(summary, Mapping) and int(summary.get("omitted_rows") or 0) > 0:
            lines.append(
                f"Only {len(_mapping_rows(value, key))} of {summary.get('total_rows')} {key} rows "
                f"were recorded in these facts; {summary.get('omitted_rows')} further rows and "
                f"their qualifications remain in {location}."
            )
    recorded = value.get("qualification")
    if isinstance(recorded, list | tuple):
        lines.extend(
            _model_support_statement(index, item)
            for index, item in enumerate(recorded, 1)
            if isinstance(item, Mapping)
        )
    lines.extend(f"Limitation: {item}" for item in _text_items(value.get("limitations")))
    lines.extend(_text_items(value.get("qualifications")))
    if any(key in value for key in ("scoring_policy", "integrated_evidence", "planning_mode")):
        lines.append(pxrf_scoring_description(value))
    return [
        *lines,
        *(line for child in value.values() for line in _qualifications(child, location=location)),
    ]


def _mapping_rows(value: Any, key: str) -> list[Mapping[str, Any]]:
    rows = value.get(key) if isinstance(value, Mapping) else None
    # Large row lists are recorded as summarised tables whose first rows sit under "rows".
    if isinstance(rows, Mapping) and isinstance(rows.get("rows"), list | tuple):
        rows = rows["rows"]
    return (
        [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list | tuple) else []
    )


def write_run_report(
    path: str | Path,
    *,
    project_name: str,
    run_id: str,
    epsg: int | None,
    phases: Sequence[Mapping[str, Any]],
    artifacts: Sequence[Mapping[str, Any]],
    facts: Sequence[Mapping[str, Any]] = (),
    gaps: Sequence[str] = (),
) -> Path:
    """Summarize caller-verified run records and canonical facts without reading raw inputs."""
    phase_summaries = []
    for phase in phases:
        summary = {
            key: phase[key]
            for key in (
                "phase_id",
                "id",
                "name",
                "status",
                "execution_mode",
                "execution_status",
                "evidence_status",
                "advance_allowed",
                "qaqc_passed",
                "qaqc_pending",
                "gate",
                "qualification",
                "qualifications",
                "error",
            )
            if key in phase
        }
        if "outputs" in phase or "output_artifacts" in phase:
            outputs = phase.get("outputs", phase.get("output_artifacts"))
            summary["output_count"] = len(outputs) if isinstance(outputs, list | tuple) else None
        failures = phase.get("ingest_failures")
        if isinstance(failures, list | tuple) and failures:
            summary["ingest_failure_count"] = len(failures)
            summary["ingest_failure_reasons"] = list(
                dict.fromkeys(
                    str(failure.get("error") or "Ingestion failure reason unrecorded")
                    if isinstance(failure, Mapping)
                    else str(failure)
                    for failure in failures
                )
            )
        phase_summaries.append(summary)

    def has_payload(value: Any) -> bool:
        if isinstance(value, Mapping):
            return any(
                has_payload(child)
                for key, child in value.items()
                if key not in {"title", "record_location"}
            )
        if isinstance(value, list | tuple):
            return any(has_payload(child) for child in value)
        if isinstance(value, str):
            return bool(value.strip())
        return value is not None

    canonical_facts = tuple(fact for fact in facts if has_payload(fact))
    sections = [
        Section(
            "Run evidence and limitations",
            (
                Paragraph(
                    "Observations, derived results, model predictions, interpretations and design "
                    "assumptions retain their source roles. Screening concentrations are not interval "
                    "grades; scores are not calibrated discovery probabilities. Inversion fit and "
                    "rendered geometry do not establish geological uniqueness or economic viability."
                ),
                Bullets(
                    tuple(gaps)
                    or (
                        "No additional delivery gaps were supplied; the phase and source qualifications below still apply.",
                    )
                ),
            ),
        ),
        Section(
            "Executed operations",
            tuple(
                Table(("Recorded field", "Recorded value"), tuple(_fact_rows(phase)))
                for phase in phase_summaries
            )
            or (Paragraph("No executed operations were supplied."),),
        ),
    ]
    for index, fact in enumerate(canonical_facts, 1):
        heading = str(fact.get("title") or f"Canonical scientific result {index}")
        location = str(fact.get("record_location") or "the referenced canonical artifact")
        payload = {
            key: value for key, value in fact.items() if key not in {"title", "record_location"}
        }
        qualifications = tuple(dict.fromkeys(_qualifications(payload, location=location)))
        sections.append(
            Section(
                heading,
                (
                    Bullets(qualifications),
                    Table(
                        ("Recorded field / unit", "Recorded value"),
                        tuple(_fact_rows(payload, location=location, omit=_BULLET_FIELDS)),
                    ),
                ),
            )
        )
    if not canonical_facts:
        sections.append(
            Section(
                "Scientific results",
                (
                    Paragraph(
                        "No classified canonical scientific facts were supplied. The artifact inventory alone does not establish a scientific finding."
                    ),
                ),
            )
        )
    sections.append(
        Section(
            "Verified scientific artifacts",
            (
                Table(
                    ("Artifact / source", "Identity and recorded role"),
                    tuple(
                        (
                            str(item.get("path", "unrecorded")),
                            f"SHA256 {item.get('sha256', 'unrecorded')}; {item.get('size_bytes', 'unrecorded')} bytes; "
                            f"phase {item.get('phase_id', 'unrecorded')}; role {item.get('role', 'unrecorded')}",
                        )
                        for item in artifacts
                    ),
                ),
            ),
        )
    )
    bundled_images: set[Path] = set()
    for artifact in artifacts:
        if artifact.get("role") != "scientific_figures":
            continue
        relative = Path(str(artifact.get("path", "")))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Report figures must use portable delivery-relative paths")
        bundle = Path(path).parent / relative
        pages, qualifications = pdf_map.read_figure_bundle(bundle)
        bundled_images.update(pdf_map.figure_bundle_dependencies(bundle))
        if qualifications:
            sections.append(Section("Scientific figure qualifications", (Bullets(qualifications),)))
        sections.append(Section("Scientific figures", pages))
    for artifact in artifacts:
        if artifact.get("role") != "figure":
            continue
        relative = Path(str(artifact.get("path", "")))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Report figures must use portable delivery-relative paths")
        if relative.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            continue
        if (Path(path).parent / relative).resolve() in bundled_images:
            continue
        from PIL import Image

        with Image.open(Path(path).parent / relative) as original:
            image = original.convert("RGBA")
            image.thumbnail(
                (REPORT_FIGURE_LONG_EDGE, REPORT_FIGURE_LONG_EDGE), Image.Resampling.LANCZOS
            )
            alpha = image.getchannel("A").tobytes()
            rgb = image.convert("RGB")
            sections.append(
                Section(
                    "Scientific figure",
                    (
                        Figure(
                            pdf_map.PdfImage(
                                image.width,
                                image.height,
                                rgb.tobytes(),
                                alpha=alpha
                                if alpha != b"\xff" * (image.width * image.height)
                                else None,
                            ),
                            str(artifact.get("caption") or relative.as_posix()),
                        ),
                    ),
                )
            )
    return write_report(
        Report(
            title=f"{project_name} | Scientific run report",
            subtitle=(
                f"Run {run_id}",
                f"CRS EPSG:{epsg}" if epsg is not None else "CRS unrecorded",
            ),
            sections=tuple(sections),
        ),
        path,
    )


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
        start_y: float = 494,
        bottom: float = 70,
        render_text: Callable[[float, float, str, float], str] = pdf_map.pdf_text,
    ) -> None:
        self.header = header
        self.first_page = first_page
        self.heading = heading
        self.columns = columns
        self.intro = intro
        self.start_y, self.bottom, self.render_text = start_y, bottom, render_text
        self.completed: list[pdf_map.PdfPage] = []
        self.content: list[str] = []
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
        self.images: Mapping[str, pdf_map.PdfImage] = {}
        if self.heading:
            self.content.append(pdf_map.pdf_text(48, 516, self.heading, 11))
        self.y = self.start_y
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
                self.new_page()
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
        if self.y - height < self.bottom:
            self.new_page()

    def new_page(self, content: list[str] | None = None) -> None:
        self.completed.append(pdf_map.PdfPage(content="\n".join(self.content), images=self.images))
        self._start()
        if content is not None:
            self.content = content

    def text(
        self,
        text: str,
        *,
        x: float = 48,
        width: float | None = None,
        size: float = 8,
        gap: float = 4,
        characters: int | None = None,
        leading: float | None = None,
        paginate: bool = True,
        keep: bool = False,
    ) -> None:
        available = 804 - x if width is None else min(width, 804 - x)
        leading = size * 1.45 if leading is None else leading
        for paragraph in [str(text)] if characters else str(text).splitlines() or [""]:
            lines = (
                textwrap.wrap(paragraph, width=characters)
                if characters
                else _glyph_lines(paragraph, width=available, size=size)
            )
            height = leading * len(lines)
            if keep and self.y < self.start_y and self.start_y - height >= self.bottom:
                self.ensure(height)
            for line in lines:
                if paginate:
                    # Character-wrapped reports place the baseline at the floor; glyph layouts
                    # reserve the next line's full height to keep their original page breaks.
                    self.ensure(0 if characters else leading)
                self.content.append(self.render_text(x, self.y, line, size))
                self.y -= leading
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
        return [*self.completed, pdf_map.PdfPage("\n".join(self.content), self.images)]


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


def pxrf_scoring_description(metadata):
    """Describe the policy that produced the recorded search, including legacy runs."""
    policy = metadata.get("scoring_policy", {})
    if (
        metadata.get("planning_mode") == "conceptual_surface"
        or policy.get("purpose") == "conceptual_surface"
    ):
        return (
            "pXRF and laboratory observations satisfying the declared relative field-screening "
            "requirements contribute to surface-site priority. These requirements include source "
            "identity, coordinates, units, instrument, sample family and routine or field role. "
            "Anomalies are evaluated within separate population, instrument, sample-family, method "
            "and unit groups. Utility counts distinct anomalous XY stations within the configured "
            "radius; element coverage and anomaly strength provide small tie-breaks. Coincident "
            "samples, instruments and copied exports do not add station support; element channels "
            "remain correlated. This diagnostic field-screening priority remains on HOLD and does "
            "not establish independent assay confirmation, interval grade or discovery probability."
        )
    included = policy.get("pxrf_contributes", metadata.get("integrated_evidence"))
    if included is True:
        pxrf_weight = float(policy.get("pxrf_weight", 10))
        lab_weight = float(policy.get("laboratory_weight", 20))
        stations = int(policy.get("station_saturation_count", 3))
        return (
            f"pXRF can contribute up to {pxrf_weight:g} surface-chemistry utility points from "
            f"anomalous eligible stations, saturating at {stations} stations. Laboratory evidence "
            f"can contribute up to {lab_weight:g} points; the larger method contribution is used, "
            "so the methods are not added as independent confirmations. Station counts alone do "
            "not establish a contribution; the recorded surface contribution combines these methods. "
            "This heuristic is not calibrated to grade or discovery probability."
        )
    if included is False:
        return "pXRF is screening context and does not enter the score for this search."
    return (
        "The pXRF scoring policy was not recorded for this search; sample counts do not establish "
        "whether pXRF entered the score."
    )


def surface_chemistry_description(row):
    value = getattr(row, "surface_contribution", None)
    if value is None:
        return "Surface-chemistry contribution was not recorded in the collar table."
    if getattr(row, "planning_mode", None) == "conceptual_surface":
        stations = getattr(row, "screening_support_stations", None)
        support = (
            f", supported by {stations:g} distinct anomalous XY stations"
            if stations is not None
            else ""
        )
        return (
            f"Recorded field-screening site utility: {value:g}{support}. "
            "This station-based priority is not an assay prediction."
        )
    return (
        f"Recorded surface-chemistry utility contribution: {value:g}. "
        "This combined method contribution is not an assay prediction."
    )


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
