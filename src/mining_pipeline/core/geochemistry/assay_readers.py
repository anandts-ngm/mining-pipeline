"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.geochemistry.elements import ELEMENT_SYMBOLS
from mining_pipeline.core.geochemistry.units import ppm_per_unit

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd


class AssayLabError(Exception):
    """The file is not a readable SGS certificate."""


class NotAnSgsCertificate(AssayLabError):
    """The file was nominated by its name alone and has no certificate structure at all.

    A folder of certificates also holds working copies that carry a job number in their
    filename - a merge of four jobs, a submission list - and those are not damaged
    certificates to be repaired but files that were never certificates. Callers that must
    fail on a certificate they cannot read can still skip these, which is the difference
    between "this laboratory result is unreadable" and "this is not a laboratory result".
    """


#: The unit spellings an SGS certificate writes. Any other unit keeps its native value only.
_SGS_UNITS = frozenset({"ppm", "ppb", "%", "pct"})


_ANALYTE = re.compile(r"^(?P<element>[A-Z][a-z]?)(?:\((?P<variant>\w+)\))?$")


_NUMBER = re.compile(r"^[<>]?\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")

#: A screen fire assay ("screened metallics", SGS Geochemistry Guide 2026, p. 33: GO_FAS30K and
#: GO_FAS50K screen 500 g, the M and V codes 1,000 g and more, with 30 or 50 g fire-assay
#: charges; the certificate writes the code without ``GO_``). SGS screens the pulp at a stated
#: size (SCR32 at Buduunkhad, 75 um), weighs the fractions, assays the entire plus fraction and
#: the undersize in duplicate, and reports each fraction's weight and gold and the total gold
#: content calculated from them, ``Au(Calc)``. That total is the sample's gold.
_SCREEN_FIRE_METHOD = re.compile(r"^(?:GO_)?FAS\d{2}[A-Z]$")
_SCREENING_METHOD = re.compile(r"^SCR\d+$")
#: ``Au(Calc)``, ``Wt(Total)``: the whole sample.
_SCREEN_TOTAL = re.compile(r"^(?P<quantity>[A-Z][a-z]?)\((?:Calc|Total)\)$")
#: ``Au(+75)``, ``Wt(-75)``, and the undersize's duplicate assays ``Au-75 (1)``, ``Au-75 (2)``.
_SCREEN_FRACTION = re.compile(
    r"^(?P<quantity>[A-Z][a-z]?)"
    r"(?:\((?P<size>[+-]\d+)\)|(?P<repeated>[+-]\d+)\s*\((?P<assay>\d+)\))$"
)
#: A screening column naming its fraction, ``+75µm`` or ``-75um``.
_SCREEN_SIZE = re.compile(r"^(?P<size>[+-]\d+)\s*(?:µm|um)$")


@dataclass(frozen=True)
class Analyte:
    """One certificate column: what was measured, how, and between which limits.

    ``label`` is the laboratory's column name where the analyte is named otherwise: a screen
    fire assay's calculated total ``Au(Calc)`` is the analyte ``Au``, and a column the
    certificate repeats under one method in another unit takes its unit into its name.
    ``screen_fraction`` says which part of a screened sample a screen fire assay's column
    weighs or assays (``total``, ``+75 um``, ``-75 um``, ``-75 um assay 1``).
    """

    name: str
    element: str | None
    variant: str
    method: str
    unit: str
    lower_detection_ppm: float | None
    upper_detection_ppm: float | None
    label: str = ""
    screen_fraction: str = ""

    @property
    def is_concentration(self) -> bool:
        return self.element is not None and ppm_per_unit(self.unit, accepted=_SGS_UNITS) is not None


@dataclass(frozen=True)
class SgsCertificate:
    """One certificate: its identity, its column contract, and the tidy results.

    ``results`` is one row per sample per analyte: ``sample_id``, ``analyte``, ``element``,
    ``method``, ``value_ppm``, and three mutually exclusive flags - ``censored`` (below the
    lower limit, value held as that limit's ppm), ``over_limit`` (above the upper), and
    ``not_analysed``.
    """

    source: Path
    job: str
    batch: str
    received: str | None
    reported: str | None
    analytes: tuple[Analyte, ...]
    results: pd.DataFrame

    @property
    def sample_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.results["sample_id"]))


