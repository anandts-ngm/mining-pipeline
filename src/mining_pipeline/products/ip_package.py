"""The IP packages: A4 sheets of finished ``ip.process`` runs, one PNG per sheet, one PDF of
them all and one PDF per detail area.

The IP package (``SECTIONS``) draws the 2.5-D DC/IP sections: a summary of the lines and their
fits, a plan of every line on the licence, a sheet of chargeability and resistivity sections for
each line at that line's own true scale, and for each detail area a plan of its lines, which the
area's own document follows with its lines' sheets. The IP 3-D package (``VOLUMES``) draws the
joint 3-D models of some of the lines: the plan of the lines, for each line a sheet setting the
3-D model's cells along it beside its 2.5-D sections on the line's own colour stretch, each depth
slice its run wrote, and each detail area's plan. A model whose lines measured chargeability over
more than one decay window has one chargeability fit per window
(``core.ip.package.PackageVolume``); each fit's lines are drawn with their own fit, and each fit
has its own depth sheets, threshold and colour stretch. Each section is redrawn from the run's
own model cells with the shared colour standard (``products.ip_section_display``): interpolated
between the model's cell centres for display, resistivity in log10, so every peak and low drawn
is a cell's; each line keeps its own colour stretch over its cells, and the depth of
investigation follows the run's own rule. Every document closes with the package's Table 1
(``products.table1``) and the Methods and Sources sheets every package ends with, and beside the
sheets lie the package's standard outputs (``products.ip_package_outputs``). Nothing here
computes a scientific quantity.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.ip.survey import file_time
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    ip_depth_slices,
    ip_package_diagnostics,
    ip_package_outputs,
    map_sheets,
    package_frame,
    package_outputs,
    section_frame,
    section_panel,
    sheet_package,
    sheet_tables,
    table1,
)
from mining_pipeline.products.ip_depth_slices import read_slice_values
from mining_pipeline.products.ip_package_outputs import (
    DOI_SHORT,
    DOI_WORDS,
    DOWNWEIGHTED,
    SECTIONS,
    VOLUMES,
    declared_notes,
    fit_words,
    line_title,
    reading_words,
    reason_count,
    repeat_notes,
    set_aside_words,
)
from mining_pipeline.products.ip_section_display import (
    BASE_LINE,
    CONTOUR_DASHES,
    DEPTH_MARGIN,
    DISPLAY_STEP_M,
    DOI_LINE,
    DOI_MEDIAN_WORDS,
    FLUSH_WORDS,
    HALO,
    INTERPOLATED_WORDS,
    Section,
    ThresholdMarks,
    crop,
    decade_ticks,
    doi_window,
    flush,
    line_section,
    line_views,
    run_terrain,
    scale_denominator,
    stretch_words,
    threshold_bar_words,
    threshold_marks,
    threshold_words,
    unmodelled_key,
    volume_scale,
    volume_section,
    widen,
)
from mining_pipeline.strict_json import write_json

__all__ = ["FOLDER", "SECTIONS", "VOLUMES", "DetailArea", "PackageSpec", "write_package"]

FOLDER = "package"
OTHER_LINES = "#2b2b2b"
FAINT_LINE = "#8c8c8c"
_MAP = (0.05, 0.10, 0.60, 0.78)
CHARGEABLE_WORDS = "the run's chargeable threshold"


class DetailArea(sheet_package.AreaOutline):
    """An area drawn closer, with the lines it holds: those named, or else those crossing it."""

    lines: tuple[str, ...] = ()


class PackageSpec(BaseModel):
    """How the package is drawn. Every value is presentation; the runs are read as they are.

    ``archive_root`` and ``provenance`` say where the files behind the package lie in the archive
    and on Drive, with the meaning ``sheet_package.PresentationSpec`` gives them.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    boundary: str = Field(min_length=1, description="the licence boundary drawn on the plans")
    terrain: str | None = Field(default=None, description="elevation raster for the hillshade")
    detail_areas: tuple[DetailArea, ...] = ()
    geology: tuple[geology_map.GeologyMap, ...] = ()
    archive_root: str | None = None
    provenance: tuple[sheet_package.ProvenanceRegister, ...] = ()

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        geology_map.check_areas(self.geology, [area.name for area in self.detail_areas])
        return self


@dataclass
class _Context:
    project: str
    epsg: int
    boundary: list
    terrain: Path | None
    lines: list
    areas: list[tuple[str, Any, list[str], str]]
    sections: dict[str, Section]
    frame: tuple[float, float, float, float]
    created: str
    volumes: list = field(default_factory=list)
    #: Which package is drawn: the 2.5-D sections (``SECTIONS``) or the joint 3-D models
    #: (``VOLUMES``).
    kind: str = SECTIONS
    volume_sections: dict[tuple[str, str], Section] = field(default_factory=dict)
    volume_scales: dict[tuple[str, str], color_ramps.ColorScale] = field(default_factory=dict)
    #: Each joint 3-D model's depth slices that lie wholly beyond its depth of investigation, by
    #: the volume's key (``ip_depth_slices.beyond_doi``): they draw on no page.
    beyond_doi: dict[str, tuple[float, ...]] = field(default_factory=dict)
    #: Each joint 3-D model's depth slices that repeat the slice drawn above them, by the
    #: volume's key (``ip_depth_slices.repeats``): they draw on no page either.
    repeated: dict[str, tuple[float, ...]] = field(default_factory=dict)
    #: The declared geological maps (``geology_map.GeologyLayer``).
    geology: tuple = ()
    #: The satellite background under the plans (``satellite_background.Background``), if any.
    background: Any = None
    #: Each section's chargeable stretches (``ip_package_outputs.chargeable_stretches``), for
    #: the sheets and the outputs alike; none in the IP 3-D package.
    stretches: list[dict[str, Any]] = field(default_factory=list)
    shade: sheet_package.FrameShade = field(init=False)

    def __post_init__(self) -> None:
        self.shade = sheet_package.FrameShade(self.terrain, self.epsg, self.background)

    def area_of(self, line_id: str) -> str:
        return next((name for name, _, ids, _ in self.areas if line_id in ids), "")

    def colour_of(self, line_id: str) -> str:
        return next((colour for _, _, ids, colour in self.areas if line_id in ids), OTHER_LINES)


