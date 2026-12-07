"""The line sheets: one A4 page per DC/IP line, stacking on the line's own chainage what the
licence's finished runs hold under it, in the manner of the integrated profiles of Wang et al.
(2024, Minerals 14(11), 1066, Figures 16 and 17).

Each sheet draws, from the top: the declared geological maps under the line with the mapped
structures that cross it; the soil results of a corridor either side, each over its population's
fence; the magnetic field along the line from a magnetics run's grid; the 3-D magnetic model on
the vertical plane through the line; the line's 2.5-D chargeability and resistivity sections;
the drill traces in the corridor projected onto the sections; and the bodies of a
deposit-hypotheses run the line crosses, numbered and keyed with their leading deposit model.
The joint 3-D DC/IP model that fitted the line is named in the notes but not drawn: the IP 3-D
package (``products.ip_package``) draws it beside the line's 2.5-D model, and leaving it out
here gives the sections the page's height. Every section is at one true scale over one elevation
window (``products.line_sheet_panels``), in full colour with its model's depth of
investigation as a line. Every panel lies in the same place on every sheet of a package and
takes its slot's whole width: the line's electrode spread fills it, or, where the window needs
more height than the panels have, the panels run on past both ends of the line, the sections
hatched there as holding no model. A sheet keeps the frame of the
map-sheet section pages (``products.section_frame``): no column beside its panels, its true
scale, coordinate system and datum under its chainage axis, its key in a row under that and the
plan of its line in the band of its titles; what every sheet draws, each area's ranking of its
deposit models and each line's own record are said on the notes sheets ahead of the sheets
(:func:`_notes`), on as many sheets as they need. The workflow
(``engine.workflows.line_sheets``) places everything along the line; this module draws it from
the runs' own values and writes the package's standard outputs (``products.package_outputs``).
Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    line_sheet_panels,
    map_sheets,
    package_outputs,
    section_frame,
    section_interpolation,
    sheet_package,
)
from mining_pipeline.products.deposit_hypotheses import factor_text
from mining_pipeline.products.ip_package_outputs import fit_words
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DEPTH_MARGIN,
    DISPLAY_STEP_M,
    DOI_LINE,
    INTERPOLATED_WORDS,
    Section,
    crop,
    doi_window,
    flush,
    line_section,
    run_on_views,
    run_terrain,
    scale_denominator,
    threshold_words,
    unmodelled_key,
    volume_doi,
    widen,
)

__all__ = ["FOLDER", "KIND", "LineSheet", "body_name", "model_words", "write_package"]

FOLDER = "package"
#: The kind the package's index names, which the licence project files under Targeting.
KIND = "line sheets"
#: Panels with fewer resolved cells than this take their colour stretch over every cell drawn.
MINIMUM_STRETCH_CELLS = 10
QUALIFICATION = (
    "Presentation of finished runs along each DC/IP line: the sections are the runs' own models "
    "(the 2.5-D model and the 3-D magnetic models interpolated between their cell centres "
    "for display, bilinearly and trilinearly, resistivity in log10, so the values drawn are the models' cells') with "
    "their own depths of investigation and thresholds; the soil results, magnetic grids, maps, "
    "drill traces and deposit-hypothesis bodies are those of their runs and files, placed at "
    "their chainage along the line."
)


@dataclass
class LineSheet:
    """What one line's sheet draws, placed along the line by the workflow.

    ``line`` is the 2.5-D line (``core.ip.package.PackageLine``) whose chainage, ground and
    stations every panel shares; ``corridor`` the polygon either side of it. ``volume`` is the
    joint 3-D model that fitted the line (``core.ip.package.PackageVolume``), named in the notes
    and drawn by the IP 3-D package, not on the sheet; ``magnetic_models`` the 3-D
    magnetic models (``core.interpretation.line_profiles.SectionModel``) and
    ``magnetic_grids`` the field grids by product (``residual_tmi``, ``reduced_to_pole``) of the
    magnetics run named by ``magnetic_grid_label``. ``soils`` are the judged soil results in the
    corridor with their chainage and offset (``deposit_sources.judged_samples``), drawn for
    ``elements``; ``populations`` names each population drawn. ``geology`` holds each map's
    units under the line (title, intervals) and ``structures`` the mapped traces crossing it.
    ``bodies`` are the crossings of the deposit-hypothesis bodies (one row per interval along the
    line), ``ranking`` the line's area's models as the hypotheses run ranked them and ``holes``
    the drill traces entering the corridor (``line_profiles.hole_traces``).
    """

    line: Any
    area: str | None
    corridor: Any
    volume: Any = None
    magnetic_models: tuple = ()
    magnetic_grids: dict[str, Path] = field(default_factory=dict)
    magnetic_grid_label: str = ""
    soils: pd.DataFrame = field(default_factory=pd.DataFrame)
    elements: tuple[str, ...] = ()
    element_basis: str = ""
    populations: tuple[tuple[str, str], ...] = ()
    geology: list[tuple[str, pd.DataFrame]] = field(default_factory=list)
    structures: pd.DataFrame = field(default_factory=pd.DataFrame)
    bodies: pd.DataFrame = field(default_factory=pd.DataFrame)
    ranking: list[tuple[int, str, float]] = field(default_factory=list)
    holes: pd.DataFrame = field(default_factory=pd.DataFrame)


@dataclass
class _Panel:
    """One section of a sheet: its field on the 2.5-D display grid of the window, the DOI line
    (``None`` where the model holds no index), its colour scale and chargeable threshold and,
    for the magnetic section, the model each pixel is drawn from (its place among the models
    drawn, ``_Drawing.magnetic_used``; NaN where none is)."""

    key: str
    title: str
    field: np.ndarray
    doi: np.ndarray | None
    scale: color_ramps.ColorScale
    threshold: float = math.nan
    models: np.ndarray | None = None
    #: The pixels under the ground no model reaches, hatched, and the model's base
    #: (``section_interpolation.carried``).
    unmodelled: np.ndarray | None = None
    base: np.ndarray | None = None


@dataclass
class _Drawing:
    sheet: LineSheet
    section: Section
    panels: list[_Panel]
    window: tuple[float, float]
    depth_basis: str
    profile: dict[str, np.ndarray]
    profile_scale: color_ramps.ColorScale | None
    magnetic_used: list[str]
    bodies: list[dict[str, Any]]
    #: The line's own first and last display columns (chainage), within which its models and
    #: profiles are read; the panels may run on past them (:func:`_placed`).
    along: tuple[float, float] = (math.nan, math.nan)
    #: The sheet's true scale, one to this, the width of its panels (a fraction of the page's)
    #: and the chainage and elevations they show, set when the package is laid out
    #: (:func:`_placed`).
    scale_denominator: float = math.nan
    width: float = math.nan
    x_limits: tuple[float, float] = (math.nan, math.nan)
    shown: tuple[float, float] = (math.nan, math.nan)


@dataclass
class _Context:
    project: str
    epsg: int
    boundary: list
    areas: list[tuple[str, Any]]
    geology: tuple
    corridor: tuple[float, str]
    depth_m: float | None
    runs: dict[str, Any]
    traces: dict[str, Any]
    created: str
    ratio: color_ramps.ColorScale = field(init=False)
    drawings: dict[str, _Drawing] = field(default_factory=dict)
    #: The package's one layout and the most map rows and soil elements a sheet has room for.
    layout: line_sheet_panels.Layout | None = None
    rows: int = 1
    elements: int = 1

    def __post_init__(self) -> None:
        self.ratio = line_sheet_panels.ratio_scale()

    def colours(self) -> dict[str, dict[str, str]]:
        return {layer.title: layer.colours for layer in self.geology}


def write_package(
    sheets: Sequence[LineSheet],
    output: Path,
    *,
    project: str,
    epsg: int,
    corridor: tuple[float, str],
    boundary: Sequence = (),
    areas: Sequence[tuple[str, Any]] = (),
    geology: Sequence[Any] = (),
    depth_m: float | None = None,
    runs: dict[str, Any] | None = None,
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
) -> dict[str, Any]:
    """Draw one sheet per line of ``sheets`` into ``output/package`` with the package's facts and
    standard outputs, and return the facts.

    ``corridor`` is the half-width either side of each line, in metres, with its basis;
    ``boundary`` the licence's geometries and ``areas`` the named outlines, in ``epsg``;
    ``geology`` the declared maps (``geology_map.GeologyLayer``). ``depth_m``, where given, is
    how far below a line's lowest ground its sections reach. ``runs`` records the runs each kind
    of panel came from, for the notes and the facts; ``provenance`` is the package's lineage.
    """

    if not sheets:
        raise ValueError("the line sheets need at least one line")
    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    c = _Context(
        project=project,
        epsg=int(epsg),
        boundary=list(boundary),
        areas=list(areas),
        geology=tuple(geology),
        corridor=corridor,
        depth_m=depth_m,
        runs=dict(runs or {}),
        traces={sheet.line.line_id: sheet.line.trace for sheet in sheets},
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
    )
    for sheet in sheets:
        c.drawings[sheet.line.line_id] = drawing(sheet, depth_m)
    c.rows = max(1, *(len(sheet.geology) for sheet in sheets))
    c.elements = max(1, *(len(sheet.elements) for sheet in sheets))
    c.layout = _layout(c)
    for sheet in sheets:
        c.drawings[sheet.line.line_id] = _placed(c, c.drawings[sheet.line.line_id])
    stem = f"{sheet_package.safe_name(project, 'Licence')}_Line_Sheets"
    # The notes stand ahead of the sheets in the package's document, and an area's own notes,
    # of its lines alone, ahead of its sheets in the area's.
    notes_sheets = package_outputs.text_sheets(
        project, "Notes to the line sheets", "Notes", _notes(c, sheets)
    )
    makers = [
        sheet_package.Sheet(
            f"Line_{sheet_package.safe_name(sheet.line.line_id, 'line')}",
            lambda d=c.drawings[sheet.line.line_id]: _line_sheet(c, d),
        )
        for sheet in sheets
    ]
    lineage_runs, lineage_files = provenance
    sources_name = f"{stem}_Sources.csv"
    closing = package_outputs.provenance_sheets(
        project, statements=methods(c), runs=lineage_runs, files=lineage_files, epsg=c.epsg,
        terrain=None, sources_name=sources_name,
    )  # fmt: skip

    def footer(file: str) -> str:
        return (
            f"Line sheets | EPSG:{c.epsg} | colour standard {color_ramps.STYLE_VERSION} | "
            f"generated {c.created} | {file}"
        )

    pdf = folder / f"{stem}.pdf"
    records = sheet_package.write_sheets(
        [*notes_sheets, *makers, *closing], folder, pdf, file_name=sheet_package.numbered(stem),
        title=f"{project}: line sheets", footer=footer,
    )  # fmt: skip
    files = {record["sheet"]: record["file"] for record in records}
    area_pdfs = {}
    for area in dict.fromkeys(sheet.area for sheet in sheets if sheet.area):
        own = [m for m, s in zip(makers, sheets, strict=True) if s.area == area]
        path = folder / f"{stem}_{sheet_package.safe_name(area, 'area')}.pdf"
        notes = package_outputs.text_sheets(
            project, f"Notes to the line sheets of {area}",
            f"{sheet_package.safe_name(area, 'area')}_Notes",
            _notes(c, [sheet for sheet in sheets if sheet.area == area]),
        )  # fmt: skip
        # An area's notes are drawn for its document alone, so their footer names it, not a PNG.
        sheet_package.write_document(
            [*notes, *own, *closing], path, title=f"{project}: line sheets, {area}",
            footer=lambda item, name=path.name: footer(files.get(item.name, name)),
        )  # fmt: skip
        area_pdfs[area] = path.name
    pages = {
        sheet.line.line_id: files[maker.name] for sheet, maker in zip(sheets, makers, strict=True)
    }
    facts = _facts(c, sheets, pdf, area_pdfs, pages, list(files.values()))
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        (json.dumps(facts, indent=2, ensure_ascii=False, default=_plain) + "\n").encode("utf-8"),
    )
    package_outputs.write_outputs(
        folder, stem, title=f"{project}: line sheets", epsg=c.epsg,
        layers=_layers(c, sheets, pages), tables=_tables(c, sheets), files=lineage_files,
        groups=["Line sheets", geology_map.GROUP, package_outputs.OUTLINES],
    )  # fmt: skip
    package_outputs.write_index(folder, stem, project=project, package=KIND)
    return facts


# ---- what each sheet draws ------------------------------------------------------------------------
def drawing(
    sheet: LineSheet, depth_m: float | None, *, reach: float | None = None,
    span: tuple[float, float] | None = None, epsg: int | None = None,
) -> _Drawing:  # fmt: skip
    """The panels of one line's sheet on its 2.5-D display grid, cut to the sheet's window, or
    down to ``reach`` where its panels show more below the window, and carried on past the
    line's ends to ``span`` (chainages) where its panels run on past them
    (``ip_section_display.widen``, under the terrain the line's run took its ground from, read
    in ``epsg``): every section hatched where no model reaches, past the line's ends and below
    its model's last cells (``ip_section_display.flush``)."""

    full = line_section(sheet.line)
    low, high, basis = _window(full, depth_m)
    foot = low if reach is None else min(low, reach)
    s = crop(full, foot, high)
    along = (float(s.x[0]), float(s.x[-1]))
    if span is not None:
        s = widen(s, *span, epsg=epsg)
    s = flush(s, foot)
    line = sheet.line
    panels = []
    magnetic, used = _magnetic_panel(sheet, s, along)
    if magnetic is not None:
        panels.append(magnetic)
    for name, label in (("chargeability", "Chargeability"), ("resistivity", "Resistivity")):
        panels.append(
            _Panel(
                f"{name}_2d", f"{label}\n2.5-D model", s.fields[name], s.doi[name],
                s.scales[name],
                line.chargeable_mv_v if name == "chargeability" else math.nan,
                unmodelled=(s.unmodelled or {}).get(name), base=(s.base or {}).get(name),
            )
        )  # fmt: skip
    profile, scale = _profile(sheet, s, along)
    return _Drawing(
        sheet=sheet,
        section=s,
        panels=panels,
        window=(low, high),
        depth_basis=basis,
        profile=profile,
        profile_scale=scale,
        magnetic_used=used,
        bodies=_numbered_bodies(sheet, [panel.key for panel in panels]),
        along=along,
    )


