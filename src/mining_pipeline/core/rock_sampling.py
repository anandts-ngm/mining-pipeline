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
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from zipfile import BadZipFile, ZipFile

from mining_pipeline.core import sample_ids
from mining_pipeline.core.pxrf import classify_reading

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    pass

__all__ = [
    "RockSamplingError",
    "is_lab_submission_workbook",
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
    "Sample ID": "sample_id_raw",
    "Sample_ID": "sample_id_raw",
    "Багц": "batch",
    "Bag marker": "batch",
    "Уут №": "batch",
    "Дээжийн жин, кг": "weight_kg",
    "Жин, кг": "weight_kg",
    "Жин": "weight_kg",
    "Weight kg": "weight_kg",
    "Чулуулгийн тодорхойлолт": "description",
    "Rock description": "description",
    "QA_QC": "qa_qc_type",
    "QA/QC type": "qa_qc_type",
    "QA/QC classification": "qa_qc_type",
    "Sample_Type": "qa_qc_type",
    "Linked original Sample ID": "linked_original_raw",
    "CRM/Blank code": "control_code",
    "QA/QC source code": "control_code",
    "Comments": "control_code",
    "Dispatch": "batch",
    "QA/QC remarks": "remarks",
    "Preparation / lab note": "remarks",
}

#: Journal sheets and the sampling mode a row gets when its own cell is blank - the sheet is
#: the statement of mode; the cell repeats it.
_JOURNAL_SHEETS: tuple[tuple[str, str], ...] = (
    ("06_Цэглэн", "Rock chip"),
    ("07_Ховилон", "Channel"),
)

