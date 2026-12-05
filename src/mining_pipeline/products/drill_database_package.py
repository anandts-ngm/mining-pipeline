"""The drillhole package: A4 sheets of a finished drillhole database, one PNG per sheet and one PDF
of them all.

The sheets draw what a sealed ``drilling.database`` run wrote, with the shared colour standard as
it is now: a summary of every hole, a plan of the collars and traces on the terrain, a strip log
of every hole logged, sampled or read down its length, the core pXRF instruments and the
conversions that put them on one scale, and, where the run read rock classes from core
chemistry, how those compare with the logged holes. Given a deposit check of the run, read by
``products.drill_model_agreement``, a summary and a page per hole (``products.drill_model_sheets``)
set each hole's core pXRF, as the check read it against its fences, beside the deposit model the
hole's evidence favours and the hypotheses its area held before drilling. The report closes with
the Methods and Sources sheets every package ends with. Beside the sheets lie the package's
standard outputs (``products.package_outputs``): a GeoPackage of the collars, the traces and every
interval the sheets draw as 3-D lines along the traces, the tables behind the sheets, a workbook
of those tables with a Methods and a Sources sheet, a QGIS project drawing each layer in its
sheet's colours, the sources list and the index. Nothing here computes a scientific quantity: a
depth below the collar is the down-hole depth times the sine of the hole's dip, and the counts
describe what is drawn.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.values import finite_float, natural_key
from mining_pipeline.products import (
    color_ramps,
    drill_database_layers,
    drill_model_agreement,
    drill_model_sheets,
    geology_map,
    map_sheets,
    package_frame,
    package_outputs,
    sheet_labels,
    sheet_package,
)
from mining_pipeline.products.drill_database_layers import (
    FEATURE_GROUPS,
    TRACE_COLOUR,
    assemblage_status,
    element_ranges,
    hole_rows,
    level_colours,
    lithology_column,
    lithology_names,
    rock_class_column,
)

__all__ = [
    "FOLDER",
    "AreaOutline",
    "DatabaseRun",
    "PackageSpec",
    "level_colours",
    "lithology_column",
    "lithology_names",
    "plan_extent",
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
#: Rock classes are drawn in strong colours and logged lithologies in tab20's light ones, so a
#: class read from chemistry never takes the colour of a logged rock beside it.
CLASS_COLOURS = ("#525252", "#e31a1c", "#1f78b4", "#33a02c", "#6a3d9a", "#ff7f00")


AreaOutline = sheet_package.AreaOutline


class PackageSpec(sheet_package.PresentationSpec):
    """The native specification of ``drilling.database-package``. Every setting is presentation.

    ``elements`` are the strip logs' element columns, drawn from the run's reference-scale
    composites. ``areas`` are outlines drawn on the plan and ``boundary`` the licence;
    ``plan_margin_m`` is the ground drawn around the holes. ``archive_root`` and ``provenance``
    say where the Sources sheets and list take each file's archive path and Drive origin from.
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

    def reference_composites(self) -> pd.DataFrame:
        """The run's core pXRF composites on its reference scale: the series it names
        ``<reference> scale``, which holds the reference instrument's own readings and those of
        the other instruments converted to it. Every composite where the run has no reference
        scale."""

        composites = self.table("pXRF_Composites")
        if not len(composites) or self.reference is None:
            return composites
        return composites[composites["series"].astype(str) == f"{self.reference} scale"]

    @property
    def holes(self) -> list[dict[str, Any]]:
        return list(self.summary.get("holes") or [])

    @property
    def rock_classes(self) -> dict[str, Any] | None:
        return self.summary.get("rock_classes")

    def reference_series(self, columns: Sequence[str] | None = None) -> pd.DataFrame | None:
        """The run's core pXRF readings on its reference scale (:data:`REFERENCE_SERIES`), each
        hole id read as text and ``censored`` and ``converted`` as flags; ``columns`` (with
        ``scale``) where only those are wanted. ``None`` where the run holds no reference scale.
        """

        path = self.folder / REFERENCE_SERIES
        if self.reference is None or not path.is_file():
            return None
        wanted = None if columns is None else list(dict.fromkeys([*columns, "scale"]))
        frame = pd.read_csv(path, usecols=wanted, low_memory=False)
        frame = frame[frame["scale"].astype(str) == self.reference]
        flags = {
            name: frame[name].astype(str).str.lower().isin(("true", "1"))
            for name in ("censored", "converted")
            if name in frame
        }
        return frame.assign(hole_id=frame["hole_id"].astype(str), **flags).reset_index(drop=True)

    def native_spec(self) -> dict[str, Any]:
        """The native specification the run was made with, as the run keeps it."""

        from mining_pipeline.core.datasets.run_specification import NATIVE_SPEC

        path = self.folder / NATIVE_SPEC
        if not path.is_file():
            raise ValueError(f"{self.folder} keeps no {NATIVE_SPEC} to read its settings from")
        return json.loads(path.read_text(encoding="utf-8"))

    def reading_spacing(self) -> dict[str, float]:
        """Each hole's widest declared core pXRF reading spacing, by which the run gave every
        point reading the core it stands for."""

        return {
            str(hole["hole_id"]): float(hole["pxrf_maximum_spacing_m"])
            for hole in self.native_spec().get("holes") or []
            if hole.get("core_pxrf")
        }


