"""The tier of each hole a drill package draws, in words a reader cannot take for a target.

A drill calculation proposes target holes with near-miss holes beside them, or where its target
volumes give none, near-miss holes, and beside any of them a deposit-body hole through each
deposit-hypothesis body that glows in the 3-D view; where it proposes none of these, a best
exploration hole with the options behind it (``hole_tiers``, ``body_holes``). Each drawn hole's
tier is its row's (``tier``; a run made before the tiers designed target holes only). A
near-miss, deposit-body or best exploration hole is labelled as such wherever it is named, and
its purpose says which ground or body it tests and how near that ground came or where the hole
runs through the body. A near-miss or best exploration hole's design page says once that it is
no target, in the label it opens with (the owner's rule for drill packages, 3 December 2026: a
limitation is stated once). A deposit-body hole is named by its body's own evidence instead
(``body_holes.body_evidence``: the body, its leading deposit model, that model's support ratio and
band), never by a nought chance of meeting a target it is not aimed at (the owner's decision of
7 December 2026); the tables' column gives its chance of crossing the body, the chance its value
of information is taken times (:func:`crossing_chance`). Where no plausible model makes a target
along a hole, its page says so in one line in place of an empty interval table
(:func:`meets_no_target`).
The grounds are the run's (``Hole_Tier_Grounds.csv``, ``hole_tiers`` in ``Designs_Summary.json``).
Nothing is recalculated.
"""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Any

import pandas as pd

from mining_pipeline.core.drilling.body_holes import body_evidence
from mining_pipeline.core.drilling.collar_sites import flagged
from mining_pipeline.core.drilling.design_records import body_models
from mining_pipeline.core.drilling.field_ids import FIELD_ID
from mining_pipeline.core.drilling.hole_tiers import (
    DEPOSIT_BODY,
    EXPLORATION,
    NEAR_MISS,
    TARGET,
    tier_of,
)
from mining_pipeline.core.drilling.package_models import num
from mining_pipeline.core.drilling.trajectories import vertical
from mining_pipeline.core.interpretation.deposit_bands import factor_text

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = [
    "BESIDE_PROGRAMME",
    "FIELD_STATUSES",
    "NOT_TARGET_NOTE",
    "NO_TARGET_ALONG",
    "TIER_PROGRAMMES",
    "body_size_lines",
    "chance",
    "crossing_chance",
    "design_label",
    "expected_target",
    "field_status",
    "field_words",
    "meets_no_target",
    "programme_heading",
    "read_tiers",
    "targeted",
    "tier_aim",
    "tier_details",
    "tier_kind",
    "tier_label",
    "tier_ranks",
    "tier_status",
    "tier_target",
    "unsited_note",
]

