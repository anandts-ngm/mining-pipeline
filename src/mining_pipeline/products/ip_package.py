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
linearly between the model's cell centres for display, resistivity in log10, so every value drawn
is a cell's; each line keeps its own colour stretch over its cells, and the depth of
investigation follows the run's own rule. Every document closes with the package's Table 1
(``products.table1``) and the Methods and Sources sheets every package ends with, and beside the
sheets lie the package's standard outputs (``products.ip_package_outputs``). Nothing here
computes a scientific quantity.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.ip.survey import file_time
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    ip_package_outputs,
    map_sheets,
    package_outputs,
    sheet_package,
    table1,
)
from mining_pipeline.products.ip_package_outputs import (
    DOI_SHORT,
    DOI_WORDS,
    DOWNWEIGHTED,
    SECTIONS,
    VOLUMES,
    declared_notes,
    fit_short,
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
    DOI_MEDIAN_STATIONS,
    FLUSH_WORDS,
    HALO,
    INTERPOLATED_WORDS,
    Section,
    clip_to_ground,
    crop,
    decade_ticks,
    doi_window,
    flush,
    hatch_unmodelled,
    line_section,
    line_views,
    scale_denominator,
    volume_section,
)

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
    #: The declared geological maps (``geology_map.GeologyLayer``).
    geology: tuple = ()
    #: The satellite background under the plans (``satellite_background.Background``), if any.
    background: Any = None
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
        for name in ("chargeability", "resistivity"):
            context.volume_scales[(volume.key, name)] = _volume_scale(volume, name)
    stem = sheet_package.safe_name(project, "area")
    # Each page names the PDFs it belongs to: the package's, and an area's for that area's pages.
    makers: list[tuple[str, Callable[[], Any], tuple[str, ...]]] = (
        [("Summary", lambda: _summary_sheet(context), ())] if kind == SECTIONS else []
    )
    makers.append(("Licence_Plan", lambda: _licence_sheet(context), ()))
    for line in lines:
        owners = tuple(name for name, _, ids, _ in areas if line.line_id in ids)
        if kind == SECTIONS:
            makers.append(
                (
                    f"Line_{sheet_package.safe_name(line.line_id, 'area')}_Sections",
                    lambda line=line: _line_sheet(context, line),
                    owners,
                )
            )
        for volume in context.volumes:
            if volume.owns(line.line_id):
                makers.append(
                    (
                        f"Line_{sheet_package.safe_name(line.line_id, 'area')}_3D_Model",
                        lambda line=line, volume=volume: _volume_line_sheet(context, line, volume),
                        owners,
                    )
                )
    for volume in context.volumes:
        owners = tuple(
            name for name, _, ids, _ in areas if any(volume.owns(line_id) for line_id in ids)
        )
        for depth in volume.slices:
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
    for area, path in area_paths.items():
        own = [sheet_package.Sheet(name, make) for name, make, owners in makers if area in owners]
        ordered = [
            sheet
            for sheet in own
            if sheet.name.startswith(sheet_package.safe_name(area, "area") + "_")
        ]
        ordered += [sheet for sheet in own if sheet not in ordered]
        sheet_package.write_document(
            [*ordered, *closing],
            path,
            title=f"{project}: {drawn}, {area}",
            footer=lambda sheet: footer(files[sheet.name]),
        )
    facts = _facts(context, pdf_path, area_paths, list(files.values()))
    if background is not None:
        facts["background"] = background.record()
    atomic_bytes(
        folder / f"{package_stem}_Facts.json", (json.dumps(facts, indent=2) + "\n").encode("utf-8")
    )
    table1.write(folder, package_stem, rows)
    ip_package_outputs.write_outputs(context, folder, package_stem, files=lineage_files, tables=[])
    return facts


# ---- sections ------------------------------------------------------------------------------------
#: Where a joint 3-D page's notes start at the lowest, and how far below its lowest panel they
#: start, in fractions of the page: clear of the panel's station axis and its stated scale.
NOTES_TOP = 0.15
NOTES_BELOW_PANEL = 0.075