_JOURNAL_SHEET_ALIASES: tuple[tuple[str, str], ...] = (
    ("01_rock_chip", "Rock chip"),
    ("01_rock_channel", "Channel"),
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

_CSV_JOURNAL_COLUMNS: dict[str, str] = {
    "sample_id": "sample_id_raw",
    "easting": "easting",
    "northing": "northing",
    "utm_x": "easting",
    "utm_y": "northing",
    "height": "elevation",
    "rl": "elevation",
    "sample_type": "mode",
    "rock_type": "lithology",
    "lithology": "lithology",
    "alteration": "alteration",
    "mineralization": "mineralization",
    "length_m": "length_m",
    "description": "remarks",
    "program_id": "batch",
}

#: ``BK-11-RC`` and ``BK26-235-2RC`` are both photograph names for samples; the first hyphenates
#: the type suffix the journal writes attached.
_HYPHENATED_KIND = re.compile(r"-([A-Z]+)$")
_ATTACHED_KIND = re.compile(r"^(?P<base>.*\d)(?P<kind>[A-Z]+)$")


def is_lab_submission_workbook(path: str | Path) -> bool:
    """Recognise laboratory-facing lists under both received naming conventions."""

    candidate = Path(path)
    folded = candidate.stem.casefold().replace(" ", "_")
    return candidate.suffix.casefold() == ".xlsx" and (
        folded.startswith("lab_submission")
        or "sample_movement_register" in folded
        or ("sample" in folded and "qaqc" in folded)
        or folded.startswith("wm_dsh_rockchip_")
    )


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
    if path.suffix.casefold() == ".csv":
        try:
            raw = pd.read_csv(path, low_memory=False)
        except (OSError, UnicodeError, pd.errors.ParserError) as exc:
            raise RockSamplingError(f"{path.name} is not a readable CSV journal") from exc
        available = {str(column).strip().casefold(): column for column in raw.columns}
        selected_columns = {
            available[source]: target
            for source, target in _CSV_JOURNAL_COLUMNS.items()
            if source in available
        }
        required = {"sample_id_raw", "easting", "northing"}
        missing = required - set(selected_columns.values())
        if missing:
            raise RockSamplingError(f"{path.name} lacks CSV journal columns {sorted(missing)}")
        journal = raw[list(selected_columns)].rename(columns=selected_columns)
        journal = journal.dropna(subset=["sample_id_raw"]).copy()
        for column in _JOURNAL_COLUMNS.values():
            if column not in journal.columns:
                journal[column] = None
        structure_columns = [
            available[name] for name in ("strike", "dip_direction", "dip") if name in available
        ]
        if structure_columns:
            journal["structure"] = raw.loc[journal.index, structure_columns].apply(
                lambda row: "; ".join(
                    f"{column}={value}"
                    for column, value in row.items()
                    if pd.notna(value) and str(value).strip()
                ),
                axis=1,
            )
        journal["source_sheet"] = "csv"
        for column in _NUMERIC:
            journal[column] = pd.to_numeric(journal[column], errors="coerce")
        journal["sample_id"] = journal["sample_id_raw"].map(
            lambda value: sample_ids.normalise(str(value))
        )
        journal["control_kind"] = journal["qa_qc"].map(lambda value: classify_reading(value).value)
        return journal.reset_index(drop=True)
    try:
        available = set(pd.ExcelFile(path).sheet_names)
    except (OSError, ValueError) as exc:
        raise RockSamplingError(f"{path.name} is not a readable workbook") from exc
    selected = [item for item in _JOURNAL_SHEETS if item[0] in available]
    if not selected:
        selected = [item for item in _JOURNAL_SHEET_ALIASES if item[0] in available]
    if not selected:
        expected = ", ".join(
            repr(sheet) for sheet, _ in (*_JOURNAL_SHEETS, *_JOURNAL_SHEET_ALIASES)
        )
        raise RockSamplingError(f"{path.name} has none of the sampling sheets {expected}")

    frames = []
    for sheet, default_mode in selected:
        raw = pd.read_excel(path, sheet_name=sheet, header=None)
        header = _header_row(raw, "Master Sample ID")
        frame = pd.read_excel(path, sheet_name=sheet, header=header)
        frame = frame[[c for c in frame.columns if str(c) in _JOURNAL_COLUMNS]]
        frame = frame.rename(columns={c: _JOURNAL_COLUMNS[str(c)] for c in frame.columns})
        frame = frame.dropna(subset=["sample_id_raw"])
        for column in _JOURNAL_COLUMNS.values():
            if column not in frame.columns:
                frame[column] = None
        frame["mode"] = frame["mode"].fillna(default_mode)
        frame["source_sheet"] = sheet
        frames.append(frame)
    journal = pd.concat(frames, ignore_index=True)
    for column in _NUMERIC:
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    # Excel hands back a column of Timestamps under `object` dtype when any cell is blank or
    # text, and GDAL cannot type that - it fails writing the layer with "Cannot cast
    # DatetimeArray to dtype timedelta64". The reader owns the dtype, so it settles it here
    # rather than leaving every downstream writer to guess.
    if "date" in journal.columns:
        journal["date"] = pd.to_datetime(journal["date"], errors="coerce")
    journal["sample_id"] = journal["sample_id_raw"].map(lambda v: sample_ids.normalise(str(v)))
    journal["control_kind"] = journal["qa_qc"].map(lambda v: classify_reading(v).value)
    return journal


def read_lab_submission(path: str | Path, *, sheet: int | str = 0):
    """Read every sample-list sheet in a lab-facing movement or submission workbook.

    Some campaign movement registers hold soil, rock-chip, channel and specialist samples on
    separate sheets.  Treating ``sheet`` as a fallback search and returning the first match drops
    every later sample class while still making the workbook look successfully parsed.  It is a
    preferred starting sheet only; every sheet carrying a recognised sample-id header is returned
    and identified by ``source_sheet`` so the consuming phase can apply its own scope.
    """

    import pandas as pd

    path = Path(path)
    try:
        sheet_names = pd.ExcelFile(path).sheet_names
    except (OSError, ValueError) as exc:
        raise RockSamplingError(f"{path.name} is not a readable workbook") from exc

    try:
        preferred = sheet_names[sheet] if isinstance(sheet, int) else sheet
    except (IndexError, TypeError) as exc:
        raise RockSamplingError(f"{path.name} has no worksheet {sheet!r}") from exc
    candidates = [preferred, *(name for name in sheet_names if name != preferred)]

    frames = []
    sample_headers = tuple(
        header for header, tidy in _SUBMISSION_COLUMNS.items() if tidy == "sample_id_raw"
    )
    for candidate in candidates:
        raw = pd.read_excel(path, sheet_name=candidate, header=None)
        header = next(
            (
                index
                for marker in sample_headers
                for index in range(min(8, len(raw)))
                if any(str(value).strip() == marker for value in raw.iloc[index])
            ),
            None,
        )
        if header is None:
            continue
        proposed = pd.read_excel(path, sheet_name=candidate, header=header)
        keep = [c for c in proposed.columns if str(c).strip() in _SUBMISSION_COLUMNS]
        if not any(_SUBMISSION_COLUMNS[str(column).strip()] == "sample_id_raw" for column in keep):
            continue
        frame = proposed[keep].rename(
            columns={column: _SUBMISSION_COLUMNS[str(column).strip()] for column in keep}
        )
        frame = frame.dropna(subset=["sample_id_raw"])
        if frame.empty:
            continue
        frame["source_sheet"] = str(candidate)
        frames.append(frame)
    if not frames:
        raise RockSamplingError(f"{path.name} carries no sample-id column")
    frame = pd.concat(frames, ignore_index=True, sort=False)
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


_PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".heic"})


