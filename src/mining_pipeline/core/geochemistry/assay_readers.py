"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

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


@dataclass(frozen=True)
class Analyte:
    """One certificate column: what was measured, how, and between which limits."""

    name: str
    element: str | None
    variant: str
    method: str
    unit: str
    lower_detection_ppm: float | None
    upper_detection_ppm: float | None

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

    analytes: list[Analyte] = []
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
        matched = _ANALYTE.match(name)
        unit = units[column].strip()
        factor = ppm_per_unit(unit, accepted=_SGS_UNITS) if matched else None
        analyte = Analyte(
            name=name,
            element=matched["element"] if matched else None,
            variant=(matched["variant"] or "") if matched else "",
            method=method[column].strip(),
            unit=unit,
            lower_detection_ppm=_limit(lower[column], factor),
            upper_detection_ppm=_limit(upper[column], factor),
        )
        analytes.append(analyte)
        by_column[column] = analyte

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


def _result(sample_id: str, analyte: Analyte, cell: str) -> dict[str, object]:
    factor = ppm_per_unit(analyte.unit, accepted=_SGS_UNITS) if analyte.is_concentration else None
    record: dict[str, object] = {
        "sample_id": sample_id,
        "analyte": analyte.name,
        "element": analyte.element,
        "method": analyte.method,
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
