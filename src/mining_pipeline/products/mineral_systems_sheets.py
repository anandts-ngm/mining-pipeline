"""The mineral-system package: A4 map sheets of a mineral-system mapping, one PNG per sheet and
one PDF of them all, with the package's standard outputs beside them.

The sheets draw what ``core.remote_sensing.mineral_systems`` wrote into a mapping's run, read
from the run by ``interpretation.mineral-systems-package``: the deposit-type ranking of the
area's zones, one map per system with its groups anomalous and its candidate areas, the silica
anomalies and their trends beside the mapped structures, the mineral-group maps, a closer view
of every declared detail area and the table of every ranked zone, closing with its Table 1
(``products.table1``) and the Methods and Sources sheets every package ends with. Maps lie on
the hillshade of the terrain when one is given. Beside the sheets lie the GeoPackage, class
rasters, tables and QGIS project of ``products.mineral_systems``, the sources list and the
index. Nothing here computes a scientific quantity, and nothing is written into the mapping's
run.
"""

from __future__ import annotations

import textwrap
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.remote_sensing.mineral_systems import TIE
from mining_pipeline.products import (
    color_ramps,
    map_sheets,
    mineral_systems,
    package_outputs,
    sheet_package,
    sheet_tables,
    table1,
)
from mining_pipeline.products.mineral_systems import (
    CANDIDATE_COLOUR,
    DETAIL_COLOUR,
    GROUP_CLASSES,
    GROUP_COLOURS,
    STRUCTURE_STYLES,
    SUPPORT_COLOURS,
    SYSTEM_COLOURS,
    TREND_COLOUR,
    UNOBSERVED,
    ZONE_COLOURS,
    ZONE_OPACITY,
    class_rgba,
    system_classes,
    zone_counts,
)
from mining_pipeline.strict_json import write_json

__all__ = ["FOLDER", "write_package"]

FOLDER = "package"
_MAP = (0.05, 0.09, 0.52, 0.80)
#: The ranked zones' table: its type, its columns' widths as shares of the sheet's width, its
#: heading, and the height a sheet gives it, as a share of the sheet's: what 50 rows of one line
#: take under a heading of one.
_ZONE_SIZE = 6.4
_ZONE_WIDTHS = (0.07, 0.11, 0.04, 0.09, 0.10, 0.04, 0.05, 0.11, 0.37)
_ZONE_HEADER = ("Zone", "Most like", "Share", "p (adjusted)", "Runner-up", "Share", "Area ha",
                "Centre E, N", "All")  # fmt: skip
_ZONE_ROOM = sheet_tables.table_line(_ZONE_SIZE) * (1 + sheet_tables.HEADING_GAP + 50)
#: Characters a line of a map's key holds. A mapped line layer's name is wrapped at it, not
#: cut: a contractor's interpretation names its source and that it is a draft not checked in
#: the field, and a key cut to 'contractor's 1:25 000 han...' lost that caveat.
KEY_WIDTH = 56


@dataclass
class _Context:
    summary: dict[str, Any]
    epsg: int
    boundary: list
    frame: tuple[float, float, float, float]
    terrain: Path | None
    structures: Sequence[tuple[str, Sequence]]
    details: Sequence[tuple[str, Any]]
    layers: dict[str, Any]
    rasters: dict[tuple[str, str], dict[str, Any]]
    inside: np.ndarray
    created: str
    #: The satellite background under the maps (``satellite_background.Background``), if any.
    background: Any = None
    shade: sheet_package.FrameShade = field(init=False)

    def __post_init__(self) -> None:
        self.shade = sheet_package.FrameShade(self.terrain, self.epsg, self.background)

    @property
    def project(self) -> str:
        return self.summary["project"]

    @property
    def licence_frame(self) -> tuple[float, float, float, float]:
        """The licence sheets' map frame: the area's, widened to the shape of their map."""

        return sheet_package.to_panel(self.frame, _MAP)

    @property
    def cell_ha(self) -> float:
        return self.summary["grid"]["resolution_m"] ** 2 / 10000.0