def _layout(slots, sections: Sequence[Section]):
    """The panels of one line's page, at one true scale, the same along the line and in depth:
    sections are never exaggerated vertically, so a body's shape and dip read as they are in
    the ground.

    ``slots`` are (left, top, width, height) in figure fractions and ``sections`` the sections
    as far as each must be drawn (to its depth of investigation and margin), each over its
    line's electrode spread. The scale is the larger at which every section's length and depth
    fit their slots (``ip_section_display.line_views``): the line fills its slot's width, or,
    where its depth needs more height than the slot has, the panel is narrowed to the line;
    nothing past the line's ends is drawn. Where a slot holds more depth at that scale, the
    panel shows more ground below the section, under its DOI line, down to its foot, the
    ground below its model's last cells hatched (:func:`_fit`). Returns each panel's rectangle
    and its (x, z) limits in metres.
    """

    half = DISPLAY_STEP_M / 2
    rects = [(left, top - height, width, height) for left, top, width, height in slots]
    deepest = max(s.z_span for s in sections)
    windows = []
    for s in sections:
        x0, z1 = float(s.x[0]) - half, float(s.z[-1]) + half
        windows.append((x0, x0 + s.x_span, z1 - deepest, z1))
    views = line_views(windows, rects, map_sheets.SHEET_SIZE_IN)
    return [(rect, (view[:2], view[2:])) for rect, view in views]


def _fit(slots, fulls: Sequence[Section], *, joint: bool = False):
    """Each whole section of ``fulls`` placed in its slot (:func:`_layout`): the scale is set by
    the sections cut to their depth of investigation and margin (each its own, or with
    ``joint`` the deepest of them all), and each is drawn as deep as its panel then reaches, the
    ground below its model's last cells left in no colour and hatched as holding no model
    (``ip_section_display.flush``), so every panel of a page keeps its whole slot. Returns
    (rectangle, section to draw, limits) per panel."""

    windows = [doi_window(*fulls)] * len(fulls) if joint else [doi_window(f) for f in fulls]
    shown = [crop(full, *window) for full, window in zip(fulls, windows, strict=True)]
    return [
        (rect, flush(crop(full, min(limits[1][0], window[0]), window[1]), limits[1][0]), limits)
        for (rect, limits), full, window in zip(_layout(slots, shown), fulls, windows, strict=True)
    ]


def _scale_words(placed) -> str:
    """A page's true scale in words, from its first placed panel (:func:`_fit`)."""

    rect, _, (x_limits, _) = placed[0]
    denominator = scale_denominator(x_limits, rect, map_sheets.SHEET_SIZE_IN)
    return f"true scale 1:{denominator:,.0f}, no vertical exaggeration"


