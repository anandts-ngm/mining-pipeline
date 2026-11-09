"""The IP package: A4 sheets of the 2.5-D DC/IP sections of finished ``ip.process`` runs, one
PNG per sheet, one PDF of them all and one PDF per detail area.

The sheets are a summary of the lines and their fits, a plan of every line on the licence, a sheet
of chargeability and resistivity sections and a sheet of the data fit for each line, and for each
detail area a plan of its lines and their sections side by side at one scale. Where a joint 3-D
model of the lines is given, each of its lines gets a sheet setting the 3-D model's cells along
the line beside its 2.5-D sections on the line's own colour stretch, and each depth slice the
3-D run wrote gets a plan sheet. Each section is
redrawn from the run's own model cells with the shared colour standard
(``products.ip_section_display``): values are interpolated between cell centres for the picture,
each line keeps its own colour stretch, and the depth of investigation follows the run's own
rule. Every document closes with the package's Table 1 (``products.table1``) and the Methods and
Sources sheets every package ends with, and beside the sheets lie the package's standard outputs
(``products.ip_package_outputs``). Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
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
    declared_notes,
    fit_short,
    fit_words,
    reading_words,
    reason_count,
    repeat_notes,
    set_aside_words,
)
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DOI_LINE,
    DOI_MEDIAN_STATIONS,
    HALO,
    interpolators,
    kept_cells,
    running_median,
    station_doi_depths,
    stretch_cells,
)

__all__ = ["FOLDER", "DetailArea", "PackageSpec", "write_package"]

FOLDER = "package"
DISPLAY_STEP_M = 2.5
#: Vertical exaggerations a section may take, so a long line still fills its panel.
EXAGGERATIONS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
OTHER_LINES = "#2b2b2b"
FAINT_LINE = "#8c8c8c"
_MAP = (0.05, 0.10, 0.60, 0.78)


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
class _Section:
    """A line drawn in its own (station, elevation) frame on a 2.5 m display grid."""

    line: Any
    x: np.ndarray
    z: np.ndarray
    ground: np.ndarray
    fields: dict[str, np.ndarray]
    doi: dict[str, np.ndarray]
    scales: dict[str, color_ramps.ColorScale]
    #: Whether each scale spans the cells inside the DOI, or every kept cell where it admits too
    #: few (``ip_section_display.stretch_cells``).
    stretched_in_doi: dict[str, bool]
    held_cells: int
    stations: np.ndarray
    station_ground: np.ndarray

    @property
    def x_span(self) -> float:
        return float(self.x[-1] - self.x[0] + DISPLAY_STEP_M)

    @property
    def z_span(self) -> float:
        return float(self.z[-1] - self.z[0] + DISPLAY_STEP_M)


@dataclass
class _Context:
    project: str
    epsg: int
    boundary: list
    terrain: Path | None
    lines: list
    areas: list[tuple[str, Any, list[str], str]]
    sections: dict[str, _Section]
    frame: tuple[float, float, float, float]
    created: str
    volumes: list = field(default_factory=list)
    volume_sections: dict[tuple[str, str], _Section] = field(default_factory=dict)
    volume_scales: dict[tuple[str, str], color_ramps.ColorScale] = field(default_factory=dict)
    #: The declared geological maps (``geology_map.GeologyLayer``).
    geology: tuple = ()
    shade: sheet_package.FrameShade = field(init=False)

    def __post_init__(self) -> None:
        self.shade = sheet_package.FrameShade(self.terrain, self.epsg)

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
) -> dict[str, Any]:
    """Draw ``lines`` (``core.ip.package.PackageLine``) into ``output/package`` with the
    package's facts and standard outputs beside them.

    ``boundary`` is the licence's geometries and ``details`` the areas drawn closer (name,
    geometry, declared line ids), all in ``epsg``. An area that declares no lines holds the lines
    crossing it. ``volumes`` are joint 3-D models of some of the lines
    (``core.ip.package.PackageVolume``). ``provenance`` is the package's lineage, its run records
    and source files (``package_layers.package_lineage``). ``geology``, the declared geological
    maps (``geology_map.GeologyLayer``), are filled under the plans, an area's own map on its
    plan, and written as layers of the group ``Geology``: filled beneath the lines, or, where
    the package draws depth slices, as contacts above them. Returns the facts.
    """

    if not lines:
        raise ValueError("the IP package needs at least one inverted line")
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
        geology=tuple(geology),
    )
    for volume in context.volumes:
        for name in ("chargeability", "resistivity"):
            context.volume_scales[(volume.run_id, name)] = _volume_scale(volume, name)
    stem = sheet_package.safe_name(project, "area")
    by_id = {line.line_id: line for line in lines}
    # Each page names the PDFs it belongs to: the package's, and an area's for that area's pages.
    makers: list[tuple[str, Callable[[], Any], tuple[str, ...]]] = [
        ("Summary", lambda: _summary_sheet(context), ()),
        ("Licence_Plan", lambda: _licence_sheet(context), ()),
    ]
    for line in lines:
        owners = tuple(name for name, _, ids, _ in areas if line.line_id in ids)
        makers.append(
            (
                f"Line_{sheet_package.safe_name(line.line_id, 'area')}_Sections",
                lambda line=line: _line_sheet(context, line),
                owners,
            )
        )
        if _has_fit(line):
            makers.append(
                (
                    f"Line_{sheet_package.safe_name(line.line_id, 'area')}_Data_Fit",
                    lambda line=line: _fit_sheet(context, line),
                    owners,
                )
            )
        for volume in context.volumes:
            if line.line_id in volume.lines:
                makers.append(
                    (
                        f"Line_{sheet_package.safe_name(line.line_id, 'area')}_3D_Model",
                        lambda line=line, volume=volume: _volume_line_sheet(context, line, volume),
                        owners,
                    )
                )
    for volume in context.volumes:
        owners = tuple(
            name for name, _, ids, _ in areas if any(line_id in volume.lines for line_id in ids)
        )
        for depth in volume.slices:
            makers.append(
                (
                    f"{sheet_package.safe_name(volume.run_id, 'run')}_3D_Depth_{depth:03.0f}m",
                    lambda volume=volume, depth=depth: _volume_depth_sheet(context, volume, depth),
                    owners,
                )
            )
    for name, geometry, ids, colour in areas:
        makers.append(
            (
                f"{sheet_package.safe_name(name, 'area')}_Plan",
                lambda n=name, g=geometry, i=ids, c=colour: _area_plan(context, n, g, i, c),
                (name,),
            )
        )
        held = [by_id[line_id] for line_id in ids]
        for start in range(0, len(held), 2):
            part = held[start : start + 2]
            suffix = f"_{start // 2 + 1}" if len(held) > 2 else ""
            makers.append(
                (
                    f"{sheet_package.safe_name(name, 'area')}_Sections{suffix}",
                    lambda n=name, p=part: _area_sections(context, n, p),
                    (name,),
                )
            )
    package_stem = f"{stem}_IP_Package"
    pdf_path = folder / f"{package_stem}.pdf"
    lineage_runs, lineage_files = provenance
    # Every document, the package's and each area's, closes with the same Table 1, Methods and
    # Sources.
    sources_name = f"{package_stem}_Sources.csv"
    rows = table1.ip(context, files=lineage_files, sources_name=sources_name)
    closing = table1.sheets(project, rows) + package_outputs.provenance_sheets(
        project, statements=ip_package_outputs.methods(context), runs=lineage_runs,
        files=lineage_files, epsg=context.epsg, terrain=terrain, sources_name=sources_name,
    )  # fmt: skip

    def footer(file: str) -> str:
        return f"DC/IP sections | EPSG:{context.epsg} | generated {context.created} | {file}"

    records = sheet_package.write_sheets(
        [*(sheet_package.Sheet(name, make) for name, make, _ in makers), *closing],
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=f"{project}: DC/IP sections",
        footer=footer,
    )
    files = {record["sheet"]: record["file"] for record in records}
    # An area's own document opens with its plan and sections and then gives its lines' sheets,
    # so its sheets are drawn again in that order rather than taken in the package's order. Each
    # keeps the footer naming its sheet's PNG in the package.
    area_paths = {
        name: folder / f"{stem}_IP_{sheet_package.safe_name(name, 'area')}.pdf"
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
            title=f"{project}: DC/IP sections, {area}",
            footer=lambda sheet: footer(files[sheet.name]),
        )
    facts = _facts(context, pdf_path, area_paths, list(files.values()))
    atomic_bytes(
        folder / f"{package_stem}_Facts.json", (json.dumps(facts, indent=2) + "\n").encode("utf-8")
    )
    ip_package_outputs.write_outputs(
        context, folder, package_stem, files=lineage_files, tables=[table1.table(rows)]
    )
    return facts


# ---- sections ------------------------------------------------------------------------------------
def line_section(line) -> _Section:
    """The line's chargeability and resistivity on the display grid over its electrode spread,
    each panel's DOI line by the run's rule, and the line's colour scales."""

    cells = line.cells
    frame = cells.assign(surface=cells.elevation_m + cells.depth_m)
    surface = frame.groupby("along_m", sort=True)["surface"].mean()
    x = np.arange(line.electrode_from, line.electrode_to + DISPLAY_STEP_M / 2, DISPLAY_STEP_M)
    ground = np.interp(x, surface.index.to_numpy(float), surface.to_numpy(float))
    deepest = float((cells.depth_m + cells.cell_m / 2).max())
    z = np.arange(
        math.floor((ground.min() - deepest) / DISPLAY_STEP_M) * DISPLAY_STEP_M,
        ground.max() + DISPLAY_STEP_M,
        DISPLAY_STEP_M,
    )
    depth = ground[None, :] - z[:, None]
    query = np.c_[np.broadcast_to(x[None, :], depth.shape).ravel(), depth.ravel()]
    inside = (depth >= 0) & (depth <= deepest)
    smooth = interpolators(cells)
    fields = {}
    for name, key in (("chargeability", "chargeability_mv_v"), ("resistivity", "log_resistivity")):
        values = smooth[key](query).reshape(depth.shape)
        values = 10.0**values if name == "resistivity" else values
        fields[name] = np.where(inside, values, np.nan)
    stations = line.stations.station_m.to_numpy(float)
    stations = stations[(stations >= line.electrode_from) & (stations <= line.electrode_to)]
    if not len(stations):
        stations = np.arange(line.electrode_from, line.electrode_to + 0.1, 50.0)
    keep = kept_cells(cells, line.electrode_from, line.electrode_to, line.bounds)
    doi, scales, stretched_in_doi = {}, {}, {}
    for name, quantity, column, unit in (
        ("chargeability", "ip", "chargeability_mv_v", "mV/V"),
        ("resistivity", "dc", "resistivity_ohm_m", "ohm m"),
    ):
        admitted = line.admitted(quantity)
        depths = running_median(
            station_doi_depths(cells, admitted, stations, "deepest"), DOI_MEDIAN_STATIONS
        )
        doi[name] = ground - np.interp(x, stations, depths)
        chosen = stretch_cells(keep, admitted)
        stretched_in_doi[name] = bool(np.all(admitted[chosen]))
        scales[name] = color_ramps.resolve_scale(
            color_ramps.quantity_style(name, unit=unit), cells[column].to_numpy(float)[chosen]
        )
    return _Section(
        line=line,
        x=x,
        z=z,
        ground=ground,
        fields=fields,
        doi=doi,
        scales=scales,
        stretched_in_doi=stretched_in_doi,
        held_cells=int((~keep & _in_spread(line)).sum()),
        stations=stations,
        station_ground=np.interp(stations, x, ground),
    )


