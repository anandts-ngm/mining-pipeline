"""The rock-chip and channel sampling record, from journal to laboratory.

The campaign's record is spread across four artefacts that no one file summarises: the sampling
journals in the project workbook (one sheet per mode, Mongolian headers, the header four banner
rows deep), the lab submission list (Cyrillic columns, QA/QC typed per row), the photographs
(filenames that are sample ids), and the SGS certificates. Phase 07's whole claim - "every
sample is traceable from outcrop to assay" - is a join across all four, and this module owns the
joins so the phase stays orchestration.

Everything returns tidy frames with one English vocabulary. Sample identifiers are normalised
through :mod:`mining_pipeline.core.sample_ids` and controls classified through the shared
patterns in :mod:`mining_pipeline.core.pxrf`, so the journal's ``Dub`` and ``Oreos 502d`` mean
here exactly what they mean everywhere else.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core import sample_ids
from mining_pipeline.core.pxrf import classify_reading

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    pass

__all__ = [
    "RockSamplingError",
    "photo_index",
    "read_lab_submission",
    "read_sampling_journal",
    "reconcile",
]


class RockSamplingError(Exception):
    """The workbook is not a readable sampling record."""


#: Journal header -> tidy name. Both journal sheets share this schema verbatim.
_JOURNAL_COLUMNS: dict[str, str] = {
    "Master Sample ID": "sample_id_raw",
    "QA_QC": "qa_qc",
    "Date": "date",
    "Sampler": "sampler",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Sample weight kg": "weight_kg",
    "Sample mode (chip/channel)": "mode",
    "Outcrop/trench ID": "outcrop_id",
    "Channel width cm": "channel_width_cm",
    "From m": "from_m",
    "To m": "to_m",
    "Length m": "length_m",
    "Lithology": "lithology",
    "Alteration": "alteration",
    "Mineralization": "mineralization",
    "Structural orientation": "structure",
    "Continuity note": "continuity",
    "Photo IDs": "photo_ids",
    "Dispatch batch": "batch",
    "Lab": "lab",
    "Requested analysis": "requested_analysis",
    "Checked by": "checked_by",
    "Validation status": "validation_status",
    "Remarks": "remarks",
}

#: Submission header -> tidy name. The lab-facing list writes its headers in Mongolian.
_SUBMISSION_COLUMNS: dict[str, str] = {
    "Дээжийн дугаар": "sample_id_raw",
    "Багц": "batch",
    "Дээжийн жин, кг": "weight_kg",
    "Чулуулгийн тодорхойлолт": "description",
    "QA/QC type": "qa_qc_type",
    "Linked original Sample ID": "linked_original_raw",
    "CRM/Blank code": "control_code",
    "QA/QC remarks": "remarks",
}

#: Journal sheets and the sampling mode a row gets when its own cell is blank - the sheet is
#: the statement of mode; the cell repeats it.
_JOURNAL_SHEETS: tuple[tuple[str, str], ...] = (
    ("06_Цэглэн", "Rock chip"),
    ("07_Ховилон", "Channel"),
)

_NUMERIC = (
    "easting",
    "northing",
    "elevation",
    "weight_kg",
    "channel_width_cm",
    "from_m",
    "to_m",
    "length_m",
)

#: ``BK-11-RC`` and ``BK26-235-2RC`` are both photograph names for samples; the first hyphenates
#: the type suffix the journal writes attached.
_HYPHENATED_KIND = re.compile(r"-([A-Z]+)$")


def _header_row(frame, marker: str) -> int:
    for index in range(min(8, len(frame))):
        if any(str(value).strip() == marker for value in frame.iloc[index]):
            return index
    raise RockSamplingError(f"no header row carries {marker!r} in the first eight rows")


def read_sampling_journal(path: str | Path):
    """Both journal sheets as one tidy register, one row per sample.

    Adds ``sample_id`` (normalised), ``control_kind`` from the shared classifier - the journal
    types its inline controls as ``Dub`` and by OREAS code - and ``source_sheet`` so a row can
    be traced to the page it was written on.
    """

    import pandas as pd

    path = Path(path)
    frames = []
    for sheet, default_mode in _JOURNAL_SHEETS:
        try:
            raw = pd.read_excel(path, sheet_name=sheet, header=None)
        except ValueError as exc:
            raise RockSamplingError(f"{path.name} has no sheet {sheet!r}") from exc
        header = _header_row(raw, "Master Sample ID")
        frame = pd.read_excel(path, sheet_name=sheet, header=header)
        frame = frame[[c for c in frame.columns if str(c) in _JOURNAL_COLUMNS]]
        frame = frame.rename(columns={c: _JOURNAL_COLUMNS[str(c)] for c in frame.columns})
        frame = frame.dropna(subset=["sample_id_raw"])
        frame["mode"] = frame["mode"].fillna(default_mode)
        frame["source_sheet"] = sheet
        frames.append(frame)
    journal = pd.concat(frames, ignore_index=True)
    for column in _NUMERIC:
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    journal["sample_id"] = journal["sample_id_raw"].map(lambda v: sample_ids.normalise(str(v)))
    journal["control_kind"] = journal["qa_qc"].map(lambda v: classify_reading(v).value)
    return journal


def read_lab_submission(path: str | Path, *, sheet: int | str = 0):
    """The lab-facing sample list: what was declared to the laboratory, QA/QC typing included."""

    import pandas as pd

    frame = pd.read_excel(path, sheet_name=sheet)
    keep = [c for c in frame.columns if str(c) in _SUBMISSION_COLUMNS]
    if not any(_SUBMISSION_COLUMNS[str(c)] == "sample_id_raw" for c in keep):
        raise RockSamplingError(f"{Path(path).name} carries no sample-id column")
    frame = frame[keep].rename(columns={c: _SUBMISSION_COLUMNS[str(c)] for c in keep})
    frame = frame.dropna(subset=["sample_id_raw"])
    frame["sample_id"] = frame["sample_id_raw"].map(lambda v: sample_ids.normalise(str(v)))
    frame["control_kind"] = [
        classify_reading(a, b).value
        for a, b in zip(
            frame.get("qa_qc_type", pd.Series(index=frame.index, dtype=object)),
            frame.get("control_code", pd.Series(index=frame.index, dtype=object)),
            strict=False,
        )
    ]
    if "linked_original_raw" in frame.columns:
        frame["linked_original"] = frame["linked_original_raw"].map(
            lambda v: sample_ids.normalise(str(v)) if isinstance(v, str) else None
        )
    return frame


def photo_index(root: str | Path, known_ids: set[str]):
    """Every photograph under ``root``, matched to the sample its filename names.

    Filenames are ids in two spellings - ``BK26-235-2RC.jpg`` and ``BK-11-RC.jpg`` with the type
    suffix hyphenated - so matching tries the stem as written, then with the trailing hyphen
    collapsed. Unmatched photographs stay in the index with a null ``sample_id``: a photo of an
    unknown sample is a register gap to report, not a file to lose.
    """

    import pandas as pd

    rows = []
    for photo in sorted(
        path
        for path in Path(root).rglob("*")
        if path.is_file() and path.suffix.casefold() in {".jpg", ".jpeg"}
    ):
        stem = sample_ids.normalise(photo.stem)
        candidate = stem if stem in known_ids else _HYPHENATED_KIND.sub(r"\1", stem)
        rows.append(
            {
                "photo": photo.name,
                "photo_path": str(photo),
                "sample_id": candidate if candidate in known_ids else None,
            }
        )
    return pd.DataFrame(rows, columns=["photo", "photo_path", "sample_id"])


def reconcile(journal, submission, certificate_ids: set[str]):
    """Per journal sample: did it reach the submission list, and did a certificate come back.

    The traceability chain the phase reports on. Matching is by normalised id and never looser -
    an unmatched row is the finding, and the ``extra_in_submission`` frame carries the reverse
    failure: samples declared to the laboratory that the journal never registered.
    """

    submitted = set(submission["sample_id"])
    certified = {sample_ids.normalise(value) for value in certificate_ids}
    per_sample = journal[["sample_id", "sample_id_raw", "mode", "control_kind", "batch"]].copy()
    per_sample["in_submission"] = per_sample["sample_id"].isin(submitted)
    per_sample["has_certificate"] = per_sample["sample_id"].isin(certified)

    registered = set(journal["sample_id"])
    extra = submission[~submission["sample_id"].isin(registered)].copy()

    summary = {
        "journal_samples": int(len(journal)),
        "submitted": int(per_sample["in_submission"].sum()),
        "with_certificate": int(per_sample["has_certificate"].sum()),
        "extra_in_submission": int(len(extra)),
    }
    return per_sample, extra, summary