def _draw_section(
    figure, rect, s: Section, name: str, *, limits, title: str,
    bar: bool = True, size: float = 6.5, true_scale: str = "",
):  # fmt: skip
    """One panel over ``limits`` ((x, z) in metres, :func:`_layout`): the field on its line's
    scale in full colour, the DOI line, the ground and the electrodes, with its colour bar to
    the right of the panel and the page's ``true_scale`` under its station axis. The ground the
    model does not reach is hatched over no colour, with the model's base a thin dashed line
    (``ip_section_display.flush``). The chargeable threshold is a dashed contour on the section
    and a dashed mark on the bar."""

    axes = figure.add_axes(rect)
    scale = s.scales[name]
    half = DISPLAY_STEP_M / 2
    rgba = color_ramps.colourize(s.fields[name], scale)
    beyond = s.z[:, None] < np.asarray(s.doi[name], float)[None, :]
    drawn = [
        map_sheets.draw_cells(
            axes, rgba, (s.x[0] - half, s.x[-1] + half, s.z[0] - half, s.z[-1] + half),
            origin="lower", zorder=1,
        )
    ]  # fmt: skip
    unmodelled = (getattr(s, "unmodelled", None) or {}).get(name)
    if unmodelled is not None:
        drawn.append(hatch_unmodelled(axes, s.x, s.z, unmodelled))
    threshold = s.line.chargeable_mv_v if name == "chargeability" else math.nan
    marks = _threshold_marks(s) if name == "chargeability" else ThresholdMarks()
    if marks.contour:
        # Below the DOI line the model is the reference model's, so the threshold is not
        # contoured there.
        values = np.ma.masked_invalid(np.where(beyond, np.nan, s.fields[name]))
        drawn.append(
            axes.contour(
                s.x, s.z, values, levels=[threshold], colors="black", linewidths=0.6,
                linestyles=[CONTOUR_DASHES], zorder=4,
            )
        )  # fmt: skip
    clip_to_ground(axes, s.x, s.ground, *drawn)
    axes.plot(s.x, s.doi[name], zorder=4, **DOI_LINE)
    base = (getattr(s, "base", None) or {}).get(name)
    if base is not None and np.isfinite(base).any() and np.nanmax(base) > limits[1][0]:
        axes.plot(s.x, base, zorder=4, **BASE_LINE)
    axes.plot(s.x, s.ground, color="black", lw=0.9, zorder=5)
    axes.plot(
        s.stations, s.station_ground, ls="none", marker="|", markersize=3, color="black",
        markeredgewidth=0.6, zorder=5,
    )  # fmt: skip
    axes.set_xlim(*limits[0])
    axes.set_ylim(*limits[1])
    axes.set_aspect(1.0, adjustable="box", anchor="NW")
    axes.set_title(title, fontsize=size + 1, loc="left", pad=3)
    axes.set_xlabel(f"station (m); {true_scale}" if true_scale else "station (m)", fontsize=size)
    axes.set_ylabel("elevation (m)", fontsize=size)
    axes.tick_params(labelsize=size - 0.5, length=2.5)
    axes.grid(alpha=0.18, lw=0.4)
    if bar:
        axes.apply_aspect()
        box = axes.get_position()
        height = box.height * 0.82
        ramp = map_sheets.ramp_bar(
            figure, scale, (box.x1 + 0.008, box.y0 + (box.height - height) / 2, 0.009, height),
            title=scale.unit, size=size - 0.5,
        )  # fmt: skip
        decade_ticks(ramp, scale)
        if marks.mark:
            ramp.axhline(threshold, color="black", lw=0.9, ls=CONTOUR_DASHES)
    return axes


@dataclass(frozen=True)
class ThresholdMarks:
    """How a chargeability map or section shows its run's chargeable threshold: as a dashed
    ``contour`` where its values above the DOI line cross it, as a dashed ``mark`` on the colour
    bar where it lies inside the stretch; ``above`` where it lies above every value drawn."""

    contour: bool = False
    mark: bool = False
    above: bool = False


def _marks(threshold: float, values, scale: color_ramps.ColorScale) -> ThresholdMarks:
    """How ``values`` (masked where not drawn above the DOI) on ``scale`` show ``threshold``."""

    if not math.isfinite(threshold):
        return ThresholdMarks()
    contour = bool(values.count() > 10 and values.min() < threshold < values.max())
    above = bool(values.count() and threshold >= values.max())
    return ThresholdMarks(contour, scale.minimum < threshold < scale.maximum, above)


def _threshold_marks(s: Section) -> ThresholdMarks:
    """How the chargeability of section ``s`` shows the threshold of its line's run, so its
    notes name only the marks drawn."""

    beyond = s.z[:, None] < np.asarray(s.doi["chargeability"], float)[None, :]
    values = np.ma.masked_invalid(np.where(beyond, np.nan, s.fields["chargeability"]))
    return _marks(s.line.chargeable_mv_v, values, s.scales["chargeability"])


def threshold_words(
    threshold: float, marks: ThresholdMarks, what: str, *, values: str = "every value drawn"
) -> str:
    """The chargeable threshold as the notes name it: the marks drawn for it, or why none is
    (it lies beyond the ``values`` drawn)."""

    if not math.isfinite(threshold):
        return f"{what} is not recorded, so no contour or mark shows it"
    level = f"{threshold:.1f} mV/V"
    if marks.contour and marks.mark:
        return f"dashed contour and dashed mark on the colour bar: {level}, {what}"
    if marks.contour:
        return f"dashed contour: {level}, {what}, beyond the colour stretch"
    if marks.mark:
        return f"dashed mark on the colour bar: {level}, {what}; no drawn value crosses it"
    side = "above" if marks.above else "below"
    return f"{what}, {level}, lies {side} {values}, so no contour or mark shows it"


