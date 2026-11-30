"""What a drill package says of near-miss, deposit-body and best exploration holes: the
summary's opening, saying what they are, each one's chance of meeting target (and a deposit-body
hole's body) and why no target hole was designed, and each hole's line in the summary
(``core.drilling.package_tiers`` holds their labels, purposes and design-page openings)."""

from __future__ import annotations

import textwrap

import numpy as np

from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, EXPLORATION, NEAR_MISS
from mining_pipeline.core.drilling.package_models import num, vertical
from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.core.drilling.package_tiers import body_words, chance, targeted

__all__ = [
    "BESIDE_SUMMARY",
    "BODY_SUMMARY",
    "TIER_SUMMARIES",
    "tier_hole_line",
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
        "Chance of meeting target (the share of the plausible models in which it crosses "
        "target): {chances}.",
    ),
    EXPLORATION: (
        "BEST EXPLORATION HOLE AND THE OPTIONS BEHIND IT - NOT TARGETS",
        "The run found no target a hole can reach and no near miss gave a hole (why below). The "
        "best exploration hole and the options behind it are aimed at the ground closest to "
        "being a target; they are not target holes. Chance of meeting target (the share of the "
        "plausible models in which it crosses target): {chances}.",
    ),
}


#: What a package of target holes says first of the near-miss holes beside them.
BESIDE_SUMMARY = (
    "NEAR-MISS HOLES BESIDE THE TARGET HOLES - NOT TARGETS",
    "Beside its target holes the run proposes near-miss holes, each aimed at a near miss, ground "
    "whose persistence came near the bar of {bar:g} without clearing it, searched and ranked as "
    "a target hole would be; they are scout holes, not target holes. Chance of meeting target "
    "(the share of the plausible models in which each crosses target): {chances}.",
)


#: What a package says of the deposit-body holes it draws.
BODY_SUMMARY = (
    "DEPOSIT-BODY HOLES - NOT TARGETS",
    "Through each deposit-hypothesis body of {run} in {area} that glows in the 3-D view (its "
    "leading deposit model's Bayes factor against barren ground at least 3, positive evidence "
    "on the scale of Kass and Raftery, 1995), brightest first, the run proposes one hole, unless "
    "a hole proposed before it already runs the minimum target metres through the body. Each is "
    "designed by the hole search every hole is designed with, ranked after the target and "
    "near-miss holes and before the best exploration holes, and aimed at a deposit model's "
    "evidence, not at a target: {holes}.",
)


def body_summary_lines(S: PackageScene) -> list[str]:
    """What the summary says of the deposit-body holes drawn: what they are, each one's body
    and chance of meeting target, and the glowing bodies that got no hole of their own."""

    drawn = [d for d in S.designs if d["programme"] and d["tier"] == DEPOSIT_BODY]
    if not drawn:
        return []
    record = S.tier_record.get("deposit_bodies") or {}
    heading, words = BODY_SUMMARY
    holes = "; ".join(
        f"{d['name']} through {body_words(d['row'])}, chance of meeting target "
        f"{chance(d['row']):.2f}"
        for d in drawn
    )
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
        holes=holes,
    )
    rest = "Bodies that glow and get no hole of their own: " + "; ".join(left) + "."
    return ["", heading, *_wrap(text), *(_wrap(rest) if left else [])]


def tier_summary_lines(S: PackageScene) -> list[str]:
    """The summary's opening where some drawn holes are near-miss, deposit-body or best
    exploration holes: what they are and each one's chance of meeting target, and where the run
    designed no target hole, why."""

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
        chances = "; ".join(
            f"{d['name']} {chance(d['row']):.2f}"
            for d in S.designs
            if d["programme"] and d["tier"] == NEAR_MISS
        )
        return ["", heading, *_wrap(words.format(bar=bar, chances=chances)), *bodies]
    why = ["", "WHY NO TARGET HOLE WAS DESIGNED", *_wrap(S.no_hole["statement"])]
    if tier is None:
        return [*bodies, *why]
    heading, words = TIER_SUMMARIES[tier]
    chances = "; ".join(
        f"{d['name']} {chance(d['row']):.2f}"
        for d in S.designs
        if d["programme"] and d["tier"] == tier
    )
    # The near misses that gave no hole, and why (too shallow, no feasible collar), so a reader
    # sees why the tier passed on to the best exploration hole.
    passed = [
        f"{region} ({ground.get('ground_status')}, persistence up to "
        f"{num(ground.get('persistence_max')):.2f}): {ground.get('reason')}"
        for region, ground in S.tier_grounds.items()
        if ground.get("tier") == NEAR_MISS and ground.get("status") != "searched"
    ]
    return [
        "",
        heading,
        *_wrap(words.format(bar=bar, chances=chances)),
        *(_wrap("Near misses that gave no hole: " + "; ".join(passed) + ".") if passed else []),
        *bodies,
        *why,
    ]


def tier_hole_line(d: dict) -> str:
    """A near-miss, deposit-body or best exploration hole as the summary lists it."""

    row, dip = d["row"], d["dip"]
    start, end = num(row.get("ground_from_m")), num(row.get("ground_to_m"))
    ground = f"body {row.get('body_id')}" if d["tier"] == DEPOSIT_BODY else d["region_id"]
    through = (
        f"; through {ground} {start:.0f}-{end:.0f} m along the hole "
        f"({vertical(start, dip):.0f}-{vertical(end, dip):.0f} m vertical)"
        if np.isfinite(start) and np.isfinite(end)
        else ""
    )
    return (
        f"{d['label']}: collar E {d['collar'][0]:.1f} N {d['collar'][1]:.1f} RL {d['collar'][2]:.1f}; azimuth "
        f"{d['azimuth_grid']:.0f} grid ({d['azimuth_true']:.1f} true, {d['azimuth_magnetic']:.1f} magnetic), dip {dip:.0f}, "
        f"{d['length']:.0f} m ({vertical(d['length'], dip):.0f} m vertical){through}; chance of meeting target "
        f"{chance(row):.2f}."
    )
