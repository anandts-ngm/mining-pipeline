"""What a drill package's summary says of near-miss, deposit-body and best exploration holes:
what they are and why no target hole was designed, then one line for each programme hole of any
tier, naming what it is aimed at and, for every tier but the deposit-body holes, its chance of
meeting target (``core.drilling.package_tiers`` holds their labels and purposes). A deposit-body
hole's line names its body with the body's evidence, as its label does, and how far its path runs
through the body, never a nought chance of meeting a target it is not aimed at (the owner's
decision of 7 December 2026). Each body and ground is described in full once, on its hole's
design page; the summary names it (the owner's decision of 3 December 2026)."""

from __future__ import annotations

import textwrap

import numpy as np

from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, EXPLORATION, NEAR_MISS, TARGET
from mining_pipeline.core.drilling.package_models import num
from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.core.drilling.package_tiers import chance, targeted, tier_aim, tier_kind
from mining_pipeline.products.drill_package_trenches import why_lines

__all__ = [
    "BESIDE_SUMMARY",
    "BODY_SUMMARY",
    "TIER_SUMMARIES",
    "programme_hole_line",
    "tier_summary_lines",
]


def _wrap(text: str, indent: str = "  ") -> list[str]:
    return textwrap.wrap(text, 150, initial_indent=indent, subsequent_indent=indent + "  ")


#: What a package of near-miss or best exploration holes says of them first.
TIER_SUMMARIES = {
    NEAR_MISS: (
        "NEAR-MISS HOLES - NOT TARGETS",
        "The run found no target a hole can reach (why below). Each hole here is aimed at a near "
        "miss, ground whose persistence came near the bar of {bar:g} without clearing it, and is "
        "searched and ranked as a target hole would be; it is a scout hole, not a target hole. "
        "Its chance of meeting target is the share of the plausible models in which it crosses "
        "target.",
    ),
    EXPLORATION: (
        "BEST EXPLORATION HOLE AND THE OPTIONS BEHIND IT - NOT TARGETS",
        "The run found no target a hole can reach, and no near miss or deposit-hypothesis body "
        "gave a hole (why below). The "
        "best exploration hole and the options behind it are aimed at the ground closest to "
        "being a target; they are not target holes. Each one's chance of meeting target is the "
        "share of the plausible models in which it crosses target.",
    ),
}


#: What a package of target holes says first of the near-miss holes beside them.
BESIDE_SUMMARY = (
    "NEAR-MISS HOLES BESIDE THE TARGET HOLES - NOT TARGETS",
    "Beside its target holes the run proposes near-miss holes, each aimed at a near miss, ground "
    "whose persistence came near the bar of {bar:g} without clearing it, searched and ranked as "
    "a target hole would be; they are scout holes, not target holes. Each one's chance of meeting "
    "target is the share of the plausible models in which it crosses target.",
)


#: What a package says of the deposit-body holes it draws.
BODY_SUMMARY = (
    "DEPOSIT-BODY HOLES - EACH TESTS A DEPOSIT-HYPOTHESIS BODY",
    "Through each deposit-hypothesis body of {run} in {area} that glows in the 3-D view (its "
    "leading deposit model's weighted support ratio against barren ground at least 3, positive evidence "
    "in the categories Kass and Raftery, 1995, give for a Bayes factor, a convention here since "
    "this ratio is not one), brightest first, the run proposes one hole, unless "
    "a hole proposed before it already runs the minimum target metres through the body. Each is "
    "designed by the hole search every hole is designed with and ranked after the target and "
    "near-miss holes; where any is proposed, no best exploration hole is (the owner's decision "
    "of 7 December 2026). Each tests a deposit-hypothesis body on its leading deposit model's "
    "evidence and is no target hole; each hole's design page describes its body.",
)