def _in_spread(line) -> np.ndarray:
    along = line.cells.along_m.to_numpy(float)
    return (along >= line.electrode_from) & (along <= line.electrode_to)


def _exaggeration(width_in: float, height_in: float, x_span: float, z_span: float) -> float:
    """The largest listed vertical exaggeration at which ``z_span`` still fits the panel height
    when ``x_span`` fills its width; 1 when even that does not fit."""

    fit = (height_in / z_span) / (width_in / x_span)
    return max([step for step in EXAGGERATIONS if step <= fit + 1e-9], default=1.0)


def _layout(slots, sections: Sequence[_Section], x_span: float):
    """One vertical exaggeration and one horizontal scale for every panel of a sheet.

    ``slots`` are the room each panel has, (left, top, width, height) in figure fractions. Every
    panel spans ``x_span`` metres at the same inches per metre and takes the height its own
    elevation range needs at the shared exaggeration, top-aligned in its slot; sizing each axes
    box from that scale, rather than letting a fixed aspect shrink it, keeps a deeper line from
    being drawn at a smaller scale. Returns the exaggeration and the rectangles.
    """

    sheet_w, sheet_h = map_sheets.SHEET_SIZE_IN
    width_in = min(slot[2] for slot in slots) * sheet_w
    height_in = min(slot[3] for slot in slots) * sheet_h
    deepest = max(s.z_span for s in sections)
    exaggeration = _exaggeration(width_in, height_in, x_span, deepest)
    inches = min(width_in / x_span, height_in / (exaggeration * deepest))
    rects = [
        (
            left,
            top - inches * exaggeration * s.z_span / sheet_h,
            inches * x_span / sheet_w,
            inches * exaggeration * s.z_span / sheet_h,
        )
        for (left, top, _, _), s in zip(slots, sections, strict=True)
    ]
    return exaggeration, rects