def write_package(
    mapping: mineral_systems.MappingRun,
    output: Path,
    *,
    terrain: Path | None = None,
    structures: Sequence[tuple[str, Sequence]] = (),
    details: Sequence[tuple[str, Any]] = (),
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    satellite_run: Path | None = None,
    geology_run: Path | None = None,
    background=None,
) -> dict[str, Any]:
    """Draw the sheets of ``mapping`` (``mineral_systems.read_run``) into ``output/package``
    with the package's standard outputs; the mapping's run is only read.

    ``structures`` are the mapped line layers (description, geometries) and ``details`` the
    named areas to draw closer (name, geometry), both in the run's CRS. ``provenance`` is the
    package's lineage, its run records and source files (``package_layers.package_lineage``).
    ``satellite_run`` and ``geology_run`` are the scientific folders the mapping read; their
    layers join the project as its evidence. ``background``, a
    ``satellite_background.Background``, lies faded under the maps and at the bottom of the QGIS
    project. Returns the package's facts, also written beside it.
    """

    summary, area = mapping.summary, mapping.area
    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    context = _context(mapping, terrain, structures, details, background)
    stem = sheet_package.safe_name(summary["project"], "Area")
    package_stem = f"{stem}_Mineral_Systems"
    lineage_runs, lineage_files = provenance
    sources_name = f"{package_stem}_Sources.csv"
    rows = table1.mineral_systems(context, files=lineage_files, sources_name=sources_name)
    sheets = [sheet_package.Sheet(name, make) for name, make in _makers(context)]
    sheets += package_outputs.provenance_sheets(
        context.project, statements=[s for s in _methods(summary) if s], runs=lineage_runs,
        files=lineage_files, epsg=context.epsg, terrain=terrain, sources_name=sources_name,
        background=background,
    )  # fmt: skip
    pdf_path = folder / f"{package_stem}.pdf"
    title = f"{context.project}: mineral systems"
    pages = sheet_package.write_sheets(
        sheets,
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=title,
        footer=lambda file: (
            f"Mineral systems | EPSG:{context.epsg} | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {context.created} | {file}"
        ),
    )
    rasters = mineral_systems.write_rasters(
        mapping.folder, summary["rasters"], folder / "rasters", context.inside
    )
    evidence, evidence_groups = mineral_systems.evidence_rasters(
        folder, satellite_run=satellite_run, geology_run=geology_run
    )
    vectors = mineral_systems.layers(
        summary, context.layers, area=area, structures=structures, details=details
    )
    west, south, east, north = (float(value) for value in area.total_bounds)
    table1.write(folder, package_stem, rows)
    written = package_outputs.write_outputs(
        folder, package_stem, title=title, epsg=context.epsg, layers=vectors,
        tables=mineral_systems.tables(summary, context.layers, details=details),
        files=lineage_files,
        rasters=[*mineral_systems.project_rasters(summary, rasters), *evidence],
        groups=[*mineral_systems.project_groups(summary, vectors), *evidence_groups],
        extent=(west, south, east, north), background=background,
    )  # fmt: skip
    project = written["project"]
    facts = {
        "folder": FOLDER,
        "pdf": pdf_path.name,
        "pdf_pages": len(pages),
        "pages": [page["file"] for page in pages],
        "project": project.name,
        "runs": [run.run_id for run in lineage_runs],
        "systems": {
            name: {"label": item["label"], "candidates": item["candidates"]}
            for name, item in summary["systems"].items()
        },
        "rasters": [record["file"] for record in rasters],
        "evidence_layers": len(evidence),
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": context.created,
    }
    if background is not None:
        facts["background"] = background.record()
    write_json(folder / f"{package_stem}_Facts.json", facts)
    package_outputs.write_index(
        folder, package_stem, project=context.project, package="mineral systems"
    )
    return facts


def _context(mapping, terrain, structures, details, background) -> _Context:
    import pyogrio
    import rasterio
    from rasterio.features import geometry_mask

    from mining_pipeline.core.spatial.vector_io import read_layer_as_written

    summary, run, area = mapping.summary, mapping.folder, mapping.area
    package = run / summary["package"]
    names = {str(name) for name, _ in pyogrio.list_layers(package)}
    layers = {
        name: read_layer_as_written(package, name) for name in names if name != "layer_styles"
    }
    rasters = {(r["kind"], r["name"]): r | {"path": run / r["path"]} for r in summary["rasters"]}
    first = run / summary["rasters"][0]["path"]
    with rasterio.open(first) as dataset:
        inside = geometry_mask(
            [g for g in area.geometry if g is not None],
            out_shape=(dataset.height, dataset.width),
            transform=dataset.transform,
            invert=True,
        )
    west, south, east, north = area.total_bounds
    return _Context(
        summary=summary,
        epsg=int(summary["epsg"]),
        boundary=[g for g in area.geometry if g is not None],
        frame=sheet_package.padded((west, east, south, north), 0.03),
        terrain=terrain,
        structures=structures,
        details=details,
        layers=layers,
        rasters=rasters,
        inside=inside,
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
        background=background,
    )


def _makers(context: _Context) -> list[tuple[str, Callable[[], Any]]]:
    summary, layers, rasters = context.summary, context.layers, context.rasters
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
    ]
    if "assemblage_ranking" in layers:
        makers.append(("Ranking", lambda: _ranking_sheet(context)))
    mapped = [name for name in summary["systems"] if ("system", name) in rasters]
    makers += [
        (f"System_{name}", lambda name=name: _system_sheet(context, name))
        for name in mapped
        if summary["systems"][name]["candidates"]
    ]
    # A map with no candidate area and a detail area holding nothing the package maps were each
    # a page of outlines alone (Nergui Undur, 4 December 2026); one page says why instead.
    barren = [name for name in mapped if not summary["systems"][name]["candidates"]]
    empty = [name for name, geometry in context.details if not _holds(context, geometry)]
    if barren or empty:
        makers.append(("Not_mapped", lambda: _not_mapped_sheet(context, barren, empty)))
    if ("group", "silica") in rasters:
        makers.append(("Silica", lambda: _silica_sheet(context)))
    groups = [name for kind, name in rasters if kind == "group"]
    for start in range(0, len(groups), 10):
        part = groups[start : start + 10]
        makers.append(
            (
                f"Groups_{start // 10 + 1}" if len(groups) > 10 else "Groups",
                lambda part=part: _groups_sheet(context, part),
            )
        )
    makers += [
        (
            f"Detail_{sheet_package.safe_name(name, 'area')}",
            lambda name=name, geometry=geometry: _detail_sheet(context, name, geometry),
        )
        for name, geometry in context.details
        if name not in empty
    ]
    zones = layers.get("assemblage_ranking")
    if zones is not None and len(zones):
        pages = sheet_tables.table_pages(
            [_ZONE_HEADER, *_zone_rows(zones)], widths=_ZONE_WIDTHS, size=_ZONE_SIZE,
            room=_ZONE_ROOM,
        )  # fmt: skip
        makers += [
            (
                f"Zones_{page}" if len(pages) > 1 else "Zones",
                lambda rows=rows, page=page: _zone_sheet(context, rows, page),
            )
            for page, rows in enumerate(pages, start=1)
        ]
    return makers


