"""Table 1 of an exploration package: for each criterion of Table 1 of the JORC Code (2012
Edition), the facts the package and the runs it draws already record.

Every exploration package (``geochemistry.package``, ``magnetics.package``, ``ip.package`` and
``interpretation.mineral-systems``) writes its rows as ``tables/Table1.csv`` and as the Table 1
sheets placed before its Methods and Sources sheets, so whoever reviews the work finds its
evidence in one place, each fact beside the run or file it comes from. The rows state what was
recorded, in the runs' own values and words; a fact whose value the package does not hold is left
out rather than estimated, and a criterion the package holds nothing for reads
:data:`NOT_HELD`. Each package's statements are assembled here from what that package already
read (its context), so the package modules only call :func:`geochemistry`, :func:`magnetics`,
:func:`ip` or :func:`mineral_systems` and lay out the result. Nothing here computes a scientific
quantity: the sample spacings and line bearings describe the positions drawn.
"""

from __future__ import annotations

import textwrap
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.products import (
    ip_package_outputs,
    magnetics_package_layers,
    map_sheets,
    package_outputs,
    sheet_package,
)

__all__ = [
    "CRITERIA",
    "NAME",
    "NOT_HELD",
    "Row",
    "common",
    "complete",
    "fact",
    "geochemistry",
    "ip",
    "magnetics",
    "mineral_systems",
    "sheets",
    "table",
]

#: The table's name: ``tables/Table1.csv``, and the sheets ``Table1``, ``Table1_2``, ...
NAME = "Table1"
SECTION_1 = "Section 1: Sampling Techniques and Data"
SECTION_2 = "Section 2: Reporting of Exploration Results"
SAMPLING = "Sampling techniques"
DRILLING = "Drilling techniques"
RECOVERY = "Drill sample recovery"
LOGGING = "Logging"
SUBSAMPLING = "Sub-sampling techniques and sample preparation"
QUALITY = "Quality of assay data and laboratory tests"
VERIFICATION = "Verification of sampling and assaying"
LOCATION = "Location of data points"
SPACING = "Data spacing and distribution"
ORIENTATION = "Orientation of data in relation to geological structure"
SECURITY = "Sample security"
AUDITS = "Audits or reviews"
TENURE = "Mineral tenement and land tenure status"
OTHER_PARTIES = "Exploration done by other parties"
GEOLOGY = "Geology"
DRILL_HOLES = "Drill hole information"
AGGREGATION = "Data aggregation methods"
WIDTHS = "Relationship between mineralisation widths and intercept lengths"
DIAGRAMS = "Diagrams"
BALANCED = "Balanced reporting"
OTHER_DATA = "Other substantive exploration data"
FURTHER = "Further work"
#: Every criterion of Table 1 with its section, in the Code's order.
CRITERIA = (
    *((SECTION_1, name) for name in (
        SAMPLING, DRILLING, RECOVERY, LOGGING, SUBSAMPLING, QUALITY, VERIFICATION, LOCATION,
        SPACING, ORIENTATION, SECURITY, AUDITS,
    )),
    *((SECTION_2, name) for name in (
        TENURE, OTHER_PARTIES, GEOLOGY, DRILL_HOLES, AGGREGATION, WIDTHS, DIAGRAMS, BALANCED,
        OTHER_DATA, FURTHER,
    )),
)  # fmt: skip
_SECTIONS = {criterion: section for section, criterion in CRITERIA}
NOT_HELD = "Not held in this package."
SPECIFICATION = "package specification"


@dataclass(frozen=True)
class Row:
    """One fact under one criterion, and the run or file it comes from."""

    section: str
    criterion: str
    statement: str
    source: str = ""


def fact(criterion: str, statement: str, source: str) -> Row:
    """A row of ``criterion``, which must be one of :data:`CRITERIA`."""

    if criterion not in _SECTIONS:
        raise ValueError(f"{criterion!r} is not a criterion of Table 1")
    return Row(_SECTIONS[criterion], criterion, statement, source)


def complete(rows: Iterable[Row]) -> list[Row]:
    """``rows`` in the order of :data:`CRITERIA`, each criterion's own rows in the order given,
    and :data:`NOT_HELD` for every criterion without one."""

    held: dict[str, list[Row]] = {criterion: [] for _, criterion in CRITERIA}
    for row in rows:
        held[row.criterion].append(row)
    return [
        item
        for section, criterion in CRITERIA
        for item in (held[criterion] or [Row(section, criterion, NOT_HELD)])
    ]


def common(
    epsg: int,
    *,
    files: Sequence[Any] = (),
    sources_name: str,
    geology: Sequence[Any] = (),
) -> list[Row]:
    """The facts every package holds: its coordinate system, the list of every file behind it
    (``files``, written as ``sources_name``) and the geological maps it draws."""

    from pyproj import CRS

    rows = [
        fact(
            LOCATION,
            f"Coordinates are given in {CRS.from_epsg(epsg).name} (EPSG:{epsg}), in metres.",
            SPECIFICATION,
        )
    ]
    if files:
        rows.append(
            fact(
                VERIFICATION,
                f"Every file behind this package, from the runs it draws back to the raw data, "
                f"is listed with its archive path, size, SHA-256 and the Drive folder it was "
                f"pulled from: {_of(len(files), 'file')} in {sources_name}.",
                sources_name,
            )
        )
    for layer in geology:
        where = "" if layer.area is None else f", drawn on the sheets of {layer.area}"
        rows.append(
            fact(
                GEOLOGY,
                f"Geological map drawn under the data: {layer.title} ({len(layer.colours)} "
                f"units{where}).",
                f"{SPECIFICATION} (geology)",
            )
        )
    return rows


def table(rows: Sequence[Row]) -> package_outputs.Table:
    """``tables/Table1.csv``: one line per row, with its section, criterion, statement and
    source."""

    return package_outputs.Table(
        NAME,
        pd.DataFrame(
            [(row.section, row.criterion, row.statement, row.source) for row in rows],
            columns=["section", "criterion", "statement", "source"],
        ),
    )


# ---- sheets --------------------------------------------------------------------------------------
#: Text size of the rows, and the left edge and width of each column in figure fractions:
#: criterion, statement and source.
SIZE = 6.8
COLUMNS = ((0.04, 0.165), (0.215, 0.525), (0.75, 0.21))
#: Where the column headings stand, and how low the rows may reach above the closing note.
TOP, FLOOR = 0.865, 0.085
_LINE = SIZE * 1.45 / (map_sheets.SHEET_SIZE_IN[1] * 72)
#: The height of a section heading and the space below each row, in figure fractions.
_HEADING, _GAP = 2.0 * _LINE, 0.5 * _LINE
#: Where the first row of a sheet starts, below the column headings.
_START = TOP - 1.8 * _LINE


def _chars(width: float) -> int:
    """How many characters a column ``width`` wide holds at :data:`SIZE`: the width of an
    average character is taken as 0.56 of the text size, a little over the average of prose, so
    lines of digits and capitals still fit."""

    return max(12, int(width * map_sheets.SHEET_SIZE_IN[0] * 72 / (SIZE * 0.56)))


