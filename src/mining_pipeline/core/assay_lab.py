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
    "NotAnSgsCertificate",
    "SgsCertificate",
    "is_sgs_certificate_path",
    "read_sgs_certificate",
]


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


#: Concentration units the lab reports, as multiples of one ppm.
_PPM_PER_UNIT: dict[str, float] = {"PPM": 1.0, "PPB": 0.001, "%": 10_000.0, "PCT": 10_000.0}

#: ``Au`` -> (Au, ""); ``Au(R)`` -> (Au, R). Anything else is not an element column.
_ANALYTE = re.compile(r"^(?P<element>[A-Z][a-z]?)(?:\((?P<variant>\w+)\))?$")

_NUMBER = re.compile(r"^[<>]?\s*-?\d+(?:\.\d+)?$")
_SGS_JOB_IN_NAME = re.compile(r"(?<![A-Z0-9])UB\d{6}(?!\d)", re.IGNORECASE)


def is_sgs_certificate_path(path: str | Path) -> bool:
    """Whether a path has the received SGS certificate naming form.

    SGS supplies both ``UB123456.csv`` and project-prefixed names such as
    ``NGM_XV-022904_SGS_Assay_UB123456.csv``. The job token, not its position, identifies the
    certificate candidate.
    """

    candidate = Path(path)
    suffix = candidate.suffix.casefold()
    supported = suffix == ".csv" or (
        suffix == ".xlsx" and candidate.name.casefold().endswith(".csv.xlsx")
    )
    return supported and _SGS_JOB_IN_NAME.search(candidate.name) is not None


@dataclass(frozen=True)
class CertificateHarvest:
    """Every certificate under one root, with the two ways a candidate can fail to be one.

    ``candidates`` are the files whose names carry a job token. ``not_certificates`` were
    never certificates - a merge of several jobs, a submission list - and are reported, not
    repaired. ``unreadable`` are the ones that look like certificates and could not be read,
    which is the failure a caller should refuse to proceed past.
    """

    candidates: tuple[Path, ...]
    certificates: tuple[SgsCertificate, ...]
    not_certificates: tuple[tuple[Path, NotAnSgsCertificate], ...]
    unreadable: tuple[tuple[Path, Exception], ...]


def read_certificates_under(root: str | Path) -> CertificateHarvest:
    """Read every SGS certificate beneath ``root``, sorting out what was never one."""

    candidates = tuple(
        sorted(
            path
            for path in Path(root).rglob("*")
            if path.is_file() and is_sgs_certificate_path(path)
        )
    )
    certificates: list[SgsCertificate] = []
    not_certificates: list[tuple[Path, NotAnSgsCertificate]] = []
    unreadable: list[tuple[Path, Exception]] = []
    for path in candidates:
        try:
            certificates.append(read_sgs_certificate(path))
        except NotAnSgsCertificate as exc:
            not_certificates.append((path, exc))
        except Exception as exc:  # noqa: BLE001 - account for the bad file, keep the good ones
            unreadable.append((path, exc))
    return CertificateHarvest(
        candidates=candidates,
        certificates=tuple(certificates),
        not_certificates=tuple(not_certificates),
        unreadable=tuple(unreadable),
    )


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
    if path.suffix.casefold() == ".xlsx":
        try:
            frame = pd.read_excel(
                path, sheet_name=0, header=None, dtype=object, keep_default_na=False
            )
        except (OSError, ValueError) as exc:
            raise AssayLabError(f"{path.name} is not a readable SGS workbook") from exc
        rows = [
            ["" if value is None else str(value) for value in row]
            for row in frame.itertuples(index=False, name=None)
        ]
    else:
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
        factor = _PPM_PER_UNIT.get(unit.upper()) if matched else None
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
    for row in rows[units_index + 1 :]:
        if not row or not row[0].strip():
            continue
        sample_id = row[0].strip()
        for column in range(1, min(len(row), len(names))):
            analyte = by_column.get(column)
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


