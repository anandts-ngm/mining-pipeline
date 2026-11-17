"""SGS laboratory certificates, read as the lab writes them.

A certificate CSV is not a table: it opens with a job line, two date lines and a five-row column
description (analyte, METHOD, LDETECTION, UDETECTION, UNITS), and only then the samples. Values
are censored with the limit they were censored at (``<0.01``), over-range with the ceiling they
hit (``>10000``), and ``-`` where an analyte was not run for that sample - three different
statements that a naive parse flattens into missing data.

Analytes are not elements. ``Au``, ``Au(R)`` and ``Au(S)`` are three columns of the same element
- the assay and the lab's own replicates - and collapsing them loses exactly the repeats a
laboratory QA/QC check exists to compare. The tidy output keeps the analyte and carries the
element beside it. A screen fire assay is the exception that renames: its calculated total
``Au(Calc)`` is the analyte ``Au``, and its fraction weights and assays keep their own names
with the fraction they describe (``screen_fraction``), never read as replicates.

Everything is normalised to ppm where the unit is a concentration; a preparation column such as
``-75um`` (percent passing a screen) keeps its native value and no ppm, because 982,100 ppm of
sieve is not a number anyone should meet downstream. The raw file is never modified - the
methodology requires the lab's bytes preserved as delivered, and this reader gives the pipeline
its working view.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.geochemistry.assay_readers import (
    Analyte,
    AssayLabError,
    NotAnSgsCertificate,
    SgsCertificate,
)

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
    """Every certificate under the configured roots, and every candidate that is not one.

    ``candidates`` are the files whose names carry a job token, after repeated copies of one
    job have been reconciled to a single file (``superseded`` names the others). Of the
    candidates, ``not_certificates`` were never certificates - a merge of several jobs, a
    submission list - and ``unreadable`` look like certificates but could not be read. Both are
    ingest failures: the certificates beside them are still read, and neither disappears.
    """

    candidates: tuple[Path, ...]
    certificates: tuple[SgsCertificate, ...]
    not_certificates: tuple[tuple[Path, NotAnSgsCertificate], ...]
    unreadable: tuple[tuple[Path, Exception], ...]
    superseded: tuple[str, ...] = ()

    @property
    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        failed: dict[Path, Exception] = dict((*self.not_certificates, *self.unreadable))
        return tuple(
            IngestFailure.from_exception(
                path, input_kind="sgs_certificate", stage="parse", error=failed[path]
            )
            for path in self.candidates
            if path in failed
        )

    def notes(self) -> list[str]:
        """What a phase records about this harvest beyond the certificates it read."""

        return [
            *(f"certificate copy superseded: {finding}" for finding in self.superseded),
            *(f"configured input failed: {failure.note()}" for failure in self.ingest_failures),
        ]


def read_certificates_under(*roots: str | Path | None) -> CertificateHarvest:
    """Read every SGS certificate beneath the roots, reconciling copies of one job first."""

    found = sorted(
        {
            path
            for root in roots
            if root is not None and Path(root).is_dir()
            for path in Path(root).rglob("*")
            if path.is_file() and is_sgs_certificate_path(path)
        }
    )
    kept, superseded = reconcile_certificate_copies(found)
    chosen = set(kept)
    candidates = tuple(path for path in found if path in chosen)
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
        superseded=tuple(superseded),
    )


def read_sgs_certificate(path: str | Path, *, cache_root: Path | None = None) -> SgsCertificate:
    from mining_pipeline.core.geochemistry.normalization import (
        assay_scientific_contract,
        normalize_assays,
    )

    data = normalize_assays(Path(path), cache_root=cache_root)
    metadata = data.metadata
    results = data.frame("results")
    results.attrs["normalized_dataset"] = str(data.directory)
    results.attrs["scientific_contract"] = assay_scientific_contract(data).model_dump(mode="json")
    return SgsCertificate(
        Path(path),
        metadata["job"],
        metadata["batch"],
        metadata["received"],
        metadata["reported"],
        tuple(Analyte(**a) for a in metadata["analytes"]),
        results,
    )


def combine_certificates(certificates) -> SgsCertificate:
    """Merge laboratory jobs that together cover one survey, refusing contradictions.

    Every job must state the same analytical contract per (analyte, method), and where two jobs report the
    same (sample, analyte, method) they must agree - a silent "first job wins" would let a
    re-assay disappear under the original. Identifiers are normalised so the same sample under
    two spellings is one sample.
    """

    import pandas as pd

    from mining_pipeline.core.geochemistry import sample_ids

    certificates = list(certificates)
    if not certificates:
        raise AssayLabError("no laboratory certificate was provided to combine")
    analytes: dict[tuple[str, str], Analyte] = {}
    frames = []
    for certificate in certificates:
        for analyte in certificate.analytes:
            previous = analytes.setdefault((analyte.name, analyte.method), analyte)
            if previous != analyte:
                raise AssayLabError(
                    f"laboratory jobs disagree on the {analyte.name}/{analyte.method} analytical contract"
                )
        frame = certificate.results.copy()
        frame["sample_id"] = frame["sample_id"].map(lambda value: sample_ids.normalise(str(value)))
        if "source_job" not in frame:
            frame["source_job"] = certificate.job
        if "source_path" not in frame:
            frame["source_path"] = str(certificate.source)
        frames.append(frame)
    results = pd.concat(frames, ignore_index=True, sort=False)
    keys = ["sample_id", "analyte", "method"]
    values = ["element", "value_ppm", "censored", "over_limit", "not_analysed"]
    duplicated = results[results.duplicated(keys, keep=False)]
    for identity, group in duplicated.groupby(keys, dropna=False, sort=True):
        if len(group[values].drop_duplicates()) > 1:
            jobs = ", ".join(sorted(set(group["source_job"].astype(str))))
            raise AssayLabError(f"laboratory jobs {jobs} report conflicting results for {identity}")
    # Separate jobs remain separate observations even when their reported values agree.
    results = results.drop_duplicates().reset_index(drop=True)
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


def assay_selection(results: pd.DataFrame, *, method_by_element=None) -> pd.DataFrame:
    """Preserve assay rows and mark which support one scalar value per sample/element.

    An explicit method preference is applied before checking uniqueness. Without a preference,
    multiple methods are unresolved, including an exact value beside a censored result: their
    different digestion/measurement contracts do not establish interchangeable concentrations.
    The one exception is an ore-grade re-assay of a result over its range
    (:func:`_ore_grade_reassay`). Replicate analytes remain available for QA/QC but never become
    primary measurements. ``selection_basis`` says why each row has its status.
    """
    import logging

    from mining_pipeline.core.geochemistry import sample_ids

    frame = results.copy().reset_index(drop=True)
    frame["sample_id"] = frame["sample_id"].map(lambda value: sample_ids.normalise(str(value)))
    frame["selection_status"] = "not_primary"
    frame["selection_basis"] = "a replicate or an analyte of no element"
    eligible = frame.element.notna() & frame.analyte.eq(frame.element) & ~frame.not_analysed
    frame.loc[frame.not_analysed, "selection_basis"] = "not analysed"
    preferred = frame.element.map(method_by_element or {})
    candidates = eligible & (preferred.isna() | frame.method.eq(preferred))
    frame.loc[eligible & ~candidates, "selection_status"] = "method_not_selected"
    frame.loc[eligible & ~candidates, "selection_basis"] = "another method is declared"
    keys = ["sample_id", "element"]
    for _, group in frame[eligible].groupby(keys, sort=False):
        selected = group[candidates.loc[group.index]]
        if len(selected) == 1:
            frame.loc[selected.index, "selection_status"] = "selected"
            frame.loc[selected.index, "selection_basis"] = (
                "the declared method"
                if preferred.loc[selected.index].notna().all()
                else "the only result of its element"
            )
        elif len(selected) == 0:
            frame.loc[group.index, "selection_status"] = "requested_method_missing"
            frame.loc[group.index, "selection_basis"] = "no result by the declared method"
        elif (reassay := _ore_grade_reassay(selected)) is not None:
            routine = selected.drop(index=reassay)
            bounds = ", ".join(
                f"{row.method} >{_ppm(row.value_ppm)} ppm" for row in routine.itertuples()
            )
            frame.loc[reassay, "selection_status"] = "selected"
            frame.loc[reassay, "selection_basis"] = (
                f"ore-grade re-assay of a result over range ({bounds})"
            )
            frame.loc[routine.index, "selection_status"] = "over_range_reassayed"
            frame.loc[routine.index, "selection_basis"] = (
                f"over its range; the {selected.method[reassay]} re-assay is taken"
            )
        else:
            status = "ambiguous_method" if selected.method.nunique() > 1 else "ambiguous_result"
            frame.loc[selected.index, "selection_status"] = status
            frame.loc[selected.index, "selection_basis"] = (
                "two methods report the element and neither is an ore-grade re-assay of a "
                "result over range"
                if status == "ambiguous_method"
                else "one method reports the element twice"
            )
    unresolved = frame.selection_status.isin(
        ("ambiguous_method", "ambiguous_result", "requested_method_missing")
    )
    if unresolved.any():
        count = len(frame.loc[unresolved, keys].drop_duplicates())
        logging.getLogger(__name__).warning(
            "%d sample/element assay selections unresolved; retained in analytical tables, "
            "withheld from scalar screening",
            count,
        )
    return frame


def _ore_grade_reassay(results: pd.DataFrame):
    """The index of the one result that re-assays the others of its element above their range.

    A laboratory re-assays a sample by an ore-grade method when its routine result is over
    range: the routine cell states only a lower bound (``>10000``), the re-assay a value. That
    is the only case in which two methods of one element have a settled answer, so it is the
    only one taken. Every other result must be over its range, the re-assay must be the only
    result whose range reaches beyond all their ceilings, and it must not read below the
    highest of them, because a re-assay under the bound the routine method set contradicts it.
    Anything else, including two in-range results that disagree, stays unresolved.
    """

    import pandas as pd

    # Without each result's range there is no telling a re-assay from a disagreement.
    if not {"over_limit", "upper_detection_ppm", "censored"} <= set(results.columns):
        return None
    value = pd.to_numeric(results.value_ppm, errors="coerce")
    upper = pd.to_numeric(results.upper_detection_ppm, errors="coerce")
    over = results.over_limit.astype(bool)
    # An over-range cell states the ceiling it hit, which is the bound it sets.
    ceiling = value.where(over, upper)
    reaching = []
    for index in results.index:
        top = ceiling.drop(index=index).max()
        if over.drop(index=index).all() and upper[index] > top:
            reaching.append((index, top))
    if len(reaching) != 1:
        return None
    index, top = reaching[0]
    if bool(results.censored[index]) or not value[index] >= top:
        return None
    return index


def _ppm(value) -> str:
    return f"{float(value):,.6g}"


def selected_assays(results: pd.DataFrame, *, method_by_element=None) -> pd.DataFrame:
    """One complete assay row per sample and element, chosen by :func:`assay_selection`.

    Unresolved choices are absent rather than guessed, and each row keeps its own censoring and
    range flags: a value is never paired with another row's qualifier.
    """

    frame = assay_selection(results, method_by_element=method_by_element)
    return frame[frame["selection_status"].eq("selected")].reset_index(drop=True)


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
        # A name carrying several job tokens (a merge of jobs) is not a copy of any one of them.
        jobs = {token.upper() for token in _SGS_JOB_IN_NAME.findall(path.name)}
        identity = jobs.pop() if len(jobs) == 1 else path.name.casefold()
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