#: The table of a run's core pXRF readings on its reference instrument's scale.
REFERENCE_SERIES = "csv/pXRF_Reference_Scale.csv"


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
    geology: tuple = ()
    #: The satellite background under the plan (``satellite_background.Background``), if any.
    background: Any = None
    #: The deposit check drawn on the core pXRF pages (``drill_model_agreement.DepositModels``),
    #: and each of its elements' stretch over every reading, if a check was given.
    deposit_models: drill_model_agreement.DepositModels | None = None
    fence_ranges: dict[str, tuple[float, float]] = field(default_factory=dict)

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
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    geology: Sequence[Any] = (),
    background=None,
    deposit_models: drill_model_agreement.DepositModels | None = None,
) -> dict[str, Any]:
    """Draw the run in ``run_folder`` into ``output/package`` with the package's standard
    outputs.

    ``boundary`` is the licence as a GeoDataFrame and ``areas`` the named outlines (name,
    geometry), both in ``spec.epsg``. ``provenance`` is the package's lineage, its run records
    and source files (``package_layers.package_lineage``). ``geology``, the declared geological
    maps, are filled under the plan and written as layers of the group ``Geology``.
    ``background``, a ``satellite_background.Background``, lies faded under the plan and at the
    bottom of the QGIS project. ``deposit_models``, a deposit check of this run read for the
    package (``drill_model_agreement.read_deposit_models``), adds the core pXRF pages against
    the deposit models, their tables and layers. Returns the package's facts, also written
    beside it.
    """

    run = read_run(Path(run_folder))
    composites = run.reference_composites()
    classes = list((run.rock_classes or {}).get("classes") or {})
    context = _Context(
        run=run,
        spec=spec,
        boundary=[] if boundary is None else [g for g in boundary.geometry if g is not None],
        areas=list(areas),
        terrain=terrain,
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
        # Each hole's pages follow the holes in area and number order, not the register's.
        collars={
            str(row["hole_id"]): {str(k): v for k, v in row.items()}
            for row in sorted(
                run.table("Collars").to_dict("records"),
                key=lambda row: natural_key(str(row["hole_id"])),
            )
        },
        composites=composites,
        element_ranges=element_ranges(composites, spec.elements),
        class_colours={
            name: CLASS_COLOURS[index % len(CLASS_COLOURS)] for index, name in enumerate(classes)
        },
        geology=tuple(geology),
        background=background,
        deposit_models=deposit_models,
        fence_ranges=drill_model_sheets.fence_ranges(deposit_models),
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
        if len(hole_rows(run.table("Log_Features"), hole))
        or len(hole_rows(run.table("Log_Structures"), hole))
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
    statements = [*METHODS, *geology_map.statement(context.geology)]
    if deposit_models is not None:
        models = deposit_models
        modelled = [hole for hole in context.collars if hole in models.holes]
        if modelled:
            makers.append(
                ("Models_Summary", lambda: drill_model_sheets.summary_sheet(context, models))
            )
        makers += [
            (
                f"Models_{sheet_package.safe_name(hole, 'Package')}",
                lambda hole=hole: drill_model_sheets.hole_sheet(context, models, hole),
            )
            for hole in modelled
        ]
        statements += drill_model_agreement.methods(models)

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = sheet_package.safe_name(spec.project, "Package")
    package_stem = f"{stem}_Drillhole_Package"
    lineage_runs, lineage_files = provenance
    sheets = [sheet_package.Sheet(name, make) for name, make in makers]
    sheets += package_outputs.provenance_sheets(
        spec.project, statements=statements, runs=lineage_runs, files=lineage_files,
        epsg=spec.epsg, terrain=terrain, sources_name=f"{package_stem}_Sources.csv",
        background=background,
    )  # fmt: skip
    pdf_path = folder / f"{package_stem}.pdf"
    pages = sheet_package.write_sheets(
        sheets,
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
    if background is not None:
        facts["background"] = background.record()
    if deposit_models is not None:
        facts["deposit_models"] = drill_model_sheets.facts(deposit_models, pages)
    atomic_bytes(
        folder / f"{package_stem}_Facts.json",
        (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"),
    )
    layers, views = drill_database_layers.layers(context, _holes_table(context))
    layers += package_outputs.geology_layers(context.geology)
    tables = _tables(context)
    package_outputs.write_outputs(
        folder, package_stem, title=f"{spec.project}: drill holes", epsg=spec.epsg,
        layers=layers, views=views, tables=tables, files=lineage_files, background=background,
    )  # fmt: skip
    package_outputs.write_workbook(
        folder, package_stem, tables, statements=statements, runs=lineage_runs,
        files=lineage_files,
    )  # fmt: skip
    package_outputs.write_index(folder, package_stem, project=spec.project, package="drillholes")
    return facts


#: What the package does, for its Methods sheet.
METHODS = (
    "Every hole is drawn as the drillhole database run wrote it: collars, traces, logged and "
    "sampled intervals, core pXRF composites, logged features and rock classes are the run's "
    "own.",
    "Traces run straight from the collar in its azimuth and dip to the hole's length, as the run "
    "places them, and every interval lies on its hole's trace at its down-hole depths. The depth "
    "below the collar is the down-hole depth times the sine of the dip.",
    "Strip logs: logged lithology; the rock class read from core pXRF chemistry with its "
    "probability; each element's composites on the reference instrument's scale, coloured on the "
    "geochemistry palette with one logarithmic stretch per element over every hole (from the 1st "
    "to the 99.5th percentile of the detected composites), a composite read below detection "
    "drawn at its limit; the samples; recovery and RQD.",
    "Logged features: each feature's intensity on the scale the run declares, one colour per "
    "level on every hole; alteration assemblages as the run reads them from those intensities; "
    "structure angles to the core axis as logged.",
    "Rock classes: the classes the run reads from core pXRF chemistry, each logged hole tested "
    "on a classifier learnt from the other logged holes.",
    "GeoPackage: the collars, the traces and every interval drawn, as 3-D lines along the traces; "
    "the QGIS project draws each layer, element, feature and assemblage in its sheet's colours.",
)


def _metres(value) -> str:
    number = finite_float(value)
    return "" if not math.isfinite(number) else f"{number:g}"


def _has_strip(c: _Context, hole: str) -> bool:
    return bool(_strip_columns(c, hole))


def _strip_columns(c: _Context, hole: str) -> list[tuple[str, float]]:
    """The columns of a hole's strip log, each with its width: only what the hole has."""

    composites = hole_rows(c.composites, hole)
    geotech = hole_rows(c.run.table("Geotechnical_Intervals"), hole)
    columns: list[tuple[str, float]] = []
    if len(hole_rows(c.run.table("Geology_Intervals"), hole)):
        columns.append(("lithology", 1.7))
    if len(hole_rows(c.run.table("pXRF_Rock_Classes"), hole)):
        columns.append(("rock_class", 0.55))
    columns += [
        (f"element:{element}", 0.6)
        for element in c.spec.elements
        if element in c.element_ranges and (composites.element == element).any()
    ]
    if len(hole_rows(c.run.table("Sampling_Intervals"), hole)):
        columns.append(("samples", 0.3))
    if len(geotech) and {"recovery_pct", "rqd_pct"} <= set(geotech.columns):
        columns.append(("geotech", 0.65))
    return columns


def _hole_summary(c: _Context, hole: str) -> dict[str, Any]:
    return next((item for item in c.run.holes if str(item.get("hole_id")) == hole), {})


# ---- tables ----------------------------------------------------------------------------------
def _holes_table(c: _Context) -> pd.DataFrame:
    """One row per hole: its collar, direction, length, the collar sheet's depth, its geology log,
    its sampling intervals and its composites of each rock class."""

    classified = c.run.table("pXRF_Rock_Classes")
    collar_keys = ("easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m")
    rows = []
    for hole, collar in c.collars.items():
        record = _hole_summary(c, hole)
        classes = hole_rows(classified, hole).rock_class if len(classified) else pd.Series()
        counts = classes.value_counts()
        rows.append(
            {
                "hole_id": hole,
                **{key: finite_float(collar[key]) for key in collar_keys},
                "collar_sheet_depth_m": finite_float(record.get("drilled_depth_in_collar_sheet_m")),
                "geology_log": (record.get("geology_log") or {}).get("file", ""),
                "sampling_intervals": int(record.get("sampling_intervals") or 0),
                **{f"{name}_composites": int(counts.get(name, 0)) for name in c.classes},
            }
        )
    return pd.DataFrame(rows)


def _instruments_table(c: _Context) -> pd.DataFrame:
    """One row per hole and core pXRF instrument: its readings, the depths they span and the core
    they stand for."""

    rows = [
        {
            "hole_id": str(item.get("hole_id")),
            "instrument": name,
            "readings": value.get("readings"),
            "from_m": finite_float(value.get("from_m")),
            "to_m": finite_float(value.get("to_m")),
            "metres_read": finite_float(value.get("metres_read")),
        }
        for item in c.run.holes
        for name, value in (item.get("pxrf") or {}).items()
    ]
    columns = ["hole_id", "instrument", "readings", "from_m", "to_m", "metres_read"]
    return pd.DataFrame(rows, columns=columns)


def _conversions_table(c: _Context) -> pd.DataFrame:
    """Every instrument and element the run related to the reference scale, converted or not,
    with the pairs and factor it was judged on; a blank hole is a relation over every hole."""

    relation = c.run.table("pXRF_Instrument_Relation")
    if relation.empty:
        return relation
    relation = relation.assign(
        hole_id=relation.hole_id.astype("string").fillna("").str.strip(),
        converted=relation.converted.astype(str).isin(["True", "1", "true"]),
    )
    kept = ("instrument", "reference", "element", "hole_id", "pairs", "factor")
    kept += ("rank_correlation", "scatter_factor", "converted", "reason")
    return relation[[column for column in kept if column in relation]]


def _rock_class_test_table(c: _Context) -> pd.DataFrame:
    """Each logged hole's composites by their logged class and the class they were called, with
    the share named as logged."""

    tested = c.run.table("pXRF_Rock_Class_Test")
    rows = []
    if len(tested):
        for (hole, logged), block in tested.groupby(["hole_id", "logged_class"], sort=True):
            calls = block.set_index("rock_class").composites
            total = int(calls.sum())
            rows.append(
                {
                    "hole_id": str(hole),
                    "logged_class": str(logged),
                    **{f"called_{name}": int(calls.get(name, 0)) for name in c.classes},
                    "named_as_logged": int(calls.get(logged, 0)) / total if total else math.nan,
                }
            )
    return pd.DataFrame(rows)


def _tables(c: _Context) -> list[package_outputs.Table]:
    tables = [
        package_outputs.Table("holes", _holes_table(c)),
        package_outputs.Table("core_pxrf_instruments", _instruments_table(c)),
        package_outputs.Table("core_pxrf_conversions", _conversions_table(c)),
    ]
    if c.run.rock_classes:
        tables += [
            package_outputs.Table("rock_class_test", _rock_class_test_table(c)),
            package_outputs.Table(
                "rock_class_untrained_codes", c.run.table("pXRF_Rock_Class_Untrained_Codes")
            ),
        ]
    models = c.deposit_models
    if models is not None:
        tables += [
            package_outputs.Table(
                "deposit_model_agreement", drill_model_agreement.agreement_table(models)
            ),
            package_outputs.Table(
                "deposit_model_suites", drill_model_agreement.suites_table(models)
            ),
            package_outputs.Table(
                "core_pxrf_fences_by_hole", drill_model_agreement.elements_table(models)
            ),
        ]
    return tables


# ---- summary ---------------------------------------------------------------------------------
#: The summary table's type, its columns' widths as shares of the page's width from its left
#: margin to its right, and the room kept clear between a cell's text and the next column, in
#: inches. Each cell is wrapped to its column's width less that room as ``package_frame``
#: measures type, unhinted and widened for hinting (:func:`_fitted`): ``map_sheets.table``
#: measures it as drawn at 200 dpi, a few per cent narrower than the PDF sets the same words,
#: which ran DTDH2601's ``Vanta 804716 19.1`` into the rock classes and set ``Length (m)``
#: against ``Sheet depth (m)`` (documents audit of 5 December 2026).
SUMMARY_SIZE, SUMMARY_GUTTER_IN = 6.6, 0.08
SUMMARY_WIDTHS = (0.055, 0.05, 0.055, 0.05, 0.052, 0.05, 0.058, 0.19, 0.05, 0.2, 0.11)


def _fitted(text: str, room_in: float, **font) -> str:
    """``text`` wrapped to ``room_in`` inches of the summary's type at its spaces, never at a
    no-break space, which holds an instrument or a rock class to its number; a word wider than
    the room stands on a line of its own."""

    lines: list[str] = []
    for word in text.split(" "):
        joined = f"{lines[-1]} {word}" if lines else word
        if lines and package_frame.text_width_in(joined, SUMMARY_SIZE, **font) <= room_in:
            lines[-1] = joined
        else:
            lines.append(word)
    return "\n".join(lines)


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
    instruments = _instruments_table(c)
    for row in _holes_table(c).to_dict("records"):
        hole = row["hole_id"]
        # An instrument or class and its number are held together by no-break spaces, so a
        # cell too long for its column wraps between instruments, never inside one, and a row
        # stays one line where it fits.
        pxrf = "; ".join(
            f"{item['instrument']} {_metres(item['metres_read'])}".replace(" ", "\xa0")
            for item in instruments[instruments.hole_id == hole].to_dict("records")
        )
        counts = [row[f"{name}_composites"] for name in c.classes]
        rock = (
            ", ".join(
                f"{n} {k}".replace(" ", "\xa0") for n, k in zip(c.classes, counts, strict=True)
            )
            if any(counts)
            else ""
        )
        rows.append(
            (
                hole,
                f"{row['easting']:.1f}",
                f"{row['northing']:.1f}",
                f"{row['elevation_m']:.1f}",
                f"{row['azimuth_deg']:g} / {row['dip_deg']:g}",
                _metres(row["length_m"]),
                _metres(row["collar_sheet_depth_m"]),
                row["geology_log"],
                str(row["sampling_intervals"] or ""),
                pxrf,
                rock,
            )
        )
    rooms = [width * map_sheets.SHEET_SIZE_IN[0] - SUMMARY_GUTTER_IN for width in SUMMARY_WIDTHS]
    header, *values = rows
    rows = [
        tuple(_fitted(text, room, weight="bold") for text, room in zip(header, rooms, strict=True))
    ]
    rows += [tuple(map(_fitted, row, rooms, strict=True)) for row in values]
    bottom = map_sheets.table(
        figure, rows, x=0.04, y=0.86, widths=SUMMARY_WIDTHS, size=SUMMARY_SIZE, wrap=True
    )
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
#: Half the width of a collar's mark on the plan (5 points across and its ring), in points: a
#: hole's name is kept this far off every collar (``sheet_labels.place``).
COLLAR_MARK_PT = 3.0
#: The share of the plan's ground added on every side for the scale bar and the names written
#: beside the holes and areas nearest the frame.
PLAN_FURNITURE_SHARE = 0.03


def _plan_sheet(c: _Context):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    from mining_pipeline.core.drilling.hole_database import trace_points

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Drill holes: collars and traces")
    rect = (0.06, 0.08, 0.66, 0.79)
    frame = sheet_package.to_panel(
        sheet_package.padded(
            plan_extent(pd.DataFrame(list(c.collars.values())), c.areas, c.spec.plan_margin_m),
            PLAN_FURNITURE_SHARE,
        ),
        rect,
    )
    relief = sheet_package.FrameShade(c.terrain, c.spec.epsg, c.background)(frame)
    axes = map_sheets.base_map(
        figure, rect, frame, epsg=c.spec.epsg, relief=relief, boundary=c.boundary, areas=c.areas,
        labels=False, geology=geology_map.for_sheet(c.geology),
    )  # fmt: skip
    classified = c.run.table("pXRF_Rock_Classes")
    for hole, collar in c.collars.items():
        start = (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"]))
        azimuth, dip = float(collar["azimuth_deg"]), float(collar["dip_deg"])
        for row in hole_rows(classified, hole).to_dict("records"):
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
    # The holes' names first, nearest their collars, then the areas' names clear of them.
    sheet_labels.place(
        axes,
        [
            sheet_labels.Label(float(collar["easting"]), float(collar["northing"]), hole)
            for hole, collar in c.collars.items()
        ],
        size=7.0, marker_pt=COLLAR_MARK_PT, zorder=8,
    )  # fmt: skip
    sheet_labels.name_areas(axes, c.areas, colour=map_sheets.AREA_COLOUR)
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


def plan_extent(collars: pd.DataFrame, areas, margin: float) -> tuple[float, float, float, float]:
    """The ground the plan holds (west, east, south, north): every collar and toe (``collars``'
    ``easting``, ``northing``, ``toe_easting``, ``toe_northing``) and every declared area
    (``areas``: name, geometry) whole, each with ``margin`` metres round it, so that no outline
    is cut by the frame and no hole stands on its edge."""

    xs = [*collars.easting.astype(float), *collars.toe_easting.astype(float)]
    ys = [*collars.northing.astype(float), *collars.toe_northing.astype(float)]
    for _name, geometry in areas:
        if geometry is None or geometry.is_empty:
            continue
        west, south, east, north = geometry.bounds
        xs += [west, east]
        ys += [south, north]
    return (min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin)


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
    geology = hole_rows(c.run.table("Geology_Intervals"), hole)
    classified = hole_rows(c.run.table("pXRF_Rock_Classes"), hole)
    sampling = hole_rows(c.run.table("Sampling_Intervals"), hole)
    geotech = hole_rows(c.run.table("Geotechnical_Intervals"), hole)
    composites = hole_rows(c.composites, hole)
    columns = _strip_columns(c, hole)
    elements = [kind.split(":", 1)[1] for kind, _ in columns if kind.startswith("element:")]
    names = lithology_names(geology)
    grid = figure.add_gridspec(
        1, len(columns), width_ratios=[w for _, w in columns], left=0.07, right=0.92,
        top=0.79, bottom=0.17, wspace=0.08,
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
            rock_class_column(axes, classified, c.class_colours)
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
        # The key ends above the notes, which start at 0.095.
        map_sheets.key_under(figure, legend, grid, x=0.07, floor=0.105)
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
    geology = hole_rows(c.run.table("Geology_Intervals"), hole)
    features = hole_rows(c.run.table("Log_Features"), hole)
    structures = hole_rows(c.run.table("Log_Structures"), hole)
    assemblages = hole_rows(c.run.table("Log_Assemblages"), hole)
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
            if rows.empty and "status" not in rows:
                # A database run written before assemblages had a status leaves out a hole whose
                # log does not write the minerals that decide it.
                axes.fill_between([column, column + 1], 0.0, length, facecolor="none",
                                  edgecolor="#bbbbbb", hatch="////", lw=0)  # fmt: skip
            statuses = assemblage_status(rows)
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
    map_sheets.key_under(figure, legend, grid, x=0.07)
    return figure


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
    for item in _instruments_table(c).to_dict("records"):
        readings = finite_float(item["readings"])
        rows.append(
            (
                item["hole_id"],
                item["instrument"],
                str(int(readings)) if math.isfinite(readings) else "",
                f"{_metres(item['from_m'])}-{_metres(item['to_m'])}",
                _metres(item["metres_read"]),
            )
        )
    map_sheets.table(figure, rows, x=0.04, y=0.86, widths=(0.07, 0.09, 0.05, 0.08, 0.06), size=6.4)
    relation = _conversions_table(c)
    if relation.empty or c.run.reference is None:
        return figure
    converted = relation[relation.converted]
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
        done = set(block[block.converted].element)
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
    rows = [
        ("Logged hole", "Logged as", *[f"called {name}" for name in classes], "Named as logged")
    ]
    for row in _rock_class_test_table(c).to_dict("records"):
        share = finite_float(row["named_as_logged"])
        rows.append(
            (
                row["hole_id"],
                row["logged_class"],
                *[str(row[f"called_{name}"]) for name in classes],
                f"{share:.0%}" if math.isfinite(share) else "",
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
    for row in _holes_table(c).to_dict("records"):
        hole = row["hole_id"]
        counts = [row[f"{name}_composites"] for name in classes]
        if not any(counts):
            continue
        block = hole_rows(classified, hole).sort_values("from_m")
        common = classes[counts.index(max(counts))]
        stretches += [
            f"{hole}, {name} (m): {_stretches(block[block.rock_class == name])}"
            for name, count in zip(classes, counts, strict=True)
            if name != common and count
        ]
        rows.append((hole, str(sum(counts)), *[str(count) for count in counts]))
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
