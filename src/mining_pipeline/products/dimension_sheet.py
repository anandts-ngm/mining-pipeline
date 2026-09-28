"""One sheet per 3-D inversion with the five numbers a geologist asks for first.

The drill-target report carries everything about every body; this carries only depth from
surface to the body, thickness, length, width and volume, one table per inversion method, so
the answer to "how deep and how big" does not have to be found inside nineteen pages.

Every number is an interpreted geophysical estimate read from an isosurface of a smooth,
non-unique model, and each is printed with the band it spans across the bracketing thresholds
that defined the body. The band is the estimate; the single value is where to start reading.
Nothing here is re-derived - the rows come from the target-geometry table, so this sheet and
the target report cannot disagree.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mining_pipeline.products import pdf_map
from mining_pipeline.products.target_report import (
    PAGE_HEIGHT,
    PAGE_WIDTH,
    _header,
    _million_band,
    _million_m3,
    _number,
    _rule,
    _value_with_band,
    _wrapped,
)

__all__ = ["DimensionSheet", "METHODS", "write_dimension_sheet"]

#: Which bodies belong to which method, from the tag inside the target id, and how the
#: method is named on its page. Depth caveats differ by physics, so each method states its own.
METHODS: tuple[tuple[str, str, str, str], ...] = (
    (
        "MVI",
        "3-D magnetic vector inversion (MVI)",
        "magnetisation amplitude, A/m",
        "Magnetic depth is the depth of a magnetisation contrast in a smooth model; the body's top "
        "is where the smoothed amplitude crosses the threshold, not a lithological contact. A "
        "surface-reaching top (0 m) means the contrast persists to the top cell, not that rock "
        "outcrops. B-prefixed bodies come from the flown (UAV) blocks, G-prefixed from the "
        "walking-magnetometer blocks, whose sensor 2 m above ground resolves shallower, smaller "
        "sources over the same lines.",
    ),
    (
        "IP3D",
        "3-D induced polarisation inversion (joint DC/IP)",
        "chargeability, mV/V",
        "Electrical depth is set by the electrode separation and the resistivity structure above "
        "the body; a chargeable body's base is the least-constrained of these numbers. Between "
        "IP lines the model is regularisation unless the DOI index says otherwise - read the "
        "DOI-constrained fraction beside each body.",
    ),
    (
        "SCALAR",
        "3-D scalar susceptibility inversion",
        "susceptibility, SI",
        "Same magnetic caveat as the MVI sheet; the scalar model assumes induced magnetisation "
        "only, so where remanence matters the MVI body is the one to trust.",
    ),
)

_COLUMNS: tuple[tuple[str, float], ...] = (
    ("Target", 48),
    ("Depth to top (m)", 118),
    ("Depth to bottom (m)", 208),
    ("Thickness (m)", 306),
    ("Length (m)", 392),
    ("Width (m)", 478),
    ("Vertical extent (m)", 560),
    ("Volume (Mm3)", 652),
    ("Peak", 742),
    ("DOI ok", 775),
)


@dataclass(frozen=True)
class DimensionSheet:
    path: Path
    pages: int
    bodies_by_method: dict[str, int]
    figure_pages: int = 0


def method_of(target_id: str) -> str | None:
    """``MVI``, ``SCALAR`` or ``IP3D`` from a target id such as ``B02-MVI-03`` or ``IP3D-01``."""

    parts = str(target_id).split("-")
    if not parts:
        return None
    if parts[0] == "IP3D":
        return "IP3D"
    return parts[1] if len(parts) > 1 and parts[1] in {"MVI", "SCALAR"} else None


def _method_pages(
    title: str,
    subtitle: str,
    method: str,
    heading: str,
    quantity: str,
    caveat: str,
    rows: Sequence[Mapping[str, Any]],
    first_page: int,
    context: str = "",
    body_lines: Mapping[str, str] | None = None,
) -> list[pdf_map.PdfPage]:
    pages: list[pdf_map.PdfPage] = []
    rows_per_page = 18
    ordered = sorted(rows, key=lambda r: -float(r.get("volume_m3") or 0.0))
    for start in range(0, max(len(ordered), 1), rows_per_page):
        chunk = ordered[start : start + rows_per_page]
        content = _header(title, subtitle, first_page + len(pages))
        content.append(
            pdf_map.pdf_text(48, 516, heading + (f" - {context}" if context else ""), 11)
        )
        content.append(
            pdf_map.pdf_text(
                48,
                503,
                f"{len(rows)} body(ies), {quantity}; largest first. Each cell reads value "
                "(low-high across the bracketing thresholds). Depths are below ground at the body.",
                7.5,
            )
        )
        y = 486.0
        for name, x in _COLUMNS:
            content.append(pdf_map.pdf_text(x, y, name, 7.5))
        _rule(content, y - 5)
        y -= 18
        if not chunk:
            content.append(
                pdf_map.pdf_text(
                    48, y, "No body of this method meets the reporting threshold.", 8.5
                )
            )
        for row in chunk:
            band = _million_band(row)
            volume = (
                f"{_million_m3(row.get('volume_m3'))} ({band})"
                if band
                else _million_m3(row.get("volume_m3"))
            )
            doi = row.get("doi_constrained_fraction")
            cells = (
                str(row.get("target_id") or "-"),
                _value_with_band(row, "depth_to_top_m"),
                _value_with_band(row, "depth_to_bottom_m"),
                _value_with_band(row, "true_thickness_m"),
                _value_with_band(row, "length_m"),
                _value_with_band(row, "width_m"),
                _value_with_band(row, "vertical_extent_m"),
                volume,
                _number(row.get("value_max"), 2 if method != "IP3D" else 1),
                _number(doi, 2) if doi is not None else "-",
            )
            for (_name, x), text in zip(_COLUMNS, cells, strict=True):
                content.append(pdf_map.pdf_text(x, y, text, 6.8))
            y -= 15
        _rule(content, y + 6)
        y = _wrapped(content, 48, y - 10, caveat, width=160, size=7.5)
        y = _wrapped(
            content,
            48,
            y - 4,
            "Thickness is the true thickness across the body's short axis; vertical extent is "
            "top to bottom. 'DOI ok' is the share of the body's cells the data constrain by the "
            "depth-of-investigation index - 1.00 means the mask kept only data-constrained cells, "
            "which is how these tables are built. Peak is the largest model value inside the body.",
            width=160,
            size=7.5,
        )
        attribution = _line_attribution(chunk, body_lines)
        if attribution:
            _wrapped(content, 48, y - 4, attribution, width=160, size=7.5)
        pages.append(pdf_map.PdfPage(content="\n".join(content)))
    return pages


#: Page placement of the two images on a figure page (points): the body drawing above the
#: caption, the data graphs below it. Both keep their 10-inch-wide aspect ratio.
_BODY_IMAGE = (48.0, 236.0, 716.0, 272.0)
_GRAPH_IMAGE = (48.0, 50.0, 716.0, 172.0)


def _image_commands(name: str, box: tuple[float, float, float, float]) -> list[str]:
    x, y, width, height = box
    return ["q", f"{width:.3f} 0 0 {height:.3f} {x:.3f} {y:.3f} cm", f"/{name} Do", "Q"]


def _line_attribution(
    rows: Sequence[Mapping[str, Any]], body_lines: Mapping[str, str] | None
) -> str:
    """Which measured line each body on this page stands on, as one sentence.

    A 3-D inversion of three lines puts model everywhere between them, so the line a body sits
    on - or the distance to the nearest one - is what says whether it rests on readings or on
    regularisation. The phrases come from the caller, which holds the line geometry.
    """

    if not body_lines:
        return ""
    parts = [
        f"{row.get('target_id')} {body_lines[str(row.get('target_id') or '')]}"
        for row in rows
        if str(row.get("target_id") or "") in body_lines
    ]
    if not parts:
        return ""
    return "Which line each body stands on: " + "; ".join(parts) + "."


def _caption(row: Mapping[str, Any]) -> str:
    band = _million_band(row)
    volume = _million_m3(row.get("volume_m3")) + (f" ({band})" if band else "")
    return (
        f"Depth to top {_value_with_band(row, 'depth_to_top_m')} m | depth to bottom "
        f"{_value_with_band(row, 'depth_to_bottom_m')} m | thickness "
        f"{_value_with_band(row, 'true_thickness_m')} m | length "
        f"{_value_with_band(row, 'length_m')} m | width {_value_with_band(row, 'width_m')} m | "
        f"volume {volume} Mm3. Each value (low-high across the bracketing thresholds)."
    )


def _figure_page(
    title: str,
    subtitle: str,
    heading: str,
    row: Mapping[str, Any],
    body_image: pdf_map.PdfImage,
    graphs: pdf_map.PdfImage | None,
    page_number: int,
    line_note: str = "",
) -> pdf_map.PdfPage:
    target_id = str(row.get("target_id") or "-")
    content = _header(title, subtitle, page_number)
    content.append(
        pdf_map.pdf_text(
            48, 522, f"{target_id} - {heading}" + (f", {line_note}" if line_note else ""), 11
        )
    )
    content.append(
        pdf_map.pdf_text(
            48,
            510,
            "The body as the table measured it, drawn three ways with its dimensions as lines: "
            "length along the long principal axis, width along the intermediate, thickness "
            "across the short one, depth from the ground surface to the shallowest cell.",
            7,
        )
    )
    images: dict[str, pdf_map.PdfImage] = {"Im1": body_image}
    content.extend(_image_commands("Im1", _BODY_IMAGE))
    content.append(pdf_map.pdf_text(48, 226, _caption(row), 7))
    if graphs is not None:
        images["Im2"] = graphs
        content.extend(_image_commands("Im2", _GRAPH_IMAGE))
    else:
        content.append(
            pdf_map.pdf_text(
                48, 130, "Data graphs unavailable: the inversion's residual file was not found.", 8
            )
        )
    return pdf_map.PdfPage(content="\n".join(content), images=images)


def write_dimension_sheet(
    path: Path,
    *,
    title: str,
    subtitle: str,
    bodies: Sequence[Mapping[str, Any]],
    methods: Sequence[str] = ("MVI", "IP3D"),
    body_cells: Mapping[str, Any] | None = None,
    sources: Any | None = None,
    body_lines: Mapping[str, str] | None = None,
    method_context: Mapping[str, str] | None = None,
) -> DimensionSheet:
    """Write one table per method with depth, thickness, length, width and volume.

    With ``body_cells`` (the target table's body archive, id -> :class:`BodyCells`) every body
    also gets a figure page: the body drawn with its dimensions as lines, and, when ``sources``
    (a :class:`products.body_figures.FigureSources`) can find the inversion's residual file, the
    data graphs of the fit it came from.

    ``body_lines`` maps a target id to the phrase naming the survey line it stands on, and
    ``method_context`` a method tag to what its heading should add - for the 3-D IP inversion,
    which lines were inverted together.
    """

    pages: list[pdf_map.PdfPage] = []
    counts: dict[str, int] = {}
    figure_rows: list[tuple[str, Mapping[str, Any]]] = []
    for tag, heading, quantity, caveat in METHODS:
        if tag not in methods:
            continue
        rows = [row for row in bodies if method_of(str(row.get("target_id") or "")) == tag]
        counts[tag] = len(rows)
        pages.extend(
            _method_pages(
                title,
                subtitle,
                tag,
                heading,
                quantity,
                caveat,
                rows,
                len(pages) + 1,
                context=(method_context or {}).get(tag, ""),
                body_lines=body_lines,
            )
        )
        figure_rows.extend(
            (heading, row) for row in sorted(rows, key=lambda r: -float(r.get("volume_m3") or 0.0))
        )
    figures = 0
    if body_cells:
        from mining_pipeline.products import body_figures

        for heading, row in figure_rows:
            target_id = str(row.get("target_id") or "")
            cells = body_cells.get(target_id)
            if cells is None:
                continue
            image = body_figures.body_figure(row, cells, method=method_of(target_id) or "")
            graphs = sources.graphs_for(target_id) if sources is not None else None
            pages.append(
                _figure_page(
                    title,
                    subtitle,
                    heading,
                    row,
                    image,
                    graphs,
                    len(pages) + 1,
                    line_note=(body_lines or {}).get(target_id, ""),
                )
            )
            figures += 1
    written = pdf_map.write_pdf_document(
        Path(path), pages, page_width=PAGE_WIDTH, page_height=PAGE_HEIGHT
    )
    return DimensionSheet(
        path=written, pages=len(pages), bodies_by_method=counts, figure_pages=figures
    )