#: How the summary heads a programme of each tier.
TIER_PROGRAMMES = {
    TARGET: "PROGRAMME HOLES",
    NEAR_MISS: "PROGRAMME HOLES: NEAR-MISS HOLES - NOT TARGETS",
    DEPOSIT_BODY: "PROGRAMME HOLES: DEPOSIT-BODY HOLES - EACH TESTS A DEPOSIT-HYPOTHESIS BODY",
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
#: What a heading naming several tiers says of each tier other than target.
TIER_HEADING_NOTES = {
    NEAR_MISS: "THE NEAR-MISS HOLES ARE NOT TARGETS",
    DEPOSIT_BODY: "EACH DEPOSIT-BODY HOLE TESTS A DEPOSIT-HYPOTHESIS BODY",
    EXPLORATION: "THE BEST EXPLORATION HOLES ARE NOT TARGETS",
}
#: What the design table says where some of its holes are of a tier other than target.
NOT_TARGET_NOTE = (
    " NO TARGET: the near-miss and best exploration holes are not target holes, and each "
    "deposit-body hole tests a deposit-hypothesis body; the hit fraction is each one's chance of "
    "meeting target."
)
#: What a design page and a hole's section say in place of the predicted target interval where
#: no plausible model makes a target along the hole (:func:`meets_no_target`).
NO_TARGET_ALONG = "no plausible model makes a target along the hole"


def expected_target(metres, spec: str = ".1f", words: str = "of target") -> str:
    """A hole's or a trench's expected target metres in words: ``expected 12.5 m of target``, or
    where they round to nought at ``spec``, that no target is expected, rather than a nought a
    reader could take for a measured length."""

    value = num(metres)
    if not math.isfinite(value):
        return "expected target not recorded"
    if float(format(value, spec)) == 0:
        return "no target expected"
    return f"expected {value:{spec}} m {words}"


def read_tiers(S: PackageScene) -> None:
    """``S.tier_record`` (the run's ``hole_tiers`` record, empty for a run made before the
    tiers), ``S.site_record`` (its ``collar_sites`` record, which words the footnote of a hole
    kept without an accessible site) and ``S.tier_grounds`` (each ground of
    ``Hole_Tier_Grounds.csv`` by its id)."""

    folder = S.design_root / "06_designs"
    summary = folder / "Designs_Summary.json"
    record = json.loads(summary.read_text(encoding="utf-8")) if summary.is_file() else {}
    S.tier_record = record.get("hole_tiers") or {}
    S.site_record = record.get("collar_sites") or {}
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


def unsited_note(drawn) -> str:
    """The footnotes of the asterisk after the id of a hole or trench kept though no site met the
    slope limit and the vehicle reach, or of a deposit-body hole kept beyond the hole's limits
    (each drawn design's or trench's ``site_note``, ``collar_sites.site_footnote`` worded from
    the run's record), where any of ``drawn`` is one; empty otherwise. A page states each once,
    however many of its holes or trenches carry it."""

    return " ".join(dict.fromkeys(item["site_note"] for item in drawn if item.get("site_note")))


def programme_heading(S: PackageScene) -> str:
    """How the summary heads the drawn programme: by its tier where it holds one, else its
    target holes first and the other tiers after them, named as no targets."""

    tiers = [t for t in (NEAR_MISS, DEPOSIT_BODY, EXPLORATION) if t in _drawn_tiers(S)]
    notes = "; ".join(TIER_HEADING_NOTES[t] for t in tiers)
    if targeted(S):
        if tiers == [NEAR_MISS]:
            return BESIDE_PROGRAMME
        if not tiers:
            return TIER_PROGRAMMES[TARGET]
        names = " AND ".join(TIER_PLURALS[t] for t in tiers)
        return f"PROGRAMME HOLES: TARGET HOLES, THEN {names} BESIDE THEM - {notes}"
    if len(tiers) == 1:
        return TIER_PROGRAMMES[tiers[0]]
    if not tiers:
        return TIER_PROGRAMMES[TARGET]
    return f"PROGRAMME HOLES: {', THEN '.join(TIER_PLURALS[t] for t in tiers)} - {notes}"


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


def crossing_chance(row: dict[str, Any]) -> float:
    """A hole's chance of crossing what it is aimed at, the chance the value of its information
    is taken times (``drilling.hole-value``): a deposit-body hole's share of deviated paths that
    run the minimum target metres through the body's own cells, any other hole's chance of
    meeting target (:func:`chance`)."""

    if tier_of(row.get("tier")) == DEPOSIT_BODY:
        return num(row.get("body_crossing_share"))
    return chance(row)


#: A drawn hole's standing in the field: approved where the field team has approved its pad and
#: access on the ground (the package's ``field_approved``), blocked where its collar breaks a
#: limit the search set aside to keep it (``collar_sites.flagged``), else a candidate.
FIELD_STATUSES = ("approved", "candidate", "blocked")


def field_status(d: dict[str, Any], approved=()) -> str:
    """A drawn hole's standing in the field (:data:`FIELD_STATUSES`); ``approved`` holds the
    drill hole ids the package declares approved."""

    if d.get("programme") and d["name"] in approved:
        return FIELD_STATUSES[0]
    return FIELD_STATUSES[2] if flagged(d["row"]) else FIELD_STATUSES[1]


def field_words(d: dict[str, Any], approved=()) -> str:
    """A drawn hole's standing in the field in words, for its design page."""

    status = field_status(d, approved)
    if status == FIELD_STATUSES[0]:
        return "Field status: approved; the field team has approved its pad and access."
    if status == FIELD_STATUSES[2]:
        return (
            f"Field status: blocked; its collar breaks a limit ({d['row'].get('site_flag')}), so "
            "it is drilled only once the field team approves this pad and access or finds one "
            "that meets the limits."
        )
    return (
        "Field status: candidate; its collar meets every declared limit on the terrain the run "
        "read, and the field team has still to approve its pad and access."
    )


def meets_no_target(row: dict[str, Any]) -> bool:
    """Whether no plausible model makes a target along a hole: its hit fraction on the planned
    path is nought, and so is that over its deviated paths where the run forecast them. Its
    predicted target interval is then empty, every quantile a dash and every metre nought."""

    deviated = num(row.get("deviated_hit_fraction"))
    return num(row.get("hit_fraction")) == 0 and not deviated > 0


#: A tier's design options as their labels name them.
OPTION_KINDS = {NEAR_MISS: "near-miss", DEPOSIT_BODY: "deposit-body", EXPLORATION: "exploration"}


def tier_ranks(rows) -> dict[int, int]:
    """Each programme hole's number within its tier, in drilling order (``programme_rank``), by
    its place in ``rows`` (the drawn rows, each with whether it is in the programme). A hole of
    a tier other than target is named by this number, so the first near-miss hole is near-miss
    hole 1 however many target holes are drilled before it; its place in the whole programme is
    its row in the design table and its line in the summary, which list the programme in
    drilling order."""

    order = sorted(
        (num(row.get("programme_rank", i + 1)), i, tier_of(row.get("tier")))
        for i, (row, in_programme) in enumerate(rows)
        if in_programme
    )
    counts: dict[str, int] = {}
    ranks = {}
    for _, i, tier in order:
        counts[tier] = counts.get(tier, 0) + 1
        ranks[i] = counts[tier]
    return ranks


def tier_kind(d: dict[str, Any], rank: int) -> str:
    """What a programme hole of a tier other than target is, by its number within its tier
    (:func:`tier_ranks`): ``near-miss hole 1``, ``deposit-body hole 2``, ``best exploration
    hole`` or ``best exploration option 3``."""

    if d["tier"] == NEAR_MISS:
        return f"near-miss hole {rank}"
    if d["tier"] == DEPOSIT_BODY:
        return f"deposit-body hole {rank}"
    return "best exploration hole" if rank == 1 else f"best exploration option {rank}"


def design_label(d: dict[str, Any], rank: int, run_id: str, declared: str | None) -> str:
    """A drawn design's label: a target hole by its programme ``rank`` (with the run's id where
    the package renames it), a tier hole or option by its tier (:func:`tier_label`), any other
    option as one; a label the package declares (``declared``) in their place, keeping the
    asterisk its hole's footnote refers to."""

    if declared is not None:
        return f"{declared} *" if flagged(d["row"]) else declared
    shown = d["shown"]
    if d["tier"] != TARGET:
        return tier_label(d, d["tier_rank"], programme=d["programme"])
    if d["programme"]:
        renamed = f", the run's {run_id}" if run_id != d["name"] else ""
        return f"{shown} (programme hole {rank}{renamed})"
    return (
        f"{shown} ({'Pareto-optimal option' if d['pareto'] else 'a design of the contingent plan'})"
    )


def tier_label(d: dict[str, Any], rank: int, *, programme: bool = True) -> str:
    """The label of a near-miss, deposit-body or best exploration hole, or of one of its tier's
    options that the package draws beside it."""

    name = d["shown"]
    if d["tier"] == DEPOSIT_BODY:
        if not programme:
            return f"{name} (deposit-body design option)"
        return f"{name}, deposit-body hole through {body_evidence(d['row'])}"
    if not programme:
        return f"{name} ({OPTION_KINDS[d['tier']]} design option, NOT A TARGET)"
    return f"{name} ({tier_kind(d, rank)}, NOT A TARGET)"


def tier_aim(d: dict[str, Any]) -> str:
    """What a near-miss or best exploration hole is aimed at, in a few words: the near miss, or
    the ground closest to a target."""

    if d["tier"] == NEAR_MISS:
        return f"near miss {d['region_id']}"
    return f"{d['region_id']}, the ground closest to being a target"


def tier_status(d: dict[str, Any]) -> str:
    """A tier hole's status in the design table, numbered within its tier (``tier_rank``), or
    that it is one of its tier's design options."""

    rank = d["tier_rank"]
    if not d["programme"]:
        return (
            "deposit-body design option"
            if d["tier"] == DEPOSIT_BODY
            else ("design option (NOT A TARGET)")
        )
    if d["tier"] == NEAR_MISS:
        return f"near-miss hole {rank} (NOT A TARGET)"
    if d["tier"] == DEPOSIT_BODY:
        return f"deposit-body hole {rank} through {body_evidence(d['row'])}"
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


def _body_purpose(d: dict[str, Any]) -> str:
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
    rank, ranked = num(row.get("body_rank")), num(row.get("body_ranked"))
    area = row.get("body_area")
    where = f" in {area}" if isinstance(area, str) and area else ""
    placed = (
        f", rank {rank:.0f} of {ranked:.0f}{where} by its leading deposit model's weighted support ratio "
        "against barren ground"
        if math.isfinite(rank) and math.isfinite(ranked)
        else ""
    )
    return (
        f"Tests the deposit-hypothesis body {row.get('body_id')}{placed}, which glows in the 3-D "
        "view, on its deposit model's evidence: its planned path runs "
        f"{num(row.get('body_m')):.0f} m through the body's own cells, entering at {start:.0f} m "
        f"and leaving at {end:.0f} m along the hole ({vertical(start, dip):.0f}-"
        f"{vertical(end, dip):.0f} m vertical){paths}{also}. {_crossing_words(row)}"
    )


def _crossing_words(row: dict[str, Any]) -> str:
    """How a deposit-body hole crosses its body: at the declared plane of the mineralisation, its
    crossing angle and the true thickness of the body along it (``body_true_m``); without one,
    that no measured attitude constrains its azimuth, so it is aimed by the metres it runs
    through the body (the review of 9 December 2026)."""

    true = num(row.get("body_true_m"))
    if not math.isfinite(true):
        return (
            "No measured attitude of the mineralisation constrains its azimuth: it is aimed to "
            "run furthest through the body's own cells, and how steeply it crosses a vein or "
            "layer inside the body is not known."
        )
    low, high = num(row.get("crossing_angle_deg_p10")), num(row.get("crossing_angle_deg_p90"))
    spread = (
        f" ({low:.0f}-{high:.0f} deg over the plane's uncertainty)"
        if math.isfinite(low) and math.isfinite(high) and round(low) != round(high)
        else ""
    )
    return (
        f"It crosses the declared plane of the mineralisation at "
        f"{num(row.get('crossing_angle_deg')):.0f} deg{spread}, so its "
        f"{num(row.get('body_m')):.0f} m through the body are {true:.0f} m of true thickness."
    )


#: The grounds each tier aims at, as a best exploration hole's purpose names those that gave no
#: hole.
TIER_GROUNDS = (
    (TARGET, "target volume"),
    (NEAR_MISS, "near miss"),
    (DEPOSIT_BODY, "deposit-hypothesis body"),
)


def _purpose(S: PackageScene, d: dict[str, Any]) -> str:
    """What a near-miss, deposit-body or best exploration hole tests. It says neither that the
    hole is no target nor its chance of meeting target: on its design page the label says the one
    and the predicted target interval the other."""

    targets = S.spec.get("targets", {})
    bar = num(targets.get("persistence_threshold"))
    cutoff = num(targets.get("belief_threshold"))
    ground = S.tier_grounds.get(d["region_id"], {})
    region = d["region_id"]
    if d["tier"] == DEPOSIT_BODY:
        return _body_purpose(d)
    if d["tier"] == NEAR_MISS:
        holds = ground.get("holds")
        what = (
            f"undecided volume {holds} ({region})"
            if ground.get("ground_status") == "undecided"
            else f"near miss {region}"
        )
        return (
            f"Tests {what}, ground whose persistence came near the bar of {bar:g} without "
            f"clearing it (up to {num(ground.get('persistence_max')):.2f}); "
            + (_ground_words(S, ground) if ground else "its ground")
            + "."
        )
    measure = str(ground.get("aim_measure") or (S.tier_record.get("aim") or {}).get("aim_measure"))
    level = bar if measure == "persistence" else cutoff
    against = ("against the bar" if measure == "persistence" else "against the belief cutoff") + (
        f" of {level:g}" if math.isfinite(level) else ""
    )
    if measure != "persistence":
        against += " that makes a target"
    # A run sealed before 7 December 2026 proposes best exploration holes beside its deposit-body
    # holes, so the sentence names only the tiers that gave the run no hole.
    lacking = [words for tier, words in TIER_GROUNDS if tier not in _drawn_tiers(S)]
    none = (
        " or ".join(lacking) if len(lacking) < 3 else f"{', '.join(lacking[:-1])} or {lacking[-1]}"
    )
    return (
        f"No {none} gave a hole, so it is aimed at {region}, the ground "
        f"closest to being a target by its {measure} (up to {num(ground.get('aim_peak')):.2f} "
        f"{against}; the ground holds the cells at or above {num(ground.get('aim_floor')):.3f}): "
        + (_ground_words(S, ground) if ground else "its ground")
        + "."
    )


def tier_details(S: PackageScene, d: dict[str, Any]) -> None:
    """A near-miss or best exploration hole's purpose and the interval through the ground it is
    aimed at (``aimed ground``), added to what ``design_expectations`` made of it."""

    if d["tier"] == TARGET:
        return
    d["purpose"] = _purpose(S, d)
    if d["tier"] == DEPOSIT_BODY:
        _model_expectation(S, d)
    row, dip = d["row"], d["dip"]
    start, end = num(row.get("ground_from_m")), num(row.get("ground_to_m"))
    if not (math.isfinite(start) and math.isfinite(end) and end > start):
        if d["tier"] != DEPOSIT_BODY:
            d["purpose"] += f" Its planned path does not pass through {d['region_id']}'s cells."
        return
    measure = str(row.get("aim_measure") or "persistence")
    body = d["tier"] == DEPOSIT_BODY
    d["intervals"].insert(
        0,
        {
            "design": d["name"],
            FIELD_ID: d["field_id"],
            "run_hole_id": d["run_hole_id"],
            "from_m": round(start, 1),
            "to_m": round(end, 1),
            "vertical_from_m": round(float(vertical(start, dip)), 1),
            "vertical_to_m": round(float(vertical(end, dip)), 1),
            "kind": "deposit body" if body else "aimed ground",
            # The body's evidence or the ground's measure, as the other intervals give the
            # models' values; the hole's purpose describes the body or ground in full.
            "values": (
                f"support ratio {factor_text(num(row.get('body_support_ratio')))} against barren "
                "ground"
                if body
                else f"{measure} up to {num(row.get('path_aim_peak')):.2f}"
            ),
            "statement": (
                f"the body it is aimed at, {row.get('body_id')} ({d['region_id']})"
                if body
                else f"the ground it is aimed at, {d['region_id']}"
            ),
        },
    )


def _model_expectation(S: PackageScene, d: dict[str, Any]) -> None:
    """Put first among what a deposit-body hole should cut what its body's leading deposit model
    expects inside the body, as a trench on the body is told to look for it
    (``design_records.body_models``): the minerals carrying the model's elements, its alteration
    and its magnetic and IP responses from the deposit catalogue. The minerals the hole's own
    values name (chargeable or strongly magnetic stretches) then read against the model's,
    rather than as base-metal sulphides whatever the body (the review of 9 December 2026)."""

    found = body_models(S, d["row"], 1)
    if not found:
        return
    model, row, dip = found[0], d["row"], d["dip"]
    start, end = num(row.get("body_from_m")), num(row.get("body_to_m"))
    where = (
        f" ({start:.0f}-{end:.0f} m along the hole, {vertical(start, dip):.0f}-"
        f"{vertical(end, dip):.0f} m vertical)"
        if math.isfinite(start) and math.isfinite(end)
        else ""
    )
    minerals = ", ".join(model["minerals"])
    # The model is not named again: the hole's label names it once (the owner's decision of 3
    # December 2026).
    text = (
        f"In the body{where}, its deposit model expects "
        f"{minerals or model['elements'] or 'no named mineral'}"
        + (f", with {', '.join(model['alteration'])} alteration" if model["alteration"] else "")
        + "."
    )
    for key, words in (("magnetic", "Magnetic response"), ("ip", "IP response")):
        if model[key]:
            text += f" {words} the model expects: {model[key].rstrip('.')}."
    text += " The hole tests these expectations."
    d["expect"].insert(0, text)
    d["minerals_short"] = "; ".join(x for x in (minerals, d["minerals_short"]) if x)


def body_size_lines(S: PackageScene, d: dict[str, Any], wrap) -> list[str]:
    """How deep the body a deposit-body hole tests lies and how big it is, where the package was
    given its deposit-hypotheses run's dimensions (``PackageScene.deposit_bodies``); nothing for
    a hole of another tier. That these are a geophysical anomaly's dimensions, with no tonnage,
    the package says once, in its Methods (``drill_package_bodies.dimensions_method``)."""

    from mining_pipeline.core.interpretation.body_dimensions import dimension_words

    if d["tier"] != DEPOSIT_BODY:
        return []
    found = (getattr(S, "deposit_bodies", None) or {}).get(str(d["row"].get("body_target")))
    if found is None:
        return []
    return wrap(f"THE BODY: {d['row'].get('body_id')}: {dimension_words(found)}")
