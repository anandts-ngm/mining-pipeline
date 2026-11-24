"""The near-miss and best exploration holes a drill calculation proposes beside or in place of
its target holes (``core.drilling.hole_tiers``).

After the designs stage has searched the target volumes, the run designs, by the same search, a
hole into each ground it calls a near miss (and each undecided volume), keeping clear of the
target holes, and proposes them as near-miss holes: beside the target holes where there are
any, in their place where there are none (the owner's decisions of 24 November 2026). Where
neither gives a hole, it designs holes aimed at the ground closest to being a target and
proposes the best of them with the next options behind it as best exploration holes. Their
forecasts are made and written as the target programme's are (``drill_records``), into the same
tables after the target holes, each row carrying its ``tier``, and ``Hole_Tier_Grounds.csv``
lists every ground considered with what became of it. A near miss too shallow for a hole is
handed to the trench design. The base run alone proposes them, as it alone draws the contingent
plans: the hold-out, the back-test's plan and the sensitivity variants compare target holes. No
tier hole enters a contingent plan or the economic layer.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_adaptive import _finite
from mining_pipeline.engine.workflows.drill_context import Context
from mining_pipeline.engine.workflows.drill_records import (
    design_grades,
    programme_records,
    write_programme,
)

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
    "volume) and each undecided volume is searched for holes at its cells at or below the "
    "minimum target depth by the hole search the target volumes are searched with, keeping "
    "clear of the holes proposed before it, ranked by the same utility, and its best hole "
    "proposed; a near miss too shallow for a hole is trenched instead. Best exploration holes, "
    "where neither target volumes nor near misses give a hole: the ground closest to being a "
    "target is the connected cells around the highest "
    "persistence a hole can reach, or where no such cell has any the highest mean combined "
    "belief, that stand at least half the peak's height above the background; it is searched "
    "with the paths screened on that aim, its designs ranked by the aim along them, and the best "
    "hole proposed with the next ones, each kept apart from those before it. Every hole's chance "
    "of meeting target, expected target metres and intervals are the plausible realisations' as "
    "for every design: a near-miss or best exploration hole is not a target hole, and its chance "
    "may be small or nothing."
)


def hole_tiers(ctx: Context, targets: dict[str, Any], designs: dict[str, Any]) -> dict[str, Any]:
    """The near-miss holes the run proposes beside its target holes, or in their place, and
    where neither gives one its best exploration holes, written into ``06_designs`` after the
    target programme; returns the run's record of every proposed hole's tier (``hole_tiers``,
    which ``Designs_Summary.json`` and ``Targeting_Run.json`` hold) and the near misses with
    their cells (``near_misses``, each with ``region_id``, ``cells``, ``status`` and ``holds``),
    which the trench design takes. ``designs`` is ``drill_targeting.design_programme``'s result,
    whose search, channel, rigs, boundary, cells in reach and existing paths (the drilled and
    context holes a design keeps clear of) the tier holes are searched with."""

    from mining_pipeline.core.drilling.hole_tiers import (
        TARGET,
        TIER_BASES,
        HoleTiers,
    )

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
    found = _tier_holes(ctx, targets, designs, settings)
    proposed, options, outcomes, regions, rows, aim, near, named = found
    files = [GROUNDS_FILE]
    pd.DataFrame(rows, columns=_ground_columns()).to_csv(out / GROUNDS_FILE, index=False)
    tier = str(proposed["tier"].iloc[0]) if len(proposed) else None
    if len(proposed):
        files += _write(
            ctx, out, targets, designs, proposed, options, outcomes, regions,
            append=bool(targeted),
        )  # fmt: skip
    others = proposed["drill_hole_id"].astype(str).tolist() if len(proposed) else []
    tiers = [TARGET] * bool(targeted) + [tier] * bool(others)
    record = {
        "tier": tiers[0] if tiers else None,
        "tiers": tiers,
        "holes": targeted + others,
        "holes_by_tier": {
            **({TARGET: targeted} if targeted else {}),
            **({tier: others} if others else {}),
        },
        "why": _why(ctx, tier, proposed, rows, aim, targeted),
        "near_miss": near,
        "aim": aim,
        "grounds": rows,
        **base,
        "files": files,
    }
    record = _finite(json.loads(json.dumps(record, default=_plain)))
    ctx.notes.append(record["why"])
    _record(ctx, record, programme_holes=len(targeted) + len(others), target_holes=len(targeted))
    near_misses = [
        {"region_id": region_id, "cells": f.cells, "status": f.status, "holds": f.holds}
        for region_id, f in named
    ]
    return {"hole_tiers": record, "near_misses": near_misses}


def _ground_columns() -> list[str]:
    from mining_pipeline.core.drilling.hole_tiers import GROUND_COLUMNS

    return list(GROUND_COLUMNS)


def _plain(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return str(value)


def _tier_holes(ctx: Context, targets, designs, settings):
    """The near-miss holes, kept clear of the target programme's, else (where the run has no
    target hole either) the best exploration holes, with their options, predicted outcomes and
    grounds; every ground's row; the exploration aim's record; the near-miss settings; and the
    named near misses with their cells (``hole_tiers.named_near_misses``)."""

    from mining_pipeline.core.drilling.hole_tiers import (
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
        minimum_depth_m=float(ctx.spec["designs"]["minimum_target_depth_m"]),
        minimum_cells=minimum,
    )
    named, _ = named_near_misses(model, designs["depth"], **common)
    programme = designs["programme"]
    # Near-miss holes keep clear of the target holes as the target holes keep clear of each other.
    existing = _kept_apart(designs["existing"], programme, search) if len(programme) else None
    proposed, options, outcomes = _near_miss_holes(
        ctx, model, grounds, rows, designs, settings,
        existing=designs["existing"] if existing is None else existing,
        first_rank=len(programme) + 1,
    )  # fmt: skip
    regions = {g["region_id"]: g for g in grounds}
    aim: dict[str, Any] = {}
    if proposed.empty and not len(programme):
        found, more, aim = exploration_grounds(
            model,
            designs["depth"],
            designs["eligible"],
            count=settings.exploration_grounds,
            half_maximum=settings.half_maximum,
            dilation=search.region_dilation_cells,
        )
        rows += more
        proposed, options, outcomes = _exploration_holes(ctx, model, found, more, designs, settings)
        regions = {g["region_id"]: g for g in found}
    elif len(proposed):
        proposed = proposed.assign(tier=NEAR_MISS)
    for row in rows:
        mine = proposed[proposed.region_id == row["region_id"]] if len(proposed) else proposed
        row["holes"] = "; ".join(mine["drill_hole_id"].astype(str)) if len(mine) else ""
    return proposed, options, outcomes, regions, rows, aim, near, named


def _search(ctx: Context, model, ground, designs, existing, screen=None):
    from mining_pipeline.core.drilling.planning import search_region

    return search_region(
        model,
        ground,
        eligible=designs["eligible"],
        terrain=ctx.terrain,
        boundary=designs["boundary"],
        rigs=designs["rigs"],
        search=designs["search"],
        existing=existing,
        seed=ctx.information_seed,
        channel=designs["channel"],
        screen=screen,
    )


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


def _kept_apart(existing, chosen: pd.DataFrame, search):
    """``existing`` (sampled points of the paths a design keeps clear of) with the paths of
    ``chosen`` added, so the next ground's search keeps clear of the holes already proposed."""

    from mining_pipeline.core.drilling.planning import design_path

    paths = [design_path(row, search) for row in chosen.to_dict("records")]
    if not paths:
        return existing
    return np.concatenate([*([existing] if existing is not None else []), *paths])


