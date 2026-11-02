"""The drillhole package: A4 sheets of a finished drillhole database, one PNG per sheet and one PDF
of them all.

The sheets draw what a sealed ``drilling.database`` run wrote, with the shared colour standard as
it is now: a summary of every hole, a plan of the collars and traces on the terrain, a strip log
of every hole logged, sampled or read down its length, the core pXRF instruments and the
conversions that put them on one scale, and, where the run read rock classes from core
chemistry, how those compare with the logged holes. Nothing here computes a scientific
quantity: a depth below the collar is the down-hole depth times the sine of the hole's dip, and
the counts describe what is drawn.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.products import color_ramps, map_sheets, sheet_package

__all__ = [
    "FOLDER",
    "AreaOutline",
    "DatabaseRun",
    "PackageSpec",
    "level_colours",
    "lithology_column",
    "lithology_names",
    "read_run",
    "write_package",
]

FOLDER = "package"
TABLES = (
    "Collars",
    "Geology_Intervals",
    "Log_Features",
    "Log_Structures",
    "Log_Assemblages",
    "Geotechnical_Intervals",
    "Sampling_Intervals",
    "pXRF_Composites",
    "pXRF_Instrument_Relation",
    "pXRF_Rock_Classes",
    "pXRF_Rock_Class_Test",
    "pXRF_Rock_Class_Untrained_Codes",
)
TRACE_COLOUR = "#222222"
#: Rock classes are drawn in strong colours and logged lithologies in tab20's light ones, so a
#: class read from chemistry never takes the colour of a logged rock beside it.
CLASS_COLOURS = ("#525252", "#e31a1c", "#1f78b4", "#33a02c", "#6a3d9a", "#ff7f00")


AreaOutline = sheet_package.AreaOutline


class PackageSpec(sheet_package.PresentationSpec):
    """The native specification of ``drilling.database-package``. Every setting is presentation.

    ``elements`` are the strip logs' element columns, drawn from the run's reference-scale
    composites. ``areas`` are outlines drawn on the plan and ``boundary`` the licence;
    ``plan_margin_m`` is the ground drawn around the holes.
    """


@dataclass(frozen=True)
class DatabaseRun:
    """The summary and tables of one ``drilling.database`` run's scientific folder."""

    folder: Path
    run_id: str
    summary: dict[str, Any]
    tables: dict[str, pd.DataFrame]

    def table(self, name: str) -> pd.DataFrame:
        return self.tables.get(name, pd.DataFrame())

    @property
    def reference(self) -> str | None:
        return (self.summary.get("core_pxrf") or {}).get("reference")

    @property
    def holes(self) -> list[dict[str, Any]]:
        return list(self.summary.get("holes") or [])

    @property
    def rock_classes(self) -> dict[str, Any] | None:
        return self.summary.get("rock_classes")


def read_run(folder: Path) -> DatabaseRun:
    """The run in ``folder``: its ``Drillhole_Database.json`` and the tables under ``csv``.

    An ``Operation_Facts.json`` beside them must name ``drilling.database``.
    """

    folder, run_id = sheet_package.run_folder(
        folder, "drilling.database", "Drillhole_Database.json"
    )
    summary = folder / "Drillhole_Database.json"
    tables = {}
    for name in TABLES:
        path = folder / "csv" / f"{name}.csv"
        if path.is_file():
            try:
                tables[name] = pd.read_csv(path, low_memory=False)
            except pd.errors.EmptyDataError:
                tables[name] = pd.DataFrame()
    if tables.get("Collars", pd.DataFrame()).empty:
        raise ValueError(f"{folder} holds no collars")
    return DatabaseRun(folder, run_id, json.loads(summary.read_text(encoding="utf-8")), tables)


@dataclass
class _Context:
    run: DatabaseRun
    spec: PackageSpec
    boundary: list
    areas: list[tuple[str, Any]]
    terrain: Path | None
    created: str
    collars: dict[str, dict[str, Any]]
    composites: pd.DataFrame
    element_ranges: dict[str, tuple[float, float]]
    class_colours: dict[str, str]

    @property
    def classes(self) -> list[str]:
        return list(self.class_colours)

    @property
    def log_top(self) -> int:
        """The highest level of the declared intensity scale, so one level takes one colour on
        every sheet; the highest level logged where the run states no scale."""

        declared = ((self.run.summary.get("log_features") or {}).get("levels")) or {}
        if declared:
            return max(int(level) for level in declared)
        features = self.run.table("Log_Features")
        return int(features.intensity.max()) if len(features) else 3