def _wrap(text: str, width: float) -> list[str]:
    return textwrap.wrap(text, _chars(width), break_on_hyphens=False) or [""]


@dataclass(frozen=True)
class _Placed:
    """A row, or the part of one, as a sheet sets it: the lines of each column."""

    section: str
    criterion: list[str]
    statement: list[str]
    source: list[str]

    @property
    def lines(self) -> int:
        return max(len(self.criterion), len(self.statement), len(self.source))


def _paged(rows: Sequence[Row]) -> list[list[_Placed | str]]:
    """The rows set one after another and continued on as many sheets as they need, each
    sheet a list of section headings (text) and placed rows.

    A row starts on a new sheet where it does not fit above the floor, and a row longer than a
    whole sheet continues on the next. A section's heading is set wherever its rows start on a
    sheet, and a criterion's name beside its first row on each sheet.
    """

    room = int((_START - _HEADING - FLOOR) / _LINE)
    pages: list[list[_Placed | str]] = [[]]
    y, section, criterion = _START, None, None
    for row in rows:
        name = _wrap(row.criterion, COLUMNS[0][1])
        statement = _wrap(row.statement, COLUMNS[1][1])
        source = _wrap(row.source, COLUMNS[2][1]) if row.source else []
        for start in range(0, len(statement), room):
            placed = _Placed(
                row.section,
                name if row.criterion != criterion else [],
                statement[start : start + room],
                source if start == 0 else [],
            )
            cost = placed.lines * _LINE + _GAP + (_HEADING if row.section != section else 0.0)
            if y - cost < FLOOR and pages[-1]:
                pages.append([])
                y, section = _START, None
                placed = replace(placed, criterion=name)
            if row.section != section:
                pages[-1].append(row.section)
                y -= _HEADING
                section = row.section
            pages[-1].append(placed)
            y -= placed.lines * _LINE + _GAP
            criterion = row.criterion
    return pages


def sheets(project: str, rows: Sequence[Row]) -> list[sheet_package.Sheet]:
    """The Table 1 sheets of ``rows`` (from :func:`complete`), A4 like every other sheet,
    continued on as many as they need: ``Table1``, ``Table1_2``, ..."""

    pages = _paged(rows)
    return [
        sheet_package.Sheet(
            NAME if index == 1 else f"{NAME}_{index}",
            lambda page=page, index=index: _sheet(project, page, index, len(pages)),
        )
        for index, page in enumerate(pages, start=1)
    ]


def _sheet(project: str, page: Sequence[_Placed | str], index: int, total: int):
    from matplotlib.lines import Line2D

    figure = map_sheets.new_sheet()
    title = "JORC Code (2012) Table 1 criteria: the facts this package holds"
    map_sheets.titles(figure, project, title if total == 1 else f"{title} ({index} of {total})")
    for (x, _width), heading in zip(
        COLUMNS, ("Criterion", "Held in this package", "Source"), strict=True
    ):
        figure.text(x, TOP, heading, fontsize=SIZE + 0.4, fontweight="bold", va="top")
    rule = TOP - 1.35 * _LINE
    figure.add_artist(Line2D([0.04, 0.96], [rule, rule], color="#444444", linewidth=0.6))
    y = _START
    for item in page:
        if isinstance(item, str):
            figure.text(
                0.04, y - 0.3 * _LINE, item, fontsize=SIZE + 1.2, fontweight="bold", va="top"
            )
            y -= _HEADING
            continue
        if item.criterion:
            top = y + 0.25 * _LINE
            figure.add_artist(Line2D([0.04, 0.96], [top, top], color="#d0d0d0", linewidth=0.4))
        for (x, _width), lines, colour in zip(
            COLUMNS,
            (item.criterion, item.statement, item.source),
            ("#111111", "#222222", "#555555"),
            strict=True,
        ):
            for number, line in enumerate(lines):
                figure.text(x, y - number * _LINE, line, fontsize=SIZE, va="top", color=colour)
        y -= item.lines * _LINE + _GAP
    map_sheets.wrapped(
        figure,
        [
            "Each row gives what this package and the runs it draws record for the criterion of "
            "Table 1 of the JORC Code (2012 Edition), with the run or file it comes from; "
            f"tables/{NAME}.csv holds the same rows."
        ],
        x=0.04, y=0.07, width=230, bottom=0.04, size=6.6,
    )  # fmt: skip
    return figure


# ---- words ---------------------------------------------------------------------------------------
def line_out_skill_text(skill, survey: str) -> str:
    """What a leave-one-line-out skill (``magnetics.interpretation._cv_metrics``) says of ``survey``'s grid between its
    lines, as a sentence for a sheet's notes; empty where no skill was recorded."""

    if skill is None or not np.isfinite(float(skill)):
        return ""
    if float(skill) <= 0:
        return (
            f" The {survey} grid predicts a withheld line no better than the survey's mean "
            "does: between its lines it is interpolation, not measurement."
        )
    return (
        f" The {survey} grid explains {100 * float(skill):.0f} % of a withheld line's "
        "variation about the survey's mean."
    )


def _number(value, digits: int = 0) -> str:
    return f"{float(value):,.{digits}f}"


def _of(count, singular: str, plural: str | None = None) -> str:
    """``1 sample``, ``2 samples``."""

    return f"{int(count):,} {singular if int(count) == 1 else plural or singular + 's'}"


def _plain(value) -> str:
    """A limit or level as written: ``0.001``, ``0.5``, ``10``, ``10,000``."""

    number = float(value)
    return f"{number:,.0f}" if abs(number) >= 1e5 else f"{number:,g}"


def _counts(counts: Mapping[str, Any]) -> str:
    """Counts by what they count, as the run wrote it: ``6 pass, 2 unassessable``."""

    return ", ".join(
        f"{int(count):,} {str(name).replace('_', ' ').lower()}"
        for name, count in counts.items()
        if count
    )


def _listed(items: Iterable[str]) -> str:
    return ", ".join(str(item) for item in items)


def _bearing(geometry) -> float | None:
    """The grid bearing of a line from its first point to its last, as an axis (0-180
    degrees); ``None`` for a line of no length."""

    import shapely

    coordinates = shapely.get_coordinates(geometry)
    if len(coordinates) < 2:
        return None
    east, north = coordinates[-1, :2] - coordinates[0, :2]
    if east == 0 and north == 0:
        return None
    return float(np.degrees(np.arctan2(east, north)) % 180.0)


def _mean_axis(bearings: Sequence[float]) -> float:
    """The mean of axes (0-180 degrees): their doubled angles averaged as directions and
    halved, so lines at 179 and 1 degrees average to 0, not to 90."""

    doubled = np.radians(2.0 * np.asarray(bearings, float))
    return float(np.degrees(np.arctan2(np.sin(doubled).sum(), np.cos(doubled).sum())) / 2 % 180)


def _axis_words(bearing: float) -> str:
    """An axis in whole degrees both ways along it: ``090-270 degrees (grid)``; an axis a
    hair short of 180 degrees reads as north, ``000-180``."""

    axis = round(bearing) % 180
    return f"{axis:03d}-{axis + 180:03d} degrees (grid)"