def _draw_section(
    figure, rect, s: _Section, name: str, *, exaggeration: float, x_span: float, title: str,
    bar: bool = True, size: float = 6.5,
):  # fmt: skip
    """One panel: the field on its line's scale, the DOI line, the ground and the electrodes,
    with its colour bar to the right of the panel. The chargeable threshold is a dashed contour
    on the section and a dashed mark on the bar."""

    axes = figure.add_axes(rect)
    scale = s.scales[name]
    half = DISPLAY_STEP_M / 2
    axes.imshow(
        color_ramps.colourize(s.fields[name], scale),
        extent=(s.x[0] - half, s.x[-1] + half, s.z[0] - half, s.z[-1] + half),
        origin="lower", interpolation="nearest", zorder=1,
    )  # fmt: skip
    threshold = s.line.chargeable_mv_v if name == "chargeability" else math.nan
    if math.isfinite(threshold):
        values = np.ma.masked_invalid(s.fields[name])
        if values.count() > 10 and values.min() < threshold < values.max():
            axes.contour(
                s.x, s.z, values, levels=[threshold], colors="black", linewidths=0.6,
                linestyles=[CONTOUR_DASHES], zorder=4,
            )  # fmt: skip
    axes.plot(s.x, s.doi[name], zorder=4, **DOI_LINE)
    axes.plot(s.x, s.ground, color="black", lw=0.9, zorder=5)
    axes.plot(
        s.stations, s.station_ground, ls="none", marker="|", markersize=3, color="black",
        markeredgewidth=0.6, zorder=5,
    )  # fmt: skip
    axes.set_xlim(s.x[0] - half, s.x[0] - half + x_span)
    axes.set_ylim(s.z[0] - half, s.z[-1] + half)
    axes.set_aspect(exaggeration, adjustable="box", anchor="NW")
    axes.set_title(title, fontsize=size + 1, loc="left", pad=3)
    axes.set_xlabel("station (m)", fontsize=size)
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
        _decades(ramp, scale)
        if scale.minimum < threshold < scale.maximum:
            ramp.axhline(threshold, color="black", lw=0.9, ls=CONTOUR_DASHES)
    return axes