def write_package(
    run_folder: Path,
    output: Path,
    spec: PackageSpec,
    *,
    boundary=None,
    areas: Sequence[tuple[str, Any]] = (),
    terrain: Path | None = None,
) -> dict[str, Any]:
    """Draw the run in ``run_folder`` into ``output/package``.

    ``boundary`` is the licence as a GeoDataFrame and ``areas`` the named outlines (name,
    geometry), both in ``spec.epsg``. Returns the package's facts, also written beside it.
    """

    run = read_run(Path(run_folder))
    composites = run.table("pXRF_Composites")
    series = f"{run.reference} scale" if run.reference else None
    if len(composites) and series is not None:
        composites = composites[composites.series == series]
    classes = list((run.rock_classes or {}).get("classes") or {})
    context = _Context(
        run=run,
        spec=spec,
        boundary=[] if boundary is None else [g for g in boundary.geometry if g is not None],
        areas=list(areas),
        terrain=terrain,
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
        collars={
            str(row["hole_id"]): {str(k): v for k, v in row.items()}
            for row in run.table("Collars").to_dict("records")
        },
        composites=composites,
        element_ranges=_element_ranges(composites, spec.elements),
        class_colours={
            name: CLASS_COLOURS[index % len(CLASS_COLOURS)] for index, name in enumerate(classes)
        },
    )
    strips = [hole for hole in context.collars if _has_strip(context, hole)]
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
        ("Plan", lambda: _plan_sheet(context)),
    ]
    makers += [
        (
            f"Log_{sheet_package.safe_name(hole, 'Package')}",
            lambda hole=hole: _strip_sheet(context, hole),
        )
        for hole in strips
    ]
    logged = [
        hole
        for hole in context.collars
        if len(_rows(run.table("Log_Features"), hole))
        or len(_rows(run.table("Log_Structures"), hole))
    ]
    makers += [
        (
            f"Logged_{sheet_package.safe_name(hole, 'Package')}",
            lambda hole=hole: _logged_sheet(context, hole),
        )
        for hole in logged
    ]
    makers.append(("Core_pXRF", lambda: _pxrf_sheet(context)))
    if run.rock_classes:
        makers.append(("Rock_Classes", lambda: _rock_class_sheet(context)))

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = sheet_package.safe_name(spec.project, "Package")
    pdf_path = folder / f"{stem}_Drillhole_Package.pdf"
    pages = sheet_package.write_sheets(
        [sheet_package.Sheet(name, make) for name, make in makers],
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=f"{spec.project}: drill holes",
        footer=lambda file: (
            f"Run {run.run_id} | EPSG:{spec.epsg} | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {context.created} | {file}"
        ),
    )
    facts = {
        "run_id": run.run_id,
        "run_folder": str(run.folder),
        "pdf": pdf_path.name,
        "pdf_pages": len(pages),
        "pages": pages,
        "holes": list(context.collars),
        "strip_logs": strips,
        "logged_feature_sheets": logged,
        "elements": list(spec.elements),
        "reference_scale": run.reference,
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": context.created,
    }
    atomic_bytes(
        (folder / f"{stem}_Drillhole_Package_Facts.json"),
        (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"),
    )
    return facts


def _metres(value) -> str:
    number = finite_float(value)
    return "" if not math.isfinite(number) else f"{number:g}"


def _element_ranges(composites: pd.DataFrame, elements) -> dict[str, tuple[float, float]]:
    """Each element's stretch over every hole, so one element reads alike on every strip log."""

    ranges = {}
    for element in elements:
        rows = composites[composites.element == element] if len(composites) else composites
        if rows.empty:
            continue
        detected = rows[rows.censored.to_numpy(float) < 1.0].value_ppm.to_numpy(float)
        detected = detected[np.isfinite(detected) & (detected > 0)]
        if not len(detected):
            continue
        low = max(float(np.percentile(detected, 1)), float(detected.min()))
        high = float(np.percentile(detected, 99.5))
        ranges[element] = (low, high if high > low * 1.5 else low * 10.0)
    return ranges


def _rows(table: pd.DataFrame, hole: str) -> pd.DataFrame:
    if table.empty or "hole_id" not in table:
        return table.iloc[0:0]
    return table[table.hole_id.astype(str) == hole]


def _has_strip(c: _Context, hole: str) -> bool:
    return bool(_strip_columns(c, hole))


def _strip_columns(c: _Context, hole: str) -> list[tuple[str, float]]:
    """The columns of a hole's strip log, each with its width: only what the hole has."""

    composites = _rows(c.composites, hole)
    geotech = _rows(c.run.table("Geotechnical_Intervals"), hole)
    columns: list[tuple[str, float]] = []
    if len(_rows(c.run.table("Geology_Intervals"), hole)):
        columns.append(("lithology", 1.7))
    if len(_rows(c.run.table("pXRF_Rock_Classes"), hole)):
        columns.append(("rock_class", 0.55))
    columns += [
        (f"element:{element}", 0.6)
        for element in c.spec.elements
        if element in c.element_ranges and (composites.element == element).any()
    ]
    if len(_rows(c.run.table("Sampling_Intervals"), hole)):
        columns.append(("samples", 0.3))
    if len(geotech) and {"recovery_pct", "rqd_pct"} <= set(geotech.columns):
        columns.append(("geotech", 0.65))
    return columns


def _hole_summary(c: _Context, hole: str) -> dict[str, Any]:
    return next((item for item in c.run.holes if str(item.get("hole_id")) == hole), {})


# ---- summary ---------------------------------------------------------------------------------
def _summary_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Drill holes: the record of every hole")
    rows: list[tuple[str, ...]] = [
        (
            "Hole",
            "Easting",
            "Northing",
            "Elev. (m)",
            "Az / dip",
            "Length (m)",
            "Sheet depth (m)",
            "Geology log",
            "Samples",
            "Core pXRF (m read)",
            "Rock class (composites)",
        )
    ]
    classified = c.run.table("pXRF_Rock_Classes")
    for hole, collar in c.collars.items():
        record = _hole_summary(c, hole)
        log = (record.get("geology_log") or {}).get("file", "")
        pxrf = "; ".join(
            f"{name} {_metres(value.get('metres_read'))}"
            for name, value in (record.get("pxrf") or {}).items()
        )
        counts = _rows(classified, hole).rock_class.value_counts() if len(classified) else None
        rock = (
            ", ".join(f"{name} {int(counts.get(name, 0))}" for name in c.classes)
            if counts is not None and len(counts)
            else ""
        )
        rows.append(
            (
                hole,
                f"{finite_float(collar['easting']):.1f}",
                f"{finite_float(collar['northing']):.1f}",
                f"{finite_float(collar['elevation_m']):.1f}",
                f"{finite_float(collar['azimuth_deg']):g} / {finite_float(collar['dip_deg']):g}",
                _metres(collar["length_m"]),
                _metres(record.get("drilled_depth_in_collar_sheet_m")),
                log,
                str(record.get("sampling_intervals") or ""),
                pxrf,
                rock,
            )
        )
    widths = (0.06, 0.06, 0.07, 0.05, 0.055, 0.055, 0.06, 0.19, 0.04, 0.2, 0.09)
    bottom = map_sheets.table(figure, rows, x=0.03, y=0.86, widths=widths, size=6.6)
    notes = [
        f"Collars from the collar sheet, traces straight from the collar in its azimuth and dip "
        f"(no downhole survey). Core pXRF on the {c.run.reference} scale where the run converted "
        "another instrument's readings to it."
    ]
    notes += [
        f"{hole} geology log: {source['basis']}"
        for hole, source in (
            (str(item.get("hole_id")), item.get("geology_log") or {}) for item in c.run.holes
        )
        if source.get("basis")
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.8)
    return figure


# ---- plan ------------------------------------------------------------------------------------
def _plan_sheet(c: _Context):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    from mining_pipeline.core.drilling.hole_database import trace_points

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Drill holes: collars and traces")
    collars = pd.DataFrame(list(c.collars.values()))
    xs = np.r_[collars.easting.to_numpy(float), collars.toe_easting.to_numpy(float)]
    ys = np.r_[collars.northing.to_numpy(float), collars.toe_northing.to_numpy(float)]
    rect = (0.06, 0.08, 0.66, 0.79)
    aspect = (rect[2] * map_sheets.SHEET_SIZE_IN[0]) / (rect[3] * map_sheets.SHEET_SIZE_IN[1])
    margin = c.spec.plan_margin_m
    frame = sheet_package.to_aspect(
        (xs.min() - margin, xs.max() + margin, ys.min() - margin, ys.max() + margin), aspect
    )
    relief = (
        map_sheets.frame_hillshade(c.terrain, frame, c.spec.epsg) if c.terrain is not None else None
    )
    axes = map_sheets.base_map(
        figure, rect, frame, epsg=c.spec.epsg, relief=relief, boundary=c.boundary, areas=c.areas
    )
    classified = c.run.table("pXRF_Rock_Classes")
    span = max(frame[1] - frame[0], frame[3] - frame[2])
    for hole, collar in c.collars.items():
        start = (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"]))
        azimuth, dip = float(collar["azimuth_deg"]), float(collar["dip_deg"])
        for row in _rows(classified, hole).to_dict("records"):
            ends = trace_points(
                start, azimuth, dip, [row["from_m"], min(row["to_m"], collar["length_m"])]
            )
            axes.plot(ends[:, 0], ends[:, 1], color=c.class_colours[row["rock_class"]], lw=4.0,
                      solid_capstyle="butt", zorder=5)  # fmt: skip
        axes.plot(
            [start[0], float(collar["toe_easting"])],
            [start[1], float(collar["toe_northing"])],
            color=TRACE_COLOUR, lw=1.0, zorder=6,
        )  # fmt: skip
        drilled = math.isfinite(finite_float(collar.get("drilled_depth_m")))
        axes.plot(
            start[0], start[1], "o", ms=5, mec=TRACE_COLOUR, mew=1.0,
            mfc=TRACE_COLOUR if drilled else "white", zorder=9,
        )  # fmt: skip
    _collar_labels(axes, c.collars, span)
    handles: list[Any] = [
        Line2D([], [], marker="o", ls="", mfc=TRACE_COLOUR, mec=TRACE_COLOUR, label="collar, depth in the collar sheet"),
        Line2D([], [], marker="o", ls="", mfc="white", mec=TRACE_COLOUR, label="collar, depth from the shift reports"),
        Line2D([], [], color=TRACE_COLOUR, lw=1.0, label="trace in plan (straight)"),
    ]  # fmt: skip
    handles += [
        Line2D([], [], color=colour, lw=4.0, label=f"{name} (rock class from core pXRF)")
        for name, colour in c.class_colours.items()
    ]
    if c.areas:
        handles.append(Patch(fc="none", ec=map_sheets.AREA_COLOUR, label="area outline"))
    if c.boundary:
        handles.append(Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, ls="--", label="licence"))
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.75, 0.86), fontsize=7,
                  frameon=False)  # fmt: skip
    map_sheets.north_arrow(figure, x=0.83, y=0.2)
    return figure