def _line_sheet(c: _Context, line):
    full = c.sections[line.line_id]
    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"{line_title(line.line_id)}{f' ({area})' if area else ''}: chargeability and resistivity, 2.5-D model",
    )  # fmt: skip
    placed = _fit(((0.06, 0.85, 0.66, 0.33), (0.06, 0.45, 0.66, 0.33)), (full, full))
    scale = _scale_words(placed)
    for (rect, s, limits), name, label in zip(
        placed, ("chargeability", "resistivity"), ("Chargeability", "Resistivity"), strict=True
    ):
        _draw_section(
            figure, rect, s, name, limits=limits,
            title=f"{label}, {line.line_id}", size=7.0, true_scale=scale,
        )  # fmt: skip
    _locator(figure, c, (0.80, 0.68, 0.17, 0.20), line.line_id)
    notes = _line_notes(c, line, full)
    map_sheets.wrapped(figure, notes, x=0.80, y=0.65, width=43, bottom=0.06, size=6.6)
    return figure


def _line_notes(c: _Context, line, s: Section) -> list[str]:
    meta, support = line.metadata, line.support
    qc = meta.get("qc", {})
    doi = meta.get("depth_of_investigation", {})
    bases = doi.get("basis") if isinstance(doi.get("basis"), dict) else {}
    charge, rho = s.scales["chargeability"], s.scales["resistivity"]
    # The line support names the receiver and the recording time; the section metadata keeps the
    # receiver file's raw header, which for some files is a creation note rather than a name.
    instrument = support.get("instrument") or ""
    acquired = file_time(support.get("acquired_local") or "")
    notes = [
        f"Run {line.run_id}.",
        f"{line.length_m:,.0f} m along {len(line.stations)} stations; {meta.get('electrodes')} "
        f"electrodes at {meta.get('electrode_spacing_m', 0):g} m, {meta.get('array', '')} array, "
        f"separations to {meta.get('max_separation_m', 0):g} m"
        + (f"; {instrument}" if instrument else "")
        + (f"; receiver file dated {acquired}" if acquired else "")
        + ".",
        reading_words(qc),
        f"DC fit: {fit_words(meta.get('dc', {}))}. IP fit: {fit_words(meta.get('ip', {}))}.",
        f"Depth of investigation (black line): chargeability by its "
        f"{DOI_WORDS.get(str(bases.get('ip')), 'judged')} index, resistivity by its "
        f"{DOI_WORDS.get(str(bases.get('dc')), 'judged')} index, each at or below "
        f"{line.doi_threshold:g}; the base of the deepest such cell at each electrode, running "
        f"median over {DOI_MEDIAN_STATIONS} stations.",
        f"Chargeability: {_palette('chargeability')}, linear {_value(charge.minimum)}-"
        f"{_value(charge.maximum)} mV/V, the 2nd-98th percentiles of the line's cells "
        f"{_stretch_words(s, 'chargeability', 'IP')}; "
        + threshold_words(line.chargeable_mv_v, _threshold_marks(s), CHARGEABLE_WORDS)
        + ".",
        f"Resistivity: {_palette('resistivity')}, logarithmic {_value(rho.minimum)}-"
        f"{_value(rho.maximum)} ohm m, the 2nd-98th percentiles of the line's cells "
        f"{_stretch_words(s, 'resistivity', 'DC')}.",
    ]
    if s.held_cells:
        notes.append(
            f"{s.held_cells} cells at a resistivity bound of the inversion are drawn at their "
            "values and left out of the colour stretch."
        )
    # The scale is printed under each panel; said again here it pushed the last notes off
    # the column of a line with many readings set aside.
    notes += [
        "Panels: the line's electrode spread at the scale at which it fills their width, "
        "narrower where its depth needs more height than they have; drawn at least to "
        f"{DEPTH_MARGIN:.0%} of the section's elevation range below "
        "its deepest DOI and as deep as the panel then holds, in full colour; below the DOI line "
        "the model is the inversion's reference model rather than the readings'. "
        f"{FLUSH_WORDS}. Ground: the model's surface "
        f"({Path(str(meta.get('terrain_source') or 'station elevations')).stem}); ticks: "
        f"electrodes. Sections {INTERPOLATED_WORDS}.",
        "Run record: decision use "
        + str((meta.get("model_support") or {}).get("decision_use", "not recorded")).replace(
            "_", " "
        )
        + ".",
    ]
    return notes


