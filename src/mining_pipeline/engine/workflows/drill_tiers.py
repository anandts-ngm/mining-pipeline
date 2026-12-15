"""The near-miss, deposit-body and best exploration holes a drill calculation proposes beside or
in place of its target holes (``core.drilling.hole_tiers``).

After the designs stage has searched the target volumes, the run designs, by the same search, a
hole into each ground it calls a near miss (and each undecided volume), keeping clear of the
target holes, and proposes them as near-miss holes: beside the target holes where there are
any, in their place where there are none (the owner's decisions of 24 November 2026), each near
miss searched at every one of its cells however shallow (the owner's decision of 7 December
2026). Where its specification links the realisations to the deposit models, it then designs a
hole through each deposit-hypothesis body that glows in the 3-D view and that no hole proposed
before it tests (``drill_body_holes``; the owner's request of 30 November 2026). Only where no
target, near-miss or deposit-body hole is proposed (the owner's decision of 7 December 2026)
does it design holes aimed at the ground closest to being a target and propose the best of them
with the next two options behind it as best exploration holes, unless its specification switches
them off (``designs.tiers.exploration_holes`` 0, with its basis), when it searches no exploration
ground and says so with that basis where it proposes no hole. The programme ranks them in that
order: target, near-miss and deposit-body holes, or best exploration holes alone. Their
forecasts are made and written as the target programme's are (``drill_records``), into the same
tables after the target holes, each row carrying its ``tier``; ``Hole_Tier_Grounds.csv`` lists
every ground considered with what became of it, and ``Deposit_Body_Holes.csv`` every body of
the linked area. Every near miss is handed to the trench design, as is every body the
deposit-body holes aim at, which it trenches where it comes within reach. The base run alone
proposes them, as it alone draws the contingent plans: the hold-out, the back-test's plan and
the sensitivity variants compare target holes. No tier hole enters a contingent plan or the
economic layer.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.collar_sites import beyond_limits
from mining_pipeline.core.drilling.grade_model import interval_probability
from mining_pipeline.engine.workflows import drill_body_holes
from mining_pipeline.engine.workflows.drill_context import (
    Context,
    kept_apart,
    record_in_summary,
    search_ground,
)
from mining_pipeline.engine.workflows.drill_declared import DrillRegion
from mining_pipeline.engine.workflows.drill_records import (
    design_grades,
    programme_records,
    write_programme,
)
from mining_pipeline.strict_json import finite_or_none

__all__ = ["GROUNDS_FILE", "hole_tiers"]

#: Every ground the tiers considered, with what became of it, beside the holes in ``06_designs``.
GROUNDS_FILE = "Hole_Tier_Grounds.csv"
#: The purpose numbers the tier holes' deviated paths and grades are drawn with beside the run's
#: seed, which no other stream of the run uses, so proposing them changes no other draw.
STREAM, GRADE_STREAM = 74, 75

METHOD = (
    "Beside the target holes, or in their place where the target volumes give none, the run "
    "proposes near-miss holes: each ground the survey design calls a near miss (the connected "
    "cells whose persistence reaches its floor and that hold no cell of a target or undecided "
    "volume) and each undecided volume is searched for holes at every one of its cells, however "
    "shallow, by the hole search the target volumes are searched with (a target volume is "
    "searched at its cells at or below the minimum target depth), keeping clear of the holes "
    "proposed before it, ranked by the same utility, and its best hole proposed; a near miss "
    "that reaches the ground is trenched too. Best exploration holes, only where no target, "
    "near-miss or deposit-body hole is proposed: the ground closest to being a "
    "target is the connected cells around the highest "
    "persistence a hole can reach, or where no such cell has any the highest mean combined "
    "belief, that stand at least half the peak's height above the background; it is searched "
    "with the paths screened on that aim, its designs ranked by the aim along them, and the best "
    "hole proposed with the next ones, each kept apart from those before it. Every hole's chance "
    "of meeting target, expected target metres and intervals are the plausible realisations' as "
    "for every design: a near-miss, deposit-body or best exploration hole is not a target hole, "
    "and its chance may be small or nothing."
)


def hole_tiers(ctx: Context, targets: dict[str, Any], designs: dict[str, Any]) -> dict[str, Any]:
    """The near-miss and deposit-body holes the run proposes beside its target holes, or in
    their place, and where none of them gives one its best exploration holes, written into
    ``06_designs`` after the
    target programme; returns the run's record of every proposed hole's tier (``hole_tiers``,
    which ``Designs_Summary.json`` and ``Targeting_Run.json`` hold) and the near misses with
    their cells (``near_misses``, each with ``region_id``, ``cells``, ``status`` and ``holds``)
    and the deposit-hypothesis bodies the deposit-body tier read, each with its row of
    ``Deposit_Body_Holes.csv`` (``deposit_bodies``), which the trench design takes, and every
    ground the tiers searched as a hole declared at it is scored (``regions``,
    ``drill_declared.DrillRegion`` by region id). ``designs`` is
    ``drill_targeting.design_programme``'s result, whose search, channel, rigs, boundary, cells
    in reach and existing paths (the drilled and context holes a design keeps clear of) the tier
    holes are searched with."""

    from mining_pipeline.core.drilling.body_holes import BODY_COLUMNS, VARIANT_COLUMNS
    from mining_pipeline.core.drilling.hole_tiers import TARGET, TIER_BASES, HoleTiers

    out = ctx.stage("06_designs")
    settings = HoleTiers.declared((ctx.spec.get("designs") or {}).get("tiers"))
    base = {
        "settings": settings.record(),
        "declared_basis": settings.basis,
        "basis": TIER_BASES,
        "method": METHOD,
    }
    programme = designs["programme"]
    targeted = programme["drill_hole_id"].astype(str).tolist() if len(programme) else []
    blocks, rows, aim, near, named, bodies, grounds = _tier_holes(ctx, targets, designs, settings)
    files = [GROUNDS_FILE, drill_body_holes.BODIES_FILE, drill_body_holes.VARIANTS_FILE]
    pd.DataFrame(rows, columns=_ground_columns()).to_csv(out / GROUNDS_FILE, index=False)
    pd.DataFrame(bodies["bodies"], columns=list(BODY_COLUMNS)).to_csv(
        out / drill_body_holes.BODIES_FILE, index=False
    )
    pd.DataFrame(bodies["variants"], columns=list(VARIANT_COLUMNS)).to_csv(
        out / drill_body_holes.VARIANTS_FILE, index=False
    )
    by_tier: dict[str, list[str]] = {TARGET: targeted} if targeted else {}
    for tier, proposed, options, outcomes, regions, streams in blocks:
        if not len(proposed):
            continue
        files += _write(
            ctx, out, targets, designs, proposed, options, outcomes, regions,
            append=bool(by_tier), streams=streams,
        )  # fmt: skip
        by_tier[tier] = proposed["drill_hole_id"].astype(str).tolist()
        for row in proposed.to_dict("records"):
            grounds[str(row["region_id"])].holes[str(row["design_id"])] = str(row["drill_hole_id"])
    others = [hole for tier, holes in by_tier.items() if tier != TARGET for hole in holes]
    record = {
        "tier": next(iter(by_tier), None),
        "tiers": list(by_tier),
        "holes": targeted + others,
        "holes_by_tier": by_tier,
        "why": _why(ctx, blocks, rows, aim, targeted, bodies["record"], base),
        "near_miss": near,
        "aim": aim,
        "grounds": rows,
        "deposit_bodies": bodies["record"],
        **base,
        "files": list(dict.fromkeys(files)),
    }
    record = finite_or_none(record)
    ctx.notes.append(record["why"])
    sites = _sites(ctx, out, designs)
    unsited = _unsited(programme, blocks)
    beyond = {str(row["drill_hole_id"]) for row in unsited if beyond_limits(row)}
    record["no_accessible_site"] = [
        str(row["drill_hole_id"]) for row in unsited if str(row["drill_hole_id"]) not in beyond
    ]
    record["beyond_limits"] = [str(row["drill_hole_id"]) for row in unsited if beyond_limits(row)]
    if unsited:
        ctx.notes.append(_unsited_note(unsited, sites))
    _record(
        ctx, record, programme_holes=len(targeted) + len(others), target_holes=len(targeted),
        sites=sites,
    )  # fmt: skip
    near_misses = [
        {"region_id": region_id, "cells": f.cells, "status": f.status, "holds": f.holds}
        for region_id, f in named
    ]
    return {
        "hole_tiers": record,
        "near_misses": near_misses,
        "deposit_bodies": bodies["read"],
        "regions": grounds,
    }


def _sites(ctx: Context, out, designs: dict[str, Any]) -> dict[str, Any]:
    """What each collar rule removed at every ground the target holes and the tiers searched
    (``Collar_Sites.csv``), with the record ``Designs_Summary.json`` keeps of it, and the ground a
    vehicle reaches where that rule applies (``site_reach.REACH_FILES``); where any rule beyond
    the slope applies, the run's note on it."""

    from mining_pipeline.core.drilling.collar_sites import SITES_FILE

    sites = designs["sites"]
    sites.table().to_csv(out / SITES_FILE, index=False)
    if sites.reach is not None:
        sites.reach.write(out, int(ctx.spec["epsg"]))
    note = sites.note(designs["search"])
    if note:
        ctx.notes.append(note)
    return finite_or_none(sites.record(designs["search"]))