def _methods(summary: dict[str, Any]) -> list[str]:
    """What the mapping and its package do, for the Methods sheet."""

    library = summary["library"]
    sensors = sorted({item["sensor"] for item in summary["indicators"]})
    trend = summary["silica_trend"]
    return [
        f"Mineral-system library {library['version']}: each system is the set of mineral groups "
        "its declared surface assemblage holds, and each group the satellite indicators that "
        "map it.",
        f"{len(summary['indicators'])} indicators ({', '.join(sensors)}) are averaged onto one "
        f"{summary['grid']['resolution_m']:g} m grid over the area. An indicator is anomalous "
        f"where its value lies in the top {100 - summary['percentile']:g} % of its own values "
        f"inside the area and above its floor: its featureless value, or the area's median "
        "where it has none or is read from top-of-atmosphere reflectance, plus "
        f"{_multiple(summary)} times the noise of one grid cell's value (the spread of the "
        "differences between neighbouring support pixels, over the square root of the support "
        "pixels a cell averages). An indicator read on several dates is anomalous where at "
        "least half of the dates observing a cell, and at least two where two or more observe "
        "it, call it so. At each cell a mineral group takes the answer of its most specific "
        "indicator that observes the cell and detects anything in the area; an indicator that "
        "calls no cell anomalous does not overrule the next. Where the provider records each "
        "band's uncertainty (EMIT), a band depth's floor stands on the larger of that "
        "uncertainty, carried through the depth, and the image's noise.",
        str((summary.get("crosstalk") or {}).get("basis") or ""),
        "A system's map counts the anomalous groups of its assemblage in each cell, each "
        "absorption feature and each acquisition once: groups seen only through one shared "
        "feature, or read only from one satellite overpass, count as one. A candidate area is a "
        "connected patch where the count reaches the system's minimum, of at least "
        f"{_hectares(summary.get('minimum_polygon_area_m2'))} and "
        f"{_pixels(summary)} of its coarsest sensor's own pixels; a group belongs to it where it "
        "is anomalous in at least a tenth of the patch's cells.",
        "Each ranked zone, a connected part of the deposit systems' candidate areas, carries the "
        "system with a candidate area in it whose assemblage best overlaps the groups it shows: "
        "the groups both hold over the groups either holds (Jaccard similarity), each feature "
        "and acquisition counted once. Systems sharing the best share are reported as a tie.",
        _null_statement(summary),
        NOT_SCORED,
        str((summary.get("dry_vegetation") or {}).get("unscreened") or ""),
        "An elongate silica anomaly is a connected silica anomaly at least "
        f"{trend['minimum_length_m']:g} m long and {trend['minimum_elongation']:g} times longer "
        "than wide; its axis is the long direction of its cells. "
        f"{(summary.get('silica_trend_null') or {}).get('reading', '')} Each mapped structure "
        "layer is measured for the share of its length within one cell of a silica anomaly.",
        "A system's map colours each count of its groups anomalous on one ordinal ramp, counts "
        "short of the system's minimum faint and cells no indicator observes grey; a group's map "
        "shows its anomalous, observed and unobserved cells. The GeoPackage holds every outline, "
        "zone and trend drawn, the rasters each system's and group's classes, and the QGIS "
        "project draws them in the sheets' colours.",
    ]