def write_package(
    lines: Sequence[Any],
    output: Path,
    *,
    project: str,
    epsg: int,
    boundary: Sequence,
    terrain: Path | None = None,
    details: Sequence[tuple[str, Any, Sequence[str]]] = (),
    volumes: Sequence[Any] = (),
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    geology: Sequence[Any] = (),
    kind: str = SECTIONS,
    background=None,
) -> dict[str, Any]:
    """Draw ``lines`` (``core.ip.package.PackageLine``) into ``output/package`` with the
    package's facts and standard outputs beside them: their 2.5-D sections (``kind``
    ``SECTIONS``, the IP package) or the joint 3-D models ``volumes`` of some of them
    (``VOLUMES``, the IP 3-D package; ``core.ip.package.PackageVolume``, one per chargeability
    fit), drawn beside the lines' sections.

    ``boundary`` is the licence's geometries and ``details`` the areas drawn closer (name,
    geometry, declared line ids), all in ``epsg``. An area that declares no lines holds the lines
    crossing it. ``provenance`` is the package's lineage, its run records and source files
    (``package_layers.package_lineage``). ``geology``, the declared geological maps
    (``geology_map.GeologyLayer``), are filled under the plans, an area's own map on its plan,
    and written as layers of the group ``Geology``: filled beneath the lines, or, where the
    package draws depth slices, as contacts above them. ``background``, a
    ``satellite_background.Background``, lies faded under the plans and at the bottom of the QGIS
    project. Returns the facts.
    """

    if not lines:
        raise ValueError("the IP package needs at least one inverted line")
    if kind not in (SECTIONS, VOLUMES):
        raise ValueError(f"unknown IP package {kind!r}")
    if kind == SECTIONS and volumes:
        raise ValueError(
            "the IP package draws the 2.5-D sections; joint 3-D models go into the IP 3-D "
            "package (ip.volume-package)"
        )
    if kind == VOLUMES and not volumes:
        raise ValueError("the IP 3-D package needs at least one joint 3-D model")
    output = Path(output)
    folder = output / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    known = {line.line_id for line in lines}
    colours = color_ramps.categorical_colours(max(len(details), 1))
    areas = []
    for (name, geometry, declared), colour in zip(details, colours, strict=False):
        unknown = sorted(set(declared) - known)
        if unknown:
            raise ValueError(f"detail area {name} names lines no run inverted: {unknown}")
        held = list(declared) or [line.line_id for line in lines if line.trace.intersects(geometry)]
        areas.append((name, geometry, held, colour))
    # The summary, the sheets and the layers take the areas in their declared order and each
    # area's lines in its own; a line in no area follows them in the order given.
    rank: dict[str, tuple[int, int]] = {}
    for index, (_name, _geometry, ids, _colour) in enumerate(areas):
        for position, line_id in enumerate(ids):
            rank.setdefault(line_id, (index, position))
    lines = sorted(lines, key=lambda line: rank.get(line.line_id, (len(areas), 0)))
    west, south, east, north = _bounds([*boundary, *(line.trace for line in lines)])
    context = _Context(
        project=project,
        epsg=int(epsg),
        boundary=list(boundary),
        terrain=terrain,
        lines=list(lines),
        areas=areas,
        sections={line.line_id: line_section(line) for line in lines},
        frame=sheet_package.padded((west, east, south, north), 0.03),
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
        volumes=list(volumes),
        kind=kind,
        geology=tuple(geology),
        background=background,
    )
    for volume in context.volumes:
        for name in QUANTITIES:
            context.volume_scales[(volume.key, name)] = volume_scale(volume, name)
        scales = {name: context.volume_scales[(volume.key, name)] for name in QUANTITIES}
        context.beyond_doi[volume.key], context.repeated[volume.key] = ip_depth_slices.left_out(
            volume, scales
        )
    stem = sheet_package.safe_name(project, "area")
    # Each page names the PDFs it belongs to: the package's, and an area's for that area's pages.
    makers: list[tuple[str, Callable[[], Any], tuple[str, ...]]] = []
    if kind == SECTIONS:
        context.stretches = [
            item
            for line in lines
            for item in ip_package_outputs.chargeable_stretches(context.sections[line.line_id])
        ]
        makers += [
            ("Summary", lambda: _summary_sheet(context), ()),
            ("Fit_Confidence", lambda: ip_package_diagnostics.fit_confidence_sheet(context), ()),
        ]
        factors, pairs = ip_package_diagnostics.receiver_comparison(lines)
        if factors:
            makers.append(
                (
                    "Receivers",
                    lambda: ip_package_diagnostics.receiver_sheet(context, factors, pairs),
                    (),
                )
            )
        ground = ip_package_diagnostics.anomaly_sheets(context, context.stretches)
        makers += [(sheet.name, sheet.draw, ()) for sheet in ground]
    makers.append(("Licence_Plan", lambda: _licence_sheet(context), ()))
    # The notes say once what every line's page draws, ahead of the line pages in the package's
    # document; each area's document has its own, of its lines alone (:func:`_area_notes`).
    notes = _sections_notes(context) if kind == SECTIONS else _volume_notes(context)
    for sheet in package_outputs.text_sheets(
        project, "Notes to the line pages", "Line_Notes", notes
    ):
        makers.append((sheet.name, sheet.draw, ()))
    for line in lines:
        owners = tuple(name for name, _, ids, _ in areas if line.line_id in ids)
        if kind == SECTIONS:
            name = sheet_package.safe_name(line.line_id, "area")
            makers += [
                (f"Line_{name}_Sections", lambda line=line: _line_page(context, line), owners),
                (
                    f"Line_{name}_Data_Fit",
                    lambda line=line: ip_package_diagnostics.line_fit_sheet(context, line),
                    owners,
                ),
            ]
        for volume in context.volumes:
            if volume.owns(line.line_id):
                makers += [
                    (
                        f"Line_{sheet_package.safe_name(line.line_id, 'area')}_3D_"
                        f"{name.capitalize()}",
                        lambda line=line, volume=volume, name=name: _volume_line_page(
                            context, line, volume, name
                        ),
                        owners,
                    )
                    for name in QUANTITIES
                ]
    for volume in context.volumes:
        owners = tuple(
            name for name, _, ids, _ in areas if any(volume.owns(line_id) for line_id in ids)
        )
        left_out = (*context.beyond_doi[volume.key], *context.repeated[volume.key])
        drawn = [depth for depth in volume.slices if depth not in left_out]
        for depth in drawn:
            makers.append(
                (
                    f"{sheet_package.safe_name(volume.key, 'run')}_3D_Depth_{depth:03.0f}m",
                    lambda volume=volume, depth=depth: _volume_depth_sheet(context, volume, depth),
                    owners,
                )
            )
    # An area's lines are drawn on their own pages, one line a page at its own scale, which the
    # area's document gives after its plan; a page of the area's sections beside one another
    # would repeat them.
    for name, geometry, ids, colour in areas:
        makers.append(
            (
                f"{sheet_package.safe_name(name, 'area')}_Plan",
                lambda n=name, g=geometry, i=ids, c=colour: _area_plan(context, n, g, i, c),
                (name,),
            )
        )
    package_stem = f"{stem}_IP_Package" if kind == SECTIONS else f"{stem}_IP_3D_Package"
    drawn = "DC/IP sections" if kind == SECTIONS else "joint 3-D DC/IP models"
    pdf_path = folder / f"{package_stem}.pdf"
    lineage_runs, lineage_files = provenance
    # Every document, the package's and each area's, closes with the same Methods and Sources.
    sources_name = f"{package_stem}_Sources.csv"
    rows = table1.ip(context, files=lineage_files, sources_name=sources_name)
    closing = package_outputs.provenance_sheets(
        project, statements=ip_package_outputs.methods(context), runs=lineage_runs,
        files=lineage_files, epsg=context.epsg, terrain=terrain, sources_name=sources_name,
        background=background,
    )  # fmt: skip

    def footer(file: str) -> str:
        return f"{drawn} | EPSG:{context.epsg} | generated {context.created} | {file}"

    records = sheet_package.write_sheets(
        [*(sheet_package.Sheet(name, make) for name, make, _ in makers), *closing],
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=f"{project}: {drawn}",
        footer=footer,
    )
    files = {record["sheet"]: record["file"] for record in records}
    # An area's own document opens with its plan and then gives its lines' sheets, so its sheets
    # are drawn again in that order rather than taken in the package's order. Each keeps the
    # footer naming its sheet's PNG in the package.
    area_paths = {
        name: folder
        / f"{stem}_IP{'' if kind == SECTIONS else '_3D'}_{sheet_package.safe_name(name, 'area')}.pdf"
        for name, _, _, _ in areas
    }
    for (area, path), (_, _, ids, _) in zip(area_paths.items(), areas, strict=True):
        own = [sheet_package.Sheet(name, make) for name, make, owners in makers if area in owners]
        ordered = [
            sheet
            for sheet in own
            if sheet.name.startswith(sheet_package.safe_name(area, "area") + "_")
        ]
        ordered += _area_notes(context, area, ids)
        ordered += [sheet for sheet in own if sheet not in ordered]
        # An area's notes are drawn for its document alone, so their footer names it, not a PNG.
        sheet_package.write_document(
            [*ordered, *closing],
            path,
            title=f"{project}: {drawn}, {area}",
            footer=lambda sheet, name=path.name: footer(files.get(sheet.name, name)),
        )
    facts = _facts(context, pdf_path, area_paths, list(files.values()))
    if background is not None:
        facts["background"] = background.record()
    write_json(folder / f"{package_stem}_Facts.json", facts)
    table1.write(folder, package_stem, rows)
    ip_package_outputs.write_outputs(context, folder, package_stem, files=lineage_files, tables=[])
    return facts