def _unsited(programme: pd.DataFrame, blocks) -> list[dict]:
    """The proposed holes, target holes first, that were kept though no design met every limit
    (``collar_sites.SITE_FLAG``): the slope limit and the vehicle reach, or for a deposit-body
    hole any limit but the licence boundary; each as its programme row."""

    from mining_pipeline.core.drilling.collar_sites import flagged

    frames = [programme, *(block[1] for block in blocks)]
    return [
        row for frame in frames if len(frame) for row in frame.to_dict("records") if flagged(row)
    ]


def _unsited_note(rows: list[dict], sites: dict[str, Any]) -> str:
    """The run's note on the holes kept without an accessible site, then on those kept beyond the
    search's limits: each by its marked id with what it breaks and its collar's slope, and the
    footnote the asterisk refers to."""

    from mining_pipeline.core.drilling.collar_sites import SITE_FLAG, marked, site_footnote

    def holes(group):
        return "; ".join(
            f"{marked(row['drill_hole_id'], row)} ({row[SITE_FLAG]}; collar slope "
            f"{float(row['terrain_slope_deg']):.1f} degrees)"
            for row in group
        )

    beyond = [row for row in rows if beyond_limits(row)]
    sited = [row for row in rows if not beyond_limits(row)]
    notes = []
    if sited:
        notes.append(
            "HOLES KEPT WITHOUT AN ACCESSIBLE SITE (the owner's decision of 8 December 2026): "
            f"{holes(sited)}. {site_footnote(sites)}"
        )
    if beyond:
        notes.append(
            "HOLES KEPT BEYOND THE SEARCH'S LIMITS (the owner's decisions of 8 December 2026): "
            f"{holes(beyond)}. {site_footnote(sites, beyond=True)}"
        )
    return " ".join(notes)