# ---- sheets --------------------------------------------------------------------------------------
def _summary_sheet(c: _Context):
    s = c.summary
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "Mineral systems from VNIR, SWIR and TIR satellite data")
    scenes = Counter((item["sensor"], item["scene"]) for item in s["indicators"])
    method = [
        f"Each satellite indicator is resampled to a {s['grid']['resolution_m']:g} m grid over the "
        f"area and is anomalous in the top {100 - s['percentile']:g} % of its own values inside "
        f"the area where it also exceeds its featureless value, or the area's median, by "
        f"{_multiple(s)} times the noise of a cell's value; read on several dates, where at "
        "least half of them and at least two call it so. At each cell a mineral group takes "
        "the answer of its most specific indicator that observes the cell and detects anything. "
        "ASTER indices that measure SWIR band 5 are read only from crosstalk-corrected SWIR.",
        "A system's map counts its anomalous groups in every cell, each absorption feature and "
        "each satellite overpass once. A candidate area is a connected patch where the count "
        f"reaches the system's minimum, at least {_hectares(s.get('minimum_polygon_area_m2'))} "
        f"and {_pixels(s)} of its coarsest sensor's own pixels.",
        "Each ranked zone carries the system with a candidate area in it whose declared "
        "assemblage best overlaps the groups the zone shows: the groups both hold over the "
        "groups either holds, so 1.00 is the system's assemblage exactly and a zone showing "
        "groups a system does not predict scores that system lower. Systems sharing the best "
        "share are a tie.",
        _null_statement(s),
        NOT_SCORED,
        "Anomalies are relative to the area: the maps show where in the area each assemblage is "
        "best expressed. Thermal pixels of 70-100 m resolve silicified zones and vein swarms "
        "rather than single veins.",
    ]
    sources = [
        f"{sensor}, {scene}: {count} indicator{'s' if count > 1 else ''}"
        for (sensor, scene), count in sorted(scenes.items())
    ]
    figure.text(0.04, 0.86, "Method", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(
        figure, [m for m in method if m], x=0.04, y=0.83, width=92, bottom=0.50, size=7.0
    )
    figure.text(0.04, 0.50, "Sources", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, sources, x=0.04, y=0.47, width=92, bottom=0.07, size=7.2)
    most = zone_counts(c.layers.get("assemblage_ranking"))
    rows = [("System", "Groups (min)", "Candidates", "Candidate ha", "Zones", "x chance",
             "p (adjusted)")]  # fmt: skip
    for name, item in s["systems"].items():
        candidates = c.layers.get(f"{name}_candidates")
        hectares = float(candidates["area_ha"].sum()) if candidates is not None else 0.0
        rows.append(
            (
                item["label"],
                f"{len(item['groups'])} ({item['minimum_groups']})",
                str(item["candidates"]),
                f"{hectares:,.1f}",
                str(most.get(name, "")) if name in SYSTEM_COLOURS else "",
                _over_chance(item.get("coverage")),
                _p_value(item.get("coverage")),
            )
        )
    figure.text(0.5, 0.86, "Systems", fontsize=10, fontweight="bold", va="top")
    bottom = sheet_tables.table(
        figure, rows, x=0.5, y=0.83, widths=(0.13, 0.06, 0.055, 0.06, 0.035, 0.045, 0.08),
        size=7.2,
    )  # fmt: skip
    groups = [
        f"{_group(name)}: observed over {100 * item['observed_fraction']:.1f} % of the area, "
        f"{anomalous_words(item['anomalous_cells'], c.cell_ha)}"
        for name, item in s["groups"].items()
    ]
    top = min(0.62, bottom - 0.03)
    figure.text(0.5, top, "Mineral groups", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, groups, x=0.5, y=top - 0.03, width=86, bottom=0.07, size=7.0)
    return figure


def _ranking_sheet(c: _Context):
    from matplotlib.patches import Patch

    zones = c.layers["assemblage_ranking"]
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.project, "Deposit-type ranking: which assemblage each zone is most like"
    )
    axes = _map(figure, c, _MAP, c.licence_frame)
    counts = Counter(zones["most_like"])
    for name, (_label, colour) in ZONE_COLOURS.items():
        for geometry in zones.loc[zones["most_like"] == name, "geometry"]:
            _fill(axes, geometry, _rgb(colour), alpha=ZONE_OPACITY, edge=_rgb(colour), zorder=2)
    _trend_axes(axes, c)
    _structures(axes, c)
    largest = zones.sort_values("area_ha", ascending=False).head(15)
    _labels(axes, largest, "zone_id")
    map_sheets.north_arrow(figure, x=0.6, y=0.12, height=0.06)
    handles = [
        Patch(facecolor=_rgb(colour), edgecolor=_rgb(colour), label=f"{label} ({counts[name]})")
        for name, (label, colour) in ZONE_COLOURS.items()
        if counts.get(name)
    ]
    handles += _context_handles(c, trends=True)
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.63, 0.89), fontsize=7,
        frameon=False, title="Zone most like (zones)", title_fontsize=7.5, alignment="left",
    )  # fmt: skip
    notes = [
        "A zone is a connected part of the deposit systems' candidate areas. Its colour is the "
        "system with a candidate area in it whose declared assemblage best overlaps the groups "
        "it shows (groups both hold over groups either holds); grey where systems tie for it. "
        "The fifteen largest zones are labelled.",
        *(
            f"{row['zone_id']} ({row['area_ha']:.1f} ha): {row['ranking']}."
            for row in largest.to_dict("records")
        ),
    ]
    map_sheets.wrapped(figure, notes, x=0.63, y=0.55, width=72, bottom=0.07, size=6.8)
    return figure


def _system_sheet(c: _Context, name: str):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    item = c.summary["systems"][name]
    record = c.rasters[("system", name)]
    declared = record["groups"]
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, f"{item['label']}: groups of its assemblage anomalous")
    axes = _map(figure, c, _MAP, c.licence_frame)
    _raster(axes, c, record["path"], system_classes(declared, item["minimum_groups"]))
    candidates = c.layers.get(f"{name}_candidates")
    if candidates is not None and len(candidates):
        for geometry in candidates.geometry:
            _fill(axes, geometry, None, alpha=1.0, edge=CANDIDATE_COLOUR, zorder=3, width=0.8)
        _labels(axes, candidates.head(10), "candidate_id")
    _structures(axes, c)
    map_sheets.north_arrow(figure, x=0.6, y=0.12, height=0.06)
    handles: list[Any] = [
        Patch(
            facecolor=_support(k),
            alpha=0.9 if k >= item["minimum_groups"] else 0.3,
            label=f"{k} of {declared} groups anomalous",
        )
        for k in range(1, declared + 1)
    ]
    handles.append(Patch(facecolor=UNOBSERVED, label="no indicator observes any group"))
    handles.append(
        Line2D(
            [], [], color=CANDIDATE_COLOUR, lw=1.0,
            label=f"candidate area (at least {item['minimum_groups']} group"
            f"{'' if item['minimum_groups'] == 1 else 's'})",
        )
    )  # fmt: skip
    handles += _context_handles(c)
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.63, 0.89), fontsize=7,
        frameon=False,
    )  # fmt: skip
    hectares = "; ".join(
        f"{k} group{'s' if int(k) > 1 else ''} {float(v):,.1f} ha"
        for k, v in item["area_ha_by_groups_anomalous"].items()
    )
    notes = [
        item["basis"],
        f"Assemblage: {', '.join(_group(g) for g in item['groups'])}. A candidate area holds at "
        f"least {item['minimum_groups']} of them; {item['candidates']} candidate areas.",
        f"Area by groups anomalous: {hectares}." if hectares else "",
    ]
    if item["groups_not_observed"]:
        notes.append(
            "Groups no indicator observes over the area: "
            f"{', '.join(_group(g) for g in item['groups_not_observed'])}."
        )
    notes += [
        f"{row['candidate_id']} ({row['area_ha']:.1f} ha): {_group(row['groups_anomalous'])}."
        for row in (candidates.head(10).to_dict("records") if candidates is not None else [])
    ]
    map_sheets.wrapped(
        figure, [n for n in notes if n], x=0.63, y=0.55, width=72, bottom=0.07, size=6.8
    )
    return figure