def _nearest_spacing(easting, northing) -> tuple[int, float | None]:
    """The distinct positions among ``easting``, ``northing`` and their station spacing, the
    median distance from each to the nearest other one, as the zonation measures it
    (``zonation.nearest_spacing``); ``None`` with fewer than two. Samples sharing a position
    count once, so a repeat at one station does not read as a spacing of nothing."""

    from mining_pipeline.core.geochemistry.zonation import nearest_spacing

    points = np.unique(np.c_[np.asarray(easting, float), np.asarray(northing, float)], axis=0)
    points = points[np.isfinite(points).all(axis=1)]
    if len(points) < 2:
        return len(points), None
    return len(points), nearest_spacing(points)


# ---- geochemistry --------------------------------------------------------------------------------
_KINDS = {"crm": "reference material", "blank": "blank", "field_duplicate": "field duplicate"}
#: How a sample register's kinds of sample are counted.
_REGISTERED = {"field": "routine sample", "crm": "reference material"}


def geochemistry(
    populations: Sequence[Any],
    *,
    epsg: int,
    elements: Sequence[str],
    stem: str,
    files: Sequence[Any] = (),
    geology: Sequence[Any] = (),
    zonation: Any = None,
) -> list[Row]:
    """The rows of a geochemistry package: what each population's run recorded of its samples,
    controls, duplicates, positions and fences, the pXRF-against-laboratory comparison, and the
    zonation run where one is drawn. ``populations`` are ``geochemistry_package.Population``,
    ``elements`` the elements mapped and ``stem`` the package's file stem."""

    rows = common(epsg, files=files, sources_name=f"{stem}_Sources.csv", geology=geology)
    names = {p.key.split("/", 1)[1]: p.name for p in populations if p.key.startswith("assay/")}
    for population in populations:
        rows += _population(population, elements, names)
    gpkg = f"{stem}.gpkg"
    rows += [
        fact(
            DIAGRAMS,
            "Sheets: a plan of every sample by population; each population's mapped elements "
            f"({_listed(elements)}) as maps, detected results coloured by value, results above "
            "the fence ringed and results below detection drawn hollow; each population's "
            "reference materials and duplicates of the mapped elements. The QGIS project "
            f"{stem}.qgz draws each mapped element of each population on its sheet's colours.",
            "this package's sheets",
        ),
        fact(
            BALANCED,
            "Every sample of each population is drawn on the plan and its element maps and "
            f"listed in {gpkg} with each element's value, censoring, detection limit and fence "
            "verdict: " + "; ".join(f"{p.name} {len(p.samples):,}" for p in populations) + ".",
            gpkg,
        ),
    ]
    if zonation is not None:
        rows += _zonation(zonation)
    return complete(rows)


def _population(p: Any, elements: Sequence[str], names: Mapping[str, str]) -> list[Row]:
    laboratory = p.key.startswith("assay/")
    run = f"{'assays' if laboratory else 'pxrf'}.process run {p.run_id}"
    record = p.record
    rows = _laboratory(p, run) if laboratory else _pxrf(p, run)
    rows += _duplicates(p, run, laboratory)
    rows += _controls(p, run, laboratory)
    if len(p.accuracy):
        rows += _accuracy(p, run, elements, names)
    rows += _held_out(p, run, elements)
    count, spacing = _nearest_spacing(p.samples.easting, p.samples.northing)
    if spacing is not None:
        rows.append(
            fact(
                SPACING,
                f"{p.name}: {_of(len(p.samples), 'sample')} at {_of(count, 'position')}; the "
                f"median distance from a position to the nearest other one is {spacing:,.0f} m.",
                f"{run}, sample positions",
            )
        )
    fenced = p.fences[pd.to_numeric(p.fences.threshold_ppm, errors="coerce").notna()]
    if len(fenced):
        listed = "; ".join(
            f"{row.element} {map_sheets.format_value(float(row.threshold_ppm))}"
            + (f" ({row.method})" if isinstance(row.method, str) and row.method else "")
            for row in fenced.itertuples()
        )
        rows.append(
            fact(
                AGGREGATION,
                f"{p.name}: anomaly fences in ppm, each the Tukey upper fence of the logarithms "
                f"of the population's results of one element and method: {listed}.",
                f"{run}, {'Assay_Fences.csv' if laboratory else 'pXRF_thresholds.csv'}",
            )
        )
    if not laboratory and record.get("samples") is not None:
        rows.append(
            fact(
                AGGREGATION,
                f"{p.name}: each sample carries, element by element, the mean of its detected "
                "readings.",
                f"{run}, pXRF_samples.csv",
            )
        )
    return rows


def _laboratory(p: Any, run: str) -> list[Row]:
    record, summary = p.record, f"{run}, Assay_Summary.json"
    register = Path(str((record.get("register") or {}).get("path") or "")).name
    located = record.get("routine_located", len(p.samples))
    rows = []
    text = f"{p.name}, {p.method}: {_of(located, 'routine sample')} located"
    if register:
        text += f", typed and placed by the sample register {register}"
    if record.get("kinds"):
        kinds = _listed(
            _of(count, _REGISTERED.get(kind, kind.replace("_", " ")))
            for kind, count in record["kinds"].items()
        )
        text += f"; the register lists {kinds}"
    rows.append(fact(SAMPLING, text + ".", summary))
    certificates = []
    for item in record.get("certificates") or []:
        dates = _listed(
            f"{when} {item[when]}" for when in ("received", "reported") if item.get(when)
        )
        certificates.append(f"{item.get('job')}" + (f" ({dates})" if dates else ""))
    methods = [_method(element, item) for element, item in (record.get("elements") or {}).items()]
    if certificates or methods:
        rows.append(
            fact(
                QUALITY,
                f"{p.name}: laboratory certificates {_listed(certificates)}. Methods: "
                f"{_listed(methods)}.",
                summary,
            )
        )
    if len(p.batches):
        jobs = "; ".join(
            f"{job}: {_counts(group.status.value_counts().to_dict())}"
            for job, group in p.batches.groupby("job", sort=True)
        )
        rows.append(
            fact(
                QUALITY,
                f"{p.name}: each batch's status for every element and method its samples were "
                f"analysed by, as its judging controls set it: {jobs}.",
                f"{run}, Assay_QC_Batches.csv",
            )
        )
    for item in record.get("ore_grade_reassays") or []:
        replaced = _listed(f"{r.get('method')} {r.get('raw_value')}" for r in item["replaces"])
        rows.append(
            fact(
                VERIFICATION,
                f"{p.name}: {item['sample_id']} {item['element']} is taken from the ore-grade "
                f"re-assay by {item['method']} (job {item['job']}), "
                f"{map_sheets.format_value(item.get('value_ppm'))} ppm, in place of {replaced}.",
                summary,
            )
        )
    if record.get("set_aside_samples"):
        rows.append(
            fact(
                VERIFICATION,
                f"{p.name}: laboratory samples set aside whole, each with its reason in "
                f"Assay_Set_Aside.csv: {_listed(record['set_aside_samples'])}.",
                f"{run}, Assay_Set_Aside.csv",
            )
        )
    rewrite = (record.get("register") or {}).get("laboratory_id_rewrite") or {}
    if rewrite.get("respelled"):
        rows.append(
            fact(
                VERIFICATION,
                f"{p.name}: {_of(len(rewrite['respelled']), 'laboratory id')} respelled by the "
                f"register's declared rewrite of {rewrite.get('pattern')} to "
                f"{rewrite.get('replacement')}.",
                summary,
            )
        )
    if register:
        rows.append(
            fact(
                LOCATION,
                f"{p.name}: each routine sample is placed by its position in the sample register "
                f"{register} ({located:,} located).",
                summary,
            )
        )
    return rows