# ---- sections ------------------------------------------------------------------------------------
#: The key row under a line page's panels: its symbols in at most two rows.
KEY_IN = section_frame.key_height_in(2)
#: The quantities a line page draws, with the name its panel gives each.
QUANTITIES = {"chargeability": "Chargeability (mV/V)", "resistivity": "Resistivity (ohm m)"}


def _layout(slots, sections: Sequence[Section]):
    """The panels of one line's page, at one true scale, the same along the line and in depth:
    sections are never exaggerated vertically, so a body's shape and dip read as they are in
    the ground.

    ``slots`` are (left, top, width, height) in figure fractions and ``sections`` the sections
    as far as each must be drawn (to its depth of investigation and margin), each over its
    line's electrode spread. The scale is the larger at which every section's length and depth
    fit their slots (``ip_section_display.line_views``), and every panel takes its slot's whole
    width, so every line's page has panels of one size (the owner's decision of 7 December
    2026): the line fills the width, or, where its depth sets the scale, the panel runs on past
    both its ends, the ground there hatched as holding no model and cut at the panel's top where
    it rises above it (:func:`_fit`): that ground never sets the scale or the top. Where a slot
    holds more depth at that scale, the panel shows more ground below the section, under its
    DOI line, down to its foot, the ground below its model's last cells hatched. Returns each
    panel's rectangle and its (x0, x1, z0, z1) in metres.
    """

    half = DISPLAY_STEP_M / 2
    rects = [(left, top - height, width, height) for left, top, width, height in slots]
    deepest = max(s.z_span for s in sections)
    windows = []
    for s in sections:
        x0, z1 = float(s.x[0]) - half, float(s.z[-1]) + half
        windows.append((x0, x0 + s.x_span, z1 - deepest, z1))
    views = line_views(windows, rects, map_sheets.SHEET_SIZE_IN)
    return list(zip(rects, views, strict=True))


def _fit(slots, fulls: Sequence[Section], *, joint: bool = False, epsg: int | None = None):
    """Each whole section of ``fulls`` placed in its slot (:func:`_layout`): the scale is set by
    the sections cut to their depth of investigation and margin (each its own, or with
    ``joint`` the deepest of them all), and each is drawn as far along and as deep as its panel
    then reaches, past its line's ends (``ip_section_display.widen``, under the terrain its
    run took its ground from, read in ``epsg`` and cut at the panel's top) and below its
    model's last cells the ground
    left in no colour and hatched as holding no model (``ip_section_display.flush``), so every
    panel of a page keeps its whole slot. Returns (rectangle, section to draw, limits) per
    panel."""

    windows = [doi_window(*fulls)] * len(fulls) if joint else [doi_window(f) for f in fulls]
    shown = [crop(full, *window) for full, window in zip(fulls, windows, strict=True)]
    placed = []
    for (rect, view), full, window in zip(_layout(slots, shown), fulls, windows, strict=True):
        x0, x1, low, high = view
        drawn = widen(crop(full, min(low, window[0]), window[1]), x0, x1, epsg=epsg, top=high)
        placed.append((rect, flush(drawn, low), view))
    return placed


def _axis(c: _Context, line, placed) -> str:
    """The station axis of a line's page: its true scale, from its first placed panel
    (:func:`_fit`), the package's coordinate system and the datum of the line's elevations."""

    rect, _, limits = placed[0]
    return section_frame.axis_words(
        f"station along {line.line_id} (m)",
        scale_denominator(limits[:2], rect, map_sheets.SHEET_SIZE_IN),
        c.epsg,
        section_frame.datum_words(line.metadata),
    )


def _draw_section(
    figure, rect, s: Section, name: str, *, limits, title: str, size: float = 6.5,
    axis: str | None = None, bar_label: str = "",
) -> section_panel.Drawn:  # fmt: skip
    """One panel over ``limits`` ((x0, x1, z0, z1) in metres, :func:`_layout`), drawn by the
    shared section renderer (``products.section_panel``): the field on its line's scale in full
    colour, the DOI line, the ground and the electrodes, the ground no model reaches hatched
    over no colour with the model's base a thin dashed line, and the chargeable threshold of
    the section's run a dashed contour and a dashed mark on the bar where they reach it; its
    colour bar to the right of the panel with ``bar_label`` beside the bar's ticks. ``axis``
    labels the station axis; a panel without it writes no station labels, the panel below
    writing them for both. Returns what the panel draws, for the page's key."""

    axes = figure.add_axes(rect)
    panel = section_panel.of_section(s, name)
    drawn = section_panel.draw(axes, panel, limits=limits)
    across = rect[2] * map_sheets.SHEET_SIZE_IN[0] + section_frame.BAR_IN
    package_frame.fit_title(axes, title, across, 1, size=size + 0.5)
    if axis is None:
        axes.tick_params(axis="x", labelbottom=False)
    else:
        axes.set_xlabel(axis, fontsize=size, loc="left")
    axes.set_ylabel("elevation (m)", fontsize=size)
    axes.tick_params(labelsize=size - 0.5, length=2.5)
    section_panel.bar(figure, axes, panel, drawn, words=bar_label, size=size - 0.5)
    return drawn


def _threshold_marks(s: Section) -> ThresholdMarks:
    """How the chargeability of section ``s`` shows the threshold of its line's run
    (``section_panel.marks``), so its notes name only the marks drawn."""

    return section_panel.marks(section_panel.of_section(s, "chargeability"))[0]


def _bar_words(s: Section, name: str, *, own: bool = True) -> str:
    """What a panel's colour bar says beside its ticks: its stretch, whose cells set it, and how
    the panel shows its run's chargeable threshold (:func:`_threshold_marks`). ``own`` is false
    for a joint 3-D panel, drawn on its line's stretch."""

    scale = s.scales[name]
    kind = "linear" if name == "chargeability" else "logarithmic"
    words = f"{_palette(name)}, {kind} {_value(scale.minimum)}-{_value(scale.maximum)}: " + (
        f"the line's 2nd-98th percentiles {stretch_words(s, name)}"
        if own
        else "the line's own stretch, as panel a's"
    )
    if name == "chargeability":
        words += "; " + threshold_bar_words(s.line.chargeable_mv_v, _threshold_marks(s))
    if own and name == "resistivity" and s.held_cells:
        words += f"; {s.held_cells} cells at a bound of the inversion left out"
    return words


def _ground_words(line, placed) -> str:
    """The key's words for the ground line of a line's page placed as ``placed`` (:func:`_fit`):
    past the line's ends, where its panels run on, the terrain its run read
    (``ip_section_display.widen``)."""

    runs_on = any(
        s.x[0] < line.electrode_from - DISPLAY_STEP_M / 2
        or s.x[-1] > line.electrode_to + DISPLAY_STEP_M / 2
        for _, s, _ in placed
    )
    if runs_on and run_terrain(line) is not None:
        return "ground: the model's surface, past the line's ends the terrain its run read"
    return "ground: the model's surface"


def _key(figure, drawn: Sequence[section_panel.Drawn], ground: str) -> None:
    """The key row under a line page's panels: the symbols its panels draw (``drawn``,
    :func:`_draw_section`), the ground line in the words ``ground`` (:func:`_ground_words`)."""

    from matplotlib.lines import Line2D

    handles = [
        Line2D([], [], color="black", lw=0.9, label=ground),
        Line2D([], [], ls="none", marker="|", markersize=4, color="black", label="electrodes"),
        Line2D([], [], **DOI_LINE, label="depth of investigation, by each run's rule"),
    ]
    if any(panel.contoured for panel in drawn):
        handles.append(section_panel.threshold_key())
    if any(panel.based for panel in drawn):
        handles.append(Line2D([], [], **BASE_LINE, label="model base: no model below it"))
    if any(panel.hatched for panel in drawn):
        handles.append(unmodelled_key("no model: hatched, drawn in no colour"))
    height = map_sheets.SHEET_SIZE_IN[1]
    box = (
        section_frame.LEFT, section_frame.FOOTER_IN / height,
        section_frame.RIGHT - section_frame.LEFT, KEY_IN / height,
    )  # fmt: skip
    section_frame.key(figure, box, handles)