def body_summary_lines(S: PackageScene) -> list[str]:
    """What the summary says of the deposit-body holes drawn: what they are, and the glowing
    bodies that got no hole of their own. Each hole and its body are the programme's lines."""

    drawn = [d for d in S.designs if d["programme"] and d["tier"] == DEPOSIT_BODY]
    if not drawn:
        return []
    record = S.tier_record.get("deposit_bodies") or {}
    heading, words = BODY_SUMMARY
    left = [
        f"{target.rpartition(' ')[2]} (tested by {hole})"
        for target, hole in (record.get("tested_by_other_holes") or {}).items()
    ] + [
        f"{target.rpartition(' ')[2]} ({why})"
        for target, why in (record.get("not_drilled") or {}).items()
    ]
    text = words.format(
        run=record.get("hypotheses_run") or "the deposit-hypotheses run",
        area=record.get("area") or "no area",
    )
    rest = "Bodies that glow and get no hole of their own: " + "; ".join(left) + "."
    return ["", heading, *_wrap(text), *(_wrap(rest) if left else [])]


def tier_summary_lines(S: PackageScene) -> list[str]:
    """The summary's opening where some drawn holes are near-miss, deposit-body or best
    exploration holes: what they are, and where the run designed no target hole, why. A package
    of declared holes has none: its holes are compared with the run's, not proposed by it, and
    each one's line says what it is scored against."""

    if S.settings.declared:
        return []
    tiers = {d["tier"] for d in S.designs if d["programme"]}
    tier = next((t for t in (NEAR_MISS, EXPLORATION) if t in tiers), None)
    bodies = body_summary_lines(S)
    if tier is None and not bodies:
        return []
    bar = num(S.spec.get("targets", {}).get("persistence_threshold"))
    if targeted(S):
        if tier is None:
            return bodies
        heading, words = BESIDE_SUMMARY
        return ["", heading, *_wrap(words.format(bar=bar)), *bodies]
    why = why_lines(S, "WHY NO TARGET HOLE WAS DESIGNED", _wrap)
    if tier is None:
        return [*bodies, *why]
    heading, words = TIER_SUMMARIES[tier]
    # The near misses that gave no hole, and why (one kind of evidence, no feasible collar), so
    # a reader sees why the tier passed on.
    passed = [
        f"{region} ({ground.get('ground_status')}, persistence up to "
        f"{num(ground.get('persistence_max')):.2f}): {ground.get('reason')}"
        for region, ground in S.tier_grounds.items()
        if ground.get("tier") == NEAR_MISS and ground.get("status") != "searched"
    ]
    return [
        "",
        heading,
        *_wrap(words.format(bar=bar)),
        *(_wrap("Near misses that gave no hole: " + "; ".join(passed) + ".") if passed else []),
        *bodies,
        *why,
    ]


def programme_hole_line(S: PackageScene, d: dict) -> str:
    """A programme hole as the summary lists it, in one line, its collar, path, value and body
    being its design page's. A target hole gives its label, the target volume it is aimed at (a
    declared hole is scored against it) and where it enters and leaves the target at the median;
    a near-miss or best exploration hole what it is and what it is aimed at (scored against, when
    declared), the heading it is
    listed under saying that it is no target; each of these ends with its chance of meeting
    target. A deposit-body hole gives its label, which names the body by its evidence, and how
    far its planned path runs through the body."""

    if d["tier"] == DEPOSIT_BODY:
        metres = num(d["row"].get("body_m"))
        through = (
            f": its planned path runs {metres:.0f} m through the body's own cells"
            if np.isfinite(metres)
            else ""
        )
        return f"{d['label']}{through}."
    aimed = "scored against" if S.settings.declared else "aimed at"
    if d["tier"] != TARGET:
        return (
            f"{d['shown']} ({tier_kind(d, d['tier_rank'])}): {aimed} {tier_aim(d)}; chance of "
            f"meeting target {chance(d['row']):.2f}."
        )
    volume = d["volume"]
    target = f"target volume {volume['name']} ({d['region_id']})" if volume else d["region_id"]
    entry, exit_ = d["entry"][1], d["exit"][1]
    met = (
        f", p50 entry {entry:.0f} m and exit {exit_:.0f} m along the hole"
        if np.isfinite(entry) and np.isfinite(exit_)
        else ""
    )
    return f"{d['label']}: {aimed} {target}{met}; chance of meeting target {chance(d['row']):.2f}."