def _infeasible(row: dict) -> None:
    row.update(
        status="no feasible collar",
        reason="no collar and path satisfies the boundary, slope, rig and separation limits",
    )


def _near_miss_holes(ctx: Context, model, grounds, rows, designs, settings, *, existing,
                     first_rank: int = 1):  # fmt: skip
    """Each near miss searched in turn, keeping clear of ``existing`` (the target holes and the
    drilled and context holes) and the holes proposed before it, its designs ranked by the
    programme's utility and its best ``holes_per_near_miss`` chosen as the programme chooses
    them; ranked from ``first_rank``, after the target holes."""

    from mining_pipeline.core.drilling.hole_tiers import NEAR_MISS, TIER_CODES
    from mining_pipeline.core.drilling.planning import rank_designs, select_programme

    search = designs["search"]
    per_region = int(ctx.spec["designs"]["designs_per_region"])
    pick = dataclasses.replace(
        search, initial_holes=int(settings.holes_per_near_miss), reserve_holes=0
    )
    by_id = {row["region_id"]: row for row in rows}
    chosen, options, outcomes = [], [], {}
    persistence = np.asarray(model.persistence, float)
    for ground in grounds:
        found, scored = _search(ctx, model, ground, designs, existing)
        row = by_id[ground["region_id"]]
        row["feasible_designs"] = int(len(found))
        if found.empty:
            _infeasible(row)
            continue
        ranked = _with_aim(
            model, rank_designs(found, search).head(per_region), ground, persistence, search
        )
        outcomes.update({k: scored[k] for k in ranked.design_id})
        options.append(ranked.assign(tier=NEAR_MISS, aim_measure="persistence"))
        holes = select_programme(
            ranked, scored, model, pick, seed=ctx.information_seed, channel=designs["channel"]
        )
        chosen.append(holes.assign(aim_measure="persistence"))
        existing = _kept_apart(existing, holes, search)
    proposed = _named(chosen, search, TIER_CODES[NEAR_MISS], lambda _k: "NEAR MISS", first_rank)
    return proposed, _concat(options), outcomes