def _window(s: Section, depth_m: float | None) -> tuple[float, float, str]:
    """The elevations every section of the sheet spans, and why they end where they do."""

    if depth_m is None:
        low, high = doi_window(s)
        return low, high, f"{DEPTH_MARGIN:.0%} of the window below the 2.5-D sections' deepest DOI"
    top = float(np.max(s.ground))
    low = max(float(np.min(s.ground)) - depth_m, float(s.z[0]) - DISPLAY_STEP_M / 2)
    basis = f"{depth_m:g} m below the line's lowest ground, as declared"
    return low, top + max(10.0, 0.03 * (top - low)), basis


def _magnetic_panel(
    sheet: LineSheet, s: Section, along: tuple[float, float]
) -> tuple[_Panel | None, list[str]]:
    """The 3-D magnetic models on the section below the line's ground between the line's own
    first and last columns (``along``), drawn interpolated in three dimensions between the
    centres of the models' cells around it, each model's among its own
    (``section_interpolation.cut_cells``), each column's uppermost cell drawn up to the ground
    and the ground no model reaches hatched, past the line's ends as on the 2.5-D panels, with
    their DOI line from each cell's own model and level and their colour stretch over the
    cells, and the labels of the models drawn."""

    from mining_pipeline.core.interpretation.line_profiles import model_section

    if not sheet.magnetic_models:
        return None, []
    line = sheet.line
    stations = line.stations.station_m.to_numpy(float)
    east = np.interp(s.x, stations, line.stations.easting.to_numpy(float))
    north = np.interp(s.x, stations, line.stations.northing.to_numpy(float))
    rows, columns = np.meshgrid(np.arange(len(s.z)), np.arange(len(s.x)), indexing="ij")
    own = (s.x >= along[0]) & (s.x <= along[1])
    below = (s.z[:, None] <= s.ground[None, :]) & own[None, :]
    points = np.c_[east[columns[below]], north[columns[below]], s.z[rows[below]]]
    found = model_section(sheet.magnetic_models, points, cells=True)
    value = np.full(below.shape, np.nan)
    index = np.full(below.shape, np.nan)
    value[below], index[below] = found["value"], found["doi"]
    if not np.isfinite(value).any():
        return None, []
    held = found["model"] >= 0
    shown = np.full(len(points), np.nan)
    shown[held] = section_interpolation.cut_cells(
        points[held], found["model"][held], found["cell"][held], found["around"], ("value",)
    )["value"]
    drawn = np.full(below.shape, np.nan)
    drawn[below] = shown
    # A model's air cells hold no value, so a column's uppermost cell is the uppermost that
    # holds one.
    drawn = section_interpolation.up_to_ground(
        drawn, value, s.z, s.ground, reach=DISPLAY_STEP_M / 2
    )
    order = sorted(set(found["model"]) - {-1})
    used = [sheet.magnetic_models[i].label for i in order]
    # Each pixel's model, by its place among those drawn, carried up to the ground as its value
    # is, so the outlines of the models (``line_sheet_panels._draw_models``) follow the drawing.
    place = np.full(len(points), np.nan)
    place[held] = np.searchsorted(order, found["model"][held])
    which = np.full(below.shape, np.nan)
    which[below] = place
    which = section_interpolation.up_to_ground(
        which, which, s.z, s.ground, held=np.isfinite(value), reach=DISPLAY_STEP_M / 2
    )
    which = np.where(np.isfinite(drawn), which, np.nan)
    shown = section_interpolation.carried(drawn, s.z, s.ground, step=DISPLAY_STEP_M)
    resolved = np.isfinite(index) & (index <= 1.0)
    chosen = value[resolved] if resolved.sum() >= MINIMUM_STRETCH_CELLS else value
    model = sheet.magnetic_models[int(found["model"][found["model"] >= 0][0])]
    quantity = "susceptibility_si" if "susceptibility" in model.field else model.field
    scale = color_ramps.resolve_scale(color_ramps.quantity_style(quantity, unit="SI"), chosen)
    doi = None
    if np.isfinite(index).any():
        doi = np.where(own, volume_doi(s, index, 1.0), np.nan)
    words = "Susceptibility" if "susceptibility" in model.field else "Magnetisation"
    title = f"{words}\n3-D magnetic model" + ("s" if len(used) > 1 else "")
    return _Panel(
        "magnetic", title, shown.field, doi, scale, models=which, unmodelled=shown.unmodelled,
        base=shown.base,
    ), used  # fmt: skip