def _line_page(c: _Context, line):
    full = c.sections[line.line_id]
    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"{line_title(line.line_id)}{f' ({area})' if area else ''}: chargeability and resistivity, 2.5-D model",
    )  # fmt: skip
    placed = _fit(section_frame.panel_slots(2, key_in=KEY_IN), (full, full), epsg=c.epsg)
    axis = _axis(c, line, placed)
    drawn = [
        _draw_section(
            figure,
            rect,
            s,
            name,
            limits=limits,
            title=f"{'ab'[index]}. {QUANTITIES[name]}, {line.line_id}, 2.5-D model, run {line.run_id}",
            axis=axis if index == len(placed) - 1 else None,
            bar_label=_bar_words(s, name),
        )  # fmt: skip
        for index, ((rect, s, limits), name) in enumerate(zip(placed, QUANTITIES, strict=True))
    ]
    _key(figure, drawn, _ground_words(line, placed))
    _locator(figure, c, line.line_id)
    return figure


def _area_notes(c: _Context, area: str, ids: Sequence[str]) -> list[sheet_package.Sheet]:
    """An area's notes sheets for its own document: what every page draws, then the record of
    each of its lines (the IP package) or of each joint 3-D model drawn with them (the IP 3-D
    package), in the order its pages give them."""

    if c.kind == SECTIONS:
        notes = _sections_notes(c, [line for line in c.lines if line.line_id in ids])
    else:
        notes = _volume_notes(
            c, [volume for volume in c.volumes if any(volume.owns(i) for i in ids)]
        )
    return package_outputs.text_sheets(
        c.project, f"Notes to the line pages of {area}",
        f"{sheet_package.safe_name(area, 'area')}_Line_Notes", notes,
    )  # fmt: skip


def _sections_notes(c: _Context, lines: Sequence[Any] | None = None) -> list[str]:
    """The notes ahead of the line pages: what every page draws, said once, then the record of
    each of ``lines`` (every line where not given)."""

    notes = [
        "What each line's page draws",
        "  Two panels at one true scale, no vertical exaggeration: a. the chargeability above b. "
        "the resistivity of the line's 2.5-D model. They take the page's whole width on every "
        "line's page: the line's electrode spread fills it, or, where its depth needs more height "
        "than the page has, the panels run on past both its ends, hatched there as holding no "
        f"model; they are drawn at least to {DEPTH_MARGIN:.0%} of the section's "
        "elevation range below its deepest DOI and as deep as the panel then holds, in full "
        "colour; below the DOI line the model is the inversion's reference model rather than the "
        f"readings'. {FLUSH_WORDS}. Sections {INTERPOLATED_WORDS}. The station axis states the "
        "page's true scale, coordinate system and elevation datum.",
        "  Depth of investigation (black line): each quantity judged by its run's index (the "
        "reference-model pair where the run found it usable, else the sensitivity index) at or "
        "below the run's threshold; the base of the deepest such cell at each electrode, "
        f"{DOI_MEDIAN_WORDS}.",
        f"  Colours: chargeability {_palette('chargeability')} on a linear scale, resistivity "
        f"{_palette('resistivity')} on a logarithmic one, each line on its own stretch over the "
        "2nd-98th percentiles of its cells inside its DOI (across its electrode spread where its "
        "DOI admits too few), named beside each colour bar; cells held at a resistivity bound of "
        "the inversion are drawn at their values and left out of the stretch. The stretch is "
        "computed inside the DOI alone, and below the DOI line the cells are drawn on it in full "
        "colour: a strong colour there is the reference model's and the smoothing's, not the "
        "readings'; each line's record counts its chargeable cells there. Dashed contour: the "
        "run's chargeable threshold, drawn where the chargeability above the DOI line reaches "
        "it, with a dashed mark on the colour bar where it lies within the bar.",
        "  Ground: the model's surface; ticks: the electrodes. Top right: the line, black, on the "
        "licence, with the detail areas and the other lines.",
    ]
    lines = list(c.lines if lines is None else lines)
    facts = {line.line_id: dict(_line_facts(c, line)) for line in lines}
    # What every line's record would say alike is said once, ahead of the lines; what most of
    # them say alike is said once too, and a line's own record then says it only where it
    # differs. Only a part every line's record holds is said so, so a line that holds none (a
    # receiver its files do not name) is never read as holding the common one.
    shared, usual = {}, {}
    for key in SHAREABLE_FACTS:
        held = [facts[line.line_id].get(key) for line in lines]
        if len(lines) < 2 or None in held:
            continue
        text, count = Counter(held).most_common(1)[0]
        if count == len(lines):
            shared[key] = text
        elif count > len(lines) / 2:
            usual[key] = text
    if shared:
        notes += ["Every line", "  " + " ".join(shared.values())]
    if usual:
        notes += ["Unless a line's record below says otherwise", "  " + " ".join(usual.values())]
    notes.append("Each line")
    for line in lines:
        area = c.area_of(line.line_id)
        own = [
            text
            for key, text in facts[line.line_id].items()
            if key not in shared and usual.get(key) != text
        ]
        notes.append(f"  {line.line_id}{f' ({area})' if area else ''}: " + " ".join(own))
    return notes


#: The parts of a line's record (:func:`_line_facts`) the notes say once where every line, or
#: most, say them alike; the others are each line's own numbers.
SHAREABLE_FACTS = ("run", "array", "instrument", "doi", "ground", "decision")


def _line_facts(c: _Context, line) -> list[tuple[str, str]]:
    """What a line's record says, each part under a key so that a part every line shares is
    said once: its run and survey, its readings and fits, how its depth of investigation was
    judged, its chargeable threshold and the chargeable cells below its DOI line, its ground
    and the decision use its run records."""

    meta, support = line.metadata, line.support
    qc = meta.get("qc", {})
    doi = meta.get("depth_of_investigation", {})
    bases = doi.get("basis") if isinstance(doi.get("basis"), dict) else {}
    # The line support names the receiver and the recording time; the section metadata keeps the
    # receiver file's raw header, which for some files is a creation note rather than a name.
    instrument = support.get("instrument") or ""
    acquired = file_time(support.get("acquired_local") or "")
    s = c.sections[line.line_id]
    below = ip_package_outputs.chargeable_below_doi(s)
    decision = str((meta.get("model_support") or {}).get("decision_use", "not recorded"))
    facts = [
        ("run", f"Run {line.run_id}."),
        (
            "survey",
            f"{line.length_m:,.0f} m along {len(line.stations)} stations, "
            f"{meta.get('electrodes')} electrodes.",
        ),
        (
            "array",
            f"{str(meta.get('array', '')).capitalize()} array, electrodes "
            f"{meta.get('electrode_spacing_m', 0):g} m apart, separations to "
            f"{meta.get('max_separation_m', 0):g} m.",
        ),
    ]
    if instrument:
        facts.append(("instrument", f"Receiver {instrument}."))
    if acquired:
        facts.append(("acquired", f"Receiver file dated {acquired}."))
    fits = f"DC fit: {fit_words(meta.get('dc', {}))}. IP fit: {fit_words(meta.get('ip', {}))}."
    facts += [
        ("readings", reading_words(qc)),
        ("fits", fits),
        (
            "doi",
            f"DOI: chargeability by its {DOI_WORDS.get(str(bases.get('ip')), 'judged')} index, "
            f"resistivity by its {DOI_WORDS.get(str(bases.get('dc')), 'judged')} index, each at "
            f"or below {line.doi_threshold:g}.",
        ),
        (
            "chargeability",
            "Chargeability: "
            + threshold_words(line.chargeable_mv_v, _threshold_marks(s), CHARGEABLE_WORDS)
            + ".",
        ),
        (
            "below_doi",
            f"Chargeable cells below the DOI line: {below}."
            if below
            else "No chargeable cell below the DOI line.",
        ),
        (
            "ground",
            f"Ground: {Path(str(meta.get('terrain_source') or 'station elevations')).stem}.",
        ),
        ("decision", f"Decision use: {decision.replace('_', ' ')}."),
    ]
    return facts


