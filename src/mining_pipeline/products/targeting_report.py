"""The rock-chip targeting report: each evidence line on its own page, then the markers.

A fused target map is persuasive and easy to misread. Showing only the final markers invites the
reader to take the coincidence on trust, so this report puts each evidence line on a page of its
own first - the assays, the magnetic bodies, the iron-oxide staining - and only then the sites
where they agree. A reader who disagrees with a marker can see exactly which line put it there.

The pages deliberately show **coverage as well as content**. A line that did not reach a place is
not a line that found nothing there, and on a map those two look identical unless the extent of
each survey is drawn. Every page therefore carries the licence outline and, where it matters, the
footprint of the survey that page is about.

Built on the repository's own PDF writer, so it needs neither matplotlib nor ReportLab and its
bytes depend only on its content.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path

from mining_pipeline.core import pdf_map

__all__ = ["TargetingReport", "write_targeting_report"]

PAGE_WIDTH, PAGE_HEIGHT = 842.0, 595.0
FOOTER = (
    "Interpreted evidence, not measured geology - every marker is a place to sample, not a result."
)

#: Panel geometry shared by every map page, leaving room for the legend column on the right.
MAP_LEFT, MAP_BOTTOM, MAP_WIDTH, MAP_HEIGHT = 44.0, 64.0, 560.0, 430.0
LEGEND_X = 620.0

RGB = tuple[float, float, float]
TARGET_RED: RGB = (0.85, 0.10, 0.10)
SAMPLE_AMBER: RGB = (0.95, 0.72, 0.05)
SAMPLE_GREY: RGB = (0.62, 0.62, 0.62)
BODY_PURPLE: RGB = (0.62, 0.25, 0.70)
FERRIC_ORANGE: RGB = (0.80, 0.32, 0.08)
OUTLINE: RGB = (0.20, 0.20, 0.20)


@dataclass(frozen=True)
class TargetingReport:
    """The written report and what it was able to show."""

    path: Path
    pages: int
    targets: int
    notes: tuple[str, ...]


def _text(x: float, y: float, value: str, size: float) -> str:
    return pdf_map.pdf_text(x, y, value, size)


def _header(title: str, subtitle: str, page: int, total: int) -> list[str]:
    return [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        _text(44, 560, title, 15),
        "0.35 0.35 0.35 rg",
        _text(44, 544, subtitle, 8.5),
        _text(PAGE_WIDTH - 110, 560, f"Page {page} of {total}", 8.5),
        "0 0 0 rg",
    ]


def _footer(note: str = FOOTER) -> list[str]:
    return ["0.35 0.35 0.35 rg", _text(44, 30, note, 7.5), "0 0 0 rg"]


def _legend(entries: list[tuple[str, RGB, str]], y_start: float = 500.0) -> list[str]:
    """A legend column: swatch, label, and what the layer does not tell you."""

    commands: list[str] = []
    y = y_start
    for label, colour, caveat in entries:
        red, green, blue = colour
        commands += [
            f"{red:g} {green:g} {blue:g} rg",
            f"{LEGEND_X:.1f} {y - 6:.1f} 9 9 re f",
            "0 0 0 rg",
            _text(LEGEND_X + 14, y, label, 8.5),
        ]
        y -= 12
        if caveat:
            commands.append("0.40 0.40 0.40 rg")
            for line in textwrap.wrap(caveat, 30):
                commands.append(_text(LEGEND_X + 14, y, line, 6.8))
                y -= 8.4
            commands.append("0 0 0 rg")
        y -= 8
    return commands


def _draw(geometries, frame, colour: RGB, *, fill: bool, width: float = 0.7) -> list[str]:
    commands = [
        f"{colour[0]:g} {colour[1]:g} {colour[2]:g} RG",
        f"{colour[0]:g} {colour[1]:g} {colour[2]:g} rg",
        f"{width:g} w",
        "[] 0 d",
    ]
    for geometry in geometries:
        if geometry is None or geometry.is_empty:
            continue
        commands.extend(pdf_map._geometry_commands(geometry, frame.transform, fill=fill))
    return commands


def _dots(points, frame, colour: RGB, radius: float, *, fill: bool = True) -> list[str]:
    commands = [
        f"{colour[0]:g} {colour[1]:g} {colour[2]:g} RG",
        f"{colour[0]:g} {colour[1]:g} {colour[2]:g} rg",
        "0.5 w",
    ]
    for geometry in points:
        if geometry is None or geometry.is_empty:
            continue
        representative = geometry.representative_point()
        x, y = frame.transform(representative.x, representative.y)
        commands.extend(pdf_map.circle_commands(x, y, radius, fill=fill))
    return commands


def _map_page(
    *,
    title: str,
    subtitle: str,
    page: int,
    total: int,
    frame,
    body: list[str],
    legend: list[tuple[str, RGB, str]],
    notes: tuple[str, ...] = (),
) -> pdf_map.PdfPage:
    content = _header(title, subtitle, page, total)
    content += frame.open_commands()
    content += body
    content += frame.close_commands(
        north_arrow=(MAP_LEFT + MAP_WIDTH - 24, MAP_BOTTOM + MAP_HEIGHT - 24)
    )
    content += _legend(legend)
    y = 120.0
    for note in notes:
        content.append("0.30 0.30 0.30 rg")
        for line in textwrap.wrap(note, 34):
            content.append(_text(LEGEND_X, y, line, 6.8))
            y -= 8.4
        y -= 5
    content += _footer()
    return pdf_map.PdfPage(content="\n".join(content))


def _read(path: Path | None, layer: str | None = None, *, target_epsg: int | None = None):
    """Read a layer and put it on the report's CRS, refusing to plot degrees on a metre grid.

    A licence exported through Google Earth often arrives in EPSG:4326, and one delivered here
    additionally *claims* a projected CRS while holding degrees. Either way the geometry lands
    within a degree of the origin instead of on the survey, which on a clipped map looks exactly
    like a layer that was simply not drawn. Coordinates that cannot be metres are therefore
    detected and reprojected from geographic, whatever the file says about itself.
    """

    import geopandas as gpd

    if path is None or not Path(path).is_file():
        return None
    try:
        frame = gpd.read_file(path, layer=layer) if layer else gpd.read_file(path)
    except Exception:  # noqa: BLE001 - a missing layer is reported, not raised
        return None
    if target_epsg is None or frame.empty:
        return frame
    xmin, ymin, xmax, ymax = (float(v) for v in frame.total_bounds)
    looks_geographic = abs(xmin) <= 180.0 and abs(xmax) <= 180.0 and abs(ymax) <= 90.0
    try:
        if looks_geographic:
            # The declared CRS is not trusted here: the numbers are degrees whatever it says.
            frame = frame.set_crs(epsg=4326, allow_override=True).to_crs(epsg=target_epsg)
        elif frame.crs is not None and frame.crs.to_epsg() != target_epsg:
            frame = frame.to_crs(epsg=target_epsg)
    except Exception:  # noqa: BLE001 - an unprojectable layer is dropped, not fatal
        return None
    return frame


def write_targeting_report(
    output_path: Path,
    *,
    project_name: str,
    run_id: str,
    crs_label: str,
    targets: Path | None = None,
    sample_points: Path | None = None,
    ferric_anomalies: Path | None = None,
    magnetic_bodies: Path | None = None,
    boundary: Path | None = None,
    boundary_layer: str | None = None,
    drone_coverage: Path | None = None,
) -> TargetingReport:
    """Write the report: one page per evidence line, then the ranked markers and their table."""

    import numpy as np

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    epsg = int(crs_label.split(":")[-1]) if ":" in crs_label else None
    target_frame = _read(targets, "rock_chip_target", target_epsg=epsg)
    samples = _read(sample_points, "sample_element_point", target_epsg=epsg)
    ferric = _read(ferric_anomalies, "ferric_oxide_anomaly", target_epsg=epsg)
    bodies = _read(magnetic_bodies, "magnetic_body", target_epsg=epsg)
    outline = _read(boundary, boundary_layer, target_epsg=epsg)
    coverage = _read(drone_coverage, "drone_block_coverage", target_epsg=epsg)

    notes: list[str] = []
    collected = []
    for label, frame in (
        ("targets", target_frame),
        ("samples", samples),
        ("ferric", ferric),
        ("bodies", bodies),
    ):
        if frame is None or not len(frame):
            notes.append(f"{label}: not available, omitted from the report")
        else:
            collected.append(frame)
    if not collected:
        raise ValueError("no evidence layer was readable; there is nothing to report")

    bounds = np.array([frame.total_bounds for frame in collected], dtype=float)
    extent = (
        float(bounds[:, 0].min()),
        float(bounds[:, 1].min()),
        float(bounds[:, 2].max()),
        float(bounds[:, 3].max()),
    )
    frame = pdf_map.map_frame(
        extent,
        map_left=MAP_LEFT,
        map_bottom=MAP_BOTTOM,
        map_width=MAP_WIDTH,
        map_height=MAP_HEIGHT,
    )

    def context() -> list[str]:
        commands: list[str] = []
        if outline is not None and len(outline):
            commands += _draw(outline.geometry, frame, OUTLINE, fill=False, width=1.0)
        if coverage is not None and len(coverage):
            commands += _draw(coverage.geometry, frame, (0.30, 0.55, 0.75), fill=False, width=0.4)
        return commands

    anomalous = (
        samples[samples["anomalous_count"] > 0]
        if samples is not None and "anomalous_count" in samples.columns
        else samples
    )
    total_pages = 5
    pages: list[pdf_map.PdfPage] = []

    # 1 - the assays
    body = context()
    if samples is not None and len(samples):
        body += _dots(samples.geometry, frame, SAMPLE_GREY, 1.5)
    if anomalous is not None and len(anomalous):
        body += _dots(anomalous.geometry, frame, SAMPLE_AMBER, 2.6)
    pages.append(
        _map_page(
            title=f"{project_name} - laboratory geochemistry",
            subtitle=f"SGS certificates, located and screened against this campaign's own background - {crs_label}",
            page=1,
            total=total_pages,
            frame=frame,
            body=body,
            legend=[
                (
                    f"Anomalous samples ({len(anomalous) if anomalous is not None else 0})",
                    SAMPLE_AMBER,
                    "Above a Tukey fence on log values, computed per element from this campaign.",
                ),
                (
                    f"All located samples ({len(samples) if samples is not None else 0})",
                    SAMPLE_GREY,
                    "Sampled and found at background - evidence, not absence of evidence.",
                ),
                ("Licence boundary", OUTLINE, ""),
            ],
            notes=(
                "Assays speak only where somebody hammered. Ground between the points is "
                "unmeasured, not barren.",
            ),
        )
    )

    # 2 - the magnetics
    body = context()
    if bodies is not None and len(bodies):
        body += _draw(bodies.geometry, frame, BODY_PURPLE, fill=True, width=0.5)
    pages.append(
        _map_page(
            title=f"{project_name} - magnetic vector inversion",
            subtitle=f"Inverted body footprints from the MagArrow survey - {crs_label}",
            page=2,
            total=total_pages,
            frame=frame,
            body=body,
            legend=[
                (
                    f"Magnetic bodies ({len(bodies) if bodies is not None else 0})",
                    BODY_PURPLE,
                    "Modelled magnetisation, not rock. A body says magnetite, not which metal.",
                ),
                ("Licence boundary", OUTLINE, ""),
            ],
            notes=(
                "The inversion covers the blocks that carried enough lines to invert, not the "
                "whole survey.",
                "A body sits at depth; its surface expression is offset by source dip and field "
                "inclination.",
            ),
        )
    )

    # 3 - the imagery
    body = context()
    if ferric is not None and len(ferric):
        body += _draw(ferric.geometry, frame, FERRIC_ORANGE, fill=True, width=0.5)
        body += _dots(ferric.geometry, frame, FERRIC_ORANGE, 2.2, fill=False)
    pages.append(
        _map_page(
            title=f"{project_name} - ferric-oxide staining",
            subtitle=f"(R-B)/(R+B) on harmonised drone imagery, thresholded against its own background - {crs_label}",
            page=3,
            total=total_pages,
            frame=frame,
            body=body,
            legend=[
                (
                    f"Ferric anomalies ({len(ferric) if ferric is not None else 0})",
                    FERRIC_ORANGE,
                    "Circled for visibility: the polygons are small at this scale.",
                ),
                ("Drone block coverage", (0.30, 0.55, 0.75), "Where imagery exists at all."),
                ("Licence boundary", OUTLINE, ""),
            ],
            notes=(
                "This terrain is uniformly oxidised: the median index is about +0.46, so the whole "
                "landscape reads as rust-coloured.",
                "The anomalies are therefore 'redder than an already-red landscape', and this line "
                "discriminates weakly here.",
            ),
        )
    )

    # 4 - the coincidence
    body = context()
    if bodies is not None and len(bodies):
        body += _draw(bodies.geometry, frame, BODY_PURPLE, fill=False, width=0.5)
    if anomalous is not None and len(anomalous):
        body += _dots(anomalous.geometry, frame, SAMPLE_AMBER, 2.2)
    if ferric is not None and len(ferric):
        body += _dots(ferric.geometry, frame, FERRIC_ORANGE, 2.0, fill=False)
    if target_frame is not None and len(target_frame):
        body += _dots(target_frame.geometry, frame, TARGET_RED, 4.6)
        ranked = (
            target_frame.sort_values("rank") if "rank" in target_frame.columns else target_frame
        )
        body.append("0 0 0 rg")
        for row in ranked.itertuples():
            point = row.geometry.representative_point()
            x, y = frame.transform(point.x, point.y)
            body.append(_text(x + 6, y + 3, str(int(getattr(row, "rank", 0))), 9))
    pages.append(
        _map_page(
            title=f"{project_name} - where to sample",
            subtitle=f"Ranked rock-chip sites where independent evidence lines agree - {crs_label}",
            page=4,
            total=total_pages,
            frame=frame,
            body=body,
            legend=[
                (
                    f"Rock-chip targets ({len(target_frame) if target_frame is not None else 0})",
                    TARGET_RED,
                    "Numbered by rank: agreement between lines first, strength second.",
                ),
                ("Anomalous assays", SAMPLE_AMBER, ""),
                ("Magnetic bodies", BODY_PURPLE, ""),
                ("Ferric anomalies", FERRIC_ORANGE, ""),
            ],
            notes=(
                "Ranking counts agreeing lines before strength, because the three methods fail "
                "independently.",
                "No weighted score is produced: it would hide which line carried each site.",
            ),
        )
    )

    # 5 - the table
    pages.append(_table_page(target_frame, project_name, run_id, crs_label, total_pages))

    pdf_map.write_pdf_document(output_path, pages, page_width=PAGE_WIDTH, page_height=PAGE_HEIGHT)
    return TargetingReport(
        path=output_path,
        pages=len(pages),
        targets=int(len(target_frame)) if target_frame is not None else 0,
        notes=tuple(notes),
    )


def _field(row, name: str, default=""):
    """One attribute of a namedtuple row, tolerant of a column the layer does not carry."""

    got = getattr(row, name, default)
    return default if got is None else got


def _table_page(target_frame, project_name: str, run_id: str, crs_label: str, total: int):
    """The markers as a table, each with the evidence and the elements found beside it."""

    content = _header(
        f"{project_name} - target schedule",
        f"Each site with the evidence that placed it - {crs_label} - run {run_id}",
        total,
        total,
    )
    if target_frame is None or not len(target_frame):
        content.append(_text(44, 500, "No target met the agreement threshold.", 10))
        content += _footer()
        return pdf_map.PdfPage(content="\n".join(content))

    columns = (
        (44.0, "Rank"),
        (78.0, "Easting"),
        (132.0, "Northing"),
        (196.0, "Area ha"),
        (240.0, "Lines"),
        (274.0, "Nearest sample"),
        (360.0, "m"),
        (386.0, "Elements found nearby"),
        (700.0, "New ground"),
    )
    y = 512.0
    content.append("0 0 0 rg")
    for x, label in columns:
        content.append(_text(x, y, label, 8.5))
    content += ["0.6 0.6 0.6 RG", "0.6 w", f"44 {y - 5:.1f} m 798 {y - 5:.1f} l S", "0 0 0 rg"]
    y -= 20

    ranked = target_frame.sort_values("rank") if "rank" in target_frame.columns else target_frame
    for row in ranked.itertuples():
        cells = (
            str(int(_field(row, "rank", 0))),
            f"{float(_field(row, 'easting', 0.0)):.0f}",
            f"{float(_field(row, 'northing', 0.0)):.0f}",
            f"{float(_field(row, 'area_m2', 0.0)) / 1e4:.2f}",
            f"{int(_field(row, 'lines_agreeing', 0))}/{int(_field(row, 'lines_available', 0))}",
            str(_field(row, "nearest_sample_id", "-")),
            f"{float(_field(row, 'nearest_sample_m', 0.0)):.0f}",
            str(_field(row, "nearest_sample_elements", ""))[:60],
            "no" if bool(_field(row, "already_sampled", False)) else "yes",
        )
        for (x, _label), cell in zip(columns, cells, strict=False):
            content.append(_text(x, y, cell, 8))
        y -= 15
        if y < 90:
            break

    content.append("0.30 0.30 0.30 rg")
    content.append(
        _text(
            44,
            70,
            "Lines = evidence lines agreeing / evidence lines that could speak there. A line that "
            "does not reach a site is silent, not negative.",
            7.2,
        )
    )
    content += _footer()
    return pdf_map.PdfPage(content="\n".join(content))