def _method(element: str, item: Mapping[str, Any]) -> str:
    """An element's laboratory method as the run recorded it: the unit its certificates report
    and its detection limit and ceiling, each one value or the range of those stated."""

    def limit(value) -> str | None:
        if isinstance(value, list):
            return "-".join(_plain(v) for v in (min(value), max(value))) if value else None
        return None if value is None else _plain(value)

    parts = [f"reported in {item['reported_unit']}"] if item.get("reported_unit") else []
    low, high = limit(item.get("lower_detection_ppm")), limit(item.get("upper_detection_ppm"))
    if low is not None and high is not None:
        parts.append(f"{low} to {high} ppm")
    return f"{element} by {item.get('method')}" + (f" ({', '.join(parts)})" if parts else "")


def _pxrf(p: Any, run: str) -> list[Row]:
    record, provenance = p.record, f"{run}, pXRF_Provenance.json"
    rows = []
    if record.get("samples") is None:
        rows.append(
            fact(
                SAMPLING,
                f"{p.name}, {p.method}: {len(p.samples):,} samples.",
                f"{run}, pXRF_samples.csv",
            )
        )
        return rows
    sources = _listed(
        f"{item['file']} ({_of(item['readings'], 'reading')})"
        if item.get("readings") is not None
        else item["file"]
        for item in record.get("sources") or []
    )
    text = f"{p.name}, {p.method}: {_of(record['samples'], 'sample')}"
    if record.get("readings") is not None:
        text += f"; the run read {_of(record['readings'], 'reading')}"
    rows.append(fact(SAMPLING, text + (f" from {sources}." if sources else "."), provenance))
    inserted = [item for item in record.get("insertion") or [] if item.get("inserted")]
    if inserted:
        listed = _listed(
            _of(item["inserted"], _KINDS.get(str(item["control_kind"]), str(item["control_kind"])))
            + (
                f" ({float(item['rate_pct']):.1f} % of {_of(item['primaries'], 'primary sample')})"
                if item.get("primaries")
                else ""
            )
            for item in inserted
        )
        rows.append(
            fact(QUALITY, f"{p.name}: controls inserted: {listed}.", f"{run}, pXRF_insertion.csv")
        )
    located = record.get("coordinates") or {}
    if located:
        kinds = _listed(
            f"{count:,} as {source.replace('_', ' and ')}" for source, count in located.items()
        )
        text = f"{p.name}: "
        if record.get("readings") is not None:
            text += f"{sum(located.values()):,} of {_of(record['readings'], 'reading')} "
        else:
            text += f"{_of(sum(located.values()), 'reading')} "
        rows.append(
            fact(
                LOCATION,
                text + f"carry the position recorded with them: {kinds}.",
                f"{run}, pXRF_readings.csv",
            )
        )
    return rows


def _duplicates(p: Any, run: str, laboratory: bool) -> list[Row]:
    pairs = p.duplicates
    if not len(pairs):
        return []
    parts = []
    for kind, group in pairs.groupby("comparison_kind", sort=True):
        samples = len(group[["original_id", "duplicate_id"]].dropna().drop_duplicates())
        rpd = pd.to_numeric(group.rpd_pct, errors="coerce").dropna()
        text = (
            f"{str(kind).replace('_', ' ')}s: {_of(samples, 'sample')} paired, "
            f"{_of(len(group), 'element result')}"
        )
        if len(rpd):
            text += f", median relative difference {rpd.median():.1f} %"
        verdicts = _counts(group.verdict.astype(str).value_counts().to_dict())
        parts.append(text + (f" ({verdicts})" if verdicts else ""))
    return [
        fact(
            SUBSAMPLING,
            f"{p.name}: {'; '.join(parts)}.",
            f"{run}, {'Assay_QC_Duplicates.csv' if laboratory else 'pXRF_duplicates.csv'}",
        )
    ]


def _controls(p: Any, run: str, laboratory: bool) -> list[Row]:
    controls = p.controls
    if not len(controls):
        return []
    insertions = {
        code: item.get("insertions") for code, item in (p.record.get("controls") or {}).items()
    }
    parts = []
    for (kind, code), group in controls.groupby(["kind", "code"], sort=True):
        # A result the run says judges nothing (a certified level within the detection limit's
        # reach) keeps its verdict in the run's table but is counted apart here, as the
        # package's summary sheet counts it.
        judging = group[group.judges.astype(bool)]
        text = f"{_KINDS.get(str(kind), str(kind))} {code}"
        if insertions.get(str(code)):
            text += f" ({_of(insertions[str(code)], 'insertion')})"
        text += f": {_of(len(group), 'result')}"
        verdicts = _counts(judging.verdict.astype(str).value_counts().to_dict())
        if verdicts:
            text += f", {verdicts}"
        if len(group) > len(judging):
            text += f", {len(group) - len(judging):,} judging nothing"
        parts.append(text)
    return [
        fact(
            QUALITY,
            f"{p.name}: controls, with the run's verdict on each result: {'; '.join(parts)}.",
            f"{run}, "
            + ("Assay_QC_Controls.csv" if laboratory else "pXRF_crm.csv and pXRF_blanks.csv"),
        )
    ]


def _accuracy(p: Any, run: str, elements: Sequence[str], names: Mapping[str, str]) -> list[Row]:
    from mining_pipeline.core.geochemistry.pxrf_accuracy import WINDOW

    order = {element: index for index, element in enumerate(elements)}
    rows = []
    for laboratory, block in p.accuracy.groupby("laboratory_population", sort=False):
        block = block[block.element.isin(order)].sort_values(
            "element", key=lambda column: column.map(order), kind="stable"
        )
        parts = []
        for row in block.to_dict("records"):
            text = f"{row['element']}"
            if isinstance(row.get("method"), str):
                text += f" ({row['method']})"
            text += f" {_of(row['pairs'], 'pair')}"
            ratio = pd.to_numeric(row.get("pxrf_over_laboratory"), errors="coerce")
            if pd.notna(ratio):
                text += (
                    f", pXRF / laboratory {ratio:.2f}, {row['within_window']:.0%} within "
                    f"{WINDOW:.0%} as read and {row['within_window_after_factor']:.0%} after one "
                    f"factor, rank correlation {row['rank_correlation']:.2f}"
                )
            r = pd.to_numeric(row.get("r"), errors="coerce")
            if pd.notna(r):
                scale = " on logarithms" if row.get("regression_scale") == "log10" else ""
                low = pd.to_numeric(row.get("r_low"), errors="coerce")
                high = pd.to_numeric(row.get("r_high"), errors="coerce")
                interval = (
                    f", 95 % interval {low:.2f} to {high:.2f}"
                    if pd.notna(low) and pd.notna(high)
                    else ""
                )
                marginal = str(row.get("marginal")).strip().casefold() == "true"
                text += f", r {r:.2f} (r2 {r * r:.2f}{interval}){scale}" + (
                    ", marginal" if marginal else ""
                )
            parts.append(text)
        if parts:
            name = names.get(str(laboratory), str(laboratory))
            rows.append(
                fact(
                    VERIFICATION,
                    f"{p.name} against the laboratory population {name}, the same samples: "
                    f"{'; '.join(parts)}.",
                    f"{run}, pXRF_laboratory_accuracy.csv (assays.process run {p.compared_with})",
                )
            )
    return rows