def _read_sgs_certificate(path: str | Path) -> SgsCertificate:
    """Parse one certificate CSV into its column contract and tidy results."""

    import pandas as pd

    path = Path(path)
    if path.suffix.casefold() == ".xlsx":
        try:
            with pd.ExcelFile(path) as workbook:
                source_sheet = workbook.sheet_names[0]
                frame = pd.read_excel(
                    workbook,
                    sheet_name=source_sheet,
                    header=None,
                    dtype=object,
                    keep_default_na=False,
                )
        except (OSError, ValueError) as exc:
            raise AssayLabError(f"{path.name} is not a readable SGS workbook") from exc
        rows = [
            ["" if value is None else str(value) for value in row]
            for row in frame.itertuples(index=False, name=None)
        ]
    else:
        source_sheet = "csv"
        # The lab exports cp1252 (µ appears in screen-size analytes); utf-8 refuses these bytes.
        rows = list(csv.reader(path.read_text(encoding="cp1252").splitlines()))
    if len(rows) < 8:
        raise NotAnSgsCertificate(f"{path.name} is too short to be an SGS certificate")

    identity_row = next((row for row in rows if row and row[0].strip()), None)
    if identity_row is None:
        raise NotAnSgsCertificate(f"{path.name} contains no certificate identity")
    job = (identity_row[0].split() or ["?"])[0]
    received = _dated(rows, "Received")
    reported = _dated(rows, "Reported")

    method_index = _row_starting(rows, "METHOD")
    if method_index < 0:
        raise NotAnSgsCertificate(f"{path.name} carries no METHOD row; not an SGS certificate")
    header_index = next(
        (
            index
            for index in range(method_index - 1, -1, -1)
            if rows[index] and any(cell.strip() for cell in rows[index])
        ),
        -1,
    )
    if header_index < 0:
        raise AssayLabError(f"{path.name} carries no analyte header before METHOD")
    names = rows[header_index]
    method = _labelled(rows, "METHOD", len(names))
    lower = _labelled(rows, "LDETECTION", len(names))
    upper = _labelled(rows, "UDETECTION", len(names))
    units = _labelled(rows, "UNITS", len(names))

    # Keyed by column position, never by analyte name. A certificate routinely carries the same
    # element twice under one name: copper by ICP in ppm to 10,000 and again by ore-grade AAS in
    # per cent to 40, gold by fire assay in ppb beside gold by AAS in ppm. Keying by name keeps
    # only the last such column, and every earlier one is then read through the wrong unit - a
    # 7,450 ppm copper becomes 7.45 per cent, which is 74,500,000 ppm.
    by_column: dict[int, Analyte] = {}
    for column in range(1, len(names)):
        name = names[column].strip()
        if not name:
            continue
        unit = units[column].strip()
        code = method[column].strip()
        analyte_name, element, variant, fraction = _identity(name, code)
        factor = ppm_per_unit(unit, accepted=_SGS_UNITS) if element else None
        by_column[column] = Analyte(
            name=analyte_name,
            element=element,
            variant=variant,
            method=code,
            unit=unit,
            lower_detection_ppm=_limit(lower[column], factor),
            upper_detection_ppm=_limit(upper[column], factor),
            label=name if analyte_name != name else "",
            screen_fraction=fraction,
        )
    by_column = _told_apart(path, by_column)
    analytes = list(by_column.values())

    records: list[dict[str, object]] = []
    units_index = _row_starting(rows, "UNITS")
    for source_record, row in enumerate(rows[units_index + 1 :], start=units_index + 2):
        if not row or not row[0].strip():
            continue
        sample_id = row[0].strip()
        for column in range(1, min(len(row), len(names))):
            analyte = by_column.get(column)
            if analyte is None:
                continue
            records.append(
                dict(
                    _result(sample_id, analyte, row[column].strip()),
                    source_record=source_record,
                    source_sheet=source_sheet,
                    analyte_column=column,
                )
            )

    return SgsCertificate(
        source=path,
        job=job,
        batch=names[0].strip().strip('"'),
        received=received,
        reported=reported,
        analytes=tuple(analytes),
        results=pd.DataFrame.from_records(records),
    )


