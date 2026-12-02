"""The tier of each hole a drill package draws, in words a reader cannot take for a target.

A drill calculation proposes target holes with near-miss holes beside them, or where its target
volumes give none, near-miss holes or a best exploration hole with the options behind it, and
beside any of them a deposit-body hole through each deposit-hypothesis body that glows in the
3-D view (``hole_tiers``, ``body_holes``). Each drawn hole's tier is its row's (``tier``; a run
made before the tiers designed target holes only). A near-miss, deposit-body or best exploration
hole is labelled as such wherever it is named, its purpose says which ground or body it tests and
how near that ground came or how strongly the body's evidence favours its deposit model, and its
design page opens with its tier, its chance of meeting target and the interval it tests. The
grounds are the run's (``Hole_Tier_Grounds.csv``, ``hole_tiers`` in ``Designs_Summary.json``).
Nothing is recalculated.
"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, EXPLORATION, NEAR_MISS, TARGET
from mining_pipeline.core.drilling.package_models import num, vertical
from mining_pipeline.core.interpretation.deposit_bands import factor_text

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = [
    "BESIDE_PROGRAMME",
    "NOT_TARGET_NOTE",
    "TIER_HEADINGS",
    "TIER_PROGRAMMES",
    "body_words",
    "chance",
    "programme_heading",
    "read_tiers",
    "targeted",
    "tier_details",
    "tier_label",
    "tier_lines",
    "tier_status",
    "tier_target",
]

#: What a design page opens with for each tier.
TIER_HEADINGS = {
    TARGET: "TARGET HOLE",
    NEAR_MISS: "NEAR-MISS HOLE - NOT A TARGET",
    DEPOSIT_BODY: "DEPOSIT-BODY HOLE - NOT A TARGET",
    EXPLORATION: "BEST EXPLORATION HOLE - NOT A TARGET",
}
#: How the summary heads a programme of each tier.
TIER_PROGRAMMES = {
    TARGET: "PROGRAMME HOLES",
    NEAR_MISS: "PROGRAMME HOLES: NEAR-MISS HOLES - NOT TARGETS",
    DEPOSIT_BODY: "PROGRAMME HOLES: DEPOSIT-BODY HOLES - NOT TARGETS",
    EXPLORATION: "PROGRAMME HOLES: BEST EXPLORATION HOLES - NOT TARGETS",
}
#: How the summary heads a programme of target holes with near-miss holes beside them.
BESIDE_PROGRAMME = (
    "PROGRAMME HOLES: TARGET HOLES, THEN NEAR-MISS HOLES BESIDE THEM - THE NEAR-MISS HOLES ARE "
    "NOT TARGETS"
)
#: The tiers' names in the summary's headings, in programme order.
TIER_PLURALS = {
    NEAR_MISS: "NEAR-MISS HOLES",
    DEPOSIT_BODY: "DEPOSIT-BODY HOLES",
    EXPLORATION: "BEST EXPLORATION HOLES",
}
#: What the design table says where some of its holes are of a tier other than target.
NOT_TARGET_NOTE = (
    " NO TARGET: the near-miss, deposit-body and best exploration holes are not target holes; "
    "the hit fraction is each one's chance of meeting target."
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


def programme_heading(S: PackageScene) -> str:
    """How the summary heads the drawn programme: by its tier where it holds one, else its
    target holes first and the other tiers after them, named as no targets."""

    tiers = [t for t in (NEAR_MISS, DEPOSIT_BODY, EXPLORATION) if t in _drawn_tiers(S)]
    if targeted(S):
        if tiers == [NEAR_MISS]:
            return BESIDE_PROGRAMME
        if not tiers:
            return TIER_PROGRAMMES[TARGET]
        names = " AND ".join(TIER_PLURALS[t] for t in tiers)
        return f"PROGRAMME HOLES: TARGET HOLES, THEN {names} BESIDE THEM - THESE ARE NOT TARGETS"
    if len(tiers) == 1:
        return TIER_PROGRAMMES[tiers[0]]
    if not tiers:
        return TIER_PROGRAMMES[TARGET]
    return f"PROGRAMME HOLES: {', THEN '.join(TIER_PLURALS[t] for t in tiers)} - NOT TARGETS"


def _drawn_tiers(S: PackageScene) -> set[str]:
    return {d["tier"] for d in S.designs if d["programme"]}


def targeted(S: PackageScene) -> bool:
    """Whether the package draws a target hole."""

    return any(d["tier"] == TARGET and d["programme"] for d in S.designs)


def chance(row: dict[str, Any]) -> float:
    """A hole's chance of meeting target: over its deviated paths where the run forecast them,
    else on its planned path."""

    deviated = num(row.get("deviated_hit_fraction"))
    return deviated if math.isfinite(deviated) else num(row.get("hit_fraction"))


#: A tier's design options as their labels name them.
OPTION_KINDS = {NEAR_MISS: "near-miss", DEPOSIT_BODY: "deposit-body", EXPLORATION: "exploration"}


def body_words(row: dict[str, Any]) -> str:
    """The body a deposit-body hole is aimed at, with its rank in its area and its leading
    deposit model's Bayes factor against barren ground and band of evidence."""

    factor = num(row.get("body_bayes_factor"))
    rank, ranked = num(row.get("body_rank")), num(row.get("body_ranked"))
    area = row.get("body_area")
    where = f" in {area}" if isinstance(area, str) and area else ""
    placed = (
        f", rank {rank:.0f} of {ranked:.0f}{where}"
        if math.isfinite(rank) and math.isfinite(ranked)
        else ""
    )
    return (
        f"{row.get('body_id')}{placed} (leading deposit model {row.get('body_model_label')}, "
        f"Bayes factor {factor_text(factor)} against barren ground, {row.get('body_band')} evidence)"
    )