def _decades(bar, scale: color_ramps.ColorScale, *, horizontal: bool = False) -> None:
    """A logarithmic bar over more than three decades ticked at the decades alone: the 1-2-5
    steps of ``map_sheets.plain_log_ticks`` crowd a short bar there."""

    from matplotlib.ticker import LogLocator

    if scale.normalization == "log" and scale.maximum > 1e3 * scale.minimum:
        axis = bar.xaxis if horizontal else bar.yaxis
        axis.set_major_locator(LogLocator(base=10.0, subs=(1.0,), numticks=12))


def _line_sheet(c: _Context, line):
    s = c.sections[line.line_id]
    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"Line {line.line_id}{f' ({area})' if area else ''}: chargeability and resistivity, 2.5-D model",
    )  # fmt: skip
    exaggeration, rects = _layout(
        ((0.06, 0.85, 0.66, 0.33), (0.06, 0.45, 0.66, 0.33)), (s, s), s.x_span
    )
    for rect, name, label in zip(
        rects, ("chargeability", "resistivity"), ("Chargeability", "Resistivity"), strict=True
    ):
        _draw_section(
            figure, rect, s, name, exaggeration=exaggeration, x_span=s.x_span,
            title=f"{label}, {line.line_id}", size=7.0,
        )  # fmt: skip
    _locator(figure, c, (0.80, 0.63, 0.17, 0.25), line.line_id)
    notes = _line_notes(c, line, s, exaggeration)
    map_sheets.wrapped(figure, notes, x=0.80, y=0.60, width=43, bottom=0.06, size=6.6)
    return figure


def _line_notes(c: _Context, line, s: _Section, exaggeration: float) -> list[str]:
    meta, support = line.metadata, line.support
    qc = meta.get("qc", {})
    doi = meta.get("depth_of_investigation", {})
    bases = doi.get("basis") if isinstance(doi.get("basis"), dict) else {}
    charge, rho = s.scales["chargeability"], s.scales["resistivity"]
    # The line support names the receiver and the recording time; the section metadata keeps the
    # receiver file's raw header, which for some files is a creation note rather than a name.
    instrument, acquired = support.get("instrument") or "", support.get("acquired_local") or ""
    notes = [
        f"Run {line.run_id}.",
        f"{line.length_m:,.0f} m along {len(line.stations)} stations; {meta.get('electrodes')} "
        f"electrodes at {meta.get('electrode_spacing_m', 0):g} m, {meta.get('array', '')} array, "
        f"separations to {meta.get('max_separation_m', 0):g} m"
        + (f"; {instrument}" if instrument else "")
        + (f"; recorded {acquired}" if acquired else "")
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
        f"{_stretch_words(s, 'chargeability', 'IP')}; dashed contour and dashed mark on the "
        f"colour bar: {line.chargeable_mv_v:.1f} mV/V, the run's chargeable threshold.",
        f"Resistivity: {_palette('resistivity')}, logarithmic {_value(rho.minimum)}-"
        f"{_value(rho.maximum)} ohm m, the 2nd-98th percentiles of the line's cells "
        f"{_stretch_words(s, 'resistivity', 'DC')}.",
    ]
    if s.held_cells:
        notes.append(
            f"{s.held_cells} cells at a resistivity bound of the inversion are drawn at their "
            "values and left out of the colour stretch."
        )
    notes += [
        f"Vertical exaggeration {exaggeration:g}x. Ground: the model's surface "
        f"({Path(str(meta.get('terrain_source') or 'station elevations')).stem}); ticks: "
        "electrodes. Values between cell centres are interpolated for display.",
        "Run record: decision use "
        + str((meta.get("model_support") or {}).get("decision_use", "not recorded")).replace(
            "_", " "
        )
        + ".",
    ]
    return notes


def _stretch_words(s: _Section, name: str, label: str) -> str:
    if s.stretched_in_doi[name]:
        return f"inside its {label} DOI"
    return f"across its electrode spread (its {label} DOI admits too few cells for percentiles)"


def _area_sections(c: _Context, name: str, lines: Sequence[Any]):
    """The area's lines one under another at one horizontal scale and one exaggeration, each in
    its own colour stretch."""

    figure = map_sheets.new_sheet()
    ids = ", ".join(line.line_id for line in lines)
    map_sheets.titles(figure, c.project, f"{name}: sections of {ids}")
    sections = [c.sections[line.line_id] for line in lines]
    x_span = max(s.x_span for s in sections)
    panels = [
        (s, quantity, label)
        for s in sections
        for quantity, label in (("chargeability", "Chargeability"), ("resistivity", "Resistivity"))
    ]
    top, bottom, gap = 0.86, 0.10, 0.05
    height = (top - bottom - gap * (len(panels) - 1)) / len(panels)
    exaggeration, rects = _layout(
        [(0.06, top - row * (height + gap), 0.70, height) for row in range(len(panels))],
        [s for s, _, _ in panels],
        x_span,
    )
    right = 0.0
    for rect, (s, quantity, label) in zip(rects, panels, strict=True):
        axes = _draw_section(
            figure, rect, s, quantity, exaggeration=exaggeration, x_span=x_span,
            title=f"{label}, {s.line.line_id}", size=6.2,
        )  # fmt: skip
        right = max(right, axes.get_position().x1)
    notes = [
        f"Each line in its own colour stretch: chargeability ({_palette('chargeability')}, "
        "linear) and resistivity "
        f"({_palette('resistivity')}, logarithmic) over the 2nd-98th percentiles of the line's "
        "cells inside its DOI. Dashed contour and the dashed mark on the colour bar: the line's "
        "chargeable threshold. Black line: the depth of investigation by the run's rule.",
        f"One horizontal scale for every panel; vertical exaggeration {exaggeration:g}x.",
    ]
    for s in sections:
        line = s.line
        notes.append(
            f"{line.line_id}: {line.length_m:,.0f} m, DC {fit_words(line.metadata.get('dc', {}))}, "
            f"IP {fit_words(line.metadata.get('ip', {}))}; chargeable threshold "
            f"{line.chargeable_mv_v:.1f} mV/V; run {line.run_id}."
        )
    # A short, deep line leaves the panels narrower than their slots; the notes follow the
    # panels' colour bars rather than a fixed column.
    left = min(right + 0.09, 0.80)
    map_sheets.wrapped(
        figure, notes, x=left, y=0.86, width=int(34 * (0.97 - left) / 0.14), bottom=0.06, size=6.4
    )
    return figure