def _stretch_words(s: Section, name: str, label: str) -> str:
    if s.stretched_in_doi[name]:
        return f"inside its {label} DOI"
    return f"across its electrode spread (its {label} DOI admits too few cells for percentiles)"


# ---- joint 3-D models ----------------------------------------------------------------------------
def _volume_line_sheet(c: _Context, line, volume):
    """The line's 2.5-D sections beside the joint 3-D model's cells along the same line, at one
    scale and on the line's own colour stretch."""

    s = c.sections[line.line_id]
    key = (volume.key, line.line_id)
    if key not in c.volume_sections:
        c.volume_sections[key] = volume_section(line, s, volume)
    v = c.volume_sections[key]
    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"{line_title(line.line_id)}{f' ({area})' if area else ''}: 2.5-D model and joint 3-D model",
    )  # fmt: skip
    alone = line.line_id in volume.resistivity_only
    panels = (
        (s, "chargeability", "Chargeability", "2.5-D model"),
        (s, "resistivity", "Resistivity", "2.5-D model"),
        (v, "chargeability", "Chargeability", "joint 3-D model"),
        (v, "resistivity", "Resistivity", "joint 3-D model"),
    )
    slots = ((0.05, 0.86, 0.37, 0.30), (0.05, 0.50, 0.37, 0.30))
    slots += ((0.53, 0.86, 0.37, 0.30), (0.53, 0.50, 0.37, 0.30))
    placed = _fit(slots, [panel[0] for panel in panels], joint=True)
    scale = _scale_words(placed)
    for (rect, section, limits), (whole, name, label, kind) in zip(placed, panels, strict=True):
        if alone and whole is v and name == "chargeability":
            _resistivity_only_panel(figure, rect, line, volume)
            continue
        _draw_section(
            figure, rect, section, name, limits=limits,
            title=f"{label}, {line.line_id}, {kind}", size=6.4, true_scale=scale,
        )  # fmt: skip
    charge, rho = s.scales["chargeability"], s.scales["resistivity"]
    meta = volume.metadata
    notes = [
        f"Left: the line's 2.5-D model (run {line.run_id}). "
        f"Right: the joint 3-D model of {', '.join(volume.lines)} (run {volume.run_id}) on the "
        "vertical plane through the line's stations"
        + (
            f"; it holds the resistivity of {line.line_id} and the chargeability of "
            f"{', '.join(volume.chargeability_lines)} alone."
            if alone
            else f"; its chargeability is the fit of {', '.join(volume.chargeability_lines)}, "
            "whose receivers measured it over one decay window."
            if volume.fits > 1
            else "."
        )
        + f" Both {INTERPOLATED_WORDS}, the 3-D model's between the centres of the cells the "
        f"plane cuts. {FLUSH_WORDS}.",
        f"Both on the line's own colour stretch, so one colour is one value in both models: "
        f"chargeability {_palette('chargeability')}, linear {_value(charge.minimum)}-"
        f"{_value(charge.maximum)} mV/V; resistivity {_palette('resistivity')}, logarithmic "
        f"{_value(rho.minimum)}-{_value(rho.maximum)} ohm m.",
        "Black line: the depth of investigation by each run's rule; in the 3-D model the base of "
        "the cells from the ground down whose DOI index (IP for chargeability, DC for resistivity) "
        f"is at most {volume.doi_threshold:g} at each electrode, running median over "
        f"{DOI_MEDIAN_STATIONS} stations. "
        + " ".join(
            f"{kind}: {threshold_words(section.line.chargeable_mv_v, _threshold_marks(section), CHARGEABLE_WORDS)}."
            for section, kind in ((s, "2.5-D"), (v, "Joint 3-D"))
            if not (alone and section is v)
        ),  # fmt: skip
        f"Joint 3-D fit: DC {fit_words(meta.get('dc', {}))}, IP {fit_words(meta.get('ip', {}))}"
        + (" (this chargeability fit)" if volume.fits > 1 else "")
        + ". "
        f"{scale[:1].upper()}{scale[1:]}: every panel spans the line's electrode spread, filling "
        "its width or narrower where the depth needs more height, and reaches at least "
        f"{DEPTH_MARGIN:.0%} of the elevation range below the deeper of the two models' DOI, in "
        "full colour under each DOI line.",
    ]
    # The notes start under the lowest panel, below its station axis and the scale stated
    # under it, so where the panels are cut short at their models' base the notes have the room
    # the panels left rather than be cut off at the foot of the page.
    lowest = min(rect[1] for rect, _, _ in placed)
    top = max(NOTES_TOP, lowest - NOTES_BELOW_PANEL)
    map_sheets.wrapped(figure, notes, x=0.05, y=top, width=235, bottom=0.04, size=6.4)
    return figure