# ---- joint 3-D models ----------------------------------------------------------------------------
def _volume_line_page(c: _Context, line, volume, name: str):
    """One quantity of a line: a. its 2.5-D section above b. the joint 3-D model's cells along
    the same line, at one scale and on the line's own colour stretch, as the drill package draws
    a long section's two models of a quantity (the owner's request of 3 December 2026)."""

    s = c.sections[line.line_id]
    key = (volume.key, line.line_id)
    if key not in c.volume_sections:
        c.volume_sections[key] = volume_section(line, s, volume)
    v = c.volume_sections[key]
    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"{line_title(line.line_id)}{f' ({area})' if area else ''}: {name}, 2.5-D model above the joint 3-D model",
    )  # fmt: skip
    alone = name == "chargeability" and line.line_id in volume.resistivity_only
    placed = _fit(section_frame.panel_slots(2, key_in=KEY_IN), [s, v], joint=True, epsg=c.epsg)
    axis = _axis(c, line, placed)
    (rect, drawn, limits), (low_rect, low_drawn, low_limits) = placed
    panels = [
        _draw_section(
            figure, rect, drawn, name, limits=limits,
            title=f"a. {QUANTITIES[name]}, {line.line_id}, 2.5-D model, run {line.run_id}",
            bar_label=_bar_words(s, name),
        )
    ]  # fmt: skip
    title = (
        f"b. {QUANTITIES[name]}, {line.line_id}, joint 3-D model of {', '.join(volume.lines)}, "
        f"run {volume.run_id}, on the vertical plane through the line's stations"
    )
    if alone:
        _resistivity_only_panel(figure, low_rect, line, volume, title, axis)
    else:
        panels.append(
            _draw_section(
                figure, low_rect, low_drawn, name, limits=low_limits, title=title, axis=axis,
                bar_label=_bar_words(v, name, own=False),
            )
        )  # fmt: skip
    _key(figure, panels, _ground_words(line, placed))
    return figure


def _resistivity_only_panel(figure, rect, line, volume, title: str, axis: str) -> None:
    """In place of the 3-D chargeability of a line the run inverted for resistivity only, why
    there is none: its chargeability is not the quantity the model's chargeability is. The panel
    keeps its slot, title and station axis, so the page reads as every other."""

    axes = figure.add_axes(rect)
    axes.set_yticks([])
    axes.set_xticks([])
    axes.set_xlabel(axis, fontsize=6.5, loc="left")
    across = rect[2] * map_sheets.SHEET_SIZE_IN[0] + section_frame.BAR_IN
    package_frame.fit_title(axes, title, across, 1, size=7.0)
    own = volume.chargeability_of(line.line_id) or "a chargeability of its own definition"
    others = sorted({volume.chargeability_of(other) for other in volume.chargeability_lines} - {""})
    text = (
        f"Not inverted in 3-D. The run fitted {line.line_id}'s readings for resistivity only; "
        f"its receiver measures {own}. The model's chargeability is that of "
        f"{', '.join(volume.chargeability_lines)}"
        + (f" ({'; '.join(others)})" if others else "")
        + ", a quantity of its own window."
    )
    width = rect[2] * map_sheets.SHEET_SIZE_IN[0] * 0.6
    axes.text(
        0.02, 0.92, package_frame.wrap(text, width, 7.0), transform=axes.transAxes,
        fontsize=7.0, va="top",
    )  # fmt: skip


def _volume_notes(c: _Context, volumes: Sequence[Any] | None = None) -> list[str]:
    """The notes ahead of the IP 3-D package's line pages: what every page draws, said once,
    then the record of each of ``volumes`` (every joint 3-D model where not given)."""

    notes = [
        "What each line's pages draw",
        "  For each line a page of its chargeability and a page of its resistivity: a. the line's "
        "2.5-D model above b. the joint 3-D model on the vertical plane through the line's "
        "stations, at one true scale, no vertical exaggeration, both on the line's own colour "
        "stretch, so one colour is one value in both models. Every panel takes the page's whole "
        "width: the line's electrode spread fills it, or, where the depth needs more height, "
        "the panels run on past both its ends, hatched there as holding no model; each reaches "
        f"at least {DEPTH_MARGIN:.0%} of the elevation range below the deeper "
        f"of the two models' DOI, in full colour under each DOI line. Both {INTERPOLATED_WORDS}, "
        f"the 3-D model's between the centres of the cells the plane cuts. {FLUSH_WORDS}. The "
        "station axis states the page's true scale, coordinate system and elevation datum.",
        "  Black line: the depth of investigation by each run's rule; in the 3-D model the base "
        "of the cells from the ground down whose DOI index (IP for chargeability, DC for "
        "resistivity) is at most the model's DOI threshold at each electrode, "
        f"{DOI_MEDIAN_WORDS}. Dashed contour: each run's chargeable threshold, "
        "drawn where the chargeability above its DOI line reaches it.",
        f"  Colours: chargeability {_palette('chargeability')} on a linear scale, resistivity "
        f"{_palette('resistivity')} on a logarithmic one, over the 2nd-98th percentiles of the "
        "line's 2.5-D cells inside its DOI, named beside each colour bar. The depth slices keep "
        "one stretch per model at every depth, over its resolved slice cells.",
        "Each joint 3-D model",
    ]
    for volume in c.volumes if volumes is None else volumes:
        meta = volume.metadata
        # The model's record, on a page that runs on as long as it needs, names the slices left
        # out: a depth page's notes fill their band (Urtiin Gol's 200 m page had no room).
        left_out = ip_depth_slices.left_out_words(
            volume, c.beyond_doi.get(volume.key, ()), c.repeated.get(volume.key, ())
        )
        notes.append(
            f"  {volume.key}: the joint 3-D model of {', '.join(volume.lines)} (run "
            f"{volume.run_id}); DC {fit_words(meta.get('dc', {}))}, IP "
            f"{fit_words(meta.get('ip', {}))}"
            + (" (this chargeability fit)" if volume.fits > 1 else "")
            + (
                f"; its chargeability is that of {', '.join(volume.chargeability_lines)}, and "
                f"{', '.join(volume.resistivity_only)} entered its resistivity alone"
                if volume.resistivity_only
                else ""
            )
            + f"; chargeable threshold {volume.chargeable_mv_v:.1f} mV/V; DOI index at most "
            f"{volume.doi_threshold:g}." + (f" {left_out}" if left_out else "")
        )
    return notes


def _read_slice(path: Path, epsg: int):
    """A depth slice's values (NaN off the model) and its extent (west, east, south, north)."""

    import rasterio

    with rasterio.open(path) as source:
        if source.crs is None or source.crs.to_epsg() != epsg:
            raise ValueError(f"{path.name} is not in EPSG:{epsg}")
        values = source.read(1, masked=True).astype(float).filled(np.nan)
        left, bottom, right, top = source.bounds
    return values, (left, right, bottom, top)


def _draw_doi_edge(axes, xs, ys, values, index, level: float) -> None:
    """The edge of a depth slice's depth of investigation, drawn as the sections draw their DOI
    line: the contour of the slice's DOI index at the run's level over the cells it holds."""

    held = np.ma.masked_invalid(np.where(np.isfinite(values), index, np.nan))
    if held.count() > 10 and held.min() < level < held.max():
        edge = axes.contour(
            xs, ys, held, levels=[level], colors=DOI_LINE["color"], linewidths=DOI_LINE["lw"],
            zorder=3,
        )  # fmt: skip
        edge.set_path_effects(DOI_LINE["path_effects"])