# ---- joint 3-D models ----------------------------------------------------------------------------
def _volume_section(line, s: _Section, volume) -> _Section:
    """The joint 3-D model in the line's own section frame: the model cell under each display
    point of the vertical plane through the line's stations, on the line's colour stretch, with
    each panel's depth of investigation from the 3-D model's own index and level and the 3-D
    run's chargeable threshold. A line the run inverted for resistivity only has no 3-D
    chargeability: what the model holds under it came from other lines' readings."""

    from mining_pipeline.core.ip.package import sample_volume

    along = line.stations.station_m.to_numpy(float)
    east = np.interp(s.x, along, line.stations.easting.to_numpy(float))
    north = np.interp(s.x, along, line.stations.northing.to_numpy(float))
    rows, columns = np.meshgrid(np.arange(len(s.z)), np.arange(len(s.x)), indexing="ij")
    points = np.c_[east[columns.ravel()], north[columns.ravel()], s.z[rows.ravel()]]
    values = {
        key: value.reshape(rows.shape) for key, value in sample_volume(volume, points).items()
    }
    if line.line_id in volume.resistivity_only:
        values["chargeability"] = np.full(rows.shape, np.nan)
        values["doi_ip"] = np.full(rows.shape, np.nan)
    below = s.z[:, None] <= s.ground[None, :]
    return replace(
        s,
        line=replace(line, chargeable_mv_v=volume.chargeable_mv_v),
        fields={
            name: np.where(below, values[name], np.nan) for name in ("chargeability", "resistivity")
        },
        doi={
            name: _volume_doi(s, np.where(below, values[index], np.nan), volume.doi_threshold)
            for name, index in (("chargeability", "doi_ip"), ("resistivity", "doi_dc"))
        },
        held_cells=0,
    )


def _volume_doi(s: _Section, index: np.ndarray, level: float) -> np.ndarray:
    """The 3-D model's depth of investigation along the section, by the 2.5-D sections' rule: at
    each electrode station, the base of the run of resolved cells (DOI index at most ``level``)
    reached from the ground down (none where the top cell is not resolved), then a running
    median over ``DOI_MEDIAN_STATIONS`` stations."""

    resolved = np.isfinite(index) & (index <= level)
    depths = []
    for station in s.stations:
        column = int(np.argmin(np.abs(s.x - station)))
        held = np.flatnonzero(resolved[:, column])
        row = held.max() if held.size else -1
        while row > 0 and resolved[row - 1, column]:
            row -= 1
        base = s.z[row] - DISPLAY_STEP_M / 2 if row >= 0 else s.ground[column]
        depths.append(s.ground[column] - base)
    smoothed = running_median(depths, DOI_MEDIAN_STATIONS)
    return s.ground - np.interp(s.x, s.stations, smoothed)