def _collar_labels(axes, collars: dict[str, dict[str, Any]], span: float) -> None:
    """Each hole's name beside its collar, on the first side clear of the other collars and of
    the names already placed."""

    points = {hole: (float(r["easting"]), float(r["northing"])) for hole, r in collars.items()}
    placed: list[tuple[float, float]] = []
    step = span * 0.012
    for hole, (x, y) in sorted(points.items(), key=lambda item: (-item[1][1], item[1][0])):
        options = [(1, 1), (1, -1), (-1, 1), (-1, -1), (1, 3), (1, -3), (-1, 3), (-1, -3)]
        others = [p for name, p in points.items() if name != hole]
        chosen = options[0]
        for dx, dy in options:
            centre = (x + dx * span * 0.04, y + dy * step)
            if all(
                abs(centre[0] - p[0]) > span * 0.045 or abs(centre[1] - p[1]) > step * 1.6
                for p in [*others, *placed]
            ):
                chosen = (dx, dy)
                break
        dx, dy = chosen
        placed.append((x + dx * span * 0.04, y + dy * step))
        axes.text(
            x + dx * span * 0.006, y + dy * step, hole, fontsize=7, zorder=8,
            ha="left" if dx > 0 else "right", va="center",
            bbox={"boxstyle": "round,pad=0.15", "fc": "white", "ec": "none", "alpha": 0.75},
        )  # fmt: skip