def _ground_columns() -> list[str]:
    from mining_pipeline.core.drilling.hole_tiers import GROUND_COLUMNS

    return list(GROUND_COLUMNS)


def _tier_holes(ctx: Context, targets, designs, settings):
    """The tier holes in programme order, each tier a block of its proposed holes, options,
    predicted outcomes, grounds and the streams its deviated paths and grades are drawn from:
    the near-miss holes, kept clear of the target programme's; the deposit-body holes
    (``drill_body_holes``), kept clear of both and of each other; and, where the run has no
    target, near-miss or deposit-body hole and the specification does not switch them off
    (``HoleTiers.explores``), the best exploration holes. Also every ground's
    row, the exploration aim's record, the near-miss settings, the named near misses with their
    cells (``hole_tiers.named_near_misses``), the deposit-body tier's result and every ground
    searched as a hole declared at it is scored (``drill_declared.DrillRegion`` by region id)."""

    from mining_pipeline.core.drilling.hole_tiers import (
        DEPOSIT_BODY,
        EXPLORATION,
        NEAR_MISS,
        exploration_grounds,
        named_near_misses,
        near_miss_grounds,
    )
    from mining_pipeline.core.drilling.survey_design import (
        SurveySearch,
        check_surveys,
        undecided_cells,
    )
    from mining_pipeline.core.interpretation.target_model import persistence_rule

    model = targets["model"]
    spec = ctx.spec["targets"]
    minimum = int(spec["minimum_cells"])
    surveys = check_surveys(ctx.spec)
    near = {
        "persistence_floor": (surveys or SurveySearch()).persistence_floor,
        "maximum_regions": (surveys or SurveySearch()).maximum_regions,
        "from": "designs.surveys" if surveys is not None else "the survey design's defaults",
    }
    search = designs["search"]
    common = {
        "floor": near["persistence_floor"],
        "dilation": search.region_dilation_cells,
        "regions": targets["regions"],
        "undecided": undecided_cells(
            model,
            bar=float(spec["persistence_threshold"]),
            minimum_cells=minimum,
            rule=persistence_rule(spec),
        ),
        "maximum": near["maximum_regions"],
    }
    grounds, rows = near_miss_grounds(
        model,
        designs["depth"],
        **common,
        minimum_cells=minimum,
        minimum_kinds=settings.minimum_kinds,
    )
    named, _ = named_near_misses(model, designs["depth"], **common)
    programme = designs["programme"]
    # Near-miss holes keep clear of the target holes as the target holes keep clear of each other.
    proposed, options, outcomes, searched = _near_miss_holes(
        ctx, model, grounds, rows, designs, settings,
        existing=kept_apart(designs["existing"], programme, search),
        first_rank=len(programme) + 1,
    )  # fmt: skip
    if len(proposed):
        proposed = proposed.assign(tier=NEAR_MISS)
    before = _concat([programme, proposed])
    bodies = drill_body_holes.deposit_body_holes(
        ctx,
        targets,
        designs,
        before=before,
        existing=kept_apart(designs["existing"], before, search),
        first_rank=len(before) + 1,
    )
    body_holes = bodies["proposed"]
    rows += bodies["grounds"]
    searched |= bodies["drill_regions"]
    blocks = [
        (NEAR_MISS, proposed, options, outcomes, {g["region_id"]: g for g in grounds},
         (STREAM, GRADE_STREAM)),
        (DEPOSIT_BODY, body_holes, bodies["options"], bodies["outcomes"], bodies["regions"],
         (drill_body_holes.STREAM, drill_body_holes.GRADE_STREAM)),
    ]  # fmt: skip
    aim: dict[str, Any] = {}
    if proposed.empty and not len(programme) and not len(body_holes) and settings.explores:
        found, more, aim = exploration_grounds(
            model,
            designs["depth"],
            designs["eligible"],
            count=settings.exploration_grounds,
            half_maximum=settings.half_maximum,
            dilation=search.region_dilation_cells,
            minimum_kinds=settings.minimum_kinds,
        )
        rows += more
        explored, pooled, explored_outcomes, explored_regions = _exploration_holes(
            ctx, model, found, more, designs, settings, existing=designs["existing"]
        )
        searched |= explored_regions
        blocks.append(
            (EXPLORATION, explored, pooled, explored_outcomes,
             {g["region_id"]: g for g in found}, (STREAM, GRADE_STREAM))
        )  # fmt: skip
    every = _concat([block[1] for block in blocks])
    for row in rows:
        if row["tier"] == DEPOSIT_BODY:
            continue
        mine = every[every.region_id == row["region_id"]] if len(every) else every
        row["holes"] = "; ".join(mine["drill_hole_id"].astype(str)) if len(mine) else ""
    return blocks, rows, aim, near, named, bodies, searched