def _resistivity_only_panel(figure, rect, line, volume) -> None:
    """In place of the 3-D chargeability of a line the run inverted for resistivity only, why
    there is none: its chargeability is not the quantity the model's chargeability is."""

    own = volume.chargeability_of(line.line_id) or "a chargeability of its own definition"
    others = sorted({volume.chargeability_of(other) for other in volume.chargeability_lines} - {""})
    figure.text(
        rect[0], rect[1] + rect[3], f"Chargeability, {line.line_id}, joint 3-D model",
        fontsize=7.4, va="bottom", ha="left",
    )  # fmt: skip
    text = (
        f"Not inverted in 3-D. The run fitted {line.line_id}'s readings for resistivity only; "
        f"its receiver measures {own}. The chargeability drawn beside it is that of "
        f"{', '.join(volume.chargeability_lines)}"
        + (f" ({'; '.join(others)})" if others else "")
        + ", a quantity of its own window."
    )
    map_sheets.wrapped(
        figure, [text], x=rect[0], y=rect[1] + rect[3] - 0.02, width=60,
        bottom=rect[1], size=6.6,
    )  # fmt: skip


def _read_slice(path: Path, epsg: int):
    """A depth slice's values (NaN off the model) and its extent (west, east, south, north)."""

    import rasterio

    with rasterio.open(path) as source:
        if source.crs is None or source.crs.to_epsg() != epsg:
            raise ValueError(f"{path.name} is not in EPSG:{epsg}")
        values = source.read(1, masked=True).astype(float).filled(np.nan)
        left, bottom, right, top = source.bounds
    return values, (left, right, bottom, top)


def _volume_scale(volume, name: str) -> color_ramps.ColorScale:
    """One colour stretch for a 3-D model's quantity at every depth: its resolved slice cells,
    leaving out those held at a bound of the inversion (drawn at their values, as a section's
    are), so a limit such as 100,000 ohm m saturates the end of the scale instead of setting it."""

    from mining_pipeline.core.ip.model_support import at_bound, member_bounds

    index = "doi_ip" if name == "chargeability" else "doi_dc"
    unit = "mV/V" if name == "chargeability" else "ohm m"
    bounds = member_bounds(
        {"dc_fit": volume.metadata.get("dc"), "ip_fit": volume.metadata.get("ip")}
    )
    held = () if bounds is None else (
        bounds.chargeability_mv_v if name == "chargeability" else bounds.resistivity_ohm_m
    )  # fmt: skip
    resolved = []
    for slices in volume.slices.values():
        if name not in slices or index not in slices:
            continue
        values = _read_slice_values(slices[name])
        doi = _read_slice_values(slices[index])
        keep = np.isfinite(values) & np.isfinite(doi) & (doi <= volume.doi_threshold)
        resolved.append(values[keep & ~at_bound(values, held)])
    found = np.concatenate(resolved) if resolved else np.zeros(0)
    return color_ramps.resolve_scale(color_ramps.quantity_style(name, unit=unit), found)