def _profile(sheet: LineSheet, s: Section, along: tuple[float, float]):
    """The magnetic grids under each point of the line between its own first and last columns
    (``along``), and the colours of the first on its grid's own stretch, as the magnetics
    package draws it."""

    import rasterio

    from mining_pipeline.core.interpretation.line_profiles import grid_profile

    if not sheet.magnetic_grids:
        return {}, None
    line = sheet.line
    stations = line.stations.station_m.to_numpy(float)
    east = np.interp(s.x, stations, line.stations.easting.to_numpy(float))
    north = np.interp(s.x, stations, line.stations.northing.to_numpy(float))
    own = (s.x >= along[0]) & (s.x <= along[1])
    profile = {
        name: np.where(own, grid_profile(path, east, north), np.nan)
        for name, path in sheet.magnetic_grids.items()
    }
    first = next(name for name in ("residual_tmi", "reduced_to_pole") if name in profile)
    with rasterio.open(sheet.magnetic_grids[first]) as source:
        grid = source.read(1, masked=True).astype(float).filled(np.nan)
    scale = color_ramps.resolve_scale(color_ramps.quantity_style(first, unit="nT"), grid)
    return profile, scale


def _numbered_bodies(sheet: LineSheet, panels: Sequence[str]) -> list[dict[str, Any]]:
    """The crossed bodies numbered along the line, each with the one panel it is drawn on: a
    magnetic body on the magnetic model where it is drawn, any other on the 2.5-D
    chargeability. A body of the joint 3-D model is cut from its chargeability, so it is
    outlined on the chargeability the sheet draws."""

    bodies = sheet.bodies
    if not len(bodies):
        return []
    order = bodies.groupby("target", sort=False)["from_m"].min().sort_values()
    numbers = {target: index for index, target in enumerate(order.index, start=1)}
    out: list[dict[str, Any]] = []
    for record in bodies.to_dict("records"):
        row = {str(key): value for key, value in record.items()}
        magnetic = row.get("method") == "magnetic" and "magnetic" in panels
        panel = "magnetic" if magnetic else "chargeability_2d"
        out.append({**row, "number": numbers[row["target"]], "panel": panel})
    return out


# ---- the sheet ------------------------------------------------------------------------------------
def _layout(c: _Context) -> line_sheet_panels.Layout:
    """The package's one layout: room for the most map rows, soil elements, sections and lines
    of key any of its sheets draws, so every sheet's panels lie in the same place, each sheet's
    as wide as its line at its scale (:func:`_placed`)."""

    panels = line_sheet_panels
    profiles = [
        ("geology", panels.STRIP_ROW_IN * c.rows + 0.04),
        ("soils", max(panels.SOIL_ROW_IN * c.elements, panels.SOILS_MIN_IN)),
        ("field", panels.PROFILE_IN),
    ]
    sections = max(1, *(len(d.panels) for d in c.drawings.values()))
    lines = max(section_frame.key_lines(*_key(d)) for d in c.drawings.values())
    return panels.layout(
        map_sheets.SHEET_SIZE_IN, profiles=profiles, sections=sections,
        key_in=section_frame.key_height_in(lines),
    )  # fmt: skip


