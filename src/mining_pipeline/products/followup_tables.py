"""Phase 11 budget and readiness workbook rendering."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd


def write_budget_schedule(path: Path, quantities: pd.DataFrame) -> Path:
    import pandas as pd

    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path) as workbook:
        quantities.to_excel(workbook, sheet_name="work_quantities", index=False)
        pd.DataFrame(
            [
                {
                    "note": "quantities derive from the proposed geometry; unit costs and dates "
                    "await commercial contracts and the management schedule"
                }
            ]
        ).to_excel(workbook, sheet_name="basis", index=False)
    return path


def write_readiness(path: Path, readiness: pd.DataFrame) -> Path:
    import pandas as pd

    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path) as workbook:
        readiness.to_excel(workbook, sheet_name="readiness_matrix", index=False)
        pd.DataFrame(
            [
                {"status": "DRILL_READY", "meaning": "all minimum criteria met"},
                {
                    "status": "CONDITIONAL_DRILL",
                    "meaning": "geology strong; trench/geophysics/permit prerequisites open",
                },
                {
                    "status": "HOLD",
                    "meaning": "evidence is excluded or geometry/evidence is insufficient; inspect qualification and criteria",
                },
                {"status": "DO_NOT_DRILL", "meaning": "evidence does not justify drilling"},
            ]
        ).to_excel(workbook, sheet_name="status_definitions", index=False)
    return path