def _volume_line_sheet(c: _Context, line, volume):
    """The line's 2.5-D sections beside the joint 3-D model's cells along the same line, at one
    scale and on the line's own colour stretch."""

    s = c.sections[line.line_id]
    key = (volume.run_id, line.line_id)
    if key not in c.volume_sections:
        c.volume_sections[key] = _volume_section(line, s, volume)
    v = c.volume_sections[key]
    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"Line {line.line_id}{f' ({area})' if area else ''}: 2.5-D model and joint 3-D model",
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
    exaggeration, rects = _layout(slots, [panel[0] for panel in panels], s.x_span)
    for rect, (section, name, label, kind) in zip(rects, panels, strict=True):
        if alone and section is v and name == "chargeability":
            _resistivity_only_panel(figure, rect, line, volume)
            continue
        _draw_section(
            figure, rect, section, name, exaggeration=exaggeration, x_span=s.x_span,
            title=f"{label}, {line.line_id}, {kind}", size=6.4,
        )  # fmt: skip
    charge, rho = s.scales["chargeability"], s.scales["resistivity"]
    meta = volume.metadata
    notes = [
        f"Left: the line's 2.5-D model (run {line.run_id}), interpolated between cell centres. "
        f"Right: the joint 3-D model of {', '.join(volume.lines)} (run {volume.run_id}), the "
        "model cell under each point of the vertical plane through the line's stations, as "
        "inverted"
        + (
            f"; it holds the resistivity of {line.line_id} and the chargeability of "
            f"{', '.join(volume.chargeability_lines)} alone."
            if alone
            else "."
        ),
        f"Both on the line's own colour stretch, so one colour is one value in both models: "
        f"chargeability {_palette('chargeability')}, linear {_value(charge.minimum)}-"
        f"{_value(charge.maximum)} mV/V; resistivity {_palette('resistivity')}, logarithmic "
        f"{_value(rho.minimum)}-{_value(rho.maximum)} ohm m.",
        "Black line: the depth of investigation by each run's rule; in the 3-D model the base of "
        "the cells from the ground down whose DOI index (IP for chargeability, DC for resistivity) "
        f"is at most {volume.doi_threshold:g} at each electrode, running median over "
        f"{DOI_MEDIAN_STATIONS} stations. "
        + (
            f"Dashed contour: the 2.5-D run's chargeable threshold, {line.chargeable_mv_v:.1f} mV/V."
            if alone
            else f"Dashed contour: each run's chargeable threshold, {line.chargeable_mv_v:.1f} "
            f"mV/V (2.5-D) and {volume.chargeable_mv_v:.1f} mV/V (3-D)."
        ),
        f"Joint 3-D fit: DC {fit_words(meta.get('dc', {}))}, IP {fit_words(meta.get('ip', {}))}. "
        f"One horizontal scale for every panel; vertical exaggeration {exaggeration:g}x.",
    ]
    map_sheets.wrapped(figure, notes, x=0.05, y=0.15, width=200, bottom=0.05, size=6.4)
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
        f"Not inverted in 3-D. {line.line_id}'s receiver measures {own}"
        + (f"; the model's chargeability is {'; '.join(others)}" if others else "")
        + f", of {', '.join(volume.chargeability_lines)}. Two decay windows are two quantities, "
        f"so the run fitted {line.line_id}'s readings for resistivity only."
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