def _silica_sheet(c: _Context):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    s = c.summary
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure,
        c.project,
        "Quartz veins and silicification: thermal silica anomalies and their trends",
    )
    axes = _map(figure, c, _MAP, c.licence_frame)
    _raster(
        axes, c, c.rasters[("group", "silica")]["path"],
        {1: (GROUP_COLOURS[1][1], 0.85, ""), 255: (UNOBSERVED, 0.6, "")},
    )  # fmt: skip
    trends = c.layers.get("silica_trends")
    if trends is not None:
        for geometry in trends.geometry:
            _fill(axes, geometry, None, alpha=1.0, edge=TREND_COLOUR, zorder=3, width=0.8)
    _trend_axes(axes, c)
    if trends is not None:
        _labels(axes, trends, "trend_id")
    _structures(axes, c)
    map_sheets.north_arrow(figure, x=0.6, y=0.12, height=0.06)
    handles = [
        Patch(facecolor=GROUP_COLOURS[1][1], label="silica anomalous (TIR)"),
        Patch(facecolor=UNOBSERVED, label="no thermal indicator"),
        Line2D([], [], color=TREND_COLOUR, lw=0.8, label="elongate silica anomaly"),
        *_context_handles(c, trends=True),
    ]
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.63, 0.89), fontsize=7,
        frameon=False,
    )  # fmt: skip
    notes = [
        f"{s['groups']['silica']['label']}. A trend is an anomaly at least "
        "three times longer than wide; its axis is the long direction of its cells.",
        *([s["silica_trend_null"]["reading"]] if s.get("silica_trend_null") else []),
        *(
            f"{item['description']}: {item['features']} features, "
            f"{item['length_m'] / 1000:.1f} km, {100 * (item['share_within_silica'] or 0):.1f} % "
            "of the length within one cell of a silica anomaly."
            for item in s.get("structure_attribution", [])
        ),
        *(
            f"{row['trend_id']}: {row['length_m']:.0f} m long, {row['width_m']:.0f} m wide, "
            f"grid azimuth {row['grid_azimuth_deg']:.0f} deg."
            for row in (trends.to_dict("records") if trends is not None else [])
        ),
    ]
    map_sheets.wrapped(figure, notes, x=0.63, y=0.62, width=72, bottom=0.07, size=6.8)
    return figure


def _groups_sheet(c: _Context, groups: list[str]):
    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "Mineral groups: where each is anomalous")
    # Five panels across fill the sheet's width; each is as tall as the area's frame needs.
    width = 0.178
    aspect = (c.frame[3] - c.frame[2]) / (c.frame[1] - c.frame[0])
    height = min(0.34, width * aspect * map_sheets.SHEET_SIZE_IN[0] / map_sheets.SHEET_SIZE_IN[1])
    for index, name in enumerate(groups):
        row, column = divmod(index, 5)
        rect = (
            0.04 + column * (width + 0.012),
            0.82 - height - row * (height + 0.08),
            width,
            height,
        )
        axes = _map(
            figure, c, rect, sheet_package.to_panel(c.frame, rect), labels=False, shade=False
        )
        _raster(axes, c, c.rasters[("group", name)]["path"], GROUP_CLASSES)
        item = c.summary["groups"][name]
        axes.set_title(
            f"{_group(name)}\nobserved {100 * item['observed_fraction']:.0f} %, "
            f"{anomalous_words(item['anomalous_cells'], c.cell_ha)}",
            fontsize=7, loc="left",
        )  # fmt: skip
    figure.legend(
        handles=[
            Patch(facecolor=GROUP_COLOURS[1][1], label="anomalous"),
            Patch(facecolor=GROUP_COLOURS[0][1], label="observed, not anomalous"),
            Patch(facecolor=UNOBSERVED, label="no indicator"),
        ],
        loc="upper right", bbox_to_anchor=(0.96, 0.955), ncols=3, fontsize=7, frameon=False,
    )  # fmt: skip
    return figure


