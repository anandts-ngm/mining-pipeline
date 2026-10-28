"""The mineral-system package: A4 map sheets of a mineral-system mapping, one PNG per sheet and
one PDF of them all.

The sheets draw what ``core.remote_sensing.mineral_systems`` wrote: the deposit-type ranking of
the area's zones, one map per system with its groups anomalous and its candidate areas, the
silica anomalies and their trends beside the mapped structures, the mineral-group maps, a closer
view of every declared detail area and the table of every ranked zone. Maps lie on the hillshade
of the terrain when one is given. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from mining_pipeline.products import map_sheets
from mining_pipeline.products.mineral_systems import GROUP_COLOURS, SUPPORT_COLOURS, SYSTEM_COLOURS

__all__ = ["FOLDER", "write_sheets"]

FOLDER = "package"
UNOBSERVED = "#c9c9c9"
CANDIDATE_COLOUR = "#1f2a5a"
TREND_COLOUR = "#5e1a3a"
DETAIL_COLOUR = "#1d5c3a"
#: Mapped structure layers take these colours and dash patterns in the order they are declared.
STRUCTURE_STYLES = (("#222222", None), ("#1f5aa6", None), ("#6b3fa0", (4, 2)), ("#7a5c00", (2, 2)))
#: Terrain is resampled to this many pixels across a sheet's frame for its hillshade.
_TERRAIN_PIXELS = 1200
_MAP = (0.05, 0.09, 0.52, 0.80)
_ZONE_ROWS = 50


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
    shades: dict[tuple[float, ...], np.ndarray | None] = field(default_factory=dict)

    @property
    def project(self) -> str:
        return self.summary["project"]

    @property
    def cell_ha(self) -> float:
        return self.summary["grid"]["resolution_m"] ** 2 / 10000.0


def write_sheets(
    summary: dict[str, Any],
    output: Path,
    *,
    area,
    terrain: Path | None = None,
    structures: Sequence[tuple[str, Sequence]] = (),
    details: Sequence[tuple[str, Any]] = (),
) -> dict[str, Any]:
    """Draw the sheets of the mapping in ``output`` into ``output/package``.

    ``area`` is the mapped area in the run's CRS; ``structures`` are the mapped line layers
    (description, geometries) and ``details`` the named areas to draw closer (name, geometry),
    both in the run's CRS. Returns the PDF's name and the PNG of every page.
    """

    import geopandas as gpd
    import pyogrio
    import rasterio
    from matplotlib.backends.backend_pdf import PdfPages
    from rasterio.features import geometry_mask

    output = Path(output)
    folder = output / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    package = output / summary["package"]
    names = {str(name) for name, _ in pyogrio.list_layers(package)}
    layers = {name: gpd.read_file(package, layer=name) for name in names if name != "layer_styles"}
    rasters = {(r["kind"], r["name"]): r | {"path": output / r["path"]} for r in summary["rasters"]}
    first = output / summary["rasters"][0]["path"]
    with rasterio.open(first) as dataset:
        inside = geometry_mask(
            [g for g in area.geometry if g is not None],
            out_shape=(dataset.height, dataset.width),
            transform=dataset.transform,
            invert=True,
        )
    west, south, east, north = area.total_bounds
    context = _Context(
        summary=summary,
        epsg=int(summary["epsg"]),
        boundary=[g for g in area.geometry if g is not None],
        frame=_padded((west, east, south, north), 0.03),
        terrain=terrain,
        structures=structures,
        details=details,
        layers=layers,
        rasters=rasters,
        inside=inside,
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
    )
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", summary["project"]).strip("_") or "Area"
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
    ]
    if "assemblage_ranking" in layers:
        makers.append(("Ranking", lambda: _ranking_sheet(context)))
    makers += [
        (f"System_{name}", lambda name=name: _system_sheet(context, name))
        for name in summary["systems"]
        if ("system", name) in rasters
    ]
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
            f"Detail_{_safe(name)}",
            lambda name=name, geometry=geometry: _detail_sheet(context, name, geometry),
        )
        for name, geometry in details
    ]
    zones = layers.get("assemblage_ranking")
    if zones is not None and len(zones):
        for start in range(0, len(zones), _ZONE_ROWS):
            rows = zones.iloc[start : start + _ZONE_ROWS]
            page = start // _ZONE_ROWS + 1
            makers.append(
                (
                    f"Zones_{page}" if len(zones) > _ZONE_ROWS else "Zones",
                    lambda rows=rows, page=page: _zone_sheet(context, rows, page),
                )
            )
    pdf_path = folder / f"{stem}_Mineral_Systems.pdf"
    pages = []
    with PdfPages(pdf_path, metadata={"Title": f"{context.project}: mineral systems"}) as pdf:
        for index, (name, make) in enumerate(makers, start=1):
            destination = folder / f"{stem}_{index:02d}_{name}.png"
            figure = make()
            _footer(figure, context, destination.name)
            destination.unlink(missing_ok=True)
            figure.savefig(destination, dpi=map_sheets.SHEET_DPI, facecolor="white")
            pdf.savefig(figure)
            pages.append(destination.name)
    return {"folder": FOLDER, "pdf": pdf_path.name, "pages": pages}


# ---- sheets --------------------------------------------------------------------------------------
def _summary_sheet(c: _Context):
    s = c.summary
    figure = _figure()
    _titles(figure, c, "Mineral systems from VNIR, SWIR and TIR satellite data")
    scenes = Counter((item["sensor"], item["scene"]) for item in s["indicators"])
    method = [
        f"Each satellite indicator is resampled to a {s['grid']['resolution_m']:g} m grid over the "
        f"area and is anomalous in the top {100 - s['percentile']:g} % of its own values inside "
        "the area. A mineral group is anomalous where any of its indicators is; indicators of one "
        "group from different sensors or dates are alternatives, not extra votes.",
        "A system's map counts its anomalous groups in every cell. A candidate area is a connected "
        "patch where the count reaches the system's minimum, at least "
        f"{_hectares(s.get('minimum_polygon_area_m2'))}.",
        "Each ranked zone carries the system whose declared assemblage best overlaps the groups "
        "the zone shows: the groups both hold over the groups either holds, so 1.00 is the "
        "system's assemblage exactly and a zone showing groups a system does not predict scores "
        "that system lower.",
        "Anomalies are relative to the area: the maps show where in the area each assemblage is "
        "best expressed. Thermal pixels of 70-100 m resolve silicified zones and vein swarms "
        "rather than single veins.",
    ]
    sources = [
        f"{sensor}, {scene}: {count} indicator{'s' if count > 1 else ''}"
        for (sensor, scene), count in sorted(scenes.items())
    ]
    figure.text(0.04, 0.86, "Method", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, method, x=0.04, y=0.83, width=92, bottom=0.50, size=7.4)
    figure.text(0.04, 0.50, "Sources", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, sources, x=0.04, y=0.47, width=92, bottom=0.07, size=7.2)
    zones = c.layers.get("assemblage_ranking")
    most = Counter(zones["most_like"]) if zones is not None else Counter()
    rows = [("System", "Groups (min)", "Candidates", "Candidate ha", "Zones")]
    for name, item in s["systems"].items():
        candidates = c.layers.get(f"{name}_candidates")
        hectares = float(candidates["area_ha"].sum()) if candidates is not None else 0.0
        rows.append(
            (
                _short(item["label"], 30),
                f"{len(item['groups'])} ({item['minimum_groups']})",
                str(item["candidates"]),
                f"{hectares:,.1f}",
                str(most.get(name, "")) if name in SYSTEM_COLOURS else "",
            )
        )
    figure.text(0.5, 0.86, "Systems", fontsize=10, fontweight="bold", va="top")
    _rows(figure, rows, x=0.5, y=0.83, widths=(0.2, 0.08, 0.07, 0.08, 0.05), size=7.2)
    groups = [
        f"{_group(name)}: observed over {100 * item['observed_fraction']:.1f} % of the area, "
        f"{item['anomalous_cells'] * c.cell_ha:,.1f} ha anomalous"
        for name, item in s["groups"].items()
    ]
    figure.text(0.5, 0.62, "Mineral groups", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, groups, x=0.5, y=0.59, width=86, bottom=0.07, size=7.0)
    return figure


def _ranking_sheet(c: _Context):
    from matplotlib.patches import Patch

    zones = c.layers["assemblage_ranking"]
    figure = _figure()
    _titles(figure, c, "Deposit-type ranking: which assemblage each zone is most like")
    axes = _map(figure, c, _MAP, c.frame)
    counts = Counter(zones["most_like"])
    for name, (_label, colour) in SYSTEM_COLOURS.items():
        for geometry in zones.loc[zones["most_like"] == name, "geometry"]:
            _fill(axes, geometry, _rgb(colour), alpha=0.8, edge=_rgb(colour), zorder=2)
    _trend_axes(axes, c)
    _structures(axes, c)
    largest = zones.sort_values("area_ha", ascending=False).head(15)
    _labels(axes, largest, "zone_id")
    map_sheets.north_arrow(figure, x=0.6, y=0.12, height=0.06)
    handles = [
        Patch(facecolor=_rgb(colour), edgecolor=_rgb(colour), label=f"{label} ({counts[name]})")
        for name, (label, colour) in SYSTEM_COLOURS.items()
        if counts.get(name)
    ]
    handles += _context_handles(c, trends=True)
    figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(0.63, 0.89), fontsize=7,
        frameon=False, title="Zone most like (zones)", title_fontsize=7.5, alignment="left",
    )  # fmt: skip
    notes = [
        "A zone is a connected patch where any deposit system reaches its minimum groups. Its "
        "colour is the system whose declared assemblage best overlaps the groups it shows "
        "(groups both hold over groups either holds). The fifteen largest zones are labelled.",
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
    figure = _figure()
    _titles(figure, c, f"{item['label']}: groups of its assemblage anomalous")
    axes = _map(figure, c, _MAP, c.frame)
    # Cells short of the system's minimum are drawn faint, so the candidate areas carry the sheet.
    colours = {
        k: (_support(k), 0.9 if k >= item["minimum_groups"] else 0.3)
        for k in range(1, declared + 1)
    }
    colours[255] = (UNOBSERVED, 0.6)
    _raster(axes, c, record["path"], colours)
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
            label=f"candidate area (at least {item['minimum_groups']} groups)",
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
    figure = _figure()
    _titles(figure, c, "Quartz veins and silicification: thermal silica anomalies and their trends")
    axes = _map(figure, c, _MAP, c.frame)
    _raster(
        axes, c, c.rasters[("group", "silica")]["path"],
        {1: (GROUP_COLOURS[1][1], 0.85), 255: (UNOBSERVED, 0.6)},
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

    figure = _figure()
    _titles(figure, c, "Mineral groups: where each is anomalous")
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
        axes = _map(figure, c, rect, c.frame, labels=False, shade=False)
        _raster(
            axes, c, c.rasters[("group", name)]["path"],
            {0: (GROUP_COLOURS[0][1], 1.0), 1: (GROUP_COLOURS[1][1], 1.0), 255: (UNOBSERVED, 1.0)},
        )  # fmt: skip
        item = c.summary["groups"][name]
        axes.set_title(
            f"{_group(name)}\nobserved {100 * item['observed_fraction']:.0f} %, "
            f"{item['anomalous_cells'] * c.cell_ha:,.0f} ha anomalous",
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
    frame = _padded(
        (middle_x - span / 2, middle_x + span / 2, middle_y - span / 2, middle_y + span / 2), 0.2
    )
    figure = _figure()
    _titles(figure, c, f"{name}: surface assemblages")
    axes = _map(figure, c, _MAP, frame)
    zones = c.layers.get("assemblage_ranking")
    near = zones[zones.intersects(_box(frame))] if zones is not None else None
    if near is not None:
        for row in near.to_dict("records"):
            colour = _rgb(SYSTEM_COLOURS[row["most_like"]][1])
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
        Patch(facecolor=_rgb(colour), label=f"most like {label}")
        for key, (label, colour) in SYSTEM_COLOURS.items()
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
    if not notes:
        notes.append(f"{name} holds none of the area's ranked zones or candidate areas.")
    map_sheets.wrapped(figure, notes, x=0.63, y=0.55, width=72, bottom=0.07, size=6.8)
    return figure


def _zone_sheet(c: _Context, rows, page: int):
    figure = _figure()
    _titles(figure, c, "Ranked zones" + (f" ({page})" if page > 1 else ""))
    table = [("Zone", "Most like", "Share", "Runner-up", "Share", "Area ha", "Centre E, N", "All")]
    for row in rows.to_dict("records"):
        centre = row["geometry"].representative_point()
        table.append(
            (
                row["zone_id"],
                SYSTEM_COLOURS.get(row["most_like"], (row["most_like"], ""))[0],
                f"{row['most_like_share']:.2f}",
                SYSTEM_COLOURS.get(row["runner_up"], (row["runner_up"] or "", ""))[0],
                f"{row['runner_up_share']:.2f}" if row["runner_up"] else "",
                f"{row['area_ha']:.1f}",
                f"{centre.x:.0f}, {centre.y:.0f}",
                row["ranking"],
            )
        )
    _rows(
        figure, table, x=0.04, y=0.88, widths=(0.07, 0.09, 0.04, 0.09, 0.04, 0.05, 0.11, 0.5),
        size=6.4,
    )  # fmt: skip
    return figure


# ---- drawing -------------------------------------------------------------------------------------
def _figure():
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=map_sheets.SHEET_SIZE_IN, dpi=map_sheets.SHEET_DPI, facecolor="white")
    FigureCanvasAgg(figure)
    return figure


def _titles(figure, c: _Context, title: str) -> None:
    figure.text(0.04, 0.955, c.project, fontsize=14, fontweight="bold", va="top")
    figure.text(0.04, 0.915, title, fontsize=11.5, va="top", color="#222222")


def _footer(figure, c: _Context, name: str) -> None:
    figure.text(
        0.04, 0.025, f"Mineral systems | EPSG:{c.epsg} | generated {c.created} | {name}",
        fontsize=7, color="#333333",
    )  # fmt: skip


def _map(figure, c: _Context, rect, frame, *, labels: bool = True, shade: bool = True):
    axes = figure.add_axes(rect)
    axes.set_facecolor("white")
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    relief = _shade(c, frame) if shade else None
    if relief is not None:
        axes.imshow(
            relief, cmap="gray", vmin=0.0, vmax=1.0, extent=frame, origin="upper",
            interpolation="bilinear", alpha=0.55, zorder=0,
        )  # fmt: skip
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


def _shade(c: _Context, frame) -> np.ndarray | None:
    if c.terrain is None:
        return None
    key = tuple(round(v, 1) for v in frame)
    if key not in c.shades:
        bounds = SimpleNamespace(xmin=frame[0], ymin=frame[2], xmax=frame[1], ymax=frame[3])
        stack, cell = map_sheets.raster_to_frame(
            c.terrain, bounds, c.epsg, bands=[1], pixels=_TERRAIN_PIXELS
        )
        elevation = stack[0]
        c.shades[key] = (
            map_sheets.hillshade(elevation, cell) if np.isfinite(elevation).any() else None
        )
    return c.shades[key]


def _raster(axes, c: _Context, path, colours: dict[int, tuple[str, float]]) -> None:
    """A class raster on the map: each listed class in its colour, every other cell and every
    cell outside the area left clear."""

    import rasterio
    from matplotlib.colors import to_rgba

    with rasterio.open(path) as dataset:
        values = dataset.read(1)
        bounds = dataset.bounds
    image = np.zeros((*values.shape, 4))
    for code, (colour, alpha) in colours.items():
        image[(values == code) & c.inside] = to_rgba(colour, alpha)
    axes.imshow(
        image, extent=(bounds.left, bounds.right, bounds.bottom, bounds.top), origin="upper",
        interpolation="nearest", zorder=1,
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
        Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, lw=1.0, dashes=(5, 3), label="Area")
    ]
    if trends and "silica_trend_axes" in c.layers:
        handles.append(Line2D([], [], color=TREND_COLOUR, lw=1.4, label="silica trend axis"))
    handles += [
        Line2D([], [], color=colour, lw=0.8, dashes=dashes or (None, None), label=_short(label, 60))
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


def _rows(figure, rows, *, x: float, y: float, widths, size: float) -> None:
    """A table set as text: the first row is the header, every column cut to its width."""

    line = size * 1.45 / (map_sheets.SHEET_SIZE_IN[1] * 72)
    for index, row in enumerate(rows):
        left = x
        for value, width in zip(row, widths, strict=True):
            chars = max(3, int(width * map_sheets.SHEET_SIZE_IN[0] * 72 / (size * 0.55)))
            figure.text(
                left, y, _short(str(value), chars), fontsize=size, va="top",
                fontweight="bold" if index == 0 else "normal",
            )  # fmt: skip
            left += width
        y -= line * (1.4 if index == 0 else 1.0)


# ---- values --------------------------------------------------------------------------------------
def _padded(frame, share: float) -> tuple[float, float, float, float]:
    west, east, south, north = (float(v) for v in frame)
    pad = max(east - west, north - south) * share
    return (west - pad, east + pad, south - pad, north + pad)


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


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(1, limit - 3)].rstrip() + "..."


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_") or "area"


def _hectares(square_metres) -> str:
    return f"{float(square_metres) / 10000.0:g} ha" if square_metres else "one cell"