def combine_certificates(certificates) -> SgsCertificate:
    """Merge laboratory jobs that together cover one survey, refusing contradictions.

    Every job must state the same analytical contract per analyte, and where two jobs report the
    same (sample, analyte, method) they must agree - a silent "first job wins" would let a
    re-assay disappear under the original. Identifiers are normalised so the same sample under
    two spellings is one sample.
    """

    import pandas as pd

    from mining_pipeline.core import sample_ids

    certificates = list(certificates)
    if not certificates:
        raise AssayLabError("no laboratory certificate was provided to combine")
    analytes: dict[str, Analyte] = {}
    frames = []
    for certificate in certificates:
        for analyte in certificate.analytes:
            previous = analytes.setdefault(analyte.name, analyte)
            if previous != analyte:
                raise AssayLabError(
                    f"laboratory jobs disagree on the {analyte.name} analytical contract"
                )
        frame = certificate.results.copy()
        frame["sample_id"] = frame["sample_id"].map(lambda value: sample_ids.normalise(str(value)))
        frame["source_job"] = certificate.job
        frames.append(frame)
    results = pd.concat(frames, ignore_index=True, sort=False)
    keys = ["sample_id", "analyte", "method"]
    values = ["element", "value_ppm", "censored", "over_limit", "not_analysed"]
    duplicated = results[results.duplicated(keys, keep=False)]
    for identity, group in duplicated.groupby(keys, dropna=False, sort=True):
        if len(group[values].drop_duplicates()) > 1:
            jobs = ", ".join(sorted(set(group["source_job"].astype(str))))
            raise AssayLabError(f"laboratory jobs {jobs} report conflicting results for {identity}")
    results = results.drop_duplicates([*keys, *values], keep="first").reset_index(drop=True)
    jobs = tuple(dict.fromkeys(certificate.job for certificate in certificates))
    batches = tuple(dict.fromkeys(certificate.batch for certificate in certificates))
    received = tuple(
        dict.fromkeys(certificate.received for certificate in certificates if certificate.received)
    )
    reported = tuple(
        dict.fromkeys(certificate.reported for certificate in certificates if certificate.reported)
    )
    return SgsCertificate(
        source=certificates[0].source.parent / "combined-certificates",
        job=" + ".join(jobs),
        batch=" + ".join(batches),
        received=" + ".join(received) or None,
        reported=" + ".join(reported) or None,
        analytes=tuple(analytes[name] for name in sorted(analytes)),
        results=results,
    )


def reconcile_certificate_copies(
    paths: list[Path],
) -> tuple[list[Path], list[str]]:
    """Resolve repeated certificate files found under several roots.

    The SGS job token is the identity, including when archive software appends ``(1)`` or a
    project prefix. Byte-identical copies collapse to their first path. Of byte-different copies,
    a readable certificate wins over a stripped export, and a later laboratory report wins over
    an earlier report. Copies with the same report date must be semantically identical; otherwise
    the ambiguity is rejected instead of allowing filesystem order to select assay values.
    """

    import hashlib

    import pandas as pd

    def parsed(path: Path):
        try:
            certificate = read_sgs_certificate(path)
            return certificate, pd.to_datetime(certificate.reported or "", errors="coerce")
        except Exception:  # noqa: BLE001 - an unparseable copy simply cannot win
            return None, pd.NaT

    def semantic_digest(certificate: SgsCertificate) -> str:
        frame = certificate.results.sort_values(
            ["sample_id", "analyte", "method"], kind="stable"
        ).reset_index(drop=True)
        payload = "\n".join(
            (
                certificate.batch,
                certificate.received or "",
                certificate.reported or "",
                repr(certificate.analytes),
                frame.to_json(orient="records", double_precision=15),
            )
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    by_job: dict[str, list[Path]] = {}
    for path in paths:
        matched = _SGS_JOB_IN_NAME.search(path.name)
        identity = matched.group(0).upper() if matched else path.name.casefold()
        by_job.setdefault(identity, []).append(path)
    candidates: list[Path] = []
    superseded: list[str] = []
    for job, versions in sorted(by_job.items()):
        digests: dict[str, Path] = {}
        for path in versions:
            digests.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), path)
        if len(digests) == 1:
            candidates.append(versions[0])
            continue
        distinct = list(digests.values())
        inspected = [(path, *parsed(path)) for path in distinct]
        readable = [item for item in inspected if item[1] is not None]
        if readable:
            dated = [item for item in readable if not pd.isna(item[2])]
            if dated:
                latest = max(item[2] for item in dated)
                eligible = [item for item in dated if item[2] == latest]
            else:
                eligible = readable
            semantics = {
                semantic_digest(certificate)
                for _, certificate, _ in eligible
                if certificate is not None
            }
            if len(semantics) > 1:
                conflicting = ", ".join(str(path) for path, _, _ in eligible)
                raise AssayLabError(
                    f"certificate copies for {job} share a report date but contain conflicting "
                    f"analytical results: {conflicting}"
                )
            chosen = max(
                eligible,
                key=lambda item: (
                    len(item[1].analytes) if item[1] is not None else -1,
                    len(item[1].results) if item[1] is not None else -1,
                    str(item[0]),
                ),
            )[0]
        else:
            # Preserve one candidate so the consuming phase records the parse failure. The other
            # resolved copies remain explicit supersession findings rather than disappearing.
            chosen = min(distinct, key=str)
        candidates.append(chosen)
        superseded.extend(
            f"{job}: kept reconciled copy ({chosen}); superseded {path}"
            for path in distinct
            if path != chosen
        )
    return candidates, superseded