def _volume_depth_sheet(c: _Context, volume, depth: float):
    """The joint 3-D model's chargeability and resistivity slices at one depth below ground over
    its lines, faded where the model does not resolve them."""

    figure = map_sheets.new_sheet()
    held = [line for line in c.lines if line.line_id in volume.lines]
    names = sorted({c.area_of(line.line_id) for line in held} - {""})
    map_sheets.titles(
        figure, c.project,
        f"{' and '.join(names) + ': ' if names else ''}joint 3-D model, {depth:g} m below ground",
    )  # fmt: skip
    traces = [line.trace for line in held]
    west, south, east, north = _bounds(traces or list(c.boundary))
    frame = sheet_package.padded((west, east, south, north), 0.12)
    for rect, name, label in (
        ((0.04, 0.17, 0.38, 0.68), "chargeability", "Chargeability"),
        ((0.55, 0.17, 0.38, 0.68), "resistivity", "Resistivity"),
    ):
        axes = _map(figure, c, rect, frame)
        slices = volume.slices[depth]
        values, extent = _read_slice(slices[name], c.epsg)
        index = _read_slice_values(slices["doi_ip" if name == "chargeability" else "doi_dc"])
        scale = c.volume_scales[(volume.run_id, name)]
        rgba = color_ramps.colourize(values, scale)
        resolved = np.isfinite(index) & (index <= volume.doi_threshold)
        rgba[..., 3] = np.where(
            np.isfinite(values),
            np.where(resolved, ip_package_outputs.RESOLVED_ALPHA, ip_package_outputs.BEYOND_ALPHA),
            0,
        )
        axes.imshow(rgba, extent=extent, origin="upper", interpolation="nearest", zorder=2)
        threshold = volume.chargeable_mv_v
        if name == "chargeability" and math.isfinite(threshold):
            finite = values[np.isfinite(values)]
            if finite.size > 10 and finite.min() < threshold < finite.max():
                ys = np.linspace(extent[3], extent[2], values.shape[0])
                xs = np.linspace(extent[0], extent[1], values.shape[1])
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
        _decades(ramp, scale)
        if name == "chargeability" and scale.minimum < threshold < scale.maximum:
            ramp.axhline(threshold, color="black", lw=0.9, ls=CONTOUR_DASHES)
    map_sheets.north_arrow(figure, x=0.95, y=0.10, height=0.06)
    charge = c.volume_scales[(volume.run_id, "chargeability")]
    rho = c.volume_scales[(volume.run_id, "resistivity")]
    notes = [
        f"The joint 3-D model of {', '.join(volume.lines)} (run {volume.run_id}) {depth:g} m below "
        "ground, the slice its run wrote. Faded: cells whose DOI index (IP for chargeability, DC "
        f"for resistivity) is above {volume.doi_threshold:g}, beyond its depth of investigation.",
        *(
            [
                f"{', '.join(volume.resistivity_only)} entered the resistivity alone, as the "
                "receiver measured chargeability over another decay window. The chargeability is "
                f"that of {', '.join(volume.chargeability_lines)}, drawn over the ground those "
                "lines constrain."
            ]
            if volume.resistivity_only
            else []
        ),
        "One colour stretch at every depth, over the resolved slice cells not held at a bound "
        f"of the inversion (those are drawn at their values): chargeability "
        f"{_palette('chargeability')}, linear {_value(charge.minimum)}-{_value(charge.maximum)} "
        f"mV/V; resistivity {_palette('resistivity')}, logarithmic {_value(rho.minimum)}-"
        f"{_value(rho.maximum)} ohm m. Dashed contour: the run's chargeable threshold, "
        f"{volume.chargeable_mv_v:.1f} mV/V.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=0.12, width=200, bottom=0.04, size=6.4)
    return figure


# ---- data fit ------------------------------------------------------------------------------------
_FIT_COLUMNS = (
    "pseudo_x_m",
    "pseudo_depth_m",
    "rho_a_ohm_m",
    "rho_a_predicted_ohm_m",
    "dc_normalised_residual",
    "m_mv_v",
    "m_predicted_mv_v",
    "ip_normalised_residual",
)


def _has_fit(line) -> bool:
    return set(_FIT_COLUMNS) <= set(line.readings.columns) and len(line.readings) > 0


def _fit_sheet(c: _Context, line):
    """Observed and predicted pseudo-sections of the readings the fits used, and their misfit in
    uncertainty units."""

    readings = line.readings
    meta = line.metadata
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.project, f"Line {line.line_id}: data fit, observed and predicted pseudo-sections"
    )
    x = readings.pseudo_x_m.to_numpy(float)
    depth = readings.pseudo_depth_m.to_numpy(float)
    spacing = float(meta.get("electrode_spacing_m") or 50.0)
    rho = (readings.rho_a_ohm_m.to_numpy(float), readings.rho_a_predicted_ohm_m.to_numpy(float))
    charge = (readings.m_mv_v.to_numpy(float), readings.m_predicted_mv_v.to_numpy(float))
    rho_scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("resistivity", unit="ohm m"), rho[0], comparison_values=rho[1:]
    )
    # Apparent chargeability is drawn about zero only when the stretch itself reaches below zero;
    # a few negative readings beyond the 2nd percentile saturate at the low end, as any outlier
    # does, rather than giving half the palette to values the stretch does not hold.
    signed = color_ramps.stretch_limits(np.r_[charge[0], charge[1]])[0] < 0 or None
    charge_scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("chargeability", unit="mV/V", signed=signed),
        charge[0],
        comparison_values=charge[1:],
    )
    residual = color_ramps.quantity_style("residual", unit="uncertainties")
    rows = (
        (
            ("Apparent resistivity, observed (ohm m)", rho[0], rho_scale),
            ("Apparent resistivity, predicted (ohm m)", rho[1], rho_scale),
            (
                "DC misfit (observed - predicted) / uncertainty",
                readings.dc_normalised_residual.to_numpy(float),
                color_ramps.resolve_scale(
                    residual, readings.dc_normalised_residual, limits=(-3.0, 3.0)
                ),
            ),
        ),
        (
            ("Apparent chargeability, observed (mV/V)", charge[0], charge_scale),
            ("Apparent chargeability, predicted (mV/V)", charge[1], charge_scale),
            (
                "IP misfit (observed - predicted) / uncertainty",
                readings.ip_normalised_residual.to_numpy(float),
                color_ramps.resolve_scale(
                    residual, readings.ip_normalised_residual, limits=(-3.0, 3.0)
                ),
            ),
        ),
    )
    levels = np.unique(np.round(depth, 3))
    dz = float(np.min(np.diff(levels))) if len(levels) > 1 else spacing * 0.35
    for r, row in enumerate(rows):
        for k, (title, values, scale) in enumerate(row):
            left, bottom = 0.06 + k * 0.31, 0.60 - r * 0.365
            axes = figure.add_axes((left, bottom, 0.25, 0.24))
            combine = "largest" if "misfit" in title else "median"
            image, extent = _pseudo_grid(x, depth, values, spacing, dz, combine=combine)
            axes.imshow(
                color_ramps.colourize(image, scale), extent=extent, origin="upper",
                interpolation="nearest", aspect="auto",
            )  # fmt: skip
            axes.set_title(title, fontsize=7.5, loc="left", pad=3)
            axes.set_xlabel("station (m)", fontsize=6.5)
            axes.set_ylabel("pseudo-depth (m)", fontsize=6.5)
            axes.tick_params(labelsize=6, length=2.5)
            bar = map_sheets.ramp_bar(
                figure, scale, (left, bottom - 0.07, 0.25, 0.012),
                title="", size=6, horizontal=True,
            )  # fmt: skip
            _decades(bar, scale, horizontal=True)
    dc, ip = meta.get("dc", {}), meta.get("ip", {})
    notes = [
        f"{len(readings)} readings in the fits. DC: {fit_words(dc)}, objective nRMS "
        f"{_value(dc.get('objective_normalised_rms'))} ({dc.get('data_loss', 'l2')} misfit). "
        f"IP: {fit_words(ip)}, objective nRMS {_value(ip.get('objective_normalised_rms'))}. "
        f"Readings beyond 2 uncertainties: DC {_beyond(readings.dc_normalised_residual)}, IP "
        f"{_beyond(readings.ip_normalised_residual)}.",
        "Pseudo-depth is schematic, a fixed fraction of each reading's separation. Observed and "
        "predicted share one stretch per quantity (2nd-98th percentiles of both); apparent "
        f"chargeability is drawn about zero on {_palette('residual')} where that stretch reaches "
        "below zero. The misfit is drawn on the same palette from -3 to 3 uncertainties. Where "
        "several readings share a position (repeats and stacks), the observed and predicted "
        "panels show their median and the misfit panel the reading furthest from its fit.",
    ]
    map_sheets.wrapped(figure, notes, x=0.06, y=0.12, width=190, bottom=0.045, size=7.0)
    return figure