def _placed(c: _Context, d: _Drawing) -> _Drawing:
    """``d`` at its sheet's true scale in the package's layout (``ip_section_display.line_views``):
    the panels take the slots' whole width, less the room the line's plan needs beside them,
    so every sheet's panels have one size; ``d`` is drawn again as far along and as deep as
    they then reach, past the line's ends and below its window hatched where no model is, its
    top raised to clear the ground past the line's ends (``ip_section_display.run_on_views``)."""

    assert c.layout is not None
    s = d.section
    start = float(s.x[0]) - DISPLAY_STEP_M / 2
    left, bottom, across, up = c.layout.sections[0]
    need = line_sheet_panels.plan_room_in(_plan_path(d), d.sheet.corridor)
    slot = (left, bottom, across - need / c.layout.size[0], up)
    ((x0, x1, low, high),) = run_on_views(
        [(start, start + s.x_span, *d.window)], [slot], c.layout.size, [s], epsg=c.epsg
    )
    d = drawing(d.sheet, c.depth_m, reach=low, span=(x0, x1), epsg=c.epsg)
    d.scale_denominator = scale_denominator((x0, x1), slot, c.layout.size)
    d.x_limits, d.shown, d.width = (x0, x1), (low, high), slot[2]
    return d


def _line_sheet(c: _Context, d: _Drawing):
    assert c.layout is not None
    panels = line_sheet_panels
    sheet, s = d.sheet, d.section
    line = sheet.line
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.project,
        f"{line.line_id}{f' ({sheet.area})' if sheet.area else ''}: integrated section",
    )  # fmt: skip
    # Every panel shares the sections' chainage, so each is as wide as they are.
    rects = {name: (*rect[:2], d.width, rect[3]) for name, rect in c.layout.rects.items()}
    sections = [(*rect[:2], d.width, rect[3]) for rect in c.layout.sections]
    x_limits = d.x_limits
    panels.draw_geology(
        figure, rects["geology"], sheet.geology, c.colours(), sheet.structures, x_limits=x_limits,
        capacity=c.rows,
    )  # fmt: skip
    corridor_m = c.corridor[0]
    panels.draw_soils(
        figure, rects["soils"], sheet.soils, sheet.elements, sheet.populations, c.ratio,
        x_limits=x_limits,
        empty=f"No soil result of the declared populations within {corridor_m:g} m of the line.",
        capacity=c.elements,
    )  # fmt: skip
    last = panels.draw_magnetic_profile(
        figure, rects["field"], s.x, d.profile, d.profile_scale, x_limits=x_limits,
        empty="No magnetic grid of the runs read lies under the line.",
    )  # fmt: skip
    for index, (panel, rect) in enumerate(zip(d.panels, sections, strict=False)):
        last = panels.draw_section(
            figure, rect, s, panel, x_limits=x_limits, window=d.shown,
            holes=sheet.holes, bodies=[b for b in d.bodies if b["panel"] == panel.key],
            label_holes=index == 0,
        )  # fmt: skip
    panels.chainage_axis(
        last,
        section_frame.axis_words(
            f"chainage along {line.line_id} (m)", d.scale_denominator, c.epsg,
            section_frame.datum_words(line.metadata),
        ),
    )  # fmt: skip
    stations = line.stations
    bearings = panels.bearing_words(stations.easting.to_numpy(), stations.northing.to_numpy())
    top_axes = figure.axes[0]
    half = DISPLAY_STEP_M / 2
    panels.end_labels(figure, top_axes, bearings, (d.along[0] - half, d.along[1] + half))
    _plan(c, d, figure)
    section_frame.key(figure, c.layout.key, *_key(d))
    return figure


def _plan_path(d: _Drawing):
    """The stretch of the line its sheet draws, as a LineString."""

    from mining_pipeline.core.drilling.package_models import StationLine
    from mining_pipeline.core.interpretation.line_profiles import stretch

    return stretch(StationLine(d.sheet.line.stations), *d.along)


def _plan(c: _Context, d: _Drawing, figure) -> None:
    """The plan of the line's ground at the top right of the sheet, in the band of its titles
    or reaching down from it beside the panels' names and colour bars
    (``line_sheet_panels.plan_size``)."""

    assert c.layout is not None
    sheet = d.sheet
    path = _plan_path(d)
    width_in, height_in = map_sheets.SHEET_SIZE_IN
    least = line_sheet_panels.PLAN_LEAST_IN
    # At least the room _placed kept for the plan: measured back from the panels' width as a
    # share of the page it comes out a hair short of it, which put the plan of every line whose
    # panels fill their width in the band of the titles again.
    kept = least if line_sheet_panels.plan_room_in(path, sheet.corridor, least) else 0.0
    measured = (c.layout.sections[0][2] - d.width) * width_in - line_sheet_panels.PLAN_GAP_IN
    size = line_sheet_panels.plan_size(path, sheet.corridor, max(measured, kept), least)
    rect = line_sheet_panels.plan_rect(size)
    frame = line_sheet_panels.plan_frame(
        path, sheet.corridor, rect[2] * width_in / (rect[3] * height_in)
    )
    samples = (
        sheet.soils.drop_duplicates(["population", "sample_id"])
        if len(sheet.soils)
        else pd.DataFrame({"easting": [], "northing": []})
    )
    collars = (
        sheet.holes.sort_values("depth_m").drop_duplicates("hole_id")
        if len(sheet.holes)
        else pd.DataFrame({"easting": [], "northing": []})
    )
    start, end = path.coords[0], path.coords[-1]
    line_sheet_panels.draw_plan(
        figure, rect, frame=frame, epsg=c.epsg, stretch=path, corridor=sheet.corridor,
        others=[trace for key, trace in c.traces.items() if key != sheet.line.line_id],
        areas=c.areas, layers=c.geology, area=sheet.area, samples=samples, collars=collars,
        bodies=list({body["target"]: body for body in d.bodies}.values()),
        ends=[(start, f"{d.along[0]:.0f}"), (end, f"{d.along[1]:.0f}")],
    )  # fmt: skip


def _models_drawn(d: _Drawing) -> list[tuple[str, str]]:
    """The magnetic models the sheet's magnetic section draws, each with its letter
    (``line_sheet_panels.MODEL_LETTERS``), where it draws more than one; none where it draws
    one or none, which needs no outline."""

    panel = next((panel for panel in d.panels if panel.models is not None), None)
    if panel is None:
        return []
    assert panel.models is not None
    present = sorted(int(place) for place in np.unique(panel.models[np.isfinite(panel.models)]))
    if len(present) < 2:
        return []
    letters = line_sheet_panels.MODEL_LETTERS
    return [(letters[place % len(letters)], d.magnetic_used[place]) for place in present]