def _with_aim(model, table: pd.DataFrame, ground, values, search) -> pd.DataFrame:
    """``table`` with each design's aim along its planned path and the stretch it passes through
    its ground (``hole_tiers.path_aim``), on the ground's scoring mask as the search left it."""

    from mining_pipeline.core.drilling.hole_tiers import path_aim

    if table.empty:
        return table
    along = [
        path_aim(model, row, ground["scoring_mask"], values, search)
        for row in table.to_dict("records")
    ]
    return pd.concat([table.reset_index(drop=True), pd.DataFrame(along)], axis=1)


def _infeasible(row: dict, designs: dict[str, Any]) -> None:
    row.update(status="no feasible collar", reason=designs["sites"].no_collar_reason())


def _near_miss_holes(ctx: Context, model, grounds, rows, designs, settings, *, existing,
                     first_rank: int = 1):  # fmt: skip
    """Each near miss searched in turn at every one of its cells below the ground, however
    shallow, keeping clear of ``existing`` (the target holes and the drilled and context holes)
    and the holes proposed before it, its designs ranked by the programme's utility and its best
    ``holes_per_near_miss`` chosen as the programme chooses them; ranked from ``first_rank``,
    after the target holes."""

    from mining_pipeline.core.drilling.hole_tiers import NEAR_MISS, TIER_CODES
    from mining_pipeline.core.drilling.planning import (
        DESIGN_ORDER,
        rank_designs,
        select_programme,
    )

    search = designs["search"]
    per_region = int(ctx.spec["designs"]["designs_per_region"])
    pick = dataclasses.replace(
        search, initial_holes=int(settings.holes_per_near_miss), reserve_holes=0
    )
    by_id = {row["region_id"]: row for row in rows}
    chosen, options, outcomes, regions = [], [], {}, {}
    persistence = np.asarray(model.persistence, float)
    # A near miss counts target metres in its cells at any depth (the owner's decision of 7
    # December 2026), where the designs stage's cells stop at the minimum target depth.
    below = np.asarray(model.below_ground, bool).reshape(-1)
    fields = {"tier": NEAR_MISS, "aim_measure": "persistence"}

    def rank(table):
        return rank_designs(table, search)

    for ground in grounds:
        found, scored = search_ground(
            ctx, model, ground, designs, existing, tier=NEAR_MISS, eligible=below
        )
        row = by_id[ground["region_id"]]
        row["feasible_designs"] = int(len(found))

        def measure(table, ground=ground):
            return _with_aim(model, table, ground, persistence, search)

        listed = pd.DataFrame()
        if found.empty:
            _infeasible(row, designs)
        else:
            ranked = measure(rank(found).head(per_region))
            outcomes.update({k: scored[k] for k in ranked.design_id})
            listed = ranked.assign(**fields)
            options.append(listed)
            holes = select_programme(
                ranked, scored, model, pick, seed=ctx.information_seed, channel=designs["channel"]
            )
            chosen.append(holes.assign(aim_measure="persistence"))
            existing = kept_apart(existing, holes, search)
        regions[ground["region_id"]] = DrillRegion(
            ground, NEAR_MISS, below, rank, DESIGN_ORDER, listed, measure, fields
        )
    proposed = _named(chosen, search, TIER_CODES[NEAR_MISS], lambda _k: "NEAR MISS", first_rank)
    return proposed, _concat(options), outcomes, regions


