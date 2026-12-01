"""How a ``drilling.hole-value`` run times its holes on the company's rigs (``rig_time``, the
owner's request of 30 November 2026): the rates measured from a drillhole database run's shift
reports (``core.drilling.rig_time``), the rigs of the equipment file and the core size the drill
calculation sized its holes for, and each hole's days on each rig with the programme's totals.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.core.drilling.rig_time import Measured, RigTimeSpec

__all__ = ["RigTime", "rig_time"]


@dataclass(frozen=True)
class RigTime:
    """What a hole-value run times its holes with: the drillhole database run its rates are
    measured from, the company's rigs (``contracts.Rig``, from the equipment file), the core
    size the drill calculation sized its holes for and the rates measured."""

    spec: RigTimeSpec
    run_id: str
    equipment: Path
    equipment_record: Mapping[str, Any]
    rigs: tuple[Rig, ...]
    core_size: str | None
    measured: Measured

    def timed(self, holes: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
        """``holes`` with each one's time on each rig (``rig_time_by_rig``, JSON, and
        ``rig_time``, in words), and the run's record of how they were timed, with the
        programme's totals."""

        from mining_pipeline.core.drilling.rig_time import METHOD, hole_time, programme_totals
        from mining_pipeline.products import hole_value as product

        measured = self.measured
        times = []
        for item in holes.to_dict("records"):
            by_rig = {
                rig.name: hole_time(
                    float(item["planned_depth_m"]),
                    -float(item["dip_deg"]),
                    self.core_size,
                    rig,
                    measured.rates.get(rig.name),
                    measured.shifts_per_day,
                )
                for rig in self.rigs
            }
            times.append((str(item["hole_id"]), by_rig))
        programme = [
            pair
            for pair, candidate in zip(times, holes["candidate"], strict=True)
            if candidate == "programme"
        ]
        names = [rig.name for rig in self.rigs]
        holes = holes.assign(
            rig_time=[product.rig_time_words(by_rig) for _, by_rig in times],
            rig_time_by_rig=[json.dumps(by_rig, ensure_ascii=False) for _, by_rig in times],
        )
        record = {
            "database_run": self.run_id,
            "equipment": {"path": str(self.equipment), **self.equipment_record},
            "shift_table": self.spec.shift_table,
            "shifts": list(self.spec.shifts),
            "shifts_per_day": measured.shifts_per_day,
            "rig_names": {rig: list(found) for rig, found in self.spec.rigs.items()},
            "left_out_names": dict(self.spec.left_out),
            "names_basis": self.spec.basis,
            "core_size": self.core_size,
            "core_size_basis": (
                "the drill calculation's designs.search.core_size"
                if self.core_size
                else "the drill calculation declares no core size, so each rig's most "
                "conservative capacity stands"
            ),
            "rows": {
                "drilling_shifts": measured.rows,
                "read": measured.rows - len(measured.left_out),
                "left_out": len(measured.left_out),
                "left_out_by_reason": measured.left_out_by_reason(),
                "other_tables": measured.other_tables,
            },
            "left_out": measured.left_out.to_dict("records"),
            "rates": {
                rig: rate.record(measured.shifts_per_day) for rig, rate in measured.rates.items()
            },
            "holes_measured": measured.holes.drop(columns=["first_slot", "last_slot"]).to_dict(
                "records"
            ),
            "moves": measured.moves.to_dict("records"),
            "programme": {
                "holes": [hole for hole, _ in programme],
                "by_rig": programme_totals(programme, names),
            },
            "method": list(METHOD),
        }
        record["statement"] = product.rig_time_statement(record)
        return holes, record


def rig_time(spec: RigTimeSpec, base: Path, database_run: Path, drill: Path) -> RigTime:
    """The rates measured from ``database_run``'s shift reports as ``spec`` reads them, with the
    company's rigs from its equipment file and the drill calculation's core size. A rig the
    specification names that the equipment file does not hold is refused."""

    from mining_pipeline.core.drilling.rig_time import measure
    from mining_pipeline.products import sheet_package
    from mining_pipeline.strict_json import load_json

    folder, run_id = sheet_package.run_folder(
        Path(database_run), "drilling.database", "Drillhole_Database.json"
    )
    table = folder / "csv" / "Shift_Reports.csv"
    if not table.is_file():
        raise ValueError(f"{run_id} records no shift reports (csv/Shift_Reports.csv)")
    collars = pd.read_csv(folder / "csv" / "Collars.csv", dtype={"hole_id": str})
    lengths = dict(
        zip(collars["hole_id"], pd.to_numeric(collars["length_m"], errors="coerce"), strict=True)
    )
    equipment = beside(spec.equipment, base)
    loaded = load_json(equipment)
    if not isinstance(loaded, dict) or not isinstance(loaded.get("rigs"), list):
        raise ValueError(f"{equipment} is not a rig file: it lists no rigs")
    document = cast(dict[str, Any], loaded)
    rigs = tuple(Rig(**item) for item in document["rigs"])
    unknown = sorted(set(spec.rigs) - {rig.name for rig in rigs})
    if unknown:
        raise ValueError(f"rig_time names the rigs {unknown}, which {equipment.name} does not hold")
    native = json.loads((Path(drill) / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    core_size = ((native.get("designs") or {}).get("search") or {}).get("core_size")
    return RigTime(
        spec=spec,
        run_id=run_id,
        equipment=equipment,
        equipment_record={
            key: document[key] for key in ("source", "capacity_basis") if key in document
        },
        rigs=rigs,
        core_size=str(core_size) if core_size else None,
        measured=measure(pd.read_csv(table, low_memory=False), spec, lengths),
    )