# ---- strip log -------------------------------------------------------------------------------
def _strip_sheet(c: _Context, hole: str):
    from matplotlib.colors import LogNorm
    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    collar = c.collars[hole]
    record = _hole_summary(c, hole)
    length = float(collar["length_m"])
    dip = float(collar["dip_deg"])
    log = (record.get("geology_log") or {}).get("file", "")
    map_sheets.titles(
        figure,
        c.spec.project,
        f"Drill hole {hole}: {length:g} m at azimuth {float(collar['azimuth_deg']):g}, dip {dip:g}",
    )
    figure.text(
        0.04, 0.875,
        f"Collar {float(collar['easting']):.1f} E, {float(collar['northing']):.1f} N, "
        f"{float(collar['elevation_m']):.1f} m" + (f" | geology log: {log}" if log else ""),
        fontsize=7.5, va="top", color="#333333",
    )  # fmt: skip
    geology = _rows(c.run.table("Geology_Intervals"), hole)
    classified = _rows(c.run.table("pXRF_Rock_Classes"), hole)
    sampling = _rows(c.run.table("Sampling_Intervals"), hole)
    geotech = _rows(c.run.table("Geotechnical_Intervals"), hole)
    composites = _rows(c.composites, hole)
    columns = _strip_columns(c, hole)
    elements = [kind.split(":", 1)[1] for kind, _ in columns if kind.startswith("element:")]
    names = lithology_names(geology)
    entries = len(names) + (len(c.class_colours) if len(classified) else 0)
    bottom = 0.15 + 0.0155 * math.ceil(entries / 4)
    grid = figure.add_gridspec(
        1, len(columns), width_ratios=[w for _, w in columns], left=0.07, right=0.92,
        top=0.79, bottom=bottom, wspace=0.08,
    )  # fmt: skip
    first = None
    legend: list[Any] = []
    for index, (kind, _) in enumerate(columns):
        axes = figure.add_subplot(grid[0, index], sharey=first)
        first = first or axes
        axes.set_ylim(length, 0.0)
        axes.tick_params(labelsize=6, labelleft=index == 0)
        axes.grid(axis="y", alpha=0.3, lw=0.4)
        if kind == "lithology":
            legend += lithology_column(axes, geology, names, length)
        elif kind == "rock_class":
            _rock_class_column(c, axes, classified)
        elif kind.startswith("element:"):
            _element_column(c, axes, composites, kind.split(":", 1)[1], LogNorm)
        elif kind == "samples":
            _sample_column(axes, sampling)
        else:
            _geotech_column(axes, geotech)
    if first is not None:
        first.set_ylabel("down-hole depth (m)", fontsize=7)
        last = figure.axes[-1]
        sine = math.sin(math.radians(dip)) or 1.0
        right = last.secondary_yaxis("right", functions=(lambda d: d * sine, lambda v: v / sine))
        right.set_ylabel("depth below the collar (m)", fontsize=7)
        right.tick_params(labelsize=6)
    legend += [
        Patch(fc=colour, label=name) for name, colour in c.class_colours.items() if len(classified)
    ]
    if legend:
        figure.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.07, bottom - 0.045),
                      ncol=4, fontsize=6, frameon=False)  # fmt: skip
    notes = []
    if elements:
        notes.append(
            f"Elements: {c.run.reference} scale composites, coloured on the "
            f"{color_ramps.PALETTE_NAMES[color_ramps.palette_of('concentration')]} ramp with one "
            "logarithmic stretch per element over every hole; a grey tick is a composite read "
            "below detection, at its limit."
        )
    if len(classified):
        notes.append(
            "Rock class: the class read from core pXRF chemistry for each composite, the bar's "
            "width its probability; a logged hole is classified by what the other logged holes "
            "taught."
        )
    map_sheets.wrapped(figure, notes, x=0.07, y=0.095, width=235, bottom=0.04, size=6.3)
    return figure


