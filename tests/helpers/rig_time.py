"""Synthetic shift reports, rig file and drillhole database run for the rig-time tests.

Two rigs, ``Small`` and ``Large``. In the reports the crews write ``S-1`` or ``S1`` for the
Small, ``L-1`` for the Large, ``L-9`` for a rig the company does not have and ``Unsure`` where
the rig was not confirmed. A day has a ``Day`` and a ``Night`` shift, in that order.

On the Small, H1 runs 0-120 m over four shifts with no row for the second day's day shift (30 m
a shift), H2 0-60 m over four shifts, two of them without a row (15 m a shift, 80 m long), and
H3 starts at 10 m (40 m a shift): 260 m over 10 shifts, 26 m a shift pooled. H1 to H2 is a
measured move of no whole shift; H2 to H3 is not measured, H3 having no row of 0-10 m.

On the Large, L1 runs 0-75 m over three shifts (25 m a shift) and L2 0-80 m of its 100 m over
two (40 m a shift): 155 m over 5 shifts, 31 m a shift. L1 to L2 is a measured move of two whole
shifts. L3 reaches 90 m, but a row of the L-9 lies in its stretch, so it is not measured; L2 to L3
is not measured either, L2's last 20 m having no row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

SHIFTS = ("Day", "Night")
RIGS = {"Small": ["S-1", "S1"], "Large": ["L-1"]}
LEFT_OUT = {"L-9": "no company rig", "Unsure": "the report marks the rig unverified"}
LENGTHS = {"H1": 120.0, "H2": 80.0, "H3": 90.0, "L1": 75.0, "L2": 100.0, "L3": 90.0, "H4": 20.0}
RIG_FILE: list[dict[str, Any]] = [
    {"name": "Small", "capacities_m": {"NQ": 600, "HQ": 400, "PQ": 250}, "wireline_rope_m": 500},
    {"name": "Large", "capacities_m": {"NQ": 1200, "HQ": 900}, "wireline_rope_m": 1200},
]
EQUIPMENT = {"source": "test rig file", "capacity_basis": "test envelope", "rigs": RIG_FILE}


def _row(hole, rig, day, shift, start, end, table="drilling shifts") -> dict[str, Any]:
    return {
        "rig": rig,
        "source": "test",
        "date": f"2026-10-{day:02d}",
        "shift": shift,
        "size": "HQ",
        "from_m": start,
        "to_m": end,
        "drilled_m": end - start if table == "drilling shifts" else None,
        "hole_id": hole,
        "table": table,
        "source_file": f"{hole}.xlsx",
        "source_sheet": "shifts",
    }


def shift_reports() -> pd.DataFrame:
    """The synthetic ``Shift_Reports.csv``."""

    rows = [
        _row("H1", "S-1", 1, "Day", 0.0, 30.0),
        _row("H1", "S-1", 1, "Night", 30.0, 60.0),
        _row("H1", "S-1", 2, "Night", 90.0, 120.0),
        _row("H1", "S-1", 1, "Day", 0.0, 6.0, table="casing"),
        _row("H2", "S1", 3, "Day", 0.0, 20.0),
        _row("H2", "S-1", 4, "Night", 40.0, 60.0),
        _row("H3", "S-1", 6, "Day", 10.0, 50.0),
        _row("H3", "S-1", 6, "Night", 50.0, 90.0),
        _row("L1", "L-1", 1, "Night", 0.0, 25.0),
        _row("L1", "L-1", 2, "Day", 25.0, 50.0),
        _row("L1", "L-1", 2, "Night", 50.0, 75.0),
        _row("L2", "L-1", 4, "Day", 0.0, 40.0),
        _row("L2", "L-1", 4, "Night", 40.0, 80.0),
        _row("L3", "L-1", 6, "Day", 0.0, 30.0),
        _row("L3", "L-9", 6, "Night", 30.0, 60.0),
        _row("L3", "L-1", 7, "Day", 60.0, 90.0),
        _row("H4", "Unsure", 8, "Day", 0.0, 10.0),
        _row("H4", "", 8, "Night", 10.0, 20.0),
    ]
    return pd.DataFrame(rows).assign(source_row=range(2, 2 + len(rows)))


def rig_time_spec(equipment: str = "rigs.json") -> dict[str, Any]:
    """The ``rig_time`` block of a hole-value specification for the synthetic reports."""

    return {
        "equipment": equipment,
        "shift_table": "drilling shifts",
        "shifts": list(SHIFTS),
        "rigs": RIGS,
        "left_out": LEFT_OUT,
        "basis": "the test's crews",
    }


def database_run(folder: Path) -> Path:
    """A finished ``drilling.database`` run holding the synthetic shift reports and collars."""

    csv = folder / "csv"
    csv.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.database"}), encoding="utf-8"
    )
    (folder / "Drillhole_Database.json").write_text("{}", encoding="utf-8")
    shift_reports().to_csv(csv / "Shift_Reports.csv", index=False)
    pd.DataFrame({"hole_id": list(LENGTHS), "length_m": list(LENGTHS.values())}).to_csv(
        csv / "Collars.csv", index=False
    )
    return folder


def equipment(path: Path) -> Path:
    path.write_text(json.dumps(EQUIPMENT), encoding="utf-8")
    return path
