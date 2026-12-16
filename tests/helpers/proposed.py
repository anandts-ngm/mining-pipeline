"""Finished drill calculations and hole-value runs, as the licence view reads them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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
                "expected_share": 0.35,
                "probability_min": 0.3,
                "expected_grade": 0.08,
                "statement": "test",
            }
        ]
    ).to_csv(designs / "Predicted_Grade_Intervals.csv", index=False)
    return folder


def with_body_hole(
    drill: Path, e: float, n: float, *, prefix: str = "TH", body: str = "IP3D-01"
) -> Path:
    """``drill`` (a drill run's scientific folder) with a deposit-body hole ``<prefix>-DB01``
    after its programme, collared at (``e``, ``n``) and aimed through the deposit-hypothesis body
    ``body`` (a Cu skarn, support ratio 7.1, rank 1 of 4 in North), which its planned path runs
    through from 60 to 180 m along the hole; it meets the calculation's target in no plausible
    model and also crosses the body ``MAG-02`` from 190 to 204 m."""

    designs = Path(drill) / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    row = _design("DB01-0001", e, n, rank=len(programme) + 1, hole=f"{prefix}-DB01", dip=-70.0,
                  length=220.0, entry=float("nan"), exit_=float("nan"), hit=0.0, pareto=False)  # fmt: skip
    row |= {
        "deviated_hit_fraction": 0.0,
        "expected_target_m": 0.0,
        "tier": "deposit body",
        "stage": "DEPOSIT BODY",
        "ground_from_m": 60.0,
        "ground_to_m": 180.0,
        "body_target": f"joint-ranked {body}",
        "body_id": body,
        "body_area": "North",
        "body_rank": 1,
        "body_ranked": 4,
        "body_model": "cu_au_skarn",
        "body_model_label": "Cu(-Au-Mo) skarn",
        "body_support_ratio": 7.1,
        "body_band": "positive",
        "body_m": 120.0,
        "body_from_m": 60.0,
        "body_to_m": 180.0,
        "body_crossing_share": 0.95,
        "bodies_crossed": json.dumps(
            [
                {
                    "target": "joint-ranked MAG-02",
                    "body": "MAG-02",
                    "model": "Cu(-Au-Mo) skarn",
                    "band": "weak",
                    "from_m": 190.0,
                    "to_m": 204.0,
                }
            ]
        ),  # fmt: skip
    }
    pd.concat([programme, pd.DataFrame([row])], ignore_index=True).to_csv(
        designs / "Drill_Programme.csv", index=False
    )
    return Path(drill)


#: The limits a drill run records of its collar sites and its trenches' vehicle reach
#: (``Designs_Summary.json``), which word the footnote of a hole or trench kept without an
#: accessible site.
REACH = {"travel_grade_deg": 15.0, "side_slope_deg": 10.0}
SITE_RECORD = {"maximum_terrain_slope_deg": 15.0, "reachability": REACH}
#: The route length a reached hole or trench of ``without_access`` records, and every hole's
#: collar slope.
ROUTE_M = 1240.0
COLLAR_SLOPE_DEG = 8.25


def without_access(drill: Path) -> Path:
    """``drill`` (a drill run's scientific folder) as a run whose first programme hole, and
    first programme trench where it designed trenches, no vehicle reaches: each kept and flagged
    as the owner decided on 8 December 2026, with the limits the run recorded. Each other hole
    and trench a vehicle reaches records its route's length, ``ROUTE_M`` metres, and every hole
    the slope at its collar, ``COLLAR_SLOPE_DEG``."""

    designs = Path(drill) / "06_designs"
    for name in ("Drill_Programme.csv", "Trench_Designs.csv"):
        path = designs / name
        if not path.is_file():
            continue
        table = pd.read_csv(path)
        table["site_flag"] = [*["unreachable"][: len(table)], *[None] * (len(table) - 1)]
        table["route_length_m"] = [float("nan"), *[ROUTE_M] * (len(table) - 1)][: len(table)]
        if name == "Drill_Programme.csv":
            table["terrain_slope_deg"] = COLLAR_SLOPE_DEG
        table.to_csv(path, index=False)
    summary_path = designs / "Designs_Summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    summary["collar_sites"] = SITE_RECORD
    if (designs / "Trench_Designs.csv").is_file():
        summary.setdefault("trenches", {})["reachability"] = REACH
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    return Path(drill)


def with_collar_ground(drill: Path, terrain: Path, reach, *, west: float, north: float,
                       bounds, cell: float = 25.0) -> Path:  # fmt: skip
    """``drill`` (a drill run's scientific folder) as a run that read ``terrain`` and searched
    its collars over the analysis extent ``bounds`` (west, south, east, north), recording the
    limits of ``SITE_RECORD``, and wrote its vehicle reach: ``reach``, the classes of
    ``site_reach.REACH_CLASSES`` over ``cell`` m cells from ``west`` and ``north``."""

    from rasterio.transform import from_origin

    from tests.helpers.rasters import write_raster

    drill = Path(drill)
    spec_path = drill / "Operation_Native_Spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["terrain"] = str(terrain)
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    (drill / "00_extent").mkdir(exist_ok=True)
    (drill / "00_extent" / "Analysis_Extent.json").write_text(
        json.dumps({"bounds": [float(value) for value in bounds]}), encoding="utf-8"
    )
    write_raster(
        drill / "06_designs" / "Reachable_Ground.tif",
        reach,
        crs=f"EPSG:{spec['epsg']}",
        transform=from_origin(west, north, cell, cell),
        dtype="uint8",
    )
    summary_path = drill / "06_designs" / "Designs_Summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    summary["collar_sites"] = SITE_RECORD
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    return drill


#: Two rigs as a company's equipment file declares them, drilling no flatter than 60 degrees
#: (the processing standard's flattest hole): the first drills 800 m of HQ, held by its HQ
#: capacity below its rope, the second 1300 m.
RIGS: list[dict[str, Any]] = [
    {"name": "C1300", "capacities_m": {"NQ": 1300, "HQ": 800}, "wireline_rope_m": 1200},
    {"name": "C1800G", "capacities_m": {"NQ": 1800, "HQ": 1300}, "wireline_rope_m": 1800},
]


def with_rigs(drill: Path, rigs=RIGS, *, core_size: str = "HQ") -> Path:
    """``drill`` (a drill run's scientific folder) as a sealed run that read ``rigs`` from an
    equipment file named beside its specification and searched for ``core_size`` core: its
    manifest records the file's bytes as it read them, as ``run_file`` asks."""

    from mining_pipeline.core.datasets.fingerprints import sha256_bytes

    drill = Path(drill)
    config = drill.parents[4] / "config"
    equipment = config / "equipment" / "rigs.json"
    equipment.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps({"rigs": rigs}).encode("utf-8")
    equipment.write_bytes(content)
    spec_path = drill / "Operation_Native_Spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["equipment"] = "../equipment/rigs.json"
    spec.setdefault("designs", {}).setdefault("search", {})["core_size"] = core_size
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    base = config / "drilling"
    (drill / "Operation_Spec.json").write_text(
        json.dumps({"native_source": {"path": str(base / "drill.json"), "resolved_input_base": str(base)}}),
        encoding="utf-8",
    )  # fmt: skip
    entry = {
        "source_keys": ["native_source"],
        "configured_path": str(equipment),
        "status": "consumed",
        "sha256": sha256_bytes(content),
        "size_bytes": len(content),
    }
    manifest = {
        "run_id": drill.parents[2].name,
        "input_snapshots": [{"phase_id": "11", "entries": [entry]}],
    }
    (drill.parents[2] / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return drill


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


def with_trenches(
    drill: Path,
    e: float,
    n: float,
    ids: tuple[str, ...] = ("TR-01",),
    kinds: tuple[str, ...] = (),
) -> Path:
    """``drill`` (a drill run's scientific folder) with programme trenches ``ids``, each 80 m
    east to west from (``e``, ``n``), the next 60 m north, in programme order, and an option
    beside the first that is not in the programme. ``kinds`` gives each programme trench's kind
    of ground (a target volume where not given); a shared anomaly is ``SA<rank>``, where the IP
    and the soil agree. Each is dug as a trench with a stepped stretch and two pits."""

    import json

    from mining_pipeline.core.drilling.trench_design import GROUND_COLUMNS, TRENCH_COLUMNS
    from mining_pipeline.core.drilling.trench_grounds import GROUND_CODES

    rows, grounds = [], []
    for rank, trench in enumerate([*ids, ""], start=1):
        programme = bool(trench)
        kind = kinds[rank - 1] if programme and rank <= len(kinds) else "target"
        region = (GROUND_CODES[kind] or "TV") + f"{rank:02d}"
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
                "ground_kind": kind,
                "strike_deg": 0.0,
                "strike_source": "measured attitudes",
                "angle_to_strike_deg": 90.0,
                "slope_handling": "trench; 10 m stepped; 2 pits where too steep for a trench",
                "trench_m": 70.0,
                "stepped_m": 10.0,
                "pits": 2,
                "undug_m": 0.0,
                "shortened_m": 0.0,
                "pieces": json.dumps([[0.0, 40.0, "trench"], [50.0, 80.0, "stepped trench"]]),
                "pit_chainages_m": json.dumps([42.0, 47.0]),
                "volume_m3": 843.0,
                "samples": 62,
                "cost_usd": None,
                "information_gain_nats": 0.18,
                "information_gain_se_nats": 0.01,
            }
        )
        if programme and kind == "shared anomaly":
            rows[-1]["region_id"] = region
            grounds.append(
                {**dict.fromkeys(GROUND_COLUMNS), "ground_id": region, "ground_kind": kind,
                 "families": "IP sections; soil anomalies", "persistence_max_in_reach": 0.0,
                 "status": "trenched", "programme_trench": trench}
            )  # fmt: skip
    pd.DataFrame(rows, columns=list(TRENCH_COLUMNS)).to_csv(
        Path(drill) / "06_designs" / "Trench_Designs.csv", index=False
    )
    if grounds:
        pd.DataFrame(grounds, columns=list(GROUND_COLUMNS)).to_csv(
            Path(drill) / "06_designs" / "Trench_Grounds.csv", index=False
        )
    return drill


def survey_row(survey_id, kind, geometry, *, block=None, recommended=False, rank=1, changes=0.2):
    """A row of a run's Survey_Options.csv over the ground F01."""

    import numpy as np

    from mining_pipeline.core.drilling.survey_design import SURVEY_COLUMNS

    ends = np.asarray(geometry.coords)[[0, -1]] if kind == "ip" else np.full((2, 2), np.nan)
    row = {
        "survey_id": survey_id, "kind": kind, "focus_id": "F01", "focus_status": "near miss",
        "option_rank": rank, "recommended": recommended,
        "orientation": "parallel to the area's IP lines", "azimuth_deg": 90.0,
        "amount": 0.4 if kind != "soil" else 12.0,
        "unit": "samples" if kind == "soil" else "line km", "length_m": 400.0, "readings": 8,
        "cells_read": 40, "focus_cells_read": 10, "depth_m": 120.0, "reliability": 0.4,
        "base_rate": 0.1, "on_target": 0.46, "off_target": 0.1,
        "information_gain_nats": 0.12, "information_gain_se_nats": 0.01,
        "p_focus_changes": changes, "p_focus_changes_se": 0.012, "focus_target_now": False,
        "p_focus_target_after": changes, "focus_peak_now": 0.25, "focus_peak_after_p10": 0.1,
        "focus_peak_after_p50": 0.22, "focus_peak_after_p90": 0.6,
        "focus_peak_change_mean_abs": 0.1, "p_new_region": changes, "p_region_lost": 0.0,
        "p_regions_change": changes, "p_regions_change_se": 0.012,
        "by_region": json.dumps({"F01": {"p_target_after": changes}}),
        "survey_cost_usd": 1200.0, "value_of_information_usd": 2.5e6,
        "value_of_information_se_usd": 0.4e6, "net_value_usd": 2.5e6 - 1200.0,
        "p_decision_changes": 0.1, "decision_now": "undecided", "scenarios": 1024,
        "start_easting": ends[0, 0], "start_northing": ends[0, 1], "end_easting": ends[1, 0],
        "end_northing": ends[1, 1], "geometry_wkt": geometry.wkt,
        "block_wkt": "" if block is None else block.wkt,
    }  # fmt: skip
    return {key: row[key] for key in SURVEY_COLUMNS}


def with_surveys(drill: Path, e: float, n: float) -> Path:
    """``drill`` (a drill run's scientific folder) with its surveys over the ground F01 around
    (``e``, ``n``): the recommended IP line, a second IP line, magnetic infill of two lines and
    soil infill of eight stations, each infill in a block 200 m square."""

    from shapely.geometry import LineString, MultiLineString, MultiPoint, box

    block = box(e - 100.0, n - 100.0, e + 100.0, n + 100.0)
    pd.DataFrame(
        [
            survey_row(
                "F01-IP01", "ip", LineString([(e - 200.0, n), (e + 200.0, n)]),
                recommended=True, changes=0.31,
            ),
            survey_row(
                "F01-IP02", "ip", LineString([(e - 200.0, n + 25.0), (e + 200.0, n + 25.0)]),
                rank=2, changes=0.2,
            ),
            survey_row(
                "F01-MAG01", "magnetics",
                MultiLineString([[(e - 50.0, n - 100.0), (e - 50.0, n + 100.0)],
                                 [(e + 50.0, n - 100.0), (e + 50.0, n + 100.0)]]),
                block=block, changes=0.05,
            ),
            survey_row(
                "F01-SOIL01", "soil",
                MultiPoint([(e - 75.0 + 25 * i, n - 50.0) for i in range(8)]),
                block=block, changes=0.0,
            ),
        ]
    ).to_csv(Path(drill) / "06_designs" / "Survey_Options.csv", index=False)  # fmt: skip
    return drill


def hole_value_run(
    folder: Path,
    drill: Path,
    classes: dict[str, tuple[str, int]],
    *,
    high: dict[str, tuple[str, float]] | None = None,
) -> Path:
    """A finished hole-value run of ``drill`` (a drill run's scientific folder): each design id
    of ``classes`` with its class and rank, its value of information and cost. With ``high``,
    the run is of record at the low base rate and gives each design at both: at the low its
    class and value of record, at the high those of ``high`` (by design id, else the same)."""

    run_id = Path(drill).parents[2].name
    folder = Path(folder) / "runs" / Path(folder).name / "phases" / "11" / "scientific"
    folder.mkdir(parents=True)
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.hole-value"}), encoding="utf-8"
    )
    facts: dict = {"runs": {"drill_run": run_id}}
    if high is not None:
        facts["base_rate"] = "low"
    (folder / "Hole_Value_Facts.json").write_text(json.dumps(facts), encoding="utf-8")
    rows = []
    for design, (hole_class, rank) in classes.items():
        worth = 1_000_000.0 / rank
        row = {
            "hole_id": design,
            "design_id": design,
            "hole_class": hole_class,
            "rank": rank,
            "information_target": "Test area",
            "value_of_information_usd": worth,
            "value_of_information_se_usd": 20_000.0,
            "hole_cost_usd": 55_000.0,
            "net_value_of_information_usd": worth - 55_000.0,
        }
        if high is not None:
            high_class, high_worth = high.get(design, (hole_class, worth))
            for rate, (named, value) in {
                "low": (hole_class, worth),
                "high": (high_class, high_worth),
            }.items():
                row |= {
                    f"value_of_information_usd_{rate}": value,
                    f"net_value_of_information_usd_{rate}": value - 55_000.0,
                    f"hole_class_{rate}": named,
                }
        rows.append(row)
    pd.DataFrame(rows).to_csv(folder / "Hole_Values.csv", index=False)
    return folder