def tier_label(d: dict[str, Any], rank: int, *, programme: bool = True) -> str:
    """The label of a near-miss, deposit-body or best exploration hole, or of one of its tier's
    options that the package draws beside it."""

    name, design = d["name"], d["design_id"]
    if not programme:
        return f"{name} ({OPTION_KINDS[d['tier']]} design option, NOT A TARGET)"
    if d["tier"] == NEAR_MISS:
        return f"{name} (near-miss hole {rank}, NOT A TARGET; design {design})"
    if d["tier"] == DEPOSIT_BODY:
        body = d["row"].get("body_id")
        return f"{name} (deposit-body hole {rank} through {body}, NOT A TARGET; design {design})"
    which = "best exploration hole" if rank == 1 else f"best exploration option {rank}"
    return f"{name} ({which}, NOT A TARGET; design {design})"


def tier_status(d: dict[str, Any]) -> str:
    """A tier hole's status in the design table."""

    rank = int(num(d["row"].get("programme_rank", 1)))
    if d["tier"] == NEAR_MISS:
        return f"near-miss hole {rank} (NOT A TARGET)"
    if d["tier"] == DEPOSIT_BODY:
        return f"deposit-body hole {rank} through {d['row'].get('body_id')} (NOT A TARGET)"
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


def tier_target(r: dict) -> str:
    """What a design table row's hole tests: its target volume, or the ground or body of a hole
    of another tier, which is no target, with where it passes through it."""

    if r["tier"] == TARGET:
        return f"{r['target_volume']} ({r['region_id']})"
    start, end = num(r.get("ground_from_m")), num(r.get("ground_to_m"))
    along = (
        f", {start:.0f}-{end:.0f} m along" if math.isfinite(start) and math.isfinite(end) else ""
    )
    if r["tier"] == DEPOSIT_BODY:
        return f"none: deposit body {r.get('body_id')} ({r['region_id']}){along}"
    return f"none: {r['tier']} ground {r['region_id']}{along}"