def _exploration_holes(ctx: Context, model, grounds, rows, designs, settings):
    """Every exploration ground searched with its paths screened on its aim, the designs pooled
    and ranked by the aim along them, and the best ``exploration_holes`` kept apart."""

    from mining_pipeline.core.drilling.hole_tiers import (
        EXPLORATION,
        TIER_CODES,
        pick_apart,
        rank_exploration,
    )

    search = designs["search"]
    per_region = int(ctx.spec["designs"]["designs_per_region"])
    by_id = {row["region_id"]: row for row in rows}
    options, outcomes = [], {}
    for ground in grounds:
        found, scored = _search(ctx, model, ground, designs, designs["existing"], ground["aim"])
        row = by_id[ground["region_id"]]
        row["feasible_designs"] = int(len(found))
        if found.empty:
            _infeasible(row)
            continue
        ranked = rank_exploration(_with_aim(model, found, ground, ground["aim"], search))
        ranked = ranked.head(per_region)
        outcomes.update({k: scored[k] for k in ranked.design_id})
        options.append(ranked.assign(aim_measure=row["aim_measure"]))
    pooled = rank_exploration(_concat(options)).assign(tier=EXPLORATION) if options else None
    if pooled is None:
        return pd.DataFrame(), pd.DataFrame(), {}
    holes = pick_apart(pooled, settings.exploration_holes, search)
    proposed = _named(
        [holes], search, TIER_CODES[EXPLORATION], lambda k: "BEST" if k == 1 else "ALTERNATIVE"
    )
    return proposed, pooled, outcomes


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
           append: bool = False) -> list:  # fmt: skip
    """The proposed holes, their options and their forecasts in the tables the target programme
    is written to, after its rows where ``append`` (the near-miss holes proposed beside target
    holes); returns the files written."""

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
            probability=float(ctx.spec["grade_model"].get("interval_probability", 0.5)),
        )
        _save(out / "Design_Option_Grades.csv", option_grades, append)
        _save(out / "Design_Option_Grade_Intervals.csv", option_runs, append)
        options = options.merge(totals, on="design_id", how="left")
        files += ["Design_Option_Grades.csv", "Design_Option_Grade_Intervals.csv"]
        files += ["Predicted_Grades.csv", "Predicted_Grade_Intervals.csv"]
    _save(out / "Design_Options.csv", options, append)
    programme, logs, grade_bins, grade_runs = programme_records(
        ctx, model, proposed.assign(tier=tier), regions, outcomes, search, grade,
        deviation_rng=lambda k, _row: np.random.default_rng((ctx.seed, STREAM, k)),
        grade_stream=GRADE_STREAM,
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


def _why(ctx: Context, tier, proposed: pd.DataFrame, rows, aim, targeted=()) -> str:
    """The run's note on its proposed holes' tiers, in plain words, each near-miss or best
    exploration hole with its chance of meeting target."""

    from mining_pipeline.core.drilling.hole_tiers import EXPLORATION, NEAR_MISS

    bar = float(ctx.spec["targets"]["persistence_threshold"])
    cutoff = float(ctx.spec["targets"]["belief_threshold"])
    chances = "; ".join(
        f"{row['drill_hole_id']} {_chance(row):.2f}" for row in proposed.to_dict("records")
    )
    grounds = "; ".join(
        f"{row['region_id'] or row['focus_id']} ({row['ground_status']}, {row['status']}"
        + (f": {row['reason']}" if row.get("reason") else "")
        + ")"
        for row in rows
    )
    listed = f" Grounds (Hole_Tier_Grounds.csv): {grounds}." if rows else ""
    if targeted:
        holes = ", ".join(targeted)
        if tier == NEAR_MISS:
            return (
                f"TARGET HOLES AND NEAR-MISS HOLES: the target volumes gave {len(targeted)} "
                f"target hole(s) ({holes}); beside them the run proposes {len(proposed)} "
                f"near-miss hole(s), which are NOT TARGET HOLES: each is aimed at ground whose "
                f"persistence came near the bar of {bar:g} without clearing it. Chance of meeting "
                f"target (share of plausible models): {chances}.{listed}"
            )
        return (
            f"TARGET HOLES: the target volumes gave {len(targeted)} target hole(s) ({holes}); no "
            f"near miss gave a hole beside them.{listed}"
        )
    if tier == NEAR_MISS:
        return (
            f"NOT TARGET HOLES: no target hole was designed (no target volume a hole can reach "
            f"clears the persistence bar of {bar:g}), so the run proposes {len(proposed)} "
            f"near-miss hole(s), aimed at ground whose persistence came near the bar without "
            f"clearing it. Chance of meeting target (share of plausible models): {chances}."
            f"{listed}"
        )
    if tier == EXPLORATION:
        word = (
            f"persistence against the bar of {bar:g}"
            if aim.get("aim_measure") == "persistence"
            else f"mean combined belief against the belief cutoff of {cutoff:g} that makes a target"
        )
        return (
            "NOT TARGET HOLES: no target hole was designed and no near miss gave a hole, so the "
            f"run proposes the best exploration hole {proposed['drill_hole_id'].iloc[0]} with "
            f"{len(proposed) - 1} option(s) behind it, aimed at the ground closest to being a "
            f"target by its {word}. Chance of meeting target (share of plausible models): "
            f"{chances}.{listed}"
        )
    why = aim.get("why") or "no ground gave a feasible hole"
    return (
        "NO HOLE PROPOSED: no target hole was designed, no near miss gave a hole and no best "
        f"exploration hole could be designed: {why}.{listed}"
    )


def _record(ctx: Context, record: dict[str, Any], *, programme_holes: int,
            target_holes: int) -> None:  # fmt: skip
    """Add the tiers to the designs stage's summary (``Designs_Summary.json``), with the run's
    notes as they now stand; ``programme_holes`` counts every proposed hole, ``target_holes``
    the target holes among them."""

    from mining_pipeline.engine.workflows.drill_targeting import _json

    path = ctx.output / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    summary["hole_tiers"] = record
    summary["programme_holes"] = int(programme_holes)
    summary["target_holes"] = int(target_holes)
    summary["notes"] = ctx.notes
    _json(path, summary)