def _volume_depth_sheet(c: _Context, volume, depth: float):
    """The joint 3-D model's chargeability and resistivity slices at one depth below ground over
    its lines in full colour, the edge of the model's depth of investigation a black line. The
    model's record in the notes names the slices that draw on no page (:func:`_volume_notes`)."""

    figure = map_sheets.new_sheet()
    held = [line for line in c.lines if volume.owns(line.line_id)]
    names = sorted({c.area_of(line.line_id) for line in held} - {""})
    fit = f" ({', '.join(volume.chargeability_lines)})" if volume.fits > 1 else ""
    map_sheets.titles(
        figure, c.project,
        f"{' and '.join(names) + ': ' if names else ''}joint 3-D model{fit}, {depth:g} m below "
        "ground",
    )  # fmt: skip
    traces = [line.trace for line in held]
    west, south, east, north = _bounds(traces or list(c.boundary))
    around = sheet_package.padded((west, east, south, north), 0.12)
    marks = ThresholdMarks()
    for rect, name, label in (
        ((0.04, 0.17, 0.38, 0.68), "chargeability", "Chargeability"),
        ((0.55, 0.17, 0.38, 0.68), "resistivity", "Resistivity"),
    ):
        frame = sheet_package.to_panel(around, rect)
        axes = _map(figure, c, rect, frame)
        slices = volume.slices[depth]
        values, extent = _read_slice(slices[name], c.epsg)
        index = read_slice_values(slices["doi_ip" if name == "chargeability" else "doi_dc"])
        scale = c.volume_scales[(volume.key, name)]
        rgba = color_ramps.colourize(values, scale)
        map_sheets.draw_cells(axes, rgba, extent, zorder=2)
        ys = np.linspace(extent[3], extent[2], values.shape[0])
        xs = np.linspace(extent[0], extent[1], values.shape[1])
        _draw_doi_edge(axes, xs, ys, values, index, volume.doi_threshold)
        threshold = volume.chargeable_mv_v
        if name == "chargeability":
            marks = threshold_marks(
                threshold, np.ma.masked_invalid(values), (scale.minimum, scale.maximum)
            )
            if marks.contour:
                axes.contour(
                    xs, ys, np.ma.masked_invalid(values), levels=[threshold], colors="black",
                    linewidths=0.6, linestyles=[CONTOUR_DASHES], zorder=3,
                )  # fmt: skip
        for area_name, geometry, _, colour in c.areas:
            if area_name in names:
                map_sheets.draw_outline(
                    axes, map_sheets.exterior(geometry), colour=colour, width=1.0
                )
        for line in held:
            _draw_line(axes, line, "black", width=0.9)
            _line_label(axes, line, frame, size=5.8)
        axes.set_title(f"{label}, {depth:g} m below ground", fontsize=8, loc="left", pad=3)
        axes.apply_aspect()
        box = axes.get_position()
        ramp = map_sheets.ramp_bar(
            figure, scale, (box.x1 + 0.006, box.y0 + box.height * 0.2, 0.009, box.height * 0.6),
            title=scale.unit, size=6.2,
        )  # fmt: skip
        decade_ticks(ramp, scale)
        if name == "chargeability" and marks.mark:
            ramp.axhline(threshold, color="black", lw=0.9, ls=CONTOUR_DASHES)
    map_sheets.north_arrow(figure, x=0.95, y=0.10, height=0.06)
    charge = c.volume_scales[(volume.key, "chargeability")]
    rho = c.volume_scales[(volume.key, "resistivity")]
    notes = [
        f"The joint 3-D model of {', '.join(volume.lines)} (run {volume.run_id}) {depth:g} m below "
        "ground, the slice its run wrote, every cell in full colour. Black line: the edge of its "
        "depth of investigation, beyond which the DOI index (IP for chargeability, DC for "
        f"resistivity) is above {volume.doi_threshold:g}.",
        *(
            [
                "The chargeability is that of "
                f"{', '.join(volume.chargeability_lines)}, drawn over the ground those lines "
                "constrain"
                + (
                    ": the run fits each decay window its lines measured on its own, so "
                    f"{', '.join(volume.resistivity_only)} are not in it"
                    if volume.fits > 1
                    else f"; {', '.join(volume.resistivity_only)} entered the resistivity alone"
                )
                + ". The resistivity is that of every line."
            ]
            if volume.resistivity_only
            else []
        ),
        "One colour stretch at every depth, over the resolved slice cells not held at a bound "
        f"of the inversion (those are drawn at their values): chargeability "
        f"{_palette('chargeability')}, linear {_value(charge.minimum)}-{_value(charge.maximum)} "
        f"mV/V; resistivity {_palette('resistivity')}, logarithmic {_value(rho.minimum)}-"
        f"{_value(rho.maximum)} ohm m.",
        "Chargeability: "
        + threshold_words(
            volume.chargeable_mv_v, marks, CHARGEABLE_WORDS, values=f"every value at {depth:g} m"
        )
        + ".",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=0.12, width=200, bottom=0.04, size=6.4)
    return figure


# ---- plans ---------------------------------------------------------------------------------------
def _licence_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "DC/IP lines")
    frame = sheet_package.to_panel(c.frame, _MAP)
    axes = _map(figure, c, _MAP, frame)
    geology_map.draw_sheet_maps(axes, c.geology, frame)
    names = []
    for name, geometry, _, colour in c.areas:
        map_sheets.draw_outline(axes, map_sheets.exterior(geometry), colour=colour, width=1.1)
        names.append(_area_label(axes, geometry, name, colour))
    for line in c.lines:
        _draw_line(axes, line, c.colour_of(line.line_id), width=1.6)
    _line_labels(axes, [(line, 6.2, "black") for line in c.lines], frame, names)
    _legend(figure, c, (0.69, 0.80), include_areas=True)
    table = [("Line", "Area", "Length m", "Electrodes", "Readings")]
    for line in c.lines:
        qc = line.metadata.get("qc", {})
        table.append(
            (
                line.line_id,
                c.area_of(line.line_id) or map_sheets.MISSING,
                f"{line.length_m:,.0f}",
                f"{line.metadata.get('electrodes')} @ {line.metadata.get('electrode_spacing_m', 0):g} m",
                f"{qc.get('input_readings', '')}",
            )
        )
    bottom = sheet_tables.table(
        figure, table, x=0.69, y=0.62, widths=(0.055, 0.065, 0.05, 0.06, 0.05), size=6.4
    )
    # The arrow stands under the table, as on the area plans, where the table leaves it room
    # (the area plans' notes stop at 0.20 for it); a licence of many lines takes that room, and
    # the arrow then stands right of the key, clear of its labels.
    if bottom >= 0.2:
        map_sheets.north_arrow(figure, x=0.71, y=0.10, height=0.06)
    else:
        map_sheets.north_arrow(figure, x=0.93, y=0.72, height=0.06)
    return figure


