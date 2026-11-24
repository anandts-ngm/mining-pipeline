"""The tier of each hole a drill package draws, in words a reader cannot take for a target.

A drill calculation proposes target holes with near-miss holes beside them, or where its target
volumes give none, near-miss holes or a best exploration hole with the options behind it
(``hole_tiers``). Each drawn hole's
tier is its row's (``tier``; a run made before the tiers designed target holes only). A
near-miss or best exploration hole is labelled as such wherever it is named, its purpose says
which ground it tests and how near that ground came, and its design page opens with its tier,
its chance of meeting target and the interval it tests. The grounds are the run's
(``Hole_Tier_Grounds.csv``, ``hole_tiers`` in ``Designs_Summary.json``). Nothing is
recalculated.
"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.hole_tiers import EXPLORATION, NEAR_MISS, TARGET
from mining_pipeline.core.drilling.package_models import num, vertical

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = [
    "BESIDE_PROGRAMME",
    "TIER_HEADINGS",
    "TIER_PROGRAMMES",
    "chance",
    "read_tiers",
    "targeted",
    "tier_details",
    "tier_label",
    "tier_lines",
    "tier_status",
]

#: What a design page opens with for each tier.
TIER_HEADINGS = {
    TARGET: "TARGET HOLE",
    NEAR_MISS: "NEAR-MISS HOLE - NOT A TARGET",
    EXPLORATION: "BEST EXPLORATION HOLE - NOT A TARGET",
}
#: How the summary heads a programme of each tier.
TIER_PROGRAMMES = {
    TARGET: "PROGRAMME HOLES",
    NEAR_MISS: "PROGRAMME HOLES: NEAR-MISS HOLES - NOT TARGETS",
    EXPLORATION: "PROGRAMME HOLES: BEST EXPLORATION HOLES - NOT TARGETS",
}
#: How the summary heads a programme of target holes with near-miss holes beside them.
BESIDE_PROGRAMME = (
    "PROGRAMME HOLES: TARGET HOLES, THEN NEAR-MISS HOLES BESIDE THEM - THE NEAR-MISS HOLES ARE "
    "NOT TARGETS"
)


def read_tiers(S: PackageScene) -> None:
    """``S.tier_record`` (the run's ``hole_tiers`` record, empty for a run made before the
    tiers) and ``S.tier_grounds`` (each ground of ``Hole_Tier_Grounds.csv`` by its id)."""

    folder = S.design_root / "06_designs"
    summary = folder / "Designs_Summary.json"
    record = json.loads(summary.read_text(encoding="utf-8")) if summary.is_file() else {}
    S.tier_record = record.get("hole_tiers") or {}
    S.tier_grounds = {}
    path = folder / "Hole_Tier_Grounds.csv"
    if not path.is_file():
        return
    S.inputs.append(("designs: Hole_Tier_Grounds.csv", path, True))
    try:
        table = pd.read_csv(path, dtype={"region_id": str})
    except pd.errors.EmptyDataError:
        return
    S.tier_grounds = {
        str(row["region_id"]): {str(key): value for key, value in row.items()}
        for row in table.to_dict("records")
        if isinstance(row["region_id"], str) and row["region_id"]
    }


def targeted(S: PackageScene) -> bool:
    """Whether the package draws a target hole."""

    return any(d["tier"] == TARGET and d["programme"] for d in S.designs)


def chance(row: dict[str, Any]) -> float:
    """A hole's chance of meeting target: over its deviated paths where the run forecast them,
    else on its planned path."""

    deviated = num(row.get("deviated_hit_fraction"))
    return deviated if math.isfinite(deviated) else num(row.get("hit_fraction"))


def tier_label(d: dict[str, Any], rank: int, *, programme: bool = True) -> str:
    """The label of a near-miss or best exploration hole, or of one of its tier's options that
    the package draws beside it."""

    name, design = d["name"], d["design_id"]
    if not programme:
        kind = "near-miss" if d["tier"] == NEAR_MISS else "exploration"
        return f"{name} ({kind} design option, NOT A TARGET)"
    if d["tier"] == NEAR_MISS:
        return f"{name} (near-miss hole {rank}, NOT A TARGET; design {design})"
    which = "best exploration hole" if rank == 1 else f"best exploration option {rank}"
    return f"{name} ({which}, NOT A TARGET; design {design})"


def tier_status(d: dict[str, Any]) -> str:
    """A tier hole's status in the design table."""

    rank = int(num(d["row"].get("programme_rank", 1)))
    if d["tier"] == NEAR_MISS:
        return f"near-miss hole {rank} (NOT A TARGET)"
    which = "best exploration hole" if rank == 1 else f"exploration option {rank}"
    return f"{which} (NOT A TARGET)"