def _detail_sheet(c: _Context, name: str, geometry):
    from matplotlib.patches import Patch

    west, south, east, north = geometry.bounds
    span = max(east - west, north - south, 1500.0)
    middle_x, middle_y = (west + east) / 2, (south + north) / 2
    frame = sheet_package.to_panel(
        sheet_package.padded(
            (middle_x - span / 2, middle_x + span / 2, middle_y - span / 2, middle_y + span / 2),
            0.2,
        ),
        _MAP,
    )
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, f"{name}: surface assemblages")
    axes = _map(figure, c, _MAP, frame)
    zones = c.layers.get("assemblage_ranking")
    near = zones[zones.intersects(_box(frame))] if zones is not None else None
    if near is not None:
        for row in near.to_dict("records"):
            colour = _rgb(ZONE_COLOURS[row["most_like"]][1])
            _fill(axes, row["geometry"], colour, alpha=0.75, edge=colour, zorder=2)
    trends = c.layers.get("silica_trends")
    if trends is not None:
        for g in trends.geometry:
            _fill(axes, g, None, alpha=1.0, edge=TREND_COLOUR, zorder=3, width=0.9)
    _trend_axes(axes, c)
    _structures(axes, c)
    map_sheets.draw_outline(axes, geometry, colour=DETAIL_COLOUR, width=1.6)
    if near is not None:
        _labels(axes, near, "zone_id", size=6.5)
    map_sheets.north_arrow(figure, x=0.6, y=0.12, height=0.06)
    shown = Counter(near["most_like"]) if near is not None else Counter()
    handles = [
        Patch(facecolor=_rgb(colour), label=f"most like {label}" if key != TIE else label)
        for key, (label, colour) in ZONE_COLOURS.items()
        if shown.get(key)
    ]
    handles += [Patch(facecolor="none", edgecolor=DETAIL_COLOUR, lw=1.4, label=name)]
    handles += _context_handles(c, trends=True)
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.63, 0.89), fontsize=7,
        frameon=False,
    )  # fmt: skip
    inside = zones[zones.intersects(geometry)] if zones is not None else None
    # Counts first and the zones last: the zone list is the part the zone table repeats, so it is
    # the part to lose when the column runs out.
    notes = []
    if inside is not None and len(inside):
        notes.append(f"Ranked zones within {name}: {len(inside)}.")
    for system in c.summary["systems"]:
        candidates = c.layers.get(f"{system}_candidates")
        if candidates is None:
            continue
        touching = candidates[candidates.intersects(geometry)]
        if len(touching):
            notes.append(
                f"{c.summary['systems'][system]['label']}: {len(touching)} candidate area"
                f"{'s' if len(touching) > 1 else ''} ({', '.join(touching['candidate_id'][:8])})."
            )
    if trends is not None:
        crossing = trends[trends.intersects(geometry)]
        if len(crossing):
            notes.append(
                "Silica trends: "
                + "; ".join(
                    f"{row['trend_id']} {row['length_m']:.0f} m at {row['grid_azimuth_deg']:.0f} deg"
                    for row in crossing.to_dict("records")
                )
                + "."
            )
    if inside is not None and len(inside):
        notes += [
            f"{row['zone_id']} ({row['area_ha']:.1f} ha): {row['ranking']}."
            for row in inside.sort_values("most_like_share", ascending=False)
            .head(12)
            .to_dict("records")
        ]
    map_sheets.wrapped(figure, notes, x=0.63, y=0.55, width=72, bottom=0.07, size=6.8)
    return figure


def _holds(c: _Context, geometry) -> bool:
    """Whether a detail area holds any of what its closer map would note: a ranked zone, a
    system's candidate area or a silica trend."""

    names = ["assemblage_ranking", "silica_trends"]
    names += [f"{system}_candidates" for system in c.summary["systems"]]
    return any(
        layer is not None and bool(layer.intersects(geometry).any())
        for layer in (c.layers.get(name) for name in names)
    )


def _not_mapped_sheet(c: _Context, systems: Sequence[str], areas: Sequence[str]):
    """The systems with no candidate area and the detail areas holding nothing the package
    maps, each with why, in place of their pages of outlines."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "Systems without a candidate area, areas without a zone")
    sections = []
    if systems:
        sections.append(
            (
                "Systems without a candidate area",
                [
                    "These systems have no candidate area, so they have no map page here; each "
                    "one's map of its groups anomalous is in the package's rasters and its QGIS "
                    "project.",
                    *(
                        f"{c.summary['systems'][name]['label']}: "
                        f"{_no_candidate(c.summary['systems'][name], c.summary)}."
                        for name in systems
                    ),
                ],
            )
        )
    if areas:
        one = len(areas) == 1
        sections.append(
            (
                "Detail areas without a zone",
                [
                    f"{', '.join(areas)} hold{'s' if one else ''} none of the area's ranked "
                    "zones, candidate areas or silica trends, so "
                    f"{'it has' if one else 'they have'} no closer map; the licence maps show "
                    "the ground around "
                    f"{'it' if one else 'them'}."
                ],
            )
        )
    size, width, top = 7.2, 150, 0.86
    # A line's height as ``map_sheets.wrapped`` sets the notes, with half a line after each note.
    step = size * 1.45 / (figure.get_figheight() * 72)
    for index, (heading, notes) in enumerate(sections):
        height = sum(len(map_sheets.wrap_note(note, width)) + 0.5 for note in notes) * step
        # The areas follow the systems, on the page's last quarter at the latest.
        last = index == len(sections) - 1
        bottom = 0.07 if last else max(0.30, top - 0.035 - height)
        figure.text(0.04, top, heading, fontsize=10, fontweight="bold", va="top")
        map_sheets.wrapped(figure, notes, x=0.04, y=top - 0.035, width=width, bottom=bottom,
                           size=size)  # fmt: skip
        top = bottom - 0.04
    return figure


def _no_candidate(item: dict[str, Any], summary: dict[str, Any]) -> str:
    """Why a system has no candidate area, from the area its map gives each count of its groups
    anomalous: no cell reaches its minimum count, or the cells that do lie in patches smaller
    than a candidate area's least area."""

    least, declared = int(item["minimum_groups"]), len(item["groups"])
    by_count = {int(k): float(v) for k, v in item["area_ha_by_groups_anomalous"].items()}
    reaching = sum(area for count, area in by_count.items() if count >= least)
    if reaching > 0:
        where = (
            "its one group is"
            if declared == 1
            else f"all {declared} of its groups are"
            if least >= declared
            else f"at least {least} of its {declared} groups are"
        )
        why = (
            f"the cells where {where} anomalous cover {reaching:,.2f} ha in all, in connected "
            f"patches each smaller than the {_hectares(summary.get('minimum_polygon_area_m2'))} "
            f"or the {_pixels(summary)} of its sensors' own pixels a candidate area needs"
        )
    elif by_count:
        most = max(by_count)
        why = (
            f"no cell shows {least} of its {declared} groups anomalous together; the most any "
            f"cell shows is {most}, over {by_count[most]:,.2f} ha"
        )
    else:
        why = f"none of its {declared} groups is anomalous anywhere in the area"
    if item["groups_not_observed"]:
        why += (
            "; no indicator observes "
            f"{', '.join(_group(g) for g in item['groups_not_observed'])} over the area"
        )
    return why


