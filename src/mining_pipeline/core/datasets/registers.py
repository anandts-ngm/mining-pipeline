"""Register / inventory / readme writers (xlsx, csv, docx).

These produce the methodology's bookkeeping artefacts: the 79-input master
inventory, the raw-data integrity log, the SHA-256 checksum register, the data
confidence ranking, and the source-data readme.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from pathlib import Path

from mining_pipeline.core.datasets.raw_guard import ChecksumRecord

# Master inventory columns (methodology Phase 00 step 2 + section 4.1).
INVENTORY_COLUMNS: list[str] = [
    "no",
    "evidence_group",
    "primary_phase",
    "original_filename",
    "standardized_filename",
    "file_type",
    "is_sidecar",
    "parent_file",
    "raw_path",
    "working_copy_path",
    "file_size_mb",
    "checksum_sha256",
    "read_status",
    "open_status",
    "processing_copy_status",
    "scan_quality",
    "has_coordinate_grid",
    "georef_required",
    "georef_status",
    "vectorization_status",
    "handover_status",
    "source_note",
    "owner",
    "methodology_action",
    # provenance from the raw manifest (canonical Drive pin); blank when no manifest
    "drive_file_id",
    "drive_theme_folder",
    "manifest_size_bytes",
    "manifest_status",
]

CONFIDENCE_COLUMNS: list[str] = [
    "no",
    "evidence_group",
    "filename",
    "primary_phase",
    "data_confidence",  # High / Medium / Low / Needs verification
    "evidence_role",  # support / decision
    "limitation_note",
    "reviewer",
    "date",
]


def _autosize(ws, widths: Sequence[int]) -> None:
    for idx, w in enumerate(widths, start=1):
        col = ws.cell(row=1, column=idx).column_letter
        ws.column_dimensions[col].width = w


def write_table_xlsx(
    rows: Iterable[dict[str, object]],
    columns: list[str],
    path: Path,
    *,
    sheet_title: str = "Sheet1",
    widths: Sequence[int] | None = None,
) -> Path:
    """Generic typed-header xlsx writer used by the register helpers."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # a fresh Workbook always has an active worksheet
    ws.title = sheet_title[:31]
    ws.append(columns)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append([row.get(c, "") for c in columns])
    _autosize(ws, widths or [18] * len(columns))
    ws.freeze_panes = "A2"
    wb.save(path)
    return path


def write_inventory_xlsx(rows: Iterable[dict[str, object]], path: Path) -> Path:
    """Write the 79-input master inventory."""
    return write_table_xlsx(
        rows,
        INVENTORY_COLUMNS,
        path,
        sheet_title="Master Inventory",
        widths=[
            5,
            28,
            8,
            44,
            44,
            12,
            9,
            30,
            40,
            40,
            11,
            24,
            11,
            14,
            18,
            12,
            16,
            14,
            16,
            18,
            16,
            30,
            14,
            44,
        ],
    )


#: Phase 00 names the master inventory ``<register prefix>_<count>`` followed by this suffix.
INVENTORY_FILENAME_SUFFIX = "Input_Master_Inventory.xlsx"

#: Inventory columns a reader needs to bind a file to its registered raw original. Columns added
#: to the inventory later are optional, so registers sealed before them remain readable.
INVENTORY_IDENTITY_COLUMNS: tuple[str, ...] = ("no", "raw_path", "checksum_sha256")


def read_inventory_xlsx(path: Path) -> list[dict[str, str]]:
    """Read the master inventory written by :func:`write_inventory_xlsx`, one row per input.

    Every value is returned as text and an empty cell as ``""``, so a blank Drive file id stays
    blank rather than becoming a placeholder.
    """
    from openpyxl import load_workbook

    workbook = load_workbook(Path(path), read_only=True, data_only=True)
    try:
        if "Master Inventory" not in workbook.sheetnames:
            raise ValueError(f"{Path(path).name} has no Master Inventory sheet")
        rows = workbook["Master Inventory"].iter_rows(values_only=True)
        header = [str(value) if value is not None else "" for value in next(rows, ())]
        missing = [column for column in INVENTORY_IDENTITY_COLUMNS if column not in header]
        if missing:
            raise ValueError(f"{Path(path).name} lacks inventory columns {missing}")
        return [
            {
                name: "" if value is None else str(value)
                for name, value in zip(header, row, strict=False)
                if name
            }
            for row in rows
            if any(value not in (None, "") for value in row)
        ]
    finally:
        workbook.close()


def write_confidence_ranking_xlsx(rows: Iterable[dict[str, object]], path: Path) -> Path:
    """Write the data confidence ranking."""
    return write_table_xlsx(
        rows,
        CONFIDENCE_COLUMNS,
        path,
        sheet_title="Data Confidence",
        widths=[5, 28, 44, 8, 18, 12, 40, 16, 12],
    )


def write_integrity_log_xlsx(records: Sequence[ChecksumRecord], path: Path) -> Path:
    """Write the raw-data integrity log (checksums + size, one row per raw file)."""
    rows: list[dict[str, object]] = [
        {
            "filename": r.filename,
            "relative_path": r.relative_path,
            "sha256": r.sha256,
            "size_bytes": r.size_bytes,
            "size_mb": round(r.size_bytes / (1024 * 1024), 4),
        }
        for r in records
    ]
    return write_table_xlsx(
        rows,
        ["filename", "relative_path", "sha256", "size_bytes", "size_mb"],
        path,
        sheet_title="Raw Integrity Log",
        widths=[44, 50, 66, 14, 12],
    )


def write_checksum_register_csv(records: Sequence[ChecksumRecord], path: Path) -> Path:
    """Write the SHA-256 checksum register as CSV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["filename", "relative_path", "sha256", "size_bytes"])
        for r in records:
            w.writerow([r.filename, r.relative_path, r.sha256, r.size_bytes])
    return path


def read_checksum_register_csv(path: Path) -> dict[str, str]:
    """Read a checksum register back into ``{relative_path: sha256}``."""
    path = Path(path)
    out: dict[str, str] = {}
    if not path.exists():
        return out
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            out[row["relative_path"]] = row["sha256"]
    return out