def _held_out(p: Any, run: str, elements: Sequence[str]) -> list[Row]:
    """The elements of a pXRF population its run's laboratory gate holds out, with why."""

    held = {element: reason for element, reason in p.excluded.items() if element in elements}
    if not held:
        return []
    return [
        fact(
            VERIFICATION,
            f"{p.name}: held out of the fences and maps by the laboratory gate, kept in the "
            "tables: "
            + "; ".join(f"{element}: {reason}" for element, reason in held.items())
            + ".",
            f"{run}, pXRF_element_gate.csv",
        )
    ]


def _zonation(run: Any) -> list[Row]:
    source = f"interpretation.geochemical-zonation run {run.run_id}"
    rows = []
    surfaces = [
        f"{population.label}: "
        + _listed(s.quantity.name.replace("_", "/") for q, s in run.mapped if q is population)
        for population in run.populations
        if any(q is population for q, _ in run.mapped)
    ]
    if surfaces:
        indexed = _listed(population.label for population in run.indexed())
        rows.append(
            fact(
                OTHER_DATA,
                f"Geochemical zonation, mapped surfaces: {'; '.join(surfaces)}"
                + (f"; proximity index of {indexed}." if indexed else "."),
                source,
            )
        )
    traces = run.traces
    if len(traces):
        collars = _listed(
            f"{row.hole_id} ({_number(row.collar_easting)} E, {_number(row.collar_northing)} N)"
            for row in traces.itertuples()
        )
        rows.append(
            fact(
                DRILL_HOLES,
                f"Holes drawn in the zonation section, with their collars: {collars}.",
                f"{source}, hole traces",
            )
        )
    classes = ((run.summary.get("affinity") or {}).get("intervals_by_class")) or {}
    if classes:
        rows.append(
            fact(
                LOGGING,
                "Intrusive intervals screened for their affinity, by logged class: "
                f"{_counts(classes)}.",
                f"{source}, summary",
            )
        )
    return rows


# ---- magnetics -----------------------------------------------------------------------------------
#: The terrain a magnetics run took its readings' heights above ground from, by its record.
_TERRAIN = {
    "dem": "the declared DEM",
    "dem+drape-derived": "the declared DEM, and where it holds no value the terrain derived from "
    "the flight's own altitudes",
}