#: The groups of logged features, in the order their columns are drawn.
FEATURE_GROUPS = ("state", "alteration", "mineral")


def _logged_sheet(c: _Context, hole: str):
    """A hole's logged lithology beside its alteration types, every intensity its log writes and
    its structure angles.

    Each feature is a column of its intervals coloured by their level on the declared scale, so
    the sheet shows what the geologist wrote and nothing read from chemistry. An alteration type
    is a column filled where the run reads it from those intensities, and hatched where the log
    does not write the minerals it needs.
    """

    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    collar = c.collars[hole]
    length = float(collar["length_m"])
    record = _hole_summary(c, hole)
    log = (record.get("geology_log") or {}).get("file", "")
    map_sheets.titles(
        figure, c.spec.project, f"Drill hole {hole}: logged alteration, minerals and structures"
    )
    figure.text(0.04, 0.875, f"Geology log: {log}", fontsize=7.5, va="top", color="#333333")
    geology = _rows(c.run.table("Geology_Intervals"), hole)
    features = _rows(c.run.table("Log_Features"), hole)
    structures = _rows(c.run.table("Log_Structures"), hole)
    assemblages = _rows(c.run.table("Log_Assemblages"), hole)
    declared = list(((c.run.summary.get("log_features") or {}).get("assemblages")) or [])
    if features.empty:
        declared = []
    order = [
        name
        for group in FEATURE_GROUPS
        for name in dict.fromkeys(features[features.group == group].feature)
    ]
    levels = (
        features[["intensity", "level"]].drop_duplicates().sort_values("intensity")
        if len(features)
        else pd.DataFrame(columns=["intensity", "level"])
    )
    colours = level_colours(c.log_top)
    names = lithology_names(geology)
    panels = ["lithology"]
    widths = [1.7]
    if declared:
        panels.append("assemblages")
        widths.append(0.3 * len(declared))
    if order:
        panels.append("features")
        widths.append(0.42 * len(order))
    if len(structures):
        panels.append("angles")
        widths.append(0.9)
    grid = figure.add_gridspec(
        1, len(widths), width_ratios=widths, left=0.07, right=0.95, top=0.76, bottom=0.2,
        wspace=0.06,
    )  # fmt: skip
    lithology = figure.add_subplot(grid[0, 0])
    lithology.set_ylim(length, 0.0)
    legend = lithology_column(lithology, geology, names, length)
    lithology.set_ylabel("down-hole depth (m)", fontsize=7)
    lithology.tick_params(labelsize=6)
    if declared:
        axes = figure.add_subplot(grid[0, panels.index("assemblages")], sharey=lithology)
        hues = color_ramps.categorical_colours(len(declared))
        for column, (rule, hue) in enumerate(zip(declared, hues, strict=True)):
            rows = assemblages[assemblages.assemblage == rule["name"]]
            if "status" in rows:
                statuses = rows.status
            else:
                # A database run written before assemblages had a status says present or not,
                # and leaves out a hole whose log does not write the minerals that decide it.
                present = rows.get("present", pd.Series(dtype=object)).astype(str).str.casefold()
                statuses = present.map({"true": "present"}).fillna("absent")
                if rows.empty:
                    axes.fill_between([column, column + 1], 0.0, length, facecolor="none",
                                      edgecolor="#bbbbbb", hatch="////", lw=0)  # fmt: skip
            for start, end, status in zip(rows.from_m, rows.to_m, statuses, strict=True):
                if status == "present":
                    axes.fill_between([column, column + 1], start, end, color=hue, lw=0)
                elif status == "not_logged":
                    axes.fill_between([column, column + 1], start, end, facecolor="none",
                                      edgecolor="#bbbbbb", hatch="////", lw=0)  # fmt: skip
        for boundary in range(1, len(declared)):
            axes.axvline(boundary, color="white", lw=0.6)
        axes.set_xlim(0, len(declared))
        axes.set_xticks([index + 0.5 for index in range(len(declared))])
        axes.set_xticklabels([str(rule["name"]) for rule in declared], rotation=90, ha="center",
                             fontsize=6.5)  # fmt: skip
        axes.xaxis.tick_top()
        axes.tick_params(labelleft=False, labelsize=6)
        axes.grid(axis="y", alpha=0.3, lw=0.4)
        legend += [
            Patch(fc=hue, ec="none", label=map_sheets.shortened(str(rule["label"]), 46))
            for rule, hue in zip(declared, hues, strict=True)
        ]
        legend.append(
            Patch(fc="none", ec="#bbbbbb", hatch="////", label="deciding minerals not logged")
        )
    if order:
        matrix = figure.add_subplot(grid[0, panels.index("features")], sharey=lithology)
        for column, name in enumerate(order):
            rows = features[features.feature == name]
            for start, end, level in zip(rows.from_m, rows.to_m, rows.intensity, strict=True):
                matrix.fill_between(
                    [column, column + 1], start, end, color=colours[int(level)], lw=0
                )
        for boundary in range(1, len(order)):
            matrix.axvline(boundary, color="white", lw=0.6)
        matrix.set_xlim(0, len(order))
        matrix.set_xticks([index + 0.5 for index in range(len(order))])
        matrix.set_xticklabels([name.replace("_", " ") for name in order], rotation=90,
                               ha="center", fontsize=6.5)  # fmt: skip
        matrix.xaxis.tick_top()
        matrix.tick_params(labelleft=False, labelsize=6)
        matrix.grid(axis="y", alpha=0.3, lw=0.4)
    if len(structures):
        angles = figure.add_subplot(grid[0, panels.index("angles")], sharey=lithology)
        middle = (structures.from_m.astype(float) + structures.to_m.astype(float)) / 2
        angles.plot(structures.angle_to_core_axis_deg.astype(float), middle, "o", ms=3,
                    mfc="#222222", mec="white", mew=0.3)  # fmt: skip
        angles.set_xlim(0, 90)
        angles.set_xticks([0, 30, 60, 90])
        angles.tick_params(labelleft=False, labelsize=6)
        angles.grid(alpha=0.3, lw=0.4)
        angles.set_title("Structure angle to\nthe core axis (deg)", fontsize=6.5)
    legend += [
        Patch(fc=colours[level], ec="none", label=f"{level} {name}")
        for level, name in zip(
            levels.intensity.astype(int).tolist(), levels.level.astype(str).tolist(), strict=True
        )
    ]
    figure.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.07, 0.165), ncol=4,
                  fontsize=6, frameon=False)  # fmt: skip
    return figure