def _area_plan(c: _Context, name: str, geometry, ids: Sequence[str], colour: str):
    from shapely.geometry import box

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, f"{name}: DC/IP lines")
    held = [line for line in c.lines if line.line_id in ids]
    west, south, east, north = _bounds([geometry, *(line.trace for line in held)])
    frame = sheet_package.to_panel(sheet_package.padded((west, east, south, north), 0.08), _MAP)
    axes = _map(figure, c, _MAP, frame)
    geology_map.draw_sheet_maps(axes, c.geology, frame, area=name)
    for other_name, other, _, other_colour in c.areas:
        if other_name != name:
            map_sheets.draw_outline(
                axes, map_sheets.exterior(other), colour=other_colour, width=0.8
            )
    map_sheets.draw_outline(axes, map_sheets.exterior(geometry), colour=colour, width=1.4)
    view = box(frame[0], frame[2], frame[1], frame[3])
    others = [line for line in c.lines if line.line_id not in ids and line.trace.intersects(view)]
    for line in others:
        _draw_line(axes, line, FAINT_LINE, width=0.9)
    for line in held:
        _draw_line(axes, line, colour, width=1.8)
        _station_marks(axes, line, frame)
    labels = [(line, 7.0, "black") for line in held]
    _line_labels(axes, labels + [(line, 5.5, FAINT_LINE) for line in others], frame)
    map_sheets.north_arrow(figure, x=0.71, y=0.10, height=0.06)
    _legend(figure, c, (0.69, 0.80), area=(name, colour, bool(others)))
    notes = []
    for line in held:
        meta = line.metadata
        notes.append(
            f"{line.line_id}: {line.length_m:,.0f} m, stations {line.stations.station_m.min():.0f} "
            f"to {line.stations.station_m.max():.0f} m, {meta.get('electrodes')} electrodes at "
            f"{meta.get('electrode_spacing_m', 0):g} m; DC {fit_words(meta.get('dc', {}))}, IP "
            f"{fit_words(meta.get('ip', {}))}; run {line.run_id}."
        )
    notes.append("Station marks every 250 m along each line, labelled every 500 m.")
    map_sheets.wrapped(figure, notes, x=0.69, y=0.62, width=48, bottom=0.20, size=6.8)
    return figure


def _map(figure, c: _Context, rect, frame):
    axes = figure.add_axes(rect)
    axes.set_facecolor("white")
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.draw_relief(axes, c.shade(frame), frame, alpha=0.55)
    map_sheets.graticule(axes, frame, c.epsg)
    map_sheets.scale_bar(axes, frame)
    for geometry in c.boundary:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.BOUNDARY_COLOUR, width=1.0,
            dashes=(5, 3),
        )  # fmt: skip
    return axes


def _locator(figure, c: _Context, line_id: str) -> None:
    """Where the line lies: the licence with its detail areas and every line, this one black, at
    the top right of the page in the band of its titles (``section_frame.band_rect``), its title
    left of it."""

    west, east, south, north = c.frame
    aspect = (east - west) / max(north - south, 1e-9)
    rect = section_frame.band_rect(min(section_frame.band_height_in() * aspect, 3.0))
    frame = sheet_package.to_panel(c.frame, rect)
    axes = figure.add_axes(rect)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="NE")
    axes.set_xticks([])
    axes.set_yticks([])
    for geometry in c.boundary:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.BOUNDARY_COLOUR, width=0.6,
            dashes=(4, 2),
        )  # fmt: skip
    for _name, geometry, _, colour in c.areas:
        map_sheets.draw_outline(axes, map_sheets.exterior(geometry), colour=colour, width=0.5)
    for line in c.lines:
        if line.line_id != line_id:
            _draw_line(axes, line, FAINT_LINE, width=0.5)
    line = next(item for item in c.lines if item.line_id == line_id)
    _draw_line(axes, line, "black", width=1.6)
    section_frame.band_title(figure, rect, f"{line_id} on the licence", 6.0)


def _draw_line(axes, line, colour: str, *, width: float) -> None:
    x, y = line.trace.xy
    axes.plot(x, y, color=colour, lw=width, zorder=4, solid_capstyle="round")


def _line_labels(axes, labels, frame, reserved=()) -> None:
    """Each line's name (``labels``: line, font size, colour) beyond whichever end of the line
    keeps it clear of the names already set, of ``reserved`` texts and of the map's legend.
    Lines 50 m apart print their names over each other at licence scale; a name with no clear
    end is left out, since the area plans and the tables name every line."""

    from matplotlib.legend import Legend

    axes.apply_aspect()
    renderer = axes.figure.canvas.get_renderer()
    taken = [item.get_window_extent(renderer) for item in reserved]
    taken += [
        child.get_window_extent(renderer)
        for child in axes.get_children()
        if isinstance(child, Legend) and child.get_visible()
    ]
    for line, size, colour in labels:
        for end in (0, -1):
            text = _line_label(axes, line, frame, size=size, colour=colour, end=end)
            extent = text.get_window_extent(renderer)
            if not any(extent.overlaps(other) for other in taken):
                taken.append(extent)
                break
            text.remove()


def _line_label(axes, line, frame, *, size: float, colour: str = "black", end: int = 0):
    """The line's name beyond its first station (or its last, ``end`` -1), set away from the
    line along its direction."""

    stations = line.stations
    e, n = stations.easting.to_numpy(float), stations.northing.to_numpy(float)
    if end == -1:
        e, n = e[::-1], n[::-1]
    length = math.hypot(e[0] - e[-1], n[0] - n[-1]) or 1.0
    ue, un = (e[0] - e[-1]) / length, (n[0] - n[-1]) / length
    offset = max(frame[1] - frame[0], frame[3] - frame[2]) * 0.006
    return axes.text(
        e[0] + ue * offset, n[0] + un * offset, line.line_id, fontsize=size,
        ha="right" if ue < -0.5 else "left" if ue > 0.5 else "center",
        va="top" if un < -0.5 else "bottom" if un > 0.5 else "center",
        color=colour, zorder=6, path_effects=HALO,
    )  # fmt: skip


def _station_marks(axes, line, frame) -> None:
    stations = line.stations
    s = stations.station_m.to_numpy(float)
    marks = np.arange(math.ceil(s.min() / 250.0) * 250.0, s.max() + 0.1, 250.0)
    e = np.interp(marks, s, stations.easting.to_numpy(float))
    n = np.interp(marks, s, stations.northing.to_numpy(float))
    axes.plot(e, n, ls="none", marker="o", markersize=2.4, color="black", zorder=5)
    offset = max(frame[1] - frame[0], frame[3] - frame[2]) * 0.008
    for mark, x, y in zip(marks, e, n, strict=True):
        if mark % 500.0 == 0.0:
            axes.text(
                x + offset, y + offset, f"{mark:.0f}", fontsize=5.4, zorder=6, path_effects=HALO,
            )  # fmt: skip


def _area_label(axes, geometry, name: str, colour: str):
    west, _south, _east, north = geometry.bounds
    return axes.text(
        west, north, name, fontsize=7, color=colour, fontweight="bold", ha="left", va="bottom",
        zorder=6, path_effects=HALO,
    )  # fmt: skip


def _legend(figure, c: _Context, anchor, *, include_areas: bool = False, area=None) -> None:
    from matplotlib.lines import Line2D

    handles = [
        Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, lw=1.0, dashes=(5, 3), label="Licence")
    ]
    if include_areas:
        handles += [
            Line2D([], [], color=colour, lw=1.6, label=f"{name} area and its lines")
            for name, _, _, colour in c.areas
        ]
        if any(not c.area_of(line.line_id) for line in c.lines):
            handles.append(Line2D([], [], color=OTHER_LINES, lw=1.6, label="other lines"))
    if area is not None:
        name, colour, others = area
        handles.append(Line2D([], [], color=colour, lw=1.6, label=f"{name} area and its lines"))
        if others:
            handles.append(Line2D([], [], color=FAINT_LINE, lw=0.9, label="other lines"))
        handles.append(
            Line2D([], [], color="black", ls="none", marker="o", markersize=2.4,
                   label="station every 250 m")
        )  # fmt: skip
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=anchor, fontsize=7, frameon=False
    )