def _ground_words(S: PackageScene, ground: dict[str, Any]) -> str:
    """Where a ground lies and how big it is."""

    cells = int(num(ground.get("cells")))
    return (
        f"{cells} cell{'s' if cells != 1 else ''} of {S.grid.cell:.0f} m centred E "
        f"{num(ground.get('centroid_easting')):.0f} N {num(ground.get('centroid_northing')):.0f} "
        f"RL {num(ground.get('centroid_elevation_m')):.0f}, "
        f"{num(ground.get('depth_top_m')):.0f}-{num(ground.get('depth_bottom_m')):.0f} m below "
        "ground"
    )


def _purpose(S: PackageScene, d: dict[str, Any]) -> str:
    targets = S.spec.get("targets", {})
    bar = num(targets.get("persistence_threshold"))
    cutoff = num(targets.get("belief_threshold"))
    ground = S.tier_grounds.get(d["region_id"], {})
    region = d["region_id"]
    met = chance(d["row"])
    met_words = (
        "no plausible model makes a target along it"
        if met == 0
        else "the share of the plausible models in which it crosses target"
    )
    if d["tier"] == NEAR_MISS:
        holds = ground.get("holds")
        what = (
            f"undecided volume {holds} ({region})"
            if ground.get("ground_status") == "undecided"
            else f"near miss {region}"
        )
        return (
            f"Near-miss hole, NOT A TARGET: tests {what}, ground whose persistence came "
            f"near the bar of {bar:g} without clearing it (up to "
            f"{num(ground.get('persistence_max')):.2f}); "
            + (_ground_words(S, ground) if ground else "its ground")
            + f". Chance of meeting target {met:.2f} ({met_words})."
        )
    measure = str(ground.get("aim_measure") or (S.tier_record.get("aim") or {}).get("aim_measure"))
    against = (
        f"against the bar of {bar:g}"
        if measure == "persistence"
        else f"against the belief cutoff of {cutoff:g} that makes a target"
    )
    return (
        "Best exploration hole, NOT A TARGET: no target volume and no near miss gave a hole, so "
        f"it is aimed at {region}, the ground closest to being a target by its {measure} (up to "
        f"{num(ground.get('aim_peak')):.2f} {against}; the ground holds the cells at or above "
        f"{num(ground.get('aim_floor')):.3f}): "
        + (_ground_words(S, ground) if ground else "its ground")
        + f". Chance of meeting target {met:.2f} ({met_words})."
    )


def tier_details(S: PackageScene, d: dict[str, Any]) -> None:
    """A near-miss or best exploration hole's purpose and the interval through the ground it is
    aimed at (``aimed ground``), added to what ``design_expectations`` made of it."""

    if d["tier"] == TARGET:
        return
    d["purpose"] = _purpose(S, d)
    row, dip = d["row"], d["dip"]
    start, end = num(row.get("ground_from_m")), num(row.get("ground_to_m"))
    if not (math.isfinite(start) and math.isfinite(end) and end > start):
        return
    measure = str(row.get("aim_measure") or "persistence")
    d["intervals"].insert(
        0,
        {
            "design": d["name"],
            "run_hole_id": d["run_hole_id"],
            "from_m": round(start, 1),
            "to_m": round(end, 1),
            "vertical_from_m": round(float(vertical(start, dip)), 1),
            "vertical_to_m": round(float(vertical(end, dip)), 1),
            "kind": "aimed ground",
            "values": f"{measure} up to {num(row.get('path_aim_peak')):.2f}",
            "statement": f"{TIER_HEADINGS[d['tier']].lower()}, aimed at {d['region_id']}; "
            f"chance of meeting target {chance(row):.2f}",
        },
    )


def tier_lines(S: PackageScene, d: dict[str, Any], wrap) -> list[str]:
    """The opening of a near-miss or best exploration hole's design page: its tier, its chance of
    meeting target and the interval it tests; nothing for a target hole."""

    if d["tier"] == TARGET:
        return []
    row, dip = d["row"], d["dip"]
    start, end = num(row.get("ground_from_m")), num(row.get("ground_to_m"))
    tested = (
        f"it passes through {d['region_id']} from {start:.0f} to {end:.0f} m along the hole "
        f"({vertical(start, dip):.0f}-{vertical(end, dip):.0f} m vertical)"
        if math.isfinite(start) and math.isfinite(end)
        else f"its planned path does not pass through {d['region_id']}'s cells"
    )
    entry = num(row.get("entry_m_p50"))
    target = (
        f"; where it meets target, the median entry is {entry:.0f} m and exit "
        f"{num(row.get('exit_m_p50')):.0f} m along the hole"
        if np.isfinite(entry)
        else ""
    )
    return [
        f"TIER: {TIER_HEADINGS[d['tier']]}",
        *wrap(
            f"Chance of meeting target {chance(row):.2f} (the share of the plausible models in "
            f"which the hole crosses target); {tested}{target}; planned length "
            f"{d['length']:.0f} m ({vertical(d['length'], dip):.0f} m vertical). "
            + (
                "It is proposed beside the run's target holes, aimed at ground that came near a "
                "target without becoming one; it is not a target hole."
                if targeted(S)
                else "It is proposed because the run found no target a hole can reach; it is "
                "not a target hole."
            )
        ),
        "",
    ]