def level_colours(top: int) -> dict[int, str]:
    """A colour per level of a logged scale: the lowest (none logged) pale grey, the others from
    light to dark on the shared magnitude ramp."""

    from matplotlib.colors import to_hex

    colours = {0: "#eeeeee"}
    if top >= 1:
        ramp = color_ramps.sample_colours("magnitude", max(top, 2))[::-1]
        colours |= {level: to_hex(ramp[level - 1]) for level in range(1, top + 1)}
    return colours


def _lithology_labels(geology: pd.DataFrame) -> pd.Series:
    labels = geology.get("label", geology.get("text", pd.Series("", index=geology.index)))
    return labels.astype("string").fillna("").str.strip()


def lithology_names(geology: pd.DataFrame) -> list[str]:
    if geology.empty:
        return []
    return list(dict.fromkeys(label or "unrecorded" for label in _lithology_labels(geology)))


def lithology_column(axes, geology: pd.DataFrame, names: list[str], length: float) -> list:
    from matplotlib.patches import Patch

    labels = _lithology_labels(geology)
    palette = color_ramps.categorical_colours(20)
    light_first = [*palette[1::2], *palette[0::2]]
    colours = {name: light_first[i % len(light_first)] for i, name in enumerate(names)}
    for (start, end), label in zip(
        geology[["from_m", "to_m"]].to_numpy(float), labels, strict=True
    ):
        name = label or "unrecorded"
        axes.fill_between([0, 1], start, end, color=colours[name], ec="black", lw=0.25)
        if end - start >= length / 40:
            axes.text(0.03, (start + end) / 2, map_sheets.shortened(name, 34), fontsize=5,
                      va="center", clip_on=True)  # fmt: skip
    axes.set_xlim(0, 1)
    axes.set_xticks([])
    axes.set_title("Logged lithology", fontsize=7)
    return [Patch(fc=colour, ec="black", lw=0.25, label=map_sheets.shortened(name, 40))
            for name, colour in colours.items()]  # fmt: skip


def _rock_class_column(c: _Context, axes, classified: pd.DataFrame) -> None:
    for row in classified.to_dict("records"):
        name = str(row["rock_class"])
        axes.fill_betweenx([row["from_m"], row["to_m"]], 0, finite_float(row.get(f"p_{name}")),
                           color=c.class_colours.get(name, "white"), lw=0)  # fmt: skip
    axes.set_xlim(0, 1)
    axes.set_xticks([0, 0.5, 1], ["0", "0.5", "1"])
    axes.tick_params(axis="x", labelsize=5)
    axes.set_title("Rock class\n(core pXRF)", fontsize=6.5)