# ---- summary -------------------------------------------------------------------------------------
def _summary_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "DC resistivity and induced polarisation: 2.5-D sections")
    method = [
        "Each line was inverted on its own by ip.process: DC readings recover a bounded "
        "log-conductivity model, then the chargeability is recovered with that conductivity "
        "fixed (two-stage DC-to-IP inversion in SimPEG 2.5-D). The sections here are redrawn "
        "from each run's own model cells; nothing was re-inverted or recalculated.",
        "Colours follow the shared colour standard "
        f"{color_ramps.STYLE_VERSION}: chargeability {_palette('chargeability')} on a linear "
        f"scale, resistivity {_palette('resistivity')} on a logarithmic scale. Each line keeps "
        "its own stretch over the 2nd-98th percentiles of its cells inside its depth of "
        "investigation and electrode spread; cells held at a resistivity bound of the inversion "
        "are drawn at their values and left out of the stretch.",
        "The depth of investigation is the run's own: each quantity's judged index (the "
        "reference-model pair where the run found it usable, else the sensitivity index) at or "
        "below the run's threshold. The dashed contour is the run's chargeable threshold: "
        f"{ip_package_outputs.threshold_rule_words(c.lines)}.",
    ]
    figure.text(0.04, 0.875, "Method", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, method, x=0.04, y=0.85, width=210, bottom=0.72, size=7.0)
    figure.text(0.04, 0.705, "Lines", fontsize=10, fontweight="bold", va="top")
    table = [
        (
            "Line", "Area", "Length m", "Electrodes", "Readings", "Kept DC/IP", "Set aside",
            "Down-wt.", "DOI IP/DC", "Chargeable", "Reciprocals",
        )
    ]  # fmt: skip
    for line in c.lines:
        meta = line.metadata
        qc = meta.get("qc", {})
        doi = meta.get("depth_of_investigation", {})
        bases = doi.get("basis") if isinstance(doi.get("basis"), dict) else {}
        reciprocity = line.reciprocity
        table.append(
            (
                line.line_id,
                c.area_of(line.line_id) or map_sheets.MISSING,
                f"{line.length_m:,.0f}",
                f"{meta.get('electrodes')} @ {meta.get('electrode_spacing_m', 0):g} m",
                str(qc.get("input_readings", "")),
                f"{qc.get('dc_used', '')} / {qc.get('ip_used', '')}",
                set_aside_words(qc, short=True) or "none",
                str(reason_count(qc, DOWNWEIGHTED)),
                f"{DOI_SHORT.get(str(bases.get('ip')), '-')} / "
                f"{DOI_SHORT.get(str(bases.get('dc')), '-')}",
                f"{line.chargeable_mv_v:.1f}",
                f"{reciprocity.get('paired_observations', '-')} of "
                f"{reciprocity.get('observations', '-')}",
            )
        )
    y = sheet_tables.table(
        figure, table, x=0.04, y=0.675,
        widths=(0.07, 0.08, 0.06, 0.07, 0.06, 0.07, 0.235, 0.06, 0.07, 0.07, 0.08),
        size=6.3,
    )  # fmt: skip
    notes = [
        "Set aside: readings in neither fit, by the run's QC rule. Down-wt.: readings kept with "
        "a larger IP uncertainty for their decay shape. DOI: the index each quantity is judged "
        "by, reference pair or sensitivity. Chargeable: the run's chargeable threshold in mV/V. "
        "Reciprocals: the line's readings with a measured DC reciprocal, of all its readings. "
        "How well each line's models fit its readings is on the next sheet.",
        *declared_notes(c),
        *repeat_notes(c),
        "Runs: " + ", ".join(dict.fromkeys(line.run_id for line in c.lines)) + ".",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=y - 0.02, width=210, bottom=0.05, size=6.6)
    return figure


# ---- facts ---------------------------------------------------------------------------------------
def _facts(c: _Context, pdf_path: Path, area_paths: dict[str, Path], pages: list[str]) -> dict:
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    lines = []
    for line in c.lines:
        s = c.sections[line.line_id]
        meta = line.metadata
        lines.append(
            {
                "line_id": line.line_id,
                "run_id": line.run_id,
                "area": c.area_of(line.line_id) or None,
                "length_m": round(line.length_m, 1),
                "electrodes": meta.get("electrodes"),
                "electrode_spacing_m": meta.get("electrode_spacing_m"),
                "electrode_span_m": [line.electrode_from, line.electrode_to],
                "qc": meta.get("qc", {}),
                "dc_fit": ip_package_outputs.fit_record(meta.get("dc", {})),
                "ip_fit": ip_package_outputs.fit_record(meta.get("ip", {})),
                "doi_threshold": line.doi_threshold,
                "doi_basis": (meta.get("depth_of_investigation") or {}).get("basis"),
                "chargeable_threshold_mv_v": line.chargeable_mv_v,
                "decision_use": (meta.get("model_support") or {}).get("decision_use"),
                "cells_held_at_resistivity_bound": s.held_cells,
                "colour_scales": {name: scale.as_dict() for name, scale in s.scales.items()},
                "colour_stretch_inside_doi": s.stretched_in_doi,
                "reciprocity": line.reciprocity,
            }
        )
    inputs = sorted(
        {path for line in c.lines for path in line.files}
        | {path for volume in c.volumes for path in volume.files}
        | {
            path
            for volume in c.volumes
            for item in volume.slices.values()
            for path in item.values()
        }
        | set(_terrain_inputs(c))
    )
    return {
        "project": c.project,
        "epsg": c.epsg,
        "style_version": color_ramps.STYLE_VERSION,
        "runs": [
            {"run_id": run_id, "path": str(run), "lines": ids}
            for run_id, (run, ids) in _runs(c).items()
        ],
        "lines": lines,
        "detail_areas": [{"name": name, "lines": ids} for name, _, ids, _ in c.areas],
        "volumes": [
            {
                "run_id": volume.run_id,
                "fit": volume.key,
                "path": str(volume.run),
                "lines": list(volume.lines),
                "chargeability_lines": list(volume.chargeability_lines),
                "resistivity_only_lines": list(volume.resistivity_only),
                "chargeable_threshold_mv_v": volume.chargeable_mv_v,
                "doi_threshold": volume.doi_threshold,
                "depths_m": list(volume.slices),
                "depths_beyond_doi_m": list(c.beyond_doi.get(volume.key, ())),
                "depths_repeating_m": list(c.repeated.get(volume.key, ())),
                "dc_fit": ip_package_outputs.fit_record(volume.metadata.get("dc", {})),
                "ip_fit": ip_package_outputs.fit_record(volume.metadata.get("ip", {})),
                "colour_scales": {
                    name: c.volume_scales[(volume.key, name)].as_dict()
                    for name in ("chargeability", "resistivity")
                },
            }
            for volume in c.volumes
        ],
        "pdf": pdf_path.name,
        "area_pdfs": {name: path.name for name, path in area_paths.items()},
        "pages": pages,
        "inputs": [{"path": str(path), "sha256": sha256_file(path)} for path in inputs],
        "qualification": "Presentation of finished 2.5-D DC/IP inversions: every section is "
        "the run's own model, interpolated bilinearly between its cell centres for display only "
        "(resistivity in log10), with the run's own DOI rule, chargeable threshold and fit "
        "records. A joint 3-D model is drawn from its own cells, along a line interpolated "
        "trilinearly between the centres of its cells and in its depth slices cell for "
        "cell, with its own DOI index, level, threshold and fit.",
    }


def _terrain_inputs(c: _Context) -> list[Path]:
    """The package's hillshade terrain and the terrain each line's run took its ground from,
    which its panels draw past the line's ends (``ip_section_display.run_terrain``)."""

    own = [Path(c.terrain)] if c.terrain is not None else []
    return own + [path for line in c.lines if (path := run_terrain(line)) is not None]


def _runs(c: _Context) -> dict[str, tuple[Path, list[str]]]:
    runs: dict[str, tuple[Path, list[str]]] = {}
    for line in c.lines:
        runs.setdefault(line.run_id, (line.run, []))[1].append(line.line_id)
    return runs


# ---- words and values ----------------------------------------------------------------------------


def _palette(quantity: str) -> str:
    return color_ramps.PALETTE_NAMES[color_ramps.palette_of(quantity)]


def _value(value) -> str:
    return map_sheets.format_value(value) if value is not None else map_sheets.MISSING


def _bounds(geometries) -> tuple[float, float, float, float]:
    boxes = np.array([geometry.bounds for geometry in geometries if not geometry.is_empty])
    return (
        float(boxes[:, 0].min()),
        float(boxes[:, 1].min()),
        float(boxes[:, 2].max()),
        float(boxes[:, 3].max()),
    )
