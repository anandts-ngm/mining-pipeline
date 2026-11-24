"""What a drill package says of near-miss and best exploration holes: the summary's opening,
saying what they are, each one's chance of meeting target and why no target hole was designed,
and each hole's line in the summary (``core.drilling.package_tiers`` holds their labels,
purposes and design-page openings)."""

from __future__ import annotations

import textwrap

import numpy as np

from mining_pipeline.core.drilling.hole_tiers import EXPLORATION, NEAR_MISS
from mining_pipeline.core.drilling.package_models import num, vertical
from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.core.drilling.package_tiers import chance, targeted

__all__ = ["BESIDE_SUMMARY", "TIER_SUMMARIES", "tier_hole_line", "tier_summary_lines"]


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


def tier_summary_lines(S: PackageScene) -> list[str]:
    """The summary's opening where some drawn holes are near-miss or best exploration holes:
    what they are and each one's chance of meeting target, and where the run designed no target
    hole, why."""

    tiers = {d["tier"] for d in S.designs if d["programme"]}
    tier = next((t for t in (NEAR_MISS, EXPLORATION) if t in tiers), None)
    if tier is None:
        return []
    bar = num(S.spec.get("targets", {}).get("persistence_threshold"))
    if targeted(S):
        heading, words = BESIDE_SUMMARY
        chances = "; ".join(
            f"{d['name']} {chance(d['row']):.2f}"
            for d in S.designs
            if d["programme"] and d["tier"] == NEAR_MISS
        )
        return ["", heading, *_wrap(words.format(bar=bar, chances=chances))]
    heading, words = TIER_SUMMARIES[tier]
    chances = "; ".join(f"{d['name']} {chance(d['row']):.2f}" for d in S.designs if d["programme"])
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
        "",
        "WHY NO TARGET HOLE WAS DESIGNED",
        *_wrap(S.no_hole["statement"]),
    ]


def tier_hole_line(d: dict) -> str:
    """A near-miss or best exploration hole as the summary lists it."""

    row, dip = d["row"], d["dip"]
    start, end = num(row.get("ground_from_m")), num(row.get("ground_to_m"))
    through = (
        f"; through {d['region_id']} {start:.0f}-{end:.0f} m along the hole "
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