def _body_purpose(d: dict[str, Any], met: float, met_words: str) -> str:
    row, dip = d["row"], d["dip"]
    start, end = num(row.get("body_from_m")), num(row.get("body_to_m"))
    crossed = (
        json.loads(row["bodies_crossed"]) if isinstance(row.get("bodies_crossed"), str) else []
    )
    also = (
        "; it also crosses "
        + ", ".join(
            f"{item['body']} ({item['model']}, {item['band']}) {item['from_m']:.0f}-"
            f"{item['to_m']:.0f} m"
            for item in crossed
        )
        if crossed
        else ""
    )
    share = num(row.get("body_crossing_share"))
    paths = (
        f"; {share:.2f} of its plausible deviated paths run the minimum target metres through it"
        if math.isfinite(share)
        else ""
    )
    return (
        f"Deposit-body hole, NOT A TARGET: tests the deposit-hypothesis body {body_words(row)}, "
        "which glows in the 3-D view; its planned path runs "
        f"{num(row.get('body_m')):.0f} m through the body's own cells, entering at {start:.0f} m "
        f"and leaving at {end:.0f} m along the hole ({vertical(start, dip):.0f}-"
        f"{vertical(end, dip):.0f} m vertical){paths}{also}. It is aimed at a deposit model's "
        "evidence, not at the calculation's target. Chance of meeting target "
        f"{met:.2f} ({met_words})."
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
    if d["tier"] == DEPOSIT_BODY:
        return _body_purpose(d, met, met_words)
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
    body = d["tier"] == DEPOSIT_BODY
    d["intervals"].insert(
        0,
        {
            "design": d["name"],
            "run_hole_id": d["run_hole_id"],
            "from_m": round(start, 1),
            "to_m": round(end, 1),
            "vertical_from_m": round(float(vertical(start, dip)), 1),
            "vertical_to_m": round(float(vertical(end, dip)), 1),
            "kind": "deposit body" if body else "aimed ground",
            "values": body_words(row)
            if body
            else f"{measure} up to {num(row.get('path_aim_peak')):.2f}",
            "statement": f"{TIER_HEADINGS[d['tier']].lower()}, aimed at "
            + (f"body {row.get('body_id')} ({d['region_id']})" if body else d["region_id"])
            + f"; chance of meeting target {chance(row):.2f}",
        },
    )


def tier_lines(S: PackageScene, d: dict[str, Any], wrap) -> list[str]:
    """The opening of a near-miss or best exploration hole's design page: its tier, its chance of
    meeting target and the interval it tests; nothing for a target hole."""

    if d["tier"] == TARGET:
        return []
    row, dip = d["row"], d["dip"]
    start, end = num(row.get("ground_from_m")), num(row.get("ground_to_m"))
    through = (
        f"the deposit-hypothesis body {body_words(row)}"
        if d["tier"] == DEPOSIT_BODY
        else d["region_id"]
    )
    tested = (
        f"it passes through {through} from {start:.0f} to {end:.0f} m along the hole "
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
                "It is proposed to test a deposit-hypothesis body that glows in the 3-D view, "
                "its leading deposit model's evidence against barren ground at least positive; "
                "it is not a target hole."
                if d["tier"] == DEPOSIT_BODY
                else "It is proposed beside the run's target holes, aimed at ground that came "
                "near a target without becoming one; it is not a target hole."
                if targeted(S)
                else "It is proposed because the run found no target a hole can reach; it is "
                "not a target hole."
            )
        ),
        "",
        *_body_size_lines(S, d, wrap),
    ]


def _body_size_lines(S: PackageScene, d: dict[str, Any], wrap) -> list[str]:
    """How deep the body a deposit-body hole tests lies and how big it is, where the package was
    given its deposit-hypotheses run's dimensions (``PackageScene.deposit_bodies``)."""

    from mining_pipeline.core.interpretation.body_dimensions import (
        ANOMALY_STATEMENT,
        dimension_words,
    )

    if d["tier"] != DEPOSIT_BODY:
        return []
    found = (getattr(S, "deposit_bodies", None) or {}).get(str(d["row"].get("body_target")))
    if found is None:
        return []
    return [
        *wrap(f"THE BODY: {d['row'].get('body_id')}: {dimension_words(found)} {ANOMALY_STATEMENT}"),
        "",
    ]