def _exploration_holes(ctx: Context, model, grounds, rows, designs, settings, *, existing,
                       first_rank: int = 1):  # fmt: skip
    """Every exploration ground searched with its paths screened on its aim, keeping clear of
    ``existing`` (the drilled and context holes), the designs pooled
    and ranked by the aim along them, and the best ``exploration_holes`` kept apart, ranked from
    ``first_rank``."""

    from mining_pipeline.core.drilling.hole_tiers import (
        EXPLORATION,
        EXPLORATION_ORDER,
        TIER_CODES,
        pick_apart,
        rank_exploration,
    )

    search = designs["search"]
    per_region = int(ctx.spec["designs"]["designs_per_region"])
    by_id = {row["region_id"]: row for row in rows}
    options, outcomes, measures = [], {}, []
    for ground in grounds:
        found, scored = search_ground(
            ctx, model, ground, designs, existing, ground["aim"], tier=EXPLORATION
        )
        row = by_id[ground["region_id"]]
        row["feasible_designs"] = int(len(found))

        def measure(table, ground=ground):
            return _with_aim(model, table, ground, ground["aim"], search)

        measures.append((ground, measure, {"tier": EXPLORATION, "aim_measure": row["aim_measure"]}))
        if found.empty:
            _infeasible(row, designs)
            continue
        ranked = rank_exploration(measure(found))
        ranked = ranked.head(per_region)
        outcomes.update({k: scored[k] for k in ranked.design_id})
        options.append(ranked.assign(aim_measure=row["aim_measure"]))
    pooled = rank_exploration(_concat(options)).assign(tier=EXPLORATION) if options else None
    # The grounds' designs are ranked pooled, and a hole declared at one is ranked among them all.
    regions = {
        ground["region_id"]: DrillRegion(
            ground, EXPLORATION, designs["eligible"], rank_exploration, EXPLORATION_ORDER,
            pd.DataFrame() if pooled is None else pooled, measure, fields,
        )
        for ground, measure, fields in measures
    }  # fmt: skip
    if pooled is None:
        return pd.DataFrame(), pd.DataFrame(), {}, regions
    holes = pick_apart(pooled, settings.exploration_holes, search)
    proposed = _named(
        [holes],
        search,
        TIER_CODES[EXPLORATION],
        lambda k: "BEST" if k == 1 else "ALTERNATIVE",
        first_rank,
    )
    return proposed, pooled, outcomes, regions