def _system_names(names) -> str:
    """Systems named in a zone's column (``, ``-joined), each by its short label, a tie joined
    by ``=``."""

    if not isinstance(names, str) or not names:
        return ""
    return " = ".join(SYSTEM_COLOURS.get(name, (name, ""))[0] for name in names.split(", "))


def _zone_rows(zones) -> list[tuple[str, ...]]:
    rows = []
    for row in zones.to_dict("records"):
        centre = row["geometry"].representative_point()
        rows.append(
            (
                row["zone_id"],
                _system_names(row["most_like_systems"]),
                f"{row['most_like_share']:.2f}",
                _p_value(row),
                _system_names(row["runner_up"]),
                f"{row['runner_up_share']:.2f}" if row["runner_up"] else "",
                f"{row['area_ha']:.1f}",
                f"{centre.x:.0f}, {centre.y:.0f}",
                row["ranking"],
            )
        )
    return rows


def _zone_sheet(c: _Context, rows, page: int):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "Ranked zones" + (f" ({page})" if page > 1 else ""))
    sheet_tables.table(figure, [_ZONE_HEADER, *rows], x=0.04, y=0.88, widths=_ZONE_WIDTHS,
                       size=_ZONE_SIZE)  # fmt: skip
    return figure


def _multiple(summary: dict[str, Any]) -> str:
    return f"{float(summary.get('noise_multiple') or 0):g}"


#: What the mapping is for, said on its sheets: the owner's decision of 9 December 2026 keeps
#: the satellite out of both integrators (``evidence_contract.SATELLITE_SET_ASIDE``).
NOT_SCORED = (
    "The mapping is descriptive: neither the deposit maps nor the deposit hypotheses score it, "
    "and it never says that a deposit exists."
)


def _pixels(summary: dict[str, Any]) -> str:
    return f"{float(summary.get('minimum_native_pixels') or 0):g}"


def _over_chance(record: dict[str, Any] | None) -> str:
    """A system's coverage over the null's median."""

    ratio = (record or {}).get("coverage_over_chance")
    return "" if ratio is None else f"{ratio:.2f}"


def _number(value) -> float | None:
    return None if value is None or value != value else float(value)


def _p_value(record: dict[str, Any] | None) -> str:
    """A p-value with its Benjamini-Hochberg adjusted value in brackets; empty where untested."""

    p = _number((record or {}).get("p_value"))
    if p is None:
        return ""
    adjusted = _number((record or {}).get("p_value_adjusted"))
    return f"{p:.3g}" + ("" if adjusted is None else f" ({adjusted:.3g})")


def _null_statement(summary: dict[str, Any]) -> str:
    """What the chance test says, for the Methods and summary sheets."""

    null = summary.get("null") or {}
    if not null:
        return ""
    share = null.get("null_best_share_p95")
    expected = null.get("zones_expected_above_null_p95")
    if share is None:
        return (
            f"Against chance: {null['draws']} surrogate sets (seed {null['seed']}) replace every "
            "indicator's rank-normalised values, continued over unseen ground, by a surrogate "
            "that keeps their spectrum and their cross-spectrum with every other indicator's, "
            "and moves where they lie; each date keeps its count of anomalies in its own "
            "footprint, but the anomaly maps' own overlaps are not kept, and a p-value is "
            "relative to this surrogate model; the mapping is repeated on each. A system's coverage is given as a "
            "multiple of the surrogates' median, with its p-value. No surrogate set draws a zone"
            + (
                f", so the area's {null['zones']} zones have no chance zones to be placed among: "
                f"a zone at all is rarer than chance (p < {1 / (null['draws'] + 1):.2g})"
                if null["zones"]
                else ", nor does the area"
            )
            + ". The tables give each p-value and, in brackets, its value adjusted for the "
            "systems tested together (Benjamini-Hochberg)."
        )
    return (
        f"Against chance: {null['draws']} surrogate sets (seed {null['seed']}) replace every "
        "indicator's rank-normalised values, continued over unseen ground, by a surrogate that "
        "keeps their spectrum and their cross-spectrum with every other indicator's, and moves "
        "where they lie; each date keeps its count of anomalies in its own footprint, but the "
        "anomaly maps' own overlaps are not kept, and a p-value is relative to this surrogate "
        "model; the mapping is repeated on each. A system's coverage is given as a multiple "
        "of the surrogates' median, with its p-value; each zone's best share is placed among the "
        "best shares of the zones chance draws (95th percentile "
        f"{'-' if share is None else f'{share:.2f}'}). "
        f"{null['zones_above_null_p95']} of {null['zones']} zones exceed it"
        + ("" if expected is None else f", where chance alone would put {expected:g} there")
        + f"; chance draws {null['null_zones_median']:g} zones in the median set. The tables "
        "give each p-value and, in brackets, its value adjusted for the systems or zones tested "
        "together (Benjamini-Hochberg)."
    )