def _declared_photo_lookup(declared_photo_ids: Mapping[str, object] | None) -> dict[str, str]:
    declared: dict[str, set[str]] = defaultdict(set)
    for raw_sample_id, raw_references in (declared_photo_ids or {}).items():
        if not isinstance(raw_references, str):
            continue
        sample_id = sample_ids.normalise(str(raw_sample_id))
        for token in re.split(r"[;,]\s*", raw_references):
            reference = token.strip()
            if not reference or reference.casefold() in {"not recorded", "nan"}:
                continue
            declared[Path(reference.replace("\\", "/")).name.casefold()].add(sample_id)
    return {name: next(iter(ids)) for name, ids in declared.items() if len(ids) == 1}


def photo_index(
    root: str | Path,
    known_ids: set[str],
    *,
    declared_photo_ids: Mapping[str, object] | None = None,
):
    """Every photograph under ``root``, matched to the sample its filename names.

    Filenames are ids in two spellings - ``BK26-235-2RC.jpg`` and ``BK-11-RC.jpg`` with the type
    suffix hyphenated - so matching tries the stem as written, then with the trailing hyphen
    collapsed. Unmatched photographs stay in the index with a null ``sample_id``: a photo of an
    unknown sample is a register gap to report, not a file to lose.
    """

    import pandas as pd

    normalized_ids = {sample_ids.normalise(value) for value in known_ids}
    variants: list[tuple[str, str]] = []
    for normalized in normalized_ids:
        variants.append((normalized, normalized))
        matched = _ATTACHED_KIND.match(normalized)
        if matched:
            variants.append((f"{matched['base']}-{matched['kind']}", normalized))
    variants.sort(key=lambda item: len(item[0]), reverse=True)

    def photo_sample(stem: str) -> str | None:
        normalized_stem = sample_ids.normalise(stem)
        if normalized_stem in normalized_ids:
            return normalized_stem
        collapsed = _HYPHENATED_KIND.sub(r"\1", normalized_stem)
        if collapsed in normalized_ids:
            return collapsed
        for variant, sample_id in variants:
            if normalized_stem.startswith((f"{variant}_", f"{variant}-")):
                return sample_id
        return None

    declared = _declared_photo_lookup(declared_photo_ids)

    def match(name: str) -> tuple[str | None, str]:
        declared_sample = declared.get(Path(name).name.casefold())
        if declared_sample is not None:
            return declared_sample, "journal_photo_id"
        filename_sample = photo_sample(Path(name).stem)
        return filename_sample, "sample_id_filename" if filename_sample is not None else ""

    rows = []
    direct_names: set[str] = set()
    root = Path(root)
    for photo in sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.casefold() in _PHOTO_SUFFIXES
    ):
        direct_names.add(photo.name.casefold())
        candidate, basis = match(photo.name)
        rows.append(
            {
                "photo": photo.name,
                "photo_path": str(photo),
                "sample_id": candidate,
                "match_basis": basis,
            }
        )

    # QField commonly keeps the only copy of an attachment inside the returned project ZIP.
    # Index only members not already extracted beside the archives, so one image is not counted
    # twice merely because both storage representations survived.
    for archive in sorted(path for path in root.rglob("*.zip") if path.is_file()):
        try:
            with ZipFile(archive) as package:
                members = sorted(
                    name
                    for name in package.namelist()
                    if Path(name.replace("\\", "/")).suffix.casefold() in _PHOTO_SUFFIXES
                )
        except (BadZipFile, OSError):
            continue
        for member in members:
            name = Path(member.replace("\\", "/")).name
            if name.casefold() in direct_names:
                continue
            candidate, basis = match(name)
            rows.append(
                {
                    "photo": name,
                    "photo_path": f"{archive}::{member}",
                    "sample_id": candidate,
                    "match_basis": basis,
                }
            )
    return pd.DataFrame(rows, columns=["photo", "photo_path", "sample_id", "match_basis"])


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
    declared_control = ~submission["control_kind"].isin(("unknown", "field"))
    extra = submission[~submission["sample_id"].isin(registered) & ~declared_control].copy()

    summary = {
        "journal_samples": int(len(journal)),
        "submitted": int(per_sample["in_submission"].sum()),
        "with_certificate": int(per_sample["has_certificate"].sum()),
        "extra_in_submission": int(len(extra)),
    }
    return per_sample, extra, summary