def _identity(name: str, method: str) -> tuple[str, str | None, str, str]:
    """A column's analyte name, element, variant and screen fraction.

    An element is a chemical element's symbol: a sample weight ``Wt`` is spelled like one and
    is not. A screen fire assay's calculated total becomes the analyte of its element, the
    sample's result; its fraction weights and assays keep their names and say which fraction
    they are, so they are never read as the result or as the laboratory's replicates of it.
    """

    def element_of(symbol: str) -> str | None:
        return symbol if symbol in ELEMENT_SYMBOLS else None

    if _SCREEN_FIRE_METHOD.match(method):
        if total := _SCREEN_TOTAL.match(name):
            element = element_of(total["quantity"])
            return (element or name), element, "", "total"
        if part := _SCREEN_FRACTION.match(name):
            size = part["size"] or part["repeated"]
            fraction = f"{size} um" + (f" assay {part['assay']}" if part["assay"] else "")
            return name, element_of(part["quantity"]), "", fraction
    if _SCREENING_METHOD.match(method):
        if screened := _SCREEN_SIZE.match(name):
            return name, None, "", f"{screened['size']} um"
        if name == "Wt":
            return name, None, "", "total"
    matched = _ANALYTE.match(name)
    if matched is None or element_of(matched["element"]) is None:
        return name, None, "", ""
    return name, matched["element"], matched["variant"] or "", ""


def _told_apart(path: Path, by_column: dict[int, Analyte]) -> dict[int, Analyte]:
    """Columns one method repeats under one name, told apart by their unit.

    SGS writes a screening's fraction twice, its weight in grams and its share in per cent,
    both under ``+75µm`` and the screening's code. Each such column takes its unit into its
    name; two that share a unit too cannot be told apart, and the certificate is refused.
    """

    groups: dict[tuple[str, str], list[int]] = {}
    for column, analyte in by_column.items():
        groups.setdefault((analyte.name, analyte.method), []).append(column)
    named = dict(by_column)
    for (name, method), columns in groups.items():
        if len(columns) == 1:
            continue
        units = [by_column[column].unit for column in columns]
        if len(set(units)) != len(units):
            raise AssayLabError(
                f"{path.name} repeats {name} by {method} in one unit; its columns cannot be "
                "told apart"
            )
        for column in columns:
            analyte = by_column[column]
            named[column] = replace(
                analyte, name=f"{name} ({analyte.unit})", label=analyte.label or name
            )
    return named


def _result(sample_id: str, analyte: Analyte, cell: str) -> dict[str, object]:
    factor = ppm_per_unit(analyte.unit, accepted=_SGS_UNITS) if analyte.is_concentration else None
    record: dict[str, object] = {
        "sample_id": sample_id,
        "analyte": analyte.name,
        "element": analyte.element,
        "method": analyte.method,
        "label": analyte.label,
        "screen_fraction": analyte.screen_fraction,
        "raw_value": cell,
        "reported_unit": analyte.unit,
        "unit_to_ppm_scale": factor,
        "lower_detection_ppm": analyte.lower_detection_ppm,
        "upper_detection_ppm": analyte.upper_detection_ppm,
        "value_ppm": None,
        "censored": False,
        "over_limit": False,
        "not_analysed": False,
    }
    if cell in {"-", ""}:
        record["not_analysed"] = True
        return record
    if not _NUMBER.match(cell):
        # An annotation the lab wrote instead of a number (I.S., NSS): not analysed, and the
        # text is not silently discarded as a zero.
        record["not_analysed"] = True
        return record
    number = float(cell.lstrip("<>"))
    if not math.isfinite(number) or (factor is not None and not math.isfinite(number * factor)):
        record["not_analysed"] = True
        return record
    if cell.startswith("<"):
        record["censored"] = True
        # The value is held at the censoring limit so a substitution convention can be applied
        # downstream with the limit in hand; ``censored`` says it is a bound, not a measurement.
        record["value_ppm"] = number * factor if factor else None
        return record
    if cell.startswith(">"):
        record["over_limit"] = True
        record["value_ppm"] = number * factor if factor else None
        return record
    record["value_ppm"] = number * factor if factor else None
    return record


def _dated(rows: list[list[str]], label: str) -> str | None:
    for row in rows[:6]:
        if row and row[0].strip().startswith(label):
            return row[0].strip().removeprefix(label).strip(" ,")
    return None


def _row_starting(rows: list[list[str]], label: str) -> int:
    for index, row in enumerate(rows):
        if row and row[0].strip() == label:
            return index
    return -1


def _labelled(rows: list[list[str]], label: str, width: int) -> list[str]:
    index = _row_starting(rows, label)
    if index < 0:
        raise AssayLabError(f"certificate carries no {label} row")
    row = rows[index]
    return row + [""] * (width - len(row))


def _limit(cell: str, factor: float | None) -> float | None:
    cell = cell.strip()
    if not cell or factor is None:
        return None
    try:
        return float(cell) * factor
    except ValueError:
        return None