def _element_column(c: _Context, axes, composites: pd.DataFrame, element: str, LogNorm) -> None:
    low, high = c.element_ranges[element]
    norm = LogNorm(vmin=low, vmax=high)
    cmap = color_ramps.colormap("concentration")
    rows = composites[composites.element == element]
    best = math.nan
    for row in rows.to_dict("records"):
        span = [row["from_m"], row["to_m"]]
        if finite_float(row["censored"]) >= 1.0:
            bound = finite_float(row.get("censored_bound_ppm"))
            if bound > low:
                axes.plot([min(bound, high)] * 2, span, color=map_sheets.BELOW_DETECTION, lw=0.8)
            continue
        value = finite_float(row["value_ppm"])
        if value > 0:
            best = value if not math.isfinite(best) else max(best, value)
            axes.fill_betweenx(span, low, min(max(value, low), high),
                               color=cmap(norm(min(max(value, low), high))), lw=0)  # fmt: skip
    axes.set_xscale("log")
    axes.set_xlim(low, high)
    map_sheets.plain_log_ticks(axes.xaxis, low, high)
    axes.tick_params(axis="x", labelsize=5, labelrotation=90)
    axes.set_title(
        f"{element} (ppm)"
        + (f"\nmax {map_sheets.format_value(best)}" if math.isfinite(best) else ""),
        fontsize=6.5,
    )


def _sample_column(axes, sampling: pd.DataFrame) -> None:
    rows = sampling[sampling.from_m.notna() & sampling.to_m.notna()].drop_duplicates(
        ["from_m", "to_m"]
    )
    for index, (start, end) in enumerate(rows[["from_m", "to_m"]].to_numpy(float)):
        axes.fill_betweenx([start, end], 0, 1, color="#6f6f6f" if index % 2 else "#c9c9c9", lw=0)
    axes.set_xlim(0, 1)
    axes.set_xticks([])
    axes.set_title(f"Samples\n({len(rows)})", fontsize=6.5)


def _geotech_column(axes, geotech: pd.DataFrame) -> None:
    rows = geotech[geotech.from_m.notna() & geotech.to_m.notna()].sort_values("from_m")
    for row in rows.to_dict("records"):
        rqd = finite_float(row.get("rqd_pct"))
        if math.isfinite(rqd):
            axes.fill_betweenx([row["from_m"], row["to_m"]], 0, rqd, color="#9ecae1", lw=0)
        recovery = finite_float(row.get("recovery_pct"))
        if math.isfinite(recovery):
            axes.plot([recovery, recovery], [row["from_m"], row["to_m"]], color="black", lw=0.8)
    axes.set_xlim(0, 105)
    axes.set_xticks([0, 50, 100])
    axes.tick_params(axis="x", labelsize=5)
    axes.set_title("Recovery (line)\nRQD (bars) %", fontsize=6.5)


# ---- core pXRF ---------------------------------------------------------------------------------
def _pxrf_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Core pXRF: the instruments and one scale")
    rows: list[tuple[str, ...]] = [("Hole", "Instrument", "Readings", "From-to (m)", "Metres read")]
    for item in c.run.holes:
        for name, value in (item.get("pxrf") or {}).items():
            rows.append(
                (
                    str(item.get("hole_id")),
                    name,
                    str(value.get("readings", "")),
                    f"{_metres(value.get('from_m'))}-{_metres(value.get('to_m'))}",
                    _metres(value.get("metres_read")),
                )
            )
    map_sheets.table(figure, rows, x=0.04, y=0.86, widths=(0.07, 0.09, 0.05, 0.08, 0.06), size=6.4)
    relation = c.run.table("pXRF_Instrument_Relation")
    if relation.empty or c.run.reference is None:
        return figure
    hole_ids = relation.hole_id.astype("string").fillna("").str.strip()
    relation = relation.assign(hole_id=hole_ids)
    converted = relation[relation.converted.astype(str).isin(["True", "1", "true"])]
    table = [("Instrument", "Element", "Holes", "Pairs", "Factor")]
    for row in converted.sort_values(["instrument", "element", "hole_id"]).to_dict("records"):
        table.append(
            (
                str(row["instrument"]),
                str(row["element"]),
                str(row["hole_id"]) or "every hole",
                str(int(row["pairs"])),
                f"{finite_float(row['factor']):.3g}",
            )
        )
    figure.text(0.43, 0.875, f"Converted to the {c.run.reference} scale", fontsize=8,
                weight="bold", va="top")  # fmt: skip
    bottom = map_sheets.table(
        figure, table, x=0.43, y=0.845, widths=(0.09, 0.05, 0.08, 0.04, 0.05), size=6.2
    )
    unconverted = []
    for instrument, block in relation.groupby("instrument"):
        done = set(block[block.converted.astype(str).isin(["True", "1", "true"])].element)
        refused = sorted(set(block.element) - done)
        if refused:
            unconverted.append(f"{instrument} keeps its own scale for {', '.join(refused)}.")
    basis = ((c.run.summary.get("core_pxrf") or {}).get("scale") or {}).get("basis", "")
    map_sheets.wrapped(
        figure, [*unconverted, basis] if basis else unconverted, x=0.43, y=bottom - 0.02,
        width=105, bottom=0.06, size=6.4,
    )  # fmt: skip
    return figure


