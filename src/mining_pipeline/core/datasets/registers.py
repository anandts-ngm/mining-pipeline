"""The master inventories older runs sealed in Phase 00.

Phase 00, the raw-files archive, is retired, so no run writes an inventory now. Deliveries
written before then hold the inventories of their producing runs, and verifying a delivery reads
them to bind its files to their raw originals.
"""

from __future__ import annotations

from pathlib import Path

#: Phase 00 names the master inventory ``<register prefix>_<count>`` followed by this suffix.
INVENTORY_FILENAME_SUFFIX = "Input_Master_Inventory.xlsx"

#: Inventory columns a reader needs to bind a file to its registered raw original. Columns added
#: to the inventory later are optional, so registers sealed before them remain readable.
INVENTORY_IDENTITY_COLUMNS: tuple[str, ...] = ("no", "raw_path", "checksum_sha256")


def read_inventory_xlsx(path: Path) -> list[dict[str, str]]:
    """Read a master inventory, one row per registered input.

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