def _concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [frame for frame in frames if len(frame)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _named(chosen: list[pd.DataFrame], search, code: str, stage, first_rank: int = 1):
    """The proposed holes in order, named ``<prefix>-<code>NN`` with their stage and ranked
    from ``first_rank`` (after the target holes, where they are proposed beside them)."""

    proposed = _concat(chosen)
    if proposed.empty:
        return proposed
    ranks = range(1, len(proposed) + 1)
    return proposed.assign(
        programme_rank=[first_rank + k - 1 for k in ranks],
        drill_hole_id=[f"{search.hole_id_prefix}-{code}{k:02d}" for k in ranks],
        stage=[stage(k) for k in ranks],
    )


def _save(path, frame: pd.DataFrame, append: bool) -> None:
    """Write ``frame`` to ``path``, after the rows already there where ``append``."""

    if append and path.is_file():
        try:
            held = pd.read_csv(path, dtype={"design_id": str})
        except pd.errors.EmptyDataError:
            held = pd.DataFrame()
        frames = [f for f in (held, frame) if len(f)]
        frame = pd.concat(frames, ignore_index=True) if frames else frame
    frame.to_csv(path, index=False)


def _write(ctx: Context, out, targets, designs, proposed, options, outcomes, regions, *,
           append: bool = False, streams=(STREAM, GRADE_STREAM)) -> list:  # fmt: skip
    """One tier's proposed holes, their options and their forecasts in the tables the target
    programme is written to, after the rows already there where ``append`` (the holes proposed
    before them); their deviated paths and grades are drawn from the tier's ``streams``. Returns
    the files written."""

    model, search = targets["model"], designs["search"]
    grade = targets.get("grade")
    files = ["Drill_Programme.csv", "Design_Options.csv", "Predicted_Logs.csv"]
    tier = str(proposed["tier"].iloc[0])
    options = options.assign(tier=tier) if "tier" not in options else options
    if grade is not None and grade.models:
        option_grades, totals, option_runs = design_grades(
            grade,
            options,
            search,
            probability=interval_probability(ctx.spec["grade_model"]),
        )
        _save(out / "Design_Option_Grades.csv", option_grades, append)
        _save(out / "Design_Option_Grade_Intervals.csv", option_runs, append)
        options = options.merge(totals, on="design_id", how="left")
        files += ["Design_Option_Grades.csv", "Design_Option_Grade_Intervals.csv"]
        files += ["Predicted_Grades.csv", "Predicted_Grade_Intervals.csv"]
    _save(out / "Design_Options.csv", options, append)
    programme, logs, grade_bins, grade_runs = programme_records(
        ctx, model, proposed.assign(tier=tier), regions, outcomes, search, grade,
        deviation_rng=lambda k, _row: np.random.default_rng((ctx.seed, streams[0], k)),
        grade_stream=streams[1],
    )  # fmt: skip
    if ctx.target_test is not None:
        programme = programme.assign(
            target_model_verdict=ctx.target_test["verdict"],
            targets_supported=ctx.target_test["targets_supported"],
        )
    if not append:
        write_programme(out, programme, logs, grade_bins, grade_runs)
        return files
    _save(out / "Drill_Programme.csv", programme, True)
    _save(out / "Predicted_Logs.csv", pd.DataFrame(logs), True)
    if grade_bins:
        _save(out / "Predicted_Grades.csv", pd.concat(grade_bins, ignore_index=True), True)
        _save(out / "Predicted_Grade_Intervals.csv", pd.concat(grade_runs, ignore_index=True), True)
    return files


def _chance(row) -> float:
    deviated = row.get("deviated_hit_fraction")
    if deviated is not None and np.isfinite(float(deviated)):
        return float(deviated)
    return float(row.get("hit_fraction", float("nan")))


def _why(ctx: Context, blocks, rows, aim, targeted, bodies: dict[str, Any],
         tiers: dict[str, Any]) -> str:  # fmt: skip
    """The run's note on its proposed holes' tiers, in plain words: what the target volumes, the
    near misses and the ground closest to a target gave, each near-miss or best exploration hole
    with its chance of meeting target, then the deposit-body holes (``bodies``, their tier's
    record), then every ground considered. ``tiers`` holds the tiers' settings and the basis the
    specification states for them, as the run records them, which say where the best
    exploration holes are switched off."""

    from mining_pipeline.core.drilling.collar_sites import marked
    from mining_pipeline.core.drilling.hole_tiers import (
        DEPOSIT_BODY,
        EXPLORATION,
        NEAR_MISS,
        exploration_switched_off,
    )

    tier, proposed = next(
        (
            (tier, proposed)
            for tier, proposed, *_ in blocks
            if tier != DEPOSIT_BODY and len(proposed)
        ),
        (None, pd.DataFrame()),
    )
    drilled = any(tier == DEPOSIT_BODY and len(proposed) for tier, proposed, *_ in blocks)
    bar = float(ctx.spec["targets"]["persistence_threshold"])
    cutoff = float(ctx.spec["targets"]["belief_threshold"])
    chances = "; ".join(
        f"{marked(row['drill_hole_id'], row)} {_chance(row):.2f}"
        for row in proposed.to_dict("records")
    )
    grounds = "; ".join(
        f"{row['region_id'] or row['focus_id']} ({row['ground_status']}, {row['status']}"
        + (f": {row['reason']}" if row.get("reason") else "")
        + ")"
        for row in rows
    )
    tail = f" {bodies['why']}" + (f" Grounds (Hole_Tier_Grounds.csv): {grounds}." if rows else "")
    if targeted:
        holes = ", ".join(targeted)
        if tier == NEAR_MISS:
            return (
                f"TARGET HOLES AND NEAR-MISS HOLES: the target volumes gave {len(targeted)} "
                f"target hole(s) ({holes}); beside them the run proposes {len(proposed)} "
                f"near-miss hole(s), which are NOT TARGET HOLES: each is aimed at ground whose "
                f"persistence came near the bar of {bar:g} without clearing it. Chance of meeting "
                f"target (share of plausible models): {chances}.{tail}"
            )
        return (
            f"TARGET HOLES: the target volumes gave {len(targeted)} target hole(s) ({holes}); no "
            f"near miss gave a hole beside them.{tail}"
        )
    if tier == NEAR_MISS:
        return (
            f"NOT TARGET HOLES: no target hole was designed (no target volume a hole can reach "
            f"clears the persistence bar of {bar:g}), so the run proposes {len(proposed)} "
            f"near-miss hole(s), aimed at ground whose persistence came near the bar without "
            f"clearing it. Chance of meeting target (share of plausible models): {chances}."
            f"{tail}"
        )
    if tier == EXPLORATION:
        word = (
            f"persistence against the bar of {bar:g}"
            if aim.get("aim_measure") == "persistence"
            else f"mean combined belief against the belief cutoff of {cutoff:g} that makes a target"
        )
        return (
            "NOT TARGET HOLES: no target hole was designed and no near miss or deposit-hypothesis "
            f"body gave a hole, so the run proposes the best exploration hole "
            f"{marked(proposed['drill_hole_id'].iloc[0], proposed.iloc[0])} with "
            f"{len(proposed) - 1} option(s) behind it, "
            f"aimed at the ground closest to being a target by its {word}. Chance of meeting "
            f"target (share of plausible models): {chances}.{tail}"
        )
    if drilled:
        return (
            "DEPOSIT-BODY HOLES: no target hole was designed and no near miss gave a hole, so the "
            "run proposes the deposit-body holes, each testing a deposit-hypothesis body on that "
            "body's own evidence, and no best exploration hole beside them (the owner's decision "
            f"of 7 December 2026).{tail}"
        )
    switched_off = exploration_switched_off(tiers)
    if switched_off:
        return (
            "NO HOLE PROPOSED: no target hole was designed and no near miss or "
            f"deposit-hypothesis body gave a hole. {switched_off}{tail}"
        )
    why = aim.get("why") or "no ground gave a feasible hole"
    return (
        "NO HOLE PROPOSED: no target hole was designed, no near miss or deposit-hypothesis body "
        f"gave a hole and no best exploration hole could be designed: {why}.{tail}"
    )


def _record(ctx: Context, record: dict[str, Any], *, programme_holes: int,
            target_holes: int, sites: dict[str, Any]) -> None:  # fmt: skip
    """Add the tiers and the collar sites to the designs stage's summary
    (``Designs_Summary.json``), with the run's notes as they now stand; ``programme_holes``
    counts every proposed hole, ``target_holes`` the target holes among them."""

    record_in_summary(
        ctx,
        {
            "hole_tiers": record,
            "collar_sites": sites,
            "programme_holes": int(programme_holes),
            "target_holes": int(target_holes),
            "notes": ctx.notes,
        },
    )