def _read_slice_values(path: Path) -> np.ndarray:
    import rasterio

    with rasterio.open(path) as source:
        return source.read(1, masked=True).astype(float).filled(np.nan)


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
    its lines in full colour, the edge of the model's depth of investigation a black line."""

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
        index = _read_slice_values(slices["doi_ip" if name == "chargeability" else "doi_dc"])
        scale = c.volume_scales[(volume.key, name)]
        rgba = color_ramps.colourize(values, scale)
        map_sheets.draw_cells(axes, rgba, extent, zorder=2)
        ys = np.linspace(extent[3], extent[2], values.shape[0])
        xs = np.linspace(extent[0], extent[1], values.shape[1])
        _draw_doi_edge(axes, xs, ys, values, index, volume.doi_threshold)
        threshold = volume.chargeable_mv_v
        if name == "chargeability":
            marks = _marks(threshold, np.ma.masked_invalid(values), scale)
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
    map_sheets.north_arrow(figure, x=0.71, y=0.10, height=0.06)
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
    map_sheets.table(
        figure, table, x=0.69, y=0.62, widths=(0.055, 0.065, 0.05, 0.065, 0.045), size=6.4
    )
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


def _locator(figure, c: _Context, rect, line_id: str) -> None:
    frame = sheet_package.to_panel(c.frame, rect)
    axes = figure.add_axes(rect)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="NW")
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
            _draw_line(axes, line, FAINT_LINE, width=0.6)
    line = next(item for item in c.lines if item.line_id == line_id)
    _draw_line(axes, line, "black", width=2.0)
    axes.set_title(f"{line_id} on the licence", fontsize=6.5, loc="left", pad=2)


def _draw_line(axes, line, colour: str, *, width: float) -> None:
    x, y = line.trace.xy
    axes.plot(x, y, color=colour, lw=width, zorder=4, solid_capstyle="round")


def _line_labels(axes, labels, frame, reserved=()) -> None:
    """Each line's name (``labels``: line, font size, colour) beyond whichever end of the line
    keeps it clear of the names already set, of ``reserved`` texts and of the map's legend.
    Lines 50 m apart print their names over each other at licence scale; a name with no clear
    end is left out, since the area plans and the tables name every line."""

    axes.apply_aspect()
    renderer = axes.figure.canvas.get_renderer()
    taken = [item.get_window_extent(renderer) for item in reserved]
    if axes.get_legend() is not None:
        taken.append(axes.get_legend().get_window_extent(renderer))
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
        "8 mV/V or the line's 90th percentile inside its IP DOI, whichever is higher.",
    ]
    figure.text(0.04, 0.875, "Method", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, method, x=0.04, y=0.85, width=210, bottom=0.72, size=7.0)
    figure.text(0.04, 0.705, "Lines", fontsize=10, fontweight="bold", va="top")
    table = [
        (
            "Line", "Area", "Length m", "Electrodes", "Readings", "Kept DC/IP", "Set aside",
            "Down-wt.", "DC nRMS", "IP nRMS", "DOI IP/DC", "Chargeable", "Reciprocals",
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
                fit_short(meta.get("dc", {})),
                fit_short(meta.get("ip", {})),
                f"{DOI_SHORT.get(str(bases.get('ip')), '-')} / "
                f"{DOI_SHORT.get(str(bases.get('dc')), '-')}",
                f"{line.chargeable_mv_v:.1f}",
                f"{reciprocity.get('paired_observations', '-')} of "
                f"{reciprocity.get('observations', '-')}",
            )
        )
    y = map_sheets.table(
        figure, table, x=0.04, y=0.675,
        widths=(0.055, 0.065, 0.05, 0.06, 0.05, 0.06, 0.16, 0.045, 0.09, 0.09, 0.065, 0.06, 0.06),
        size=6.3,
    )  # fmt: skip
    notes = [
        "Set aside: readings in neither fit, by the run's QC rule. Down-wt.: readings kept with "
        "a larger IP uncertainty for their decay shape. DOI: the index each quantity is judged "
        "by, reference pair or sensitivity. Chargeable: the run's chargeable threshold in mV/V. "
        "Reciprocals: the line's readings with a measured DC reciprocal, of all its readings.",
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
        "the run's own model, interpolated linearly between its cell centres for display only "
        "(resistivity in log10), with the run's own DOI rule, chargeable threshold and fit "
        "records. A joint 3-D model is drawn from its own cells, along a line interpolated "
        "between the centres of the cells the section cuts and in its depth slices cell for "
        "cell, with its own DOI index, level, threshold and fit.",
    }


def _terrain_inputs(c: _Context) -> list[Path]:
    return [Path(c.terrain)] if c.terrain is not None else []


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