def magnetics(c: Any, *, files: Sequence[Any] = (), sources_name: str) -> list[Row]:
    """The rows of a magnetics package from its context (``magnetics_package._Context``): the
    run's survey, corrections, levelling, gridding and interpretation records."""

    from mining_pipeline.core.magnetics.interpretation import grid_product

    run, m, g = c.run, c.run.metrics, c.run.ground_metrics
    settings = run.manifest.get("settings") or {}
    source = f"magnetics.process run {run.run_id}, {run.manifest_path.name}"
    rows = common(c.epsg, files=files, sources_name=sources_name, geology=c.geology)
    airborne, ground = run.lines.get("airborne"), run.lines.get("ground")
    if airborne is not None:
        roles = airborne["line_role"].value_counts() if "line_role" in airborne else {}
        blocks = run.coverage.get("airborne")
        text = (
            f"UAV magnetic survey: {_of(len(airborne), 'flight line')} "
            f"({int(roles.get('production', 0)):,} production and {int(roles.get('tie', 0)):,} "
            f"tie) in {_of(0 if blocks is None else len(blocks), 'block')}"
        )
        if m.get("observations_10hz") is not None:
            text += f", {_of(m['observations_10hz'], 'reading')} at 10 Hz"
        if m.get("median_agl_m") is not None:
            text += f", flown a median {_number(m['median_agl_m'])} m above ground"
        rows.append(fact(SAMPLING, text + ".", source))
    if ground is not None:
        readings = m.get("ground_observations") or g.get("retained_line_observations")
        text = (
            f"Walking magnetic survey: {_of(len(ground), 'line')} in "
            f"{_of(ground['block_id'].nunique(), 'block')}"
        )
        if readings is not None:
            text += f", {_of(readings, 'reading')}"
        if settings.get("ground_sensor_height_m") is not None:
            text += f", the sensor {_number(settings['ground_sensor_height_m'], 1)} m above ground"
        rows.append(fact(SAMPLING, text + ".", source))
    read = Counter(
        str(item.get("role"))
        for item in run.manifest.get("sources") or ()
        if item.get("role") and item.get("role") != "not read"
    )
    if read:
        rows.append(fact(SAMPLING, f"Files the run read, by kind: {_counts(read)}.", source))
    if m.get("terrain_source"):
        terrain = _TERRAIN.get(str(m["terrain_source"]), str(m["terrain_source"]))
        rows.append(
            fact(LOCATION, f"Heights above ground: the readings' heights over {terrain}.", source)
        )
    # The blocks' coverage and survey lines are layers of the run's campaign GeoPackage.
    layers = (
        f"magnetics.process run {run.run_id}, {run.prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    )
    for scope in ("airborne", "ground"):
        frame = run.coverage.get(scope)
        if frame is None:
            continue
        survey = magnetics_package_layers.SURVEYS[scope]
        for row in frame.sort_values("block_id").to_dict("records"):
            text = f"{row['block_id']} ({survey}): {_of(row.get('line_count') or 0, 'line')}"
            if pd.notna(row.get("line_spacing_m")):
                text += f" {_number(row['line_spacing_m'])} m apart"
            rows.append(
                fact(SPACING, f"{text}, over {row['geometry'].area / 1e4:,.0f} ha.", layers)
            )
        lines = run.lines.get(scope)
        if lines is None:
            continue
        if "line_role" in lines:
            lines = lines[lines["line_role"].astype(str).eq("production")]
        for block, group in lines.groupby("block_id", sort=True):
            bearings = [
                b for b in (_bearing(geometry) for geometry in group.geometry) if b is not None
            ]
            if bearings:
                rows.append(
                    fact(
                        ORIENTATION,
                        f"{block} ({survey}): the {'production ' if scope == 'airborne' else ''}"
                        f"lines bear {_axis_words(_mean_axis(bearings))}, the mean axis of "
                        f"{_of(len(bearings), 'line')} from first point to last.",
                        layers,
                    )
                )
    if m.get("base_corrected_observations") is not None:
        total = (m.get("base_corrected_observations") or 0) + (
            m.get("base_uncorrected_observations") or 0
        )
        records = m.get("base_source_count")
        text = (
            f"Diurnal correction: {int(m['base_corrected_observations']):,} of {int(total):,} UAV "
            "readings lie within "
            + (
                f"one of the run's {_of(records, 'base-station record')}"
                if records is not None
                else "a base-station record"
            )
        )
        if g.get("base_coverage_fraction") is not None:
            text += f"; walking readings {float(g['base_coverage_fraction']):.0%}"
        rows.append(
            fact(QUALITY, text + ". The IGRF-14 field is removed at every reading.", source)
        )
    if m.get("crossover_count") is not None:
        levelling = (m.get("crossover_count") or 0) - (m.get("crossover_qa_only_count") or 0)
        text = (
            f"Tie-line levelling: {_of(m['crossover_count'], 'crossover')}, {int(levelling):,} "
            "of them within the height tolerance used for levelling"
        )
        if settings.get("crossover_height_tolerance_m") is not None:
            text += f" ({_number(settings['crossover_height_tolerance_m'])} m)"
        if m.get("crossover_rmse_before_nt") is not None:
            text += (
                f"; RMS crossover misfit {_number(m['crossover_rmse_before_nt'], 1)} nT before and "
                f"{_number(m.get('crossover_rmse_after_nt'), 1)} nT after levelling"
            )
        rows.append(fact(QUALITY, text + ".", source))
    if m.get("sensor_noise_p95_nt") is not None:
        rows.append(
            fact(
                QUALITY,
                f"Sensor noise: {_number(m['sensor_noise_p95_nt'], 2)} nT at the 95th percentile "
                "of the lines.",
                source,
            )
        )
    if m.get("lolo_lines") is not None:
        text = (
            f"Leave-one-line-out check: {_of(m['lolo_lines'], 'UAV line')} each left out of the "
            f"grid and compared with it, RMS difference {_number(m.get('lolo_rmse_nt'), 1)} nT"
        )
        if m.get("lolo_bias_nt") is not None:
            text += f" (bias {float(m['lolo_bias_nt']):+.2f} nT)"
        if g.get("grid_lolo_lines") is not None:
            text += (
                f"; {_of(g['grid_lolo_lines'], 'walking line')}, "
                f"{_number(g.get('grid_lolo_rmse_nt'), 1)} nT"
            )
        text += "." + line_out_skill_text(m.get("lolo_skill"), "UAV")
        text += line_out_skill_text(g.get("grid_lolo_skill"), "walking")
        rows.append(fact(VERIFICATION, text, source))
    if m.get("grid_spacing_m") is not None:
        heights = settings.get("upward_continuations_m") or []
        text = (
            f"Gridding: {_number(m['grid_spacing_m'])} m cells from equivalent sources predicted "
            "on a terrain-draped surface"
        )
        if m.get("rtp_inclination_deg") is not None:
            text += (
                f"; reduced to the pole at the IGRF-14 inclination of "
                f"{_number(m['rtp_inclination_deg'], 1)} degrees"
            )
        if heights:
            text += f"; upward continuations to {_listed(f'{h:g}' for h in heights)} m"
        rows.append(fact(AGGREGATION, text + ".", source))
    if m.get("merged_area_ha") is not None:
        rows.append(
            fact(
                AGGREGATION,
                f"Merged field: {_number(m['merged_area_ha'])} ha from "
                f"{int(m.get('merged_bins_airborne') or 0):,} UAV and "
                f"{int(m.get('merged_bins_ground') or 0):,} walking cells of readings.",
                source,
            )
        )
    grids = _listed(grid_product(name).title.lower() for name in c.quantities)
    areas = [d.name for d in c.details if d.scope is not None]
    text = (
        f"Sheets: the survey coverage and readings per hectare; the {c.licence_scope} field over "
        f"the licence: {grids}"
    )
    if areas:
        text += (
            f"; detail areas drawn from the survey block covering most of each: {_listed(areas)}, "
            "with the anomaly picks there and, on a flown block, the Euler solutions"
        )
    rows += [
        fact(DIAGRAMS, text + ".", "this package's sheets"),
        fact(
            BALANCED,
            "Each grid is drawn over the whole licence on its quantity's palette, its stretch "
            "stated beside its colour bar; the GeoTIFF of every sheet lies in rasters/.",
            "this package's sheets",
        ),
    ]
    if m.get("euler_solutions") is not None:
        from mining_pipeline.core.magnetics.euler import STRUCTURAL_INDEX_MEANING

        indices = _listed(
            f"N={index} ({STRUCTURAL_INDEX_MEANING.get(float(index), '')}) "
            f"{int(m[f'euler_si{index}_solutions']):,}, median "
            f"{_number(m.get(f'euler_si{index}_median_depth_m'))} m below ground"
            for index in (0, 1, 2, 3)
            if m.get(f"euler_si{index}_solutions") is not None
        )
        rows.append(
            fact(
                OTHER_DATA,
                f"Euler deconvolution: {_of(m['euler_solutions'], 'solution')}"
                + (f"; {indices}." if indices else "."),
                source,
            )
        )
    if m.get("anomaly_picks") is not None:
        rows.append(
            fact(
                OTHER_DATA,
                f"Anomaly picks: {int(m['anomaly_picks']):,}, "
                f"{int(m.get('anomaly_picks_high') or 0):,} of them high; a pick marks the centre "
                "of a magnetic anomaly on the grids.",
                source,
            )
        )
    return complete(rows)


# ---- DC/IP ---------------------------------------------------------------------------------------
def ip(c: Any, *, files: Sequence[Any] = (), sources_name: str) -> list[Row]:
    """The rows of an IP package from its context (``ip_package._Context``): each line's array,
    receiver, readings, error model, fits and depth of investigation as its run recorded them;
    for the IP 3-D package, each joint 3-D model's and each of its chargeability fits'."""

    from pyproj import CRS

    words = ip_package_outputs
    rows = common(c.epsg, files=files, sources_name=sources_name, geology=c.geology)
    if c.kind == words.VOLUMES:
        return complete(rows + _volume_package(c, words))
    for line in c.lines:
        meta, qc = line.metadata, line.metadata.get("qc", {})
        name = next((p.name for p in line.files if p.name.endswith("_Metadata_v01.json")), "")
        source = f"ip.process run {line.run_id}" + (f", {name}" if name else "")
        parts = [f"{meta['array']} array"] if meta.get("array") else []
        if meta.get("electrodes") is not None:
            parts.append(
                f"{_of(meta['electrodes'], 'electrode')} "
                f"{_number(meta.get('electrode_spacing_m') or 0)} m apart"
            )
        text = f"{line.line_id}: {', '.join(parts)}" + (" over" if parts else "")
        text += f" {line.length_m:,.0f} m"
        if line.support.get("instrument"):
            text += f"; receiver {line.support['instrument']}"
        if line.support.get("acquired_local"):
            text += f", recorded {line.support['acquired_local']}"
        rows.append(fact(SAMPLING, text + ".", source))
        quality = [words.reading_words(qc)] if qc else []
        labels = [item.get("label") for item in meta.get("chargeability_definition") or []]
        if any(labels):
            quality.append(f"Chargeability: {_listed(label for label in labels if label)}.")
        quality += _error_model(meta)
        if line.reciprocity.get("observations"):
            quality.append(
                f"Reciprocals: {int(line.reciprocity.get('paired_observations') or 0):,} of "
                f"{int(line.reciprocity['observations']):,} readings have a measured reciprocal."
            )
        if quality:
            rows.append(fact(QUALITY, f"{line.line_id}: " + " ".join(quality), source))
        located = []
        if meta.get("station_crs"):
            located.append(f"stations located in {CRS.from_user_input(meta['station_crs']).name}")
        if meta.get("terrain_source"):
            located.append(f"ground from {Path(str(meta['terrain_source'])).name}")
        if meta.get("vertical_datum"):
            located.append(f"heights above {meta['vertical_datum']}")
        if located:
            rows.append(fact(LOCATION, f"{line.line_id}: {'; '.join(located)}.", source))
        if meta.get("max_separation_m") is not None:
            rows.append(
                fact(
                    SPACING,
                    f"{line.line_id}: electrodes {_number(meta.get('electrode_spacing_m') or 0)} m "
                    f"apart, readings to {_number(meta['max_separation_m'])} m between current "
                    "and potential electrodes.",
                    source,
                )
            )
        bearing = _bearing(line.trace)
        if bearing is not None:
            rows.append(
                fact(
                    ORIENTATION,
                    f"{line.line_id} bears {_axis_words(bearing)}, from its first station to its "
                    "last.",
                    f"{source} (stations)",
                )
            )
        if np.isfinite(line.chargeable_mv_v):
            floor = (meta.get("settings") or {}).get("chargeable_min_mv_v")
            rule = (
                f", the higher of {float(floor):g} mV/V and the line's 90th percentile inside its "
                "IP depth of investigation"
                if floor is not None
                else ""
            )
            rows.append(
                fact(
                    AGGREGATION,
                    f"{line.line_id}: chargeable threshold {line.chargeable_mv_v:.1f} mV/V{rule}; "
                    "the chargeable stretches are where the section reaches it.",
                    source,
                )
            )
        bases = (meta.get("depth_of_investigation") or {}).get("basis")
        bases = bases if isinstance(bases, dict) else {}
        rows.append(
            fact(
                OTHER_DATA,
                f"{line.line_id}: 2.5-D inversion, DC to a bounded log-conductivity model and then "
                "the chargeability with that conductivity fixed. DC fit: "
                f"{words.fit_words(meta.get('dc', {}))}; IP fit: "
                f"{words.fit_words(meta.get('ip', {}))}. Depth of investigation: chargeability "
                f"by its {words.DOI_WORDS.get(str(bases.get('ip')), 'judged')} index, "
                f"resistivity by its {words.DOI_WORDS.get(str(bases.get('dc')), 'judged')} "
                f"index, each at or below {line.doi_threshold:g}.",
                source,
            )
        )
    for note in words.declared_notes(c):
        rows.append(fact(VERIFICATION, note, "ip.process run records (quality control)"))
    for note in words.repeat_notes(c):
        rows.append(fact(VERIFICATION, note, "ip.process run records (line support)"))
    area_names = [name for name, _, _, _ in c.areas]
    text = (
        "Sheets: a summary of the lines and their fits; a plan of every line on the licence; "
        "each line's chargeability and resistivity sections"
    )
    if area_names:
        text += f"; each detail area's plan and sections at one scale ({_listed(area_names)})"
    rows += [
        fact(DIAGRAMS, text + ".", "this package's sheets"),
        fact(
            BALANCED,
            "Every inverted line of the runs is drawn in section, each on its own stretch over "
            "the 2nd-98th percentiles of its cells inside its depth of investigation, the "
            "stretch stated beside its colour bar.",
            "this package's sheets",
        ),
    ]
    return complete(rows)


def _error_model(meta: Mapping[str, Any]) -> list[str]:
    settings, dc, ip_fit = meta.get("settings") or {}, meta.get("dc") or {}, meta.get("ip") or {}
    words = []
    if settings.get("dc_relative_error") is not None:
        text = f"DC uncertainty: {float(settings['dc_relative_error']):.0%} of |V/I|"
        if dc.get("noise_floor_ohm") is not None:
            text += f" with a floor of {map_sheets.format_value(dc['noise_floor_ohm'])} ohm"
        words.append(text + ".")
    if settings.get("ip_relative_error") is not None:
        text = f"IP uncertainty: {float(settings['ip_relative_error']):.0%} of the chargeability"
        if settings.get("ip_noise_floor_mv_v") is not None:
            floor = f"{float(settings['ip_noise_floor_mv_v']):g} mV/V"
            # A section holds one line, whose QC records the floor it took where its own
            # repeats gave one below the standard's (``quality.chargeability_floors``).
            recorded = (meta.get("qc") or {}).get("chargeability_noise_floor") or []
            if len(recorded) == 1 and recorded[0].get("basis") == "repeat_pairs":
                floor = f"{float(recorded[0]['floor_mv_v']):.2g} mV/V from the line's own repeats"
            text += f" plus the larger of the receiver's repeatability and {floor}"
        if ip_fit.get("uncertainty_mv_v_median") is not None:
            text += f", median {float(ip_fit['uncertainty_mv_v_median']):.2f} mV/V"
        words.append(text + ".")
    return words


def _volume_package(c: Any, words: Any) -> list[Row]:
    """Table 1's rows of the IP 3-D package: each model and fit, and its sheets."""

    rows = [row for volume in c.volumes for row in _volume(volume, words)]
    area_names = [name for name, _, _, _ in c.areas]
    text = (
        "Sheets: a plan of every line on the licence; each line's joint 3-D model beside its "
        "2.5-D sections; each model's depth slices, each chargeability fit's apart"
    )
    if area_names:
        text += f"; each detail area's plan ({_listed(area_names)})"
    return rows + [
        fact(DIAGRAMS, text + ".", "this package's sheets"),
        fact(
            BALANCED,
            "Every joint 3-D model is drawn at every depth its run wrote, each chargeability fit "
            "and the resistivity on one stretch each over its resolved cells not held at a "
            "bound, the stretch stated beside its colour bar.",
            "this package's sheets",
        ),
    ]


def _volume(volume: Any, words: Any) -> list[Row]:
    meta = volume.metadata
    source = f"ip.process run {volume.run_id}, IP_3D_Inversion_Metadata_v01.json"
    name = f"Joint 3-D model {volume.run_id}" + (
        f", chargeability fit of {_listed(volume.chargeability_lines)}" if volume.fits > 1 else ""
    )
    text = f"{name} of {_listed(volume.lines)}"
    if meta.get("method"):
        text += f": {meta['method']}"
    text += (
        f". DC fit: {words.fit_words(meta.get('dc', {}))}; IP fit: "
        f"{words.fit_words(meta.get('ip', {}))}. Depth of investigation: DOI index at or below "
        f"{volume.doi_threshold:g}"
    )
    if volume.slices:
        text += f"; depth slices at {_listed(f'{depth:g}' for depth in volume.slices)} m"
    rows = [fact(OTHER_DATA, text + ".", source)]
    alone = list(volume.resistivity_only)
    if alone:
        rows.append(
            fact(
                OTHER_DATA,
                f"{name}: {_listed(alone)} not in its chargeability, "
                + (
                    "each decay window being fitted on its own; "
                    if volume.fits > 1
                    else "inverted for resistivity only; "
                )
                + f"the chargeability is that of {_listed(volume.chargeability_lines)}.",
                source,
            )
        )
    if meta.get("footprint_basis"):
        rows.append(
            fact(
                SPACING,
                f"{name}: the ground its "
                f"{'chargeability ' if alone else ''}lines constrain is the "
                f"{meta['footprint_basis']}"
                + (
                    f"; for the resistivity, the ground all its lines constrain is the "
                    f"{meta['resistivity_footprint_basis']}"
                    if alone and meta.get("resistivity_footprint_basis")
                    else ""
                )
                + ".",
                source,
            )
        )
    separations = [
        f"{'-'.join(map(str, item['lines']))} {_number(item['nearest_m'])} m"
        for item in meta.get("line_separations_m") or []
        if item.get("lines") and item.get("nearest_m") is not None
    ]
    if separations:
        rows.append(
            fact(
                SPACING,
                f"{name}: nearest distance between its lines: {_listed(separations)}.",
                source,
            )
        )
    if np.isfinite(volume.chargeable_mv_v):
        rows.append(
            fact(
                AGGREGATION,
                f"{name}: chargeable threshold {volume.chargeable_mv_v:.1f} mV/V.",
                source,
            )
        )
    return rows


# ---- mineral systems -----------------------------------------------------------------------------
def mineral_systems(c: Any, *, files: Sequence[Any] = (), sources_name: str) -> list[Row]:
    """The rows of a mineral-system package from its context
    (``mineral_systems_sheets._Context``): the sensors, scenes and indicators the mapping read,
    its grid, its anomaly rule and its systems."""

    from mining_pipeline.core.remote_sensing.mineral_systems import SUMMARY_FILE

    s = c.summary
    source = f"interpretation.mineral-systems mapping, {SUMMARY_FILE}"
    rows = common(c.epsg, files=files, sources_name=sources_name)
    scenes: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for item in s["indicators"]:
        scenes.setdefault((str(item["sensor"]), str(item["scene"])), []).append(item)
    for (sensor, scene), items in sorted(scenes.items()):
        names = dict.fromkeys(str(item["indicator"]) for item in items)
        rows.append(
            fact(
                SAMPLING,
                f"{sensor}, scene {scene}: {_of(len(names), 'indicator')} ({_listed(names)}).",
                source,
            )
        )
        observed = "; ".join(
            f"{item['indicator']} ({item['group']}) {_of(item['valid_cells'], 'cell')} observed "
            f"in the area, anomalous above {map_sheets.format_value(item['threshold'])}"
            + (
                f" (noise {map_sheets.format_value(item['noise'])}, floor "
                f"{map_sheets.format_value(item['floor'])}, set by the {item['binding']}; "
                f"{_of(item['anomalous_cells'], 'cell')} anomalous)"
                if item.get("floor") is not None
                else ""
            )
            for item in items
        )
        rows.append(fact(QUALITY, f"{sensor}, scene {scene}: {observed}.", source))
    grid = s["grid"]
    rows.append(
        fact(
            SPACING,
            f"Every indicator is averaged onto one {grid['resolution_m']:g} m grid, "
            f"{int(grid['cells_in_area']):,} cells inside the area.",
            source,
        )
    )
    floor = (
        f" and above its featureless value plus {s['noise_multiple']:g} times its scene's noise"
        if s.get("noise_multiple")
        else ""
    )
    rows.append(
        fact(
            AGGREGATION,
            f"An indicator is anomalous in the top {100 - s['percentile']:g} % of its own values "
            f"inside the area{floor}; an indicator read on several dates where at least half of "
            "the dates observing a cell, and at least two, call it so; a mineral group is "
            "anomalous where any of its indicators is; a system's map counts its anomalous "
            "groups in each cell"
            + (", each absorption feature once" if s.get("features") else "")
            + ", and a candidate area is a connected patch where the count reaches the system's "
            f"minimum, of at least {_number(s.get('minimum_polygon_area_m2') or 0)} square metres.",
            source,
        )
    )
    if s.get("dry_vegetation"):
        screen = s["dry_vegetation"]
        rows.append(
            fact(
                QUALITY,
                f"Dry vegetation: {_listed(screen['masks'])} are read only where the same "
                f"scene's {screen['product']} stays within its floor. {screen['unscreened']}",
                source,
            )
        )

    def chance(item: Mapping[str, Any]) -> str:
        record = item.get("coverage") or {}
        if record.get("null_percentile") is None:
            return ""
        return (
            f"; coverage {record['coverage']:.4f} of the observed area against a chance median "
            f"of {record['null_median']:.4f} (above {record['null_percentile']:g} % of shifted "
            "sets)"
        )

    systems = _listed(
        f"{item['label']}: {_of(item['candidates'], 'candidate area')} "
        f"({_of(len(item['groups']), 'group')}, at least {item['minimum_groups']} anomalous"
        f"{chance(item)})"
        for item in s["systems"].values()
    )
    rows.append(
        fact(
            OTHER_DATA,
            f"Mineral-system library {s['library']['version']}. {systems}. "
            + (
                str(s["silica_trend_null"]["reading"])
                if s.get("silica_trend_null")
                else f"{_of(s.get('silica_trends') or 0, 'elongate silica anomaly', 'elongate silica anomalies')}."
            ),
            source,
        )
    )
    zones = c.layers.get("assemblage_ranking")
    ranked = zones is not None and len(zones) > 0
    drawn = [
        *(["the deposit-type ranking of the area's zones"] if ranked else []),
        "one map per system with its groups anomalous and its candidate areas",
        *(["the silica anomalies and their trends"] if ("group", "silica") in c.rasters else []),
        "the mineral-group maps",
        *([f"each detail area ({_listed(name for name, _ in c.details)})"] if c.details else []),
        *(["the table of every ranked zone"] if ranked else []),
    ]
    rows.append(fact(DIAGRAMS, f"Sheets: {'; '.join(drawn)}.", "this package's sheets"))
    balanced = (
        "Every cell of each system and group map is drawn: counts short of a system's minimum "
        "faint and cells no indicator observes grey."
    )
    if ranked:
        balanced += (
            f" Every ranked zone ({len(zones):,}) is listed on the Zones sheets and in "
            "tables/zones.csv."
        )
    null = s.get("null")
    if null and ranked:
        balanced += (
            f" Against {null['shifts']} random shifts of the feature maps, "
            f"{null['zones_above_null_p95']} of {null['zones']} zones have a best share above "
            "the 95th percentile of the zones chance draws"
            + (
                f", where chance alone would put {null['zones_expected_above_null_p95']:g}"
                if null.get("zones_expected_above_null_p95") is not None
                else ""
            )
            + f"; chance draws {null['null_zones_median']:g} zones in the median set."
        )
    rows.append(fact(BALANCED, balanced, "this package's sheets"))
    return complete(rows)