def _pseudo_grid(x, depth, values, dx: float, dz: float, *, combine: str = "median"):
    """Readings painted into one cell per station column and separation level; returns the grid
    (shallowest level first) and its (left, right, bottom, top) extent in metres.

    An instrument can record several readings at one position (repeats, stacks or channels: a
    Zonge GDP-32 line holds two to six), and they fall in one cell. ``combine`` says what the cell
    shows: "median" of the readings, or "largest", the one furthest from zero, so a misfit panel
    shows a cell's worst reading rather than whichever was painted last.
    """

    x0 = float(np.nanmin(x)) - dx / 2
    d0 = float(np.nanmin(depth)) - dz / 2
    columns = int(np.floor((float(np.nanmax(x)) - x0) / dx)) + 1
    rows = int(np.floor((float(np.nanmax(depth)) - d0) / dz)) + 1
    grid = np.full((rows, columns), np.nan)
    ix = np.clip(np.floor((x - x0) / dx).astype(int), 0, columns - 1)
    iz = np.clip(np.floor((depth - d0) / dz).astype(int), 0, rows - 1)
    finite = np.isfinite(values)
    cells: dict[tuple[int, int], list[float]] = {}
    for row, column, value in zip(iz[finite], ix[finite], np.asarray(values)[finite], strict=True):
        cells.setdefault((int(row), int(column)), []).append(float(value))
    for (row, column), held in cells.items():
        if combine == "largest":
            grid[row, column] = max(held, key=abs)
        else:
            grid[row, column] = float(np.median(held))
    return grid, (x0, x0 + columns * dx, d0 + rows * dz, d0)


# ---- plans ---------------------------------------------------------------------------------------
def _licence_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "DC/IP lines")
    axes = _map(figure, c, _MAP, c.frame)
    geology_map.draw_sheet_maps(axes, c.geology, c.frame)
    names = []
    for name, geometry, _, colour in c.areas:
        map_sheets.draw_outline(axes, map_sheets.exterior(geometry), colour=colour, width=1.1)
        names.append(_area_label(axes, geometry, name, colour))
    for line in c.lines:
        _draw_line(axes, line, c.colour_of(line.line_id), width=1.6)
    _line_labels(axes, [(line, 6.2, "black") for line in c.lines], c.frame, names)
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
    frame = sheet_package.padded((west, east, south, north), 0.08)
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
    relief = c.shade(frame)
    if relief is not None:
        axes.imshow(
            relief, cmap=color_ramps.colormap("hillshade"), vmin=0.0, vmax=1.0, extent=frame,
            origin="upper", interpolation="bilinear", alpha=0.55, zorder=0,
        )  # fmt: skip
    map_sheets.graticule(axes, frame, c.epsg)
    map_sheets.scale_bar(axes, frame)
    for geometry in c.boundary:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.BOUNDARY_COLOUR, width=1.0,
            dashes=(5, 3),
        )  # fmt: skip
    return axes


def _locator(figure, c: _Context, rect, line_id: str) -> None:
    axes = figure.add_axes(rect)
    axes.set_xlim(c.frame[0], c.frame[1])
    axes.set_ylim(c.frame[2], c.frame[3])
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
                "path": str(volume.run),
                "lines": list(volume.lines),
                "resistivity_only_lines": list(volume.resistivity_only),
                "chargeable_threshold_mv_v": volume.chargeable_mv_v,
                "doi_threshold": volume.doi_threshold,
                "depths_m": list(volume.slices),
                "dc_fit": ip_package_outputs.fit_record(volume.metadata.get("dc", {})),
                "ip_fit": ip_package_outputs.fit_record(volume.metadata.get("ip", {})),
                "colour_scales": {
                    name: c.volume_scales[(volume.run_id, name)].as_dict()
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
        "the run's own model, interpolated between cell centres for display only, with the "
        "run's own DOI rule, chargeable threshold and fit records. A joint 3-D model is drawn "
        "from its own cells and depth slices with its own DOI index, level, threshold and fit.",
    }


def _terrain_inputs(c: _Context) -> list[Path]:
    return [Path(c.terrain)] if c.terrain is not None else []


def _runs(c: _Context) -> dict[str, tuple[Path, list[str]]]:
    runs: dict[str, tuple[Path, list[str]]] = {}
    for line in c.lines:
        runs.setdefault(line.run_id, (line.run, []))[1].append(line.line_id)
    return runs


# ---- words and values ----------------------------------------------------------------------------
def _beyond(residuals) -> str:
    values = np.asarray(residuals, float)
    values = values[np.isfinite(values)]
    return f"{np.mean(np.abs(values) > 2.0):.0%}" if len(values) else map_sheets.MISSING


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