# ---- rock classes ------------------------------------------------------------------------------
def _rock_class_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Rock classes read from core pXRF chemistry")
    summary = c.run.rock_classes or {}
    test = summary.get("held_out_test") or {}
    classes = c.classes
    lines = [
        "Classes and the logged codes they learn from: "
        + "; ".join(
            f"{name} ({', '.join(codes)})" for name, codes in summary.get("classes", {}).items()
        ),
        f"Chemistry: {', '.join(summary.get('elements', []))} as ratios to "
        f"{summary.get('ratio_to', '')}, in {summary.get('composite_length_m', '')} m composites.",
        "Recall in logged holes, each classified by what the other logged holes taught: "
        + ", ".join(
            f"{name} {value:.0%}"
            for name, value in (test.get("recall") or {}).items()
            if value is not None
        )
        + f" over {test.get('composites', 0)} composites.",
    ]
    map_sheets.wrapped(figure, lines, x=0.04, y=0.875, width=120, bottom=0.7, size=7.2)
    tested = c.run.table("pXRF_Rock_Class_Test")
    rows = [
        ("Logged hole", "Logged as", *[f"called {name}" for name in classes], "Named as logged")
    ]
    if len(tested):
        for (hole, logged), block in tested.groupby(["hole_id", "logged_class"], sort=True):
            calls = block.set_index("rock_class").composites
            total = int(calls.sum())
            rows.append(
                (
                    str(hole),
                    str(logged),
                    *[str(int(calls.get(name, 0))) for name in classes],
                    f"{int(calls.get(logged, 0)) / total:.0%}" if total else "",
                )
            )
    figure.text(0.04, 0.69, "Logged holes", fontsize=8, weight="bold", va="top")
    bottom = map_sheets.table(
        figure, rows, x=0.04, y=0.66, widths=(0.08, 0.07, *[0.08] * len(classes), 0.07), size=6.4
    )
    untrained = c.run.table("pXRF_Rock_Class_Untrained_Codes")
    if len(untrained):
        rows = [("Logged code", "Composites", *[f"called {name}" for name in classes])]
        for row in untrained.to_dict("records"):
            rows.append(
                (
                    str(row["logged_code"]),
                    str(int(row["composites"])),
                    *[str(int(row.get(f"called_{name}", 0))) for name in classes],
                )
            )
        figure.text(0.04, bottom - 0.03, "Logged codes no class learns from", fontsize=8,
                    weight="bold", va="top")  # fmt: skip
        map_sheets.table(
            figure, rows, x=0.04, y=bottom - 0.06, widths=(0.08, 0.07, *[0.08] * len(classes)),
            size=6.4,
        )  # fmt: skip
    classified = c.run.table("pXRF_Rock_Classes")
    rows = [("Hole", "Composites", *classes)]
    stretches = []
    for hole in c.collars:
        block = _rows(classified, hole).sort_values("from_m")
        if block.empty:
            continue
        counts = block.rock_class.value_counts()
        common = str(counts.idxmax())
        stretches += [
            f"{hole}, {name} (m): {_stretches(block[block.rock_class == name])}"
            for name in classes
            if name != common and (block.rock_class == name).any()
        ]
        rows.append((hole, str(len(block)), *[str(int(counts.get(n, 0))) for n in classes]))
    figure.text(0.5, 0.69, "Every hole read on the reference scale", fontsize=8, weight="bold",
                va="top")  # fmt: skip
    bottom = map_sheets.table(
        figure, rows, x=0.5, y=0.66, widths=(0.08, 0.08, *[0.08] * len(classes)), size=6.4
    )
    if stretches:
        figure.text(0.5, bottom - 0.03, "Where a hole reads as its less common classes",
                    fontsize=8, weight="bold", va="top")  # fmt: skip
        map_sheets.wrapped(
            figure, stretches, x=0.5, y=bottom - 0.06, width=105, bottom=0.06, size=6.6
        )
    return figure


def _stretches(block: pd.DataFrame) -> str:
    """Touching composites joined into stretches, written ``from-to``."""

    spans: list[list[float]] = []
    for start, end in block[["from_m", "to_m"]].to_numpy(float):
        if spans and abs(spans[-1][1] - start) < 1e-6:
            spans[-1][1] = end
        else:
            spans.append([start, end])
    return ", ".join(f"{start:g}-{end:g}" for start, end in spans)
