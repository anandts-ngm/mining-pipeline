"""The drill-target report: what an inversion can be asked for, on the page, with its bands.

A target table is the most persuasive document an exploration programme produces and the
easiest to misread. Every number in it is computable to arbitrary precision from a voxel
model, and none of it is a measurement of rock. So this report is built around the distinction
rather than around the numbers: the first page states what a 3-D inversion gives, what a
single 2.5-D section cannot give, and that the whole table is interpretation - and every sheet
after it repeats the band beside the value, because the band is the estimate.

Written with the repository's own PDF writer, like the magnetic atlas it sits beside, so it
needs neither matplotlib nor ReportLab and its bytes depend only on its content.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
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
    "* Diagnostic only: the inversion behind this target missed its fit target, lost its "
    "requested depth of investigation, or records no fit result. It is drawn so the model can "
    "be inspected; it is not a drill target."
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


def _wrapped(content: list[str], x: float, y: float, text: str, *, width: int, size: float):
    for line in textwrap.wrap(str(text), width):
        content.append(pdf_map.pdf_text(x, y, line, size))
        y -= size * 1.45
    return y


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


def _cover_page(title: str, subtitle: str, summary: Sequence[str]) -> pdf_map.PdfPage:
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
        y2 = _wrapped(content, 438, y2, f"-  {item}", width=52, size=8.5) - 3
    y2 -= 8
    content.append(pdf_map.pdf_text(430, y2, "and you cannot get", 11))
    y2 -= 18
    for item in NOT_FROM_2D:
        y2 = _wrapped(content, 438, y2, f"-  {item}", width=52, size=8.5) - 3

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
    _wrapped(content, 60, boxed - 38, KEY_POINT, width=140, size=8.5)

    y3 = boxed - height - 20
    for line in summary:
        y3 = _wrapped(content, 48, y3, line, width=150, size=8.5) - 2
    return pdf_map.PdfPage(content="\n".join(content))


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
            width=150,
            size=7.5,
        )
        if any(_diagnostic(row) for row in chunk):
            y = _wrapped(content, 48, y - 4, DIAGNOSTIC_NOTE, width=150, size=7.5)
        if any(row.get("decision_use") != "eligible" and not _diagnostic(row) for row in chunk):
            _wrapped(content, 48, y - 4, UNASSESSED_NOTE, width=150, size=7.5)
        pages.append(pdf_map.PdfPage(content="\n".join(content)))
    return pages


def _detail_page(
    title: str,
    subtitle: str,
    row: Mapping[str, Any],
    page_number: int,
    overlaps: Sequence[Mapping[str, Any]],
) -> pdf_map.PdfPage:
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

    y = 300.0
    _rule(content, y + 12)
    content.append(pdf_map.pdf_text(48, y, "Peak and mean value", 9))
    content.append(
        pdf_map.pdf_text(
            190,
            y,
            f"max {_number(row.get('value_max'), 4)} / mean {_number(row.get('value_mean'), 4)} "
            f"{row.get('unit', '')}  ({row.get('quantity', '')})",
            8,
        )
    )
    y -= 18
    content.append(pdf_map.pdf_text(48, y, "Where the body ends", 9))
    y = _wrapped(content, 190, y, str(row.get("level_basis") or "-"), width=104, size=7.5)
    y -= 6
    content.append(pdf_map.pdf_text(48, y, "Band basis", 9))
    y = _wrapped(content, 190, y, str(row.get("band_basis") or "-"), width=104, size=7.5)
    y -= 6

    mine = [item for item in overlaps if item.get("volume_target_id") == target_id]
    content.append(pdf_map.pdf_text(48, y, "IP agreement", 9))
    if not mine:
        y = _wrapped(
            content,
            190,
            y,
            "No inverted IP line crosses this body. That is an absence of coverage, not a "
            "negative result.",
            width=104,
            size=7.5,
        )
    for item in mine:
        y = _wrapped(
            content,
            190,
            y,
            f"{item.get('section_target_id')} on line {item.get('line_id')}: "
            f"{item.get('shared_cells')} shared cell(s) over "
            f"{_number(item.get('along_from_m'))}-{_number(item.get('along_to_m'))} m along the "
            f"line at {_number(item.get('depth_from_m'))}-{_number(item.get('depth_to_m'))} m "
            f"depth; body centroid "
            f"{_number(item.get('body_centroid_distance_to_line_m'), 1)} m from the line. "
            f"{_overlap_qualification(item)}",
            width=104,
            size=7.5,
        )
        y -= 3
    y -= 8
    content.append(pdf_map.pdf_text(48, y, "Depth caveat", 9))
    y = _wrapped(
        content, 190, y, str(row.get("depth_caveat") or MAGNETIC_LIMIT), width=104, size=7.5
    )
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
        y -= 12
        content.extend(
            [
                "0.98 0.93 0.90 rg",
                f"48 {y - 30:.1f} 746 42 re f",
                "0.6 0.3 0.25 RG",
                "0.8 w",
                f"48 {y - 30:.1f} 746 42 re S",
                "0 0 0 rg",
            ]
        )
        _wrapped(content, 60, y, warning, width=140, size=7.5)
        y -= 36
    return pdf_map.PdfPage(content="\n".join(content))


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


def _zone_page(
    title: str, subtitle: str, zones: Sequence[Mapping[str, Any]], page_number: int
) -> pdf_map.PdfPage:
    """The 2.5-D lines, with the three fields they cannot supply named as such."""

    content = _header(title, subtitle, page_number)
    content.append(pdf_map.pdf_text(48, 516, "IP chargeable zones - 2.5-D sections", 11))
    content.append(
        pdf_map.pdf_text(
            48,
            503,
            "One line resolves its own vertical plane. Length, strike and volume are absent "
            "below because they are not estimable from it.",
            7.5,
        )
    )
    y = 486.0
    for heading, x in _ZONE_COLUMNS:
        content.append(pdf_map.pdf_text(x, y, heading, 7.5))
    _rule(content, y - 5)
    y -= 18
    if not zones:
        content.append(pdf_map.pdf_text(48, y, "No inverted IP line covers this area.", 8.5))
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
        for (_heading, x), text in zip(_ZONE_COLUMNS, cells, strict=True):
            content.append(pdf_map.pdf_text(x, y, text, 6.6))
        y -= 15
    _rule(content, y + 6)
    if any(_diagnostic(row) for row in zones):
        y = _wrapped(content, 48, y - 4, DIAGNOSTIC_NOTE, width=150, size=7.5)
    if any(row.get("decision_use") != "eligible" and not _diagnostic(row) for row in zones):
        y = _wrapped(content, 48, y - 4, UNASSESSED_NOTE, width=150, size=7.5)
    y -= 10
    content.append(pdf_map.pdf_text(48, y, "Not estimable from one line", 10))
    y -= 16
    for item in NOT_FROM_2D:
        y = _wrapped(content, 56, y, f"-  {item}", width=150, size=8) - 2
    return pdf_map.PdfPage(content="\n".join(content))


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


def _overlap_page(
    title: str, subtitle: str, overlaps: Sequence[Mapping[str, Any]], page_number: int
) -> pdf_map.PdfPage:
    """Where a magnetic body and a chargeable zone describe the same ground."""

    content = _header(title, subtitle, page_number)
    content.append(pdf_map.pdf_text(48, 516, "MVI / IP overlap", 11))
    y = _wrapped(
        content,
        48,
        503,
        "Reported as the part of the section that falls inside the body, never as a shared "
        "volume: a 2.5-D section has no width to share, so an intersection volume would be "
        "manufactured. Source fit and local depth support qualify each intersection. Different "
        "inversions of the same readings provide consistency, not independent corroboration.",
        width=150,
        size=7.5,
    )
    y -= 6
    for heading, x in _OVERLAP_COLUMNS:
        content.append(pdf_map.pdf_text(x, y, heading, 7.5))
    _rule(content, y - 5)
    y -= 18
    if not overlaps:
        content.append(
            pdf_map.pdf_text(
                48, y, "No interpreted body is crossed by an inverted IP line in this area.", 8.5
            )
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
        for (_heading, x), text in zip(_OVERLAP_COLUMNS, cells, strict=True):
            content.append(pdf_map.pdf_text(x, y, text, 6.8))
        y -= 15
        y = _wrapped(content, 48, y, _overlap_qualification(row), width=150, size=6.8) - 6
    return pdf_map.PdfPage(content="\n".join(content))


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


def _pick_page(
    title: str, subtitle: str, picks: Sequence[Mapping[str, Any]], page_number: int
) -> pdf_map.PdfPage:
    """2-D map anomalies: position and footprint, and nothing about depth.

    This is the weakest of the three tiers and the one most often quoted as though it were the
    strongest. A pick is a place on a map where a field is anomalous; it has no depth, no
    thickness and no volume, and the page says so beside the table rather than after it.
    """

    content = _header(title, subtitle, page_number)
    content.append(
        pdf_map.pdf_text(48, 516, "2-D map anomalies - picks from the gridded field", 11)
    )
    y = _wrapped(
        content,
        48,
        503,
        "Position and lateral extent only. No depth, thickness, dip or volume is claimed for "
        "any row here - those require a model of the ground below the surface, and a picked "
        "map anomaly is not one.",
        width=150,
        size=7.5,
    )
    y -= 4
    for heading, x in _PICK_COLUMNS:
        content.append(pdf_map.pdf_text(x, y, heading, 7.5))
    _rule(content, y - 5)
    y -= 18
    if not picks:
        content.append(pdf_map.pdf_text(48, y, "No anomaly pick covers this area.", 8.5))
    for row in list(picks)[:20]:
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
        for (_heading, x), text in zip(_PICK_COLUMNS, cells, strict=True):
            content.append(pdf_map.pdf_text(x, y, text, 6.8))
        y -= 15
    _rule(content, y + 6)
    y -= 12
    content.append(pdf_map.pdf_text(48, y, "A map pick cannot give you", 10))
    y -= 16
    for item in NOT_FROM_MAP:
        y = _wrapped(content, 56, y, f"-  {item}", width=150, size=8) - 2
    return pdf_map.PdfPage(content="\n".join(content))


def _basis_page(
    title: str, subtitle: str, page_number: int, basis: Sequence[str]
) -> pdf_map.PdfPage:
    """How every number was arrived at, and the two limits that bound all of them."""

    content = _header(title, subtitle, page_number)
    content.append(pdf_map.pdf_text(48, 516, "Basis and limits", 11))
    y = 494.0
    for heading, body in (
        ("Magnetic depth is not electrical depth", MAGNETIC_LIMIT),
        ("A magnetisation vector is not a geological dip", VECTOR_LIMIT),
    ):
        content.append(pdf_map.pdf_text(48, y, heading, 9.5))
        y = _wrapped(content, 48, y - 15, body, width=150, size=8) - 12
    if basis:
        content.append(pdf_map.pdf_text(48, y, "How this area's numbers were cut", 9.5))
        y -= 15
        for line in basis:
            y = _wrapped(content, 48, y, line, width=150, size=8) - 4
    return pdf_map.PdfPage(content="\n".join(content))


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
    pages = [_cover_page(title, subtitle, summary)]
    pages.extend(_register_pages(title, subtitle, ordered, len(pages) + 1))
    detailed: list[str] = []
    for row in ordered[: max(int(detail_limit), 0)]:
        pages.append(_detail_page(title, subtitle, row, len(pages) + 1, overlaps))
        detailed.append(str(row.get("target_id") or ""))
    pages.append(_zone_page(title, subtitle, list(zones), len(pages) + 1))
    pages.append(_pick_page(title, subtitle, list(picks), len(pages) + 1))
    batch: list[Mapping[str, Any]] = []
    used_height = 0.0
    for overlap in overlaps:
        height = 21.0 + len(textwrap.wrap(_overlap_qualification(overlap), 150)) * 6.8 * 1.45
        if batch and used_height + height > 400:
            pages.append(_overlap_page(title, subtitle, batch, len(pages) + 1))
            batch, used_height = [], 0.0
        batch.append(overlap)
        used_height += height
    if batch or not overlaps:
        pages.append(_overlap_page(title, subtitle, batch, len(pages) + 1))
    pages.append(_basis_page(title, subtitle, len(pages) + 1, basis))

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