# ---- drawing -------------------------------------------------------------------------------------
def _map(figure, c: _Context, rect, frame, *, labels: bool = True, shade: bool = True):
    axes = figure.add_axes(rect)
    axes.set_facecolor("white")
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.draw_relief(axes, c.shade(frame) if shade else None, frame, alpha=0.55,
                           credit=labels)  # fmt: skip
    if labels:
        map_sheets.graticule(axes, frame, c.epsg)
        map_sheets.scale_bar(axes, frame)
    else:
        axes.set_xticks([])
        axes.set_yticks([])
    for geometry in c.boundary:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.BOUNDARY_COLOUR, width=1.0,
            dashes=(5, 3),
        )  # fmt: skip
    return axes


def _raster(axes, c: _Context, path, classes: dict[int, tuple[str, float, str]]) -> None:
    """A class raster on the map: each listed class in its colour (:func:`class_rgba`), every
    other cell and every cell outside the area left clear."""

    import rasterio

    with rasterio.open(path) as dataset:
        values = dataset.read(1)
        bounds = dataset.bounds
    map_sheets.draw_cells(
        axes, class_rgba(values, classes, c.inside),
        (bounds.left, bounds.right, bounds.bottom, bounds.top), zorder=1,
    )  # fmt: skip


def _fill(axes, geometry, colour, *, alpha: float, edge, zorder: int, width: float = 0.4):
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.plotting import patch_from_polygon

    if not isinstance(geometry, Polygon | MultiPolygon) or geometry.is_empty:
        return
    axes.add_patch(
        patch_from_polygon(
            geometry,
            facecolor=(*colour, alpha) if colour is not None else "none",
            edgecolor=edge,
            linewidth=width,
            zorder=zorder,
        )
    )


def _trend_axes(axes, c: _Context) -> None:
    lines = c.layers.get("silica_trend_axes")
    if lines is None:
        return
    for geometry in lines.geometry:
        map_sheets.draw_outline(axes, geometry, colour=TREND_COLOUR, width=1.4)


def _structures(axes, c: _Context) -> None:
    for (_label, geometries), (colour, dashes) in zip(c.structures, STRUCTURE_STYLES, strict=False):
        for geometry in geometries:
            map_sheets.draw_outline(axes, geometry, colour=colour, width=0.6, dashes=dashes)


def _context_handles(c: _Context, *, trends: bool = False) -> list:
    from matplotlib.lines import Line2D

    handles = [
        Line2D(
            [],
            [],
            color=map_sheets.BOUNDARY_COLOUR,
            lw=1.0,
            dashes=(5, 3),
            label="Licence boundary",
        )
    ]
    if trends and "silica_trend_axes" in c.layers:
        handles.append(Line2D([], [], color=TREND_COLOUR, lw=1.4, label="silica trend axis"))
    handles += [
        Line2D(
            [],
            [],
            color=colour,
            lw=0.8,
            dashes=dashes or (None, None),
            label=textwrap.fill(label, KEY_WIDTH),
        )
        for (label, _), (colour, dashes) in zip(c.structures, STRUCTURE_STYLES, strict=False)
    ]
    return handles


def _labels(axes, frame, column: str, *, size: float = 5.8) -> None:
    import matplotlib.patheffects as effects

    x0, x1 = axes.get_xlim()
    y0, y1 = axes.get_ylim()
    for row in frame.to_dict("records"):
        point = row["geometry"].representative_point()
        if not (x0 <= point.x <= x1 and y0 <= point.y <= y1):
            continue
        axes.text(
            point.x, point.y, row[column], fontsize=size, ha="center", va="center", zorder=6,
            path_effects=[effects.withStroke(linewidth=1.8, foreground="white")],
        )  # fmt: skip


# ---- values --------------------------------------------------------------------------------------
def _box(frame):
    from shapely.geometry import box

    return box(frame[0], frame[2], frame[1], frame[3])


def _rgb(text: str) -> tuple[float, float, float]:
    red, green, blue = (int(v) / 255.0 for v in text.split(","))
    return (red, green, blue)


def _support(k: int) -> str:
    return SUPPORT_COLOURS[min(k, len(SUPPORT_COLOURS) - 1)]


def _group(name: str) -> str:
    return name.replace("_", "-")


def _hectares(square_metres) -> str:
    return f"{float(square_metres) / 10000.0:g} ha" if square_metres else "one cell"


def anomalous_words(cells: int, cell_ha: float) -> str:
    """How much of a group's map is anomalous: "none" where no cell is, so that neither no cell
    nor a few cells under half a hectare are written "0 ha"."""

    return f"{map_sheets.hectares(cells * cell_ha)} anomalous" if cells else "none anomalous"