def _key(d: _Drawing) -> tuple[list, list[str]]:
    """A sheet's key row (``section_frame.key``): the symbols of what its sections and soils
    draw, then its bodies by number and depth below ground and its magnetic models by letter."""

    from matplotlib.lines import Line2D

    panels = line_sheet_panels
    sheet = d.sheet
    drawn = set(sheet.soils.population.astype(str)) if len(sheet.soils) else set()
    handles = panels.population_handles(sheet.populations, drawn)
    handles.append(Line2D([], [], label="depth of investigation", **DOI_LINE))
    if any(panels.chargeable_marks(d.section, panel).contour for panel in d.panels):
        handles.append(
            Line2D([], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold")
        )
    if any(panel.unmodelled is not None and panel.unmodelled.any() for panel in d.panels):
        handles.append(unmodelled_key("no model: hatched, drawn in no colour"))
    if len(sheet.holes):
        handles.append(
            Line2D(
                [], [], color=panels.HOLE_COLOUR, lw=1.1, marker="v", markersize=3.5,
                markeredgecolor="black", markeredgewidth=0.4,
                label="drill trace in the corridor (grey outside it), collar",
            )
        )  # fmt: skip
    if d.bodies:
        handles.append(Line2D([], [], color=panels.BODY_COLOUR, lw=0.9, label="body, numbered"))
    models = _models_drawn(d)
    if models:
        handles.append(panels.model_handle())
    words = []
    bodies = {body["number"]: body for body in d.bodies}
    if bodies:
        words.append(
            "Bodies: "
            + ", ".join(
                f"{number} {body_name(sheet, body)} "
                f"({body['depth_from_m']:.0f}-{body['depth_to_m']:.0f} m below ground)"
                for number, body in sorted(bodies.items())
            )
        )
    if models:
        words.append(
            "magnetic models: "
            + ", ".join(f"{letter} {model_words(label)}" for letter, label in models)
        )
    return handles, ["; ".join(words)] if words else []


def _scale_words(scale: color_ramps.ColorScale) -> str:
    kind = "logarithmic" if scale.normalization == "log" else "linear"
    name = color_ramps.PALETTE_NAMES[scale.palette]
    return (
        f"{name}, {kind} {map_sheets.format_value(scale.minimum)}-"
        f"{map_sheets.format_value(scale.maximum)} {scale.unit}"
    )


def _notes(c: _Context, sheets: Sequence[LineSheet]) -> list[str]:
    """The notes ahead of the line sheets (``package_outputs.text_sheets``): what every sheet
    draws, said once, then each area's ranking of its deposit models and each line's own
    record, so no sheet carries a column of notes and none is left off for want of room."""

    half = c.corridor[0]
    window = (
        f"{c.depth_m:g} m below the line's lowest ground, as declared"
        if c.depth_m is not None
        else f"{DEPTH_MARGIN:.0%} of the window below the 2.5-D sections' deepest DOI"
    )
    out = [
        "What each sheet draws",
        "  From the top, on the line's chainage: the declared geological maps under the line with "
        f"the mapped structures crossing it; the soil results within {half:g} m either side, one "
        "row per element; the magnetic field along the line; then the sections: the 3-D "
        "magnetic model on the vertical plane through the line and the line's 2.5-D "
        "chargeability and resistivity, with the drill traces entering the corridor projected "
        "along the line's normal (solid inside the corridor) and the deposit-hypothesis bodies "
        "the line crosses, numbered along it between their top and base below ground. Every "
        "section is at one true scale, the same along the line and in elevation, over one "
        f"elevation window reaching at least {window}, and as deep as the panels then hold, in "
        "full colour; the panels take the page's whole width on every sheet: the line's "
        "electrode spread fills it, or, where the window needs more height than the page has, "
        "the panels run on past both ends of the line, the sections hatched there as holding no "
        "model, and the ground below a model's last cells is hatched too. "
        "The chainage axis states the sheet's true scale, coordinate system and elevation "
        "datum; the key under it names what the sheet draws, its bodies by number and its "
        "magnetic models by letter; at the top right, a plan of the line's ground.",
        f"  Sections {INTERPOLATED_WORDS}. Black line: each model's depth of investigation by "
        "its run's rule. Dashed contour: the 2.5-D run's chargeable threshold, drawn where the "
        "chargeability crosses it, with a dashed mark on the colour bar where the bar's range "
        "holds it; each line's notes say which it draws.",
        "  Where more than one 3-D magnetic model reaches the line, each pixel of the magnetic "
        "section is drawn from the finest model there, never a blend of two: a thin light "
        "outline round each model's cells marks where one gives way to the next, and a letter "
        "in each part names the model, as the key under the sheet lists them. A step in colour "
        "across an outline is the two models' difference, not the ground's.",
        "  Colours: each panel on its own stretch, named beside its colour bar: the chargeability "
        "and resistivity over the line's cells inside its DOI, the magnetic model over its "
        "resolved cells; the soils by their value over their population's fence, ringed above "
        f"it, hollow below detection, grey unjudged ({_scale_words(c.ratio)}), one marker per "
        "population; the magnetic field filled from its grid's colour centre in its maps' "
        "colours.",
        "  The joint 3-D DC/IP model that fitted a line is named in the line's notes and drawn "
        "beside its 2.5-D model in the IP 3-D package, not here, which leaves the sections the "
        "page's height.",
    ]
    hypotheses = c.runs.get("hypotheses")
    ranked = {sheet.area or "The area": sheet.ranking for sheet in sheets if sheet.ranking}
    if hypotheses and ranked:
        out.append(f"Each area's deposit models in run {hypotheses}")
        out += [
            f"  {area}, by rank with each model's Bayes factor against barren ground: "
            + "; ".join(
                f"{rank}. {_short(label)} "
                + ("(reference)" if not math.isfinite(factor) else f"BF {factor_text(factor)}")
                for rank, label, factor in ranking
            )
            + "."
            for area, ranking in ranked.items()
        ]
    # Each line's record is one paragraph opening with its name, as the IP package's notes give
    # theirs, so no line's name is left at the foot of a sheet without its record.
    out.append("Each line")
    for sheet in sheets:
        line = sheet.line
        name = f"{line.line_id}{f' ({sheet.area})' if sheet.area else ''}"
        out.append(f"  {name}: " + " ".join(_line_notes(c, c.drawings[line.line_id])))
    return out


def _line_notes(c: _Context, d: _Drawing) -> list[str]:
    """What is a line's own: its window and scale, its runs and their fits, how its panels show
    their thresholds, its magnetic models, soils, maps, bodies and drill traces."""

    sheet, s = d.sheet, d.section
    line = sheet.line
    meta = line.metadata
    panels = {panel.key: panel for panel in d.panels}
    marks = line_sheet_panels.chargeable_marks(s, panels["chargeability_2d"])
    notes = [
        f"Sections {d.shown[0]:,.0f}-{d.shown[1]:,.0f} m elevation, at least to {d.depth_basis}; "
        f"true scale 1:{d.scale_denominator:,.0f}.",
        f"2.5-D model, run {line.run_id}: DC {fit_words(meta.get('dc', {}))}, IP "
        f"{fit_words(meta.get('ip', {}))}; decision use "
        f"{_use((meta.get('model_support') or {}).get('decision_use'))}. Chargeability "
        f"{_scale_words(s.scales['chargeability'])}, resistivity "
        f"{_scale_words(s.scales['resistivity'])}: the line's stretch inside its DOI; "
        + threshold_words(line.chargeable_mv_v, marks, "the run's chargeable threshold")
        + ".",
    ]
    volume = sheet.volume
    if volume is not None:
        alone = line.line_id in volume.resistivity_only
        own = any(_run_of(body) == volume.run_id for body in d.bodies)
        notes.append(
            f"Joint 3-D model of {', '.join(volume.lines)}, run {volume.run_id}"
            + (f", chargeability fit {volume.fit} of {volume.fits}" if volume.fits > 1 else "")
            + ": DC "
            f"{fit_words(volume.metadata.get('dc', {}))}, IP "
            f"{fit_words(volume.metadata.get('ip', {}))}"
            + (
                f"; it fitted {line.line_id}'s readings for resistivity only"
                if alone
                else f"; chargeable threshold {volume.chargeable_mv_v:.1f} mV/V"
            )
            + ". It is drawn beside this line's 2.5-D model in the IP 3-D package, not here"
            + ("; its bodies are outlined on the 2.5-D chargeability." if own else ".")
        )
    if "magnetic" in panels:
        support = {model.label: model.support for model in sheet.magnetic_models}
        letters = {label: letter for letter, label in _models_drawn(d)}
        used = ", ".join(
            (f"{letters[label]} " if label in letters else "")
            + model_words(
                label,
                f"decision use {_use(getattr(support.get(label), 'decision_use', None))}",
            )
            for label in d.magnetic_used
        )
        notes.append(
            f"Magnetic section, {used}: "
            f"{_scale_words(panels['magnetic'].scale)} over its resolved cells"
            + ("; each pixel the finest model's, outlined and lettered." if letters else ".")
        )
    if d.profile:
        centre = (
            line_sheet_panels.profile_base(d.profile_scale) if d.profile_scale is not None else None
        )
        notes.append(
            f"Magnetic field, {sheet.magnetic_grid_label}: filled from "
            f"{map_sheets.format_value(centre)} nT in its maps' colours "
            f"({color_ramps.PALETTE_NAMES[color_ramps.palette_of('residual_tmi')]})."
        )
    notes.append(_soil_note(c, sheet))
    notes += _context_notes(c, d)
    return notes


def _soil_note(c: _Context, sheet: LineSheet) -> str:
    half = c.corridor[0]
    if not len(sheet.soils):
        counts = "none"
    else:
        samples = sheet.soils.drop_duplicates(["population", "sample_id"])
        names = dict(sheet.populations)
        # A population's name may hold commas (``Urtiin Gol soil, pXRF``), so the populations
        # are set apart by semicolons.
        counts = "; ".join(
            f"{names.get(key, key)} {count}"
            for key, count in samples.population.value_counts(sort=False).items()
        )
    return (
        f"Soil samples within {half:g} m: {counts}. Elements "
        f"{', '.join(sheet.elements) or 'none'}: {sheet.element_basis}."
    )


def _context_notes(c: _Context, d: _Drawing) -> list[str]:
    sheet = d.sheet
    notes = []
    if sheet.geology:
        notes.append(
            "Geology: "
            + "; ".join(title for title, _ in sheet.geology)
            + (
                f". Structures crossing the line: geology run {c.runs['geology']}."
                if c.runs.get("geology")
                else "."
            )
        )
    hypotheses = c.runs.get("hypotheses")
    seen: dict[int, dict[str, Any]] = {body["number"]: body for body in d.bodies}
    if seen:
        runs = sorted({_run_of(body) for body in seen.values()})
        notes.append(
            f"Bodies of {', '.join(runs)} crossed (m below ground; leading deposit models in run "
            f"{hypotheses}, rank and Bayes factor against barren ground): "
            + "; ".join(_body_key(sheet, number, body) for number, body in sorted(seen.items()))
            + "."
        )
    elif hypotheses:
        notes.append(f"The line crosses no body of run {hypotheses}.")
    database = c.runs.get("database")
    if database and len(sheet.holes):
        collars = sheet.holes.sort_values("depth_m").drop_duplicates("hole_id")
        notes.append(
            f"Drill traces of run {database} entering the corridor, projected along the line's "
            "normal (solid inside it): "
            + ", ".join(
                f"{row.hole_id} ({row.offset_m:+.0f} m at the collar)"
                for row in collars.itertuples()
            )
            + "."
        )
    elif database:
        notes.append(f"No drill trace of run {database} enters the corridor.")
    return notes


# ---- facts and outputs ----------------------------------------------------------------------------
def methods(c: _Context) -> list[str]:
    """What the package does, for its Methods sheet."""

    half, basis = c.corridor
    window = (
        f"{c.depth_m:g} m below the line's lowest ground, as declared"
        if c.depth_m is not None
        else f"to {DEPTH_MARGIN:.0%} of it below the deepest DOI of the line's 2.5-D sections"
    )
    statements = [
        "Each sheet stacks, on its DC/IP line's chainage, the maps under the line with the mapped "
        "structures crossing it, the soils of a corridor either side, the magnetic field, the "
        "3-D magnetic model, the 2.5-D chargeability and resistivity, the drill traces in the "
        "corridor and the deposit-hypothesis bodies the line crosses. Every section is at one "
        "true scale, the same along the line and in elevation, over one elevation window, "
        f"{window}; every panel takes the panels' whole width: the line's electrode spread "
        "fills it, or, where the window needs more height than the panels have, the panels run "
        "on past both ends of the line, the sections hatched there as holding no model. The "
        "joint 3-D DC/IP model that fitted a line is named in its notes and drawn "
        "beside the line's 2.5-D model in the IP 3-D package. What every sheet draws, each "
        "area's ranking and each line's record are on the notes sheets ahead of the sheets.",
        "Sections: on a 2.5 m grid, interpolated for display between the centres of the 2.5-D "
        "model's cells in the line's station and elevation, bilinearly among cells of one size "
        "(resistivity in log10), and between the centres of the magnetic models' cells in three "
        "dimensions, trilinearly (the finest model where they overlap, each among its own "
        "cells, never blended; a thin outline marks where each model's cells are drawn), so "
        "every value, peak and low drawn is a cell's and the drawing runs on to a model's edge "
        "without a step; each column's uppermost cell is drawn up to the ground "
        "(the cells follow the terrain only in steps of a cell) and nothing is smoothed. Each "
        "has its DOI line by its run's "
        "rule, and its colour stretch and threshold are read from its cells.",
        f"Soils: the declared populations' results within {half:g} m either side, each over its "
        "population's fence as the deposit hypotheses judge it, "
        f"a tenth to ten times the fence on one logarithmic stretch. The corridor: {basis}",
        "Magnetic field: the grid cell under each point, of the scope covering most of the line, "
        "filled from the grid's colour centre in its maps' colours. Drill traces: each hole's "
        "straight trace every 2 m, kept where it enters the corridor.",
        "Bodies: those whose plan footprint the line crosses, between their top and base below "
        "ground, numbered along the line with their leading two models; a magnetic body on the "
        "magnetic model, any other (the joint 3-D model's bodies among them) on the 2.5-D "
        "chargeability.",
    ]
    return [*statements, *geology_map.statement(c.geology, drawn=geology_map.FILLED)]


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def _facts(c, sheets, pdf: Path, area_pdfs, pages, files) -> dict[str, Any]:
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    lines, inputs = [], set()
    for sheet in sheets:
        d = c.drawings[sheet.line.line_id]
        line = sheet.line
        inputs |= set(line.files)
        inputs |= {path for path in [run_terrain(line)] if path is not None}
        inputs |= {Path(model.path) for model in sheet.magnetic_models}
        inputs |= set(sheet.magnetic_grids.values())
        lines.append(
            {
                "line_id": line.line_id,
                "run_id": line.run_id,
                "area": sheet.area,
                "decision_use": (line.metadata.get("model_support") or {}).get("decision_use"),
                "sheet": pages[line.line_id],
                "chainage_m": [float(d.along[0]), float(d.along[1])],
                "elevation_m": [round(d.window[0], 1), round(d.window[1], 1)],
                "window_basis": d.depth_basis,
                "scale_denominator": round(d.scale_denominator),
                "panels": [
                    {
                        "panel": panel.key,
                        "title": _flat(panel.title),
                        "colour_scale": panel.scale.as_dict(),
                    }
                    for panel in d.panels
                ],
                "joint_3d_model": sheet.volume.key if sheet.volume is not None else None,
                "magnetic_models": d.magnetic_used,
                "magnetic_grids": {name: str(path) for name, path in sheet.magnetic_grids.items()},
                "soils": {
                    "elements": list(sheet.elements),
                    "element_basis": sheet.element_basis,
                    "samples": int(
                        sheet.soils.drop_duplicates(["population", "sample_id"]).shape[0]
                    )
                    if len(sheet.soils)
                    else 0,
                    "anomalous": {
                        str(element): int(count)
                        for element, count in sheet.soils[
                            sheet.soils.anomalous.astype("boolean").fillna(False).astype(bool)
                            & sheet.soils.element.isin(sheet.elements)
                        ]
                        .element.value_counts()
                        .items()
                    }
                    if len(sheet.soils)
                    else {},
                },
                "geology": [
                    {"map": title, "intervals": intervals.to_dict("records")}
                    for title, intervals in sheet.geology
                ],
                "structures": sheet.structures.to_dict("records") if len(sheet.structures) else [],
                "bodies": [
                    {key: body[key] for key in body if key != "footprint"} for body in d.bodies
                ],
                "ranking": [
                    {"rank": rank, "model": label, "bayes_factor_vs_barren": factor}
                    for rank, label, factor in sheet.ranking
                ],
                "holes": sorted(set(sheet.holes.hole_id.astype(str))) if len(sheet.holes) else [],
            }
        )
    return {
        "project": c.project,
        "epsg": c.epsg,
        "style_version": color_ramps.STYLE_VERSION,
        "corridor": {"half_width_m": c.corridor[0], "basis": c.corridor[1]},
        "depth_m": c.depth_m,
        "runs": c.runs,
        "lines": lines,
        "pdf": pdf.name,
        "area_pdfs": area_pdfs,
        "pages": files,
        "inputs": [
            {"path": str(path), "sha256": sha256_file(path)}
            for path in sorted(inputs, key=str)
            if Path(path).is_file()
        ],
        "qualification": QUALIFICATION,
    }


def _layers(c: _Context, sheets, pages) -> list[package_outputs.Layer]:
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.drilling.package_models import StationLine
    from mining_pipeline.core.interpretation.line_profiles import stretch
    from mining_pipeline.products.qgis_project import (
        line_symbol,
        polygon_outline,
        single_symbol_qml,
    )

    crs = f"EPSG:{c.epsg}"
    lines, corridors, crossings, units = [], [], [], []
    for sheet in sheets:
        d = c.drawings[sheet.line.line_id]
        frame = StationLine(sheet.line.stations)
        x0, x1 = d.along
        lines.append(
            {
                "line_id": sheet.line.line_id,
                "area": sheet.area,
                "run_id": sheet.line.run_id,
                "sheet": pages[sheet.line.line_id],
                "geometry": stretch(frame, x0, x1),
            }
        )
        corridors.append(
            {
                "line_id": sheet.line.line_id,
                "half_width_m": c.corridor[0],
                "geometry": sheet.corridor,
            }
        )
        for body in d.bodies:
            east, north = frame.xy(np.array([body["from_m"], body["to_m"]]))
            crossings.append(
                {
                    "line_id": sheet.line.line_id,
                    "number": body["number"],
                    "target": body["target"],
                    "leading_label": body.get("leading_label"),
                    "leading_bayes_factor": body.get("leading_bayes_factor"),
                    "barren_first": bool(body.get("barren_first")),
                    "depth_from_m": body["depth_from_m"],
                    "depth_to_m": body["depth_to_m"],
                    "geometry": LineString(np.c_[east, north]),
                }
            )
        for title, intervals in sheet.geology:
            for item in intervals.itertuples():
                east, north = frame.xy(np.array([item.from_m, item.to_m]))
                units.append(
                    {
                        "line_id": sheet.line.line_id,
                        "map": title,
                        "unit": item.unit,
                        "from_m": item.from_m,
                        "to_m": item.to_m,
                        "geometry": LineString(np.c_[east, north]),
                    }
                )

    def frame_of(rows, columns):
        if rows:
            return gpd.GeoDataFrame(rows, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
        return gpd.GeoDataFrame({key: [] for key in columns}, geometry=[], crs=crs)  # ty: ignore[no-matching-overload]

    samples = _sample_points(c, sheets)
    layers = [
        package_outputs.Layer(
            "lines", frame_of(lines, ["line_id"]), "Lines drawn", "Line sheets",
            single_symbol_qml(line_symbol("0,0,0,255", 0.6), geometry_type=1), label="line_id",
            tip='<b>[% "line_id" %]</b> ([% "sheet" %])',
        ),
        package_outputs.Layer(
            "corridors", frame_of(corridors, ["line_id"]), "Soil corridors", "Line sheets",
            single_symbol_qml(polygon_outline("68,68,68,255", 0.25), geometry_type=2),
            visible=False,
        ),
        package_outputs.Layer(
            "body_crossings", frame_of(crossings, ["line_id"]), "Bodies crossed", "Line sheets",
            single_symbol_qml(line_symbol("189,13,13,255", 1.0), geometry_type=1),
            tip='[% "number" %]: [% "target" %], [% "leading_label" %]',
        ),
        package_outputs.Layer(
            "units_under_lines", frame_of(units, ["line_id"]), "Units under the lines",
            "Line sheets", single_symbol_qml(line_symbol("110,110,110,255", 0.4), geometry_type=1),
            visible=False, tip='[% "unit" %] ([% "map" %])',
        ),
    ]  # fmt: skip
    if samples is not None:
        layers.append(
            package_outputs.Layer(
                "soil_samples", samples, "Soil samples drawn (largest ratio to its fence)",
                "Line sheets",
                package_outputs.scale_qml("largest_ratio", c.ratio, samples["largest_ratio"]),
                tip='[% "sample_id" %] ([% "population" %]): [% "largest_ratio" %] x fence',
            )
        )  # fmt: skip
    layers += package_outputs.geology_layers(c.geology)
    if c.boundary:
        layers.append(
            package_outputs.Layer(
                "licence", gpd.GeoDataFrame(geometry=list(c.boundary), crs=crs), "Licence",  # ty: ignore[no-matching-overload]
                package_outputs.OUTLINES,
                single_symbol_qml(polygon_outline("191,13,13,255", 0.5), geometry_type=2),
            )
        )  # fmt: skip
    return layers


def _sample_points(c: _Context, sheets):
    import geopandas as gpd

    frames = []
    for sheet in sheets:
        soils = sheet.soils
        if not len(soils):
            continue
        soils = soils[soils.element.isin(sheet.elements)]
        ratio = soils.value_ppm / soils.fence_ppm
        grouped = soils.assign(ratio=ratio).groupby(["population", "sample_id"], sort=True)
        frame = grouped.agg(
            easting=("easting", "first"),
            northing=("northing", "first"),
            chainage_m=("chainage_m", "first"),
            offset_m=("offset_m", "first"),
            largest_ratio=("ratio", "max"),
        ).reset_index()
        frames.append(frame.assign(line_id=sheet.line.line_id))
    if not frames:
        return None
    table = pd.concat(frames, ignore_index=True)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        table, geometry=gpd.points_from_xy(table.easting, table.northing), crs=f"EPSG:{c.epsg}"
    )


def _tables(c: _Context, sheets) -> list[package_outputs.Table]:
    lines, scales, soils, units, structures, bodies, holes = [], [], [], [], [], [], []
    for sheet in sheets:
        d = c.drawings[sheet.line.line_id]
        line_id = sheet.line.line_id
        lines.append(
            {
                "line_id": line_id,
                "area": sheet.area,
                "run_id": sheet.line.run_id,
                "chainage_from_m": float(d.along[0]),
                "chainage_to_m": float(d.along[1]),
                "elevation_from_m": d.window[0],
                "elevation_to_m": d.window[1],
                "window_basis": d.depth_basis,
                "panels": "; ".join(_flat(panel.title) for panel in d.panels),
                "elements": ", ".join(sheet.elements),
            }
        )
        for panel in d.panels:
            record = panel.scale.as_dict()
            scales.append(
                {
                    "line_id": line_id,
                    "panel": panel.key,
                    **{key: record[key] for key in ("quantity", "unit", "palette_name",
                                                    "normalization", "minimum", "maximum",
                                                    "limits_basis")},
                }
            )  # fmt: skip
        if len(sheet.soils):
            soils.append(sheet.soils.assign(line_id=line_id))
        for title, intervals in sheet.geology:
            units.append(intervals.assign(line_id=line_id, map=title))
        if len(sheet.structures):
            structures.append(sheet.structures.assign(line_id=line_id))
        bodies += [
            {"line_id": line_id, **{k: v for k, v in body.items() if k != "footprint"}}
            for body in d.bodies
        ]
        if len(sheet.holes):
            first = sheet.holes.sort_values("depth_m").drop_duplicates("hole_id")
            holes.append(first[["hole_id", "chainage_m", "offset_m"]].assign(line_id=line_id))
    return [
        package_outputs.Table("lines", pd.DataFrame(lines)),
        package_outputs.Table("colour_scales", pd.DataFrame(scales)),
        package_outputs.Table("soil_results", _joined(soils)),
        package_outputs.Table("units", _joined(units)),
        package_outputs.Table("structures", _joined(structures)),
        package_outputs.Table("bodies", pd.DataFrame(bodies)),
        package_outputs.Table("holes", _joined(holes)),
    ]


def _body_key(sheet: LineSheet, number: int, body: dict[str, Any]) -> str:
    """One body in the notes: its number and name (:func:`body_name`), its depths, and its
    leading two deposit models by rank and Bayes factor against barren ground, saying where
    barren ground ranks first."""

    models = [
        f"{body[f'{prefix}_rank']}. {_short(str(body[f'{prefix}_label']))} BF "
        f"{factor_text(float(body[f'{prefix}_bayes_factor']))}"
        for prefix in ("leading", "next")
        if body.get(f"{prefix}_label")
    ]
    if body.get("barren_first"):
        models.insert(0, "1. barren ground")
    return (
        f"{number} {body_name(sheet, body)} "
        f"({body['depth_from_m']:.0f}-{body['depth_to_m']:.0f} m): {', '.join(models)}"
    )


#: The words of a magnetic model's tag (``core.interpretation.target_table``).
MODEL_QUANTITIES = {"SCALAR": "susceptibility", "MVI": "magnetisation (MVI)"}


def _scope_words(scope: str) -> str:
    """An inverted magnetic scope in words: a walked scope (``GROUND_Tsagaan_Del``) is "Tsagaan
    Del ground survey", a flown one (``MAG_B02``) "flown block B02"."""

    stem = scope.removeprefix("block_")
    if stem.startswith("GROUND_"):
        return f"{stem.removeprefix('GROUND_').replace('_', ' ')} ground survey"
    return f"flown block {stem.removeprefix('MAG_').replace('_', ' ')}"


def model_words(label: str, *also: str) -> str:
    """A 3-D magnetic model's label (``<run> <scope> <tag>``, as the workflow names it) in
    words: its scope's and its quantity's, with its run and ``also`` in brackets."""

    parts = label.rsplit(" ", 2)
    if len(parts) != 3:
        return label
    run, scope, tag = parts
    said = "; ".join([f"run {run}", *also])
    return f"{_scope_words(scope)} {MODEL_QUANTITIES.get(tag, tag)} model ({said})"


def body_name(sheet: LineSheet, body: dict[str, Any]) -> str:
    """How the sheets name a body: a magnetic body by its number in its model and the model's
    scope in words ("magnetic body 06 of the Tsagaan Del ground survey"), not by the id its
    inventory gives it, which joins the two in one code; a body of an IP model by its id
    (``IP3D2-08``), the name the drill packages give it. The facts and tables keep the ids."""

    from mining_pipeline.core.interpretation.target_table import block_prefix

    run, ident = _run_of(body), str(body["target"]).rsplit(" ", 1)[-1]
    if body.get("method") != "magnetic":
        return ident
    for model in sheet.magnetic_models:
        parts = model.label.rsplit(" ", 2)
        if len(parts) != 3 or parts[0] != run:
            continue
        prefix = f"{block_prefix(parts[1])}-{parts[2]}-"
        if ident.startswith(prefix):
            return f"magnetic body {ident.removeprefix(prefix)} of the {_scope_words(parts[1])}"
    return ident


def _run_of(body: dict[str, Any]) -> str:
    """The run a body was found in: its target is named "<run> <body id>"."""

    return str(body["target"]).rsplit(" ", 1)[0]


def _use(decision_use) -> str:
    """A run's recorded decision use in words: ``diagnostic_only`` reads "diagnostic only"."""

    return str(decision_use or "not recorded").replace("_", " ")


def _short(label: str) -> str:
    """A deposit model's label without its closing parenthesis, for the notes: "Pyritic
    silicified replacement (distal or epithermal)" is named "Pyritic silicified replacement".
    The facts and tables keep the whole label."""

    return label.split(" (", 1)[0]


def _flat(title: str) -> str:
    """A panel's name, set on two lines beside the panel, on one line."""

    return title.replace("\n", ", ")


def _joined(frames) -> pd.DataFrame:
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
