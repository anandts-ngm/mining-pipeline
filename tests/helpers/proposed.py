"""Finished drill calculations and hole-value runs, as the licence view reads them."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd


def _design(design_id, e, n, *, rank=None, hole=None, dip=-60.0, azimuth=90.0, length=200.0,
            entry=40.0, exit_=90.0, hit=0.5, utility=1.0, pareto=True) -> dict:  # fmt: skip
    row = {
        "design_id": design_id,
        "region_id": design_id.split("-")[0],
        "easting": e,
        "northing": n,
        "rl_m": 1000.0,
        "azimuth_deg": azimuth,
        "dip_deg": dip,
        "planned_depth_m": length,
        "hit_fraction": hit,
        "deviated_hit_fraction": hit - 0.05,
        "expected_target_m": 25.0,
        "entry_m_p10": entry - 10.0,
        "entry_m_p50": entry,
        "entry_m_p90": entry + 15.0,
        "exit_m_p10": exit_ - 15.0,
        "exit_m_p50": exit_,
        "exit_m_p90": exit_ + 10.0,
        "utility_median": utility,
        "pareto_optimal": pareto,
    }
    if hole is not None:
        row |= {"drill_hole_id": hole, "programme_rank": rank, "stage": "INITIAL"}
    return row


def drill_run(folder: Path, e: float, n: float, *, epsg: int, prefix: str = "TH") -> Path:
    """A finished drill calculation of two programme holes, two Pareto-optimal options beside
    them and an option off the Pareto front, around (``e``, ``n``). The first programme hole has
    a predicted log and a grade interval; the specification grades Cu and samples Mo at the
    surface."""

    folder = Path(folder) / "runs" / Path(folder).name / "phases" / "11" / "scientific"
    designs = folder / "06_designs"
    designs.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.calculate"}), encoding="utf-8"
    )
    (folder / "Operation_Native_Spec.json").write_text(
        json.dumps(
            {
                "project": "Test licence",
                "epsg": epsg,
                "grade_model": {"elements": {"Cu": {"cutoffs": [0.1]}}},
                "surface": {"elements": {"Mo": {}}},
            }
        ),
        encoding="utf-8",
    )
    pd.DataFrame(
        [
            _design("TV01-0001", e, n, rank=1, hole=f"{prefix}-01", utility=1.2),
            _design(
                "TV01-0002",
                e + 60.0,
                n,
                rank=2,
                hole=f"{prefix}-02",
                dip=-90.0,
                entry=20.0,
                exit_=60.0,
                hit=0.4,
            ),
        ]  # fmt: skip
    ).to_csv(designs / "Drill_Programme.csv", index=False)
    pd.DataFrame(
        [
            _design("TV01-0001", e, n, utility=1.2),
            _design("TV01-0003", e, n + 60.0, utility=0.9, hit=0.45),
            _design("TV01-0004", e + 60.0, n + 60.0, utility=1.1, hit=0.42),
            _design("TV01-0005", e - 60.0, n, utility=2.0, pareto=False),
        ]
    ).to_csv(designs / "Design_Options.csv", index=False)
    bins = [(0.0, 20.0, 0.0, 0.0), (20.0, 40.0, 0.2, 0.9), (40.0, 60.0, 0.6, 0.8),
            (60.0, 80.0, 0.7, 0.6), (80.0, 100.0, 0.3, 0.7)]  # fmt: skip
    pd.DataFrame(
        [
            {
                "drill_hole_id": f"{prefix}-01",
                "from_m": a,
                "to_m": b,
                "target_fraction": target,
                "class_volcanic": share if a < 60.0 else 0.1,
                "class_granite": (0.1 if a < 60.0 else share) if a else 0.0,
                "class_outside model": 1.0 if a == 0.0 else 0.0,
            }
            for a, b, target, share in bins
        ]
    ).to_csv(designs / "Predicted_Logs.csv", index=False)
    pd.DataFrame(
        [
            {
                "drill_hole_id": f"{prefix}-01",
                "from_m": 50.0,
                "to_m": 70.0,
                "element": "Cu",
                "cutoff": 0.1,
                "unit": "%",
                "probability_mean": 0.35,
                "expected_grade": 0.08,
                "statement": "test",
            }
        ]
    ).to_csv(designs / "Predicted_Grade_Intervals.csv", index=False)
    return folder


def empty_drill_run(folder: Path, *, epsg: int) -> Path:
    """A finished drill calculation that designed no hole: no target reached its threshold."""

    folder = Path(folder) / "runs" / Path(folder).name / "phases" / "11" / "scientific"
    (folder / "06_designs").mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.calculate"}), encoding="utf-8"
    )
    (folder / "Operation_Native_Spec.json").write_text(
        json.dumps({"project": "Test licence", "epsg": epsg}), encoding="utf-8"
    )
    (folder / "06_designs" / "Designs_Summary.json").write_text("{}", encoding="utf-8")
    return folder


def with_trenches(drill: Path, e: float, n: float, ids: tuple[str, ...] = ("TR-01",)) -> Path:
    """``drill`` (a drill run's scientific folder) with programme trenches ``ids``, each 80 m
    east to west from (``e``, ``n``), the next 60 m north, in programme order, and an option
    beside the first that is not in the programme."""

    from mining_pipeline.core.drilling.trench_design import TRENCH_COLUMNS

    rows = []
    for rank, trench in enumerate([*ids, ""], start=1):
        programme = bool(trench)
        north = n + 60.0 * (rank - 1) if programme else n + 30.0
        rows.append(
            {
                **dict.fromkeys(TRENCH_COLUMNS),
                "design_id": f"TV{rank:02d}-TR01" if programme else "TV01-TR02",
                "trench_id": trench,
                "programme": programme,
                "programme_rank": rank if programme else None,
                "region_id": f"TV{rank:02d}" if programme else "TV01",
                "option_rank": 1 if programme else 2,
                "orientation": "swept",
                "azimuth_deg": 90.0,
                "length_m": 80.0,
                "start_easting": e,
                "start_northing": north,
                "end_easting": e + 80.0,
                "end_northing": north,
                "expected_target_m": 31.25,
                "target_m_p10": 0.0,
                "target_m_p50": 35.0,
                "target_m_p90": 60.0,
                "expected_target_m_per_m": 0.39,
                "regions_crossed": f"TV{rank:02d}",
                "slope_max_deg": 6.5,
            }
        )
    pd.DataFrame(rows, columns=list(TRENCH_COLUMNS)).to_csv(
        Path(drill) / "06_designs" / "Trench_Designs.csv", index=False
    )
    return drill


def hole_value_run(folder: Path, drill: Path, classes: dict[str, tuple[str, int]]) -> Path:
    """A finished hole-value run of ``drill`` (a drill run's scientific folder): each design id
    of ``classes`` with its class and rank, its value of information and cost."""

    run_id = Path(drill).parents[2].name
    folder = Path(folder) / "runs" / Path(folder).name / "phases" / "11" / "scientific"
    folder.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    (folder / "Hole_Value_Facts.json").write_text(
        json.dumps({"runs": {"drill_run": run_id}}), encoding="utf-8"
    )
    pd.DataFrame(
        [
            {
                "hole_id": design,
                "design_id": design,
                "hole_class": hole_class,
                "rank": rank,
                "information_target": "Test area",
                "value_of_information_usd": 1_000_000.0 / rank,
                "value_of_information_se_usd": 20_000.0,
                "hole_cost_usd": 55_000.0,
                "net_value_of_information_usd": 1_000_000.0 / rank - 55_000.0,
            }
            for design, (hole_class, rank) in classes.items()
        ]
    ).to_csv(folder / "Hole_Values.csv", index=False)
    return folder
