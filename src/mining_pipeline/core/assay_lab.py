"""SGS laboratory certificates, read as the lab writes them.

A certificate CSV is not a table: it opens with a job line, two date lines and a five-row column
description (analyte, METHOD, LDETECTION, UDETECTION, UNITS), and only then the samples. Values
are censored with the limit they were censored at (``<0.01``), over-range with the ceiling they
hit (``>10000``), and ``-`` where an analyte was not run for that sample - three different
statements that a naive parse flattens into missing data.

Analytes are not elements. ``Au``, ``Au(R)`` and ``Au(S)`` are three columns of the same element
- the assay and the lab's own replicates - and collapsing them loses exactly the repeats a
laboratory QA/QC check exists to compare. The tidy output keeps the analyte and carries the
element beside it.

Everything is normalised to ppm where the unit is a concentration; a preparation column such as
``-75um`` (percent passing a screen) keeps its native value and no ppm, because 982,100 ppm of
sieve is not a number anyone should meet downstream. The raw file is never modified - the
methodology requires the lab's bytes preserved as delivered, and this reader gives the pipeline
its working view.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd

__all__ = [
    "Analyte",
    "AssayLabError",
    "SgsCertificate",
    "read_sgs_certificate",
]


class AssayLabError(Exception):
    """The file is not a readable SGS certificate."""


#: Concentration units the lab reports, as multiples of one ppm.
_PPM_PER_UNIT: dict[str, float] = {"PPM": 1.0, "PPB": 0.001, "%": 10_000.0, "PCT": 10_000.0}

#: ``Au`` -> (Au, ""); ``Au(R)`` -> (Au, R). Anything else is not an element column.
_ANALYTE = re.compile(r"^(?P<element>[A-Z][a-z]?)(?:\((?P<variant>\w+)\))?$")

_NUMBER = re.compile(r"^[<>]?\s*-?\d+(?:\.\d+)?$")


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
        return self.element is not None and self.unit.upper() in _PPM_PER_UNIT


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


def read_sgs_certificate(path: str | Path) -> SgsCertificate:
    """Parse one certificate CSV into its column contract and tidy results."""

    import pandas as pd

    path = Path(path)
    # The lab exports cp1252 (µ appears in screen-size analytes); utf-8 refuses these bytes.
    rows = list(csv.reader(path.read_text(encoding="cp1252").splitlines()))
    if len(rows) < 8:
        raise AssayLabError(f"{path.name} is too short to be an SGS certificate")

    job = (rows[0][0].split() or ["?"])[0]
    received = _dated(rows, "Received")
    reported = _dated(rows, "Reported")

    header_index = _row_starting(rows, "METHOD") - 1
    if header_index < 0:
        raise AssayLabError(f"{path.name} carries no METHOD row; not an SGS certificate")
    names = rows[header_index]
    method = _labelled(rows, "METHOD", len(names))
    lower = _labelled(rows, "LDETECTION", len(names))
    upper = _labelled(rows, "UDETECTION", len(names))
    units = _labelled(rows, "UNITS", len(names))

    analytes: list[Analyte] = []
    for column in range(1, len(names)):
        name = names[column].strip()
        if not name:
            continue
        matched = _ANALYTE.match(name)
        unit = units[column].strip()
        factor = _PPM_PER_UNIT.get(unit.upper()) if matched else None
        analytes.append(
            Analyte(
                name=name,
                element=matched["element"] if matched else None,
                variant=(matched["variant"] or "") if matched else "",
                method=method[column].strip(),
                unit=unit,
                lower_detection_ppm=_limit(lower[column], factor),
                upper_detection_ppm=_limit(upper[column], factor),
            )
        )
    by_column = {analyte.name: analyte for analyte in analytes}

    records: list[dict[str, object]] = []
    for row in rows[header_index + 5 :]:
        if not row or not row[0].strip():
            continue
        sample_id = row[0].strip()
        for column in range(1, min(len(row), len(names))):
            analyte = by_column.get(names[column].strip())
            if analyte is None:
                continue
            records.append(_result(sample_id, analyte, row[column].strip()))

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
    factor = _PPM_PER_UNIT.get(analyte.unit.upper()) if analyte.is_concentration else None
    record: dict[str, object] = {
        "sample_id": sample_id,
        "analyte": analyte.name,
        "element": analyte.element,
        "method": analyte.method,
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
    if cell.startswith("<"):
        record["censored"] = True
        # The value is held at the censoring limit so a substitution convention can be applied
        # downstream with the limit in hand; ``censored`` says it is a bound, not a measurement.
        record["value_ppm"] = float(cell[1:]) * factor if factor else None
        return record
    if cell.startswith(">"):
        record["over_limit"] = True
        record["value_ppm"] = float(cell[1:]) * factor if factor else None
        return record
    record["value_ppm"] = float(cell) * factor if factor else None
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
