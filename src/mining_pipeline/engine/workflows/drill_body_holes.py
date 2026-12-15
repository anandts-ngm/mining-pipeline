"""The deposit-body holes a drill calculation proposes (``core.drilling.body_holes``): one through
each deposit-hypothesis body that glows in the 3-D view (``deposit_bands.glows_in_view``) that
lies in the area the calculation's deposit-type link reads, unless a hole proposed before it
already tests it. A body whose run ranks barren ground first is drilled after the others, on its
evidence, and its hole flagged so (``body_holes.BODY_FLAG``; the owner's decision of 8 December
2026). A body no design meeting every limit runs through keeps the best design found with them set
aside, the licence boundary held (``drill_context.search_ground``'s ``every_limit``).

The bodies, their rankings and their own cells are those of the deposit-hypotheses run the link
names (``targets.deposit_types.hypotheses_run``), read back from its package as the 3-D view
reads them, so a body glowing there is a body this tier drills.
A specification that declares no link, as an area without a source a link can follow cannot,
names the run and the area for the tier alone (``designs.tiers.deposit_bodies``,
``body_holes.DeclaredBodies``); one that declares both must name the same run
(``body_source``). A run with neither proposes no deposit-body hole, and says so. Every body of
the area is written to ``Deposit_Body_Holes.csv`` with what became of it.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.body_holes import BODY_FLAG, body_flag
from mining_pipeline.core.drilling.collar_sites import (
    BEYOND_LIMITS,
    NO_ACCESSIBLE_SITE,
    SITE_FLAG,
    beyond_limits,
    beyond_reason,
    flagged,
    marked,
)
from mining_pipeline.engine.workflows.drill_context import Context, kept_apart, search_ground
from mining_pipeline.engine.workflows.drill_declared import DrillRegion

__all__ = [
    "BODIES_FILE",
    "GRADE_STREAM",
    "HYPOTHESES_FILES",
    "STREAM",
    "VARIANTS_FILE",
    "body_source",
    "check_body_source",
    "deposit_body_holes",
    "every_body",
    "linked_bodies",
]

#: Every body of the linked area with what became of it, beside the holes in ``06_designs``.
BODIES_FILE = "Deposit_Body_Holes.csv"
#: Each proposed deposit-body hole measured against its body in each of the body's variants
#: (``body_holes.VARIANT_COLUMNS``), beside it.
VARIANTS_FILE = "Deposit_Body_Hole_Variants.csv"
#: The purpose numbers the deposit-body holes' deviated paths and grades are drawn with beside
#: the run's seed, which no other stream of the run uses, so proposing them changes no other draw.
STREAM, GRADE_STREAM = 77, 78
#: The columns a deposit-body hole's rows carry beyond those of every design.
BODY_FIELDS = (
    "body_target",
    "body_id",
    "body_area",
    "body_rank",
    "body_ranked",
    "body_model",
    "body_model_label",
    "body_support_ratio",
    "body_band",
    BODY_FLAG,
)


#: What a deposit-hypotheses run's package is read back from (``read_results``), which a run
#: whose deposit-body holes read it binds.
HYPOTHESES_FILES = (
    "*_Deposit_Hypotheses_Facts.json",
    "*_Deposit_Hypotheses.gpkg",
    "tables/area_rankings.csv",
    "tables/body_rankings.csv",
    "*_Body_Cells.parquet",
    "*_Body_Variant_Cells.parquet",
)
LINKED, DECLARED = "targets.deposit_types", "designs.tiers.deposit_bodies"


def body_source(spec: dict[str, Any], resolve) -> dict[str, Any] | None:
    """The deposit-hypotheses run the deposit-body tier reads, and the target whose area it
    reads: the deposit-type link's where one is declared, else the run and area
    ``designs.tiers.deposit_bodies`` names for the tier alone; ``None`` where neither is
    declared. ``resolve`` turns a specification's path into a file. Refused: a declared run that
    is not the link's, a declared area that is not the link's target area, and a declared run
    without an area and without a link to take one from."""

    from mining_pipeline.core.drilling.body_holes import DeclaredBodies

    link = (spec.get("targets") or {}).get("deposit_types")
    block = ((spec.get("designs") or {}).get("tiers") or {}).get("deposit_bodies")
    declared = DeclaredBodies.model_validate(block) if block is not None else None
    if link is not None:
        folder = resolve(link["hypotheses_run"])
        target = dict(link["target"])
        if declared is not None:
            if Path(resolve(declared.hypotheses_run)).resolve() != Path(folder).resolve():
                raise ValueError(
                    f"{DECLARED} names {declared.hypotheses_run}, but the deposit-type link "
                    f"({LINKED}) reads {link['hypotheses_run']}: a specification names one "
                    "deposit-hypotheses run, which the link and the deposit-body holes share"
                )
            if declared.area is not None and target != {"kind": "area", "name": declared.area}:
                raise ValueError(
                    f"{DECLARED} names the area {declared.area}, but the deposit-type link's "
                    f"target is the {target['kind']} {target['name']}"
                )
        return {"folder": folder, "target": target, "from": LINKED}
    if declared is None:
        return None
    if declared.area is None:
        raise ValueError(
            f"{DECLARED} names no area, and the specification declares no deposit-type link to "
            "take one from"
        )
    return {
        "folder": resolve(declared.hypotheses_run),
        "target": {"kind": "area", "name": declared.area},
        "from": DECLARED,
        "basis": declared.basis,
    }


def check_body_source(ctx: Context) -> None:
    """Refuse, before the hours of geology, a deposit-body tier the run could not read: two
    runs named, or a run declared for the tier alone that cannot be read or ranks no area of the
    name declared (a link's run and target are checked by the link itself)."""

    from mining_pipeline.products.deposit_hypotheses import read_results

    source = body_source(ctx.spec, ctx.path)
    if source is None or source["from"] == LINKED:
        return
    hypotheses = read_results(Path(source["folder"]))
    areas = sorted(
        hypotheses.rankings.loc[hypotheses.rankings["kind"] == "area", "target"]
        .astype(str)
        .unique()
    )
    if source["target"]["name"] not in areas:
        raise ValueError(
            f"{DECLARED} names the area {source['target']['name']}, which "
            f"{hypotheses.run_id} does not rank; its areas are {areas}"
        )


def _target_area(target: dict[str, Any], hypotheses) -> tuple[str | None, str | None]:
    """The area whose bodies the tier reads, and the one body it reads alone where the target
    is a body that lies in no area."""

    from mining_pipeline.core.interpretation.deposit_bands import area_name

    if target["kind"] == "area":
        return str(target["name"]), None
    rows = hypotheses.bodies[hypotheses.bodies["target"].astype(str) == target["name"]]
    area = area_name(rows["area"].iloc[0]) if len(rows) else None
    return area, (str(target["name"]) if area is None else None)


def linked_bodies(hypotheses, area: str | None, only: str | None = None) -> list:
    """Every body of ``hypotheses`` (a ``HypothesesRun``) the run assigns to ``area`` (or the
    body ``only``), as the tier reads it: its rank in its area, its leading deposit model with
    that model's weighted support ratio against barren ground and its band of evidence, read as the 3-D
    view reads them (``HypothesesRun.ranking``, ``deposit_bands``), its depths, footprint and its
    own cells."""

    from mining_pipeline.core.drilling.body_holes import DepositBody
    from mining_pipeline.core.interpretation.deposit_bands import (
        area_name,
        evidence_band,
        ranked_bodies,
    )

    barren = str(hypotheses.facts["licence"]["barren"])
    frame = hypotheses.bodies
    ranks = ranked_bodies(frame)
    cells = hypotheses.body_cells
    owned = (
        {str(target): part for target, part in cells.groupby(cells["target"].astype(str))}
        if cells is not None
        else {}
    )
    found = []
    for row in frame.itertuples():
        target = str(row.target)
        if (only is not None and target != only) or (only is None and area_name(row.area) != area):
            continue
        ranking = hypotheses.ranking(target, "body", barren)
        leading = ranking["leading"] or {}
        barren_first = bool(ranking["top"] and ranking["top"]["barren"])
        factor = leading.get("support_ratio_vs_barren")
        own = owned.get(target)
        found.append(
            DepositBody(
                target=target,
                body=target.rpartition(" ")[2],
                area=area_name(row.area),
                rank=int(ranks[target]["rank"]),
                ranked=int(ranks[target]["ranked"]),
                model=leading.get("model"),
                label=leading.get("label"),
                factor=None if factor is None else float(factor),
                band=evidence_band(factor, barren_first),
                depth_from_m=float(row.depth_from_m),
                depth_to_m=float(row.depth_to_m),
                footprint=row.geometry,
                centres=(
                    own[["easting", "northing", "elevation_m"]].to_numpy(float)
                    if own is not None and len(own)
                    else None
                ),
                cell_m=float(own["cell_m"].iloc[0]) if own is not None and len(own) else 0.0,
            )
        )
    return found


def every_body(hypotheses) -> list:
    """Every body of the run, in any area, for the bodies a hole crosses beside the one it
    tests, which the drill package reads every drawn hole against too."""

    from mining_pipeline.core.interpretation.deposit_bands import area_name

    areas = (
        {area_name(value) for value in hypotheses.bodies["area"]} if len(hypotheses.bodies) else ()
    )
    return [body for area in areas for body in linked_bodies(hypotheses, area)]


def _none(why: str, **record) -> dict[str, Any]:
    return {
        "proposed": pd.DataFrame(),
        "options": pd.DataFrame(),
        "outcomes": {},
        "regions": {},
        "drill_regions": {},
        "grounds": [],
        "bodies": [],
        "variants": [],
        "read": [],
        "record": {**record, "holes": [], "why": why},
    }


def deposit_body_holes(
    ctx: Context,
    targets: dict[str, Any],
    designs: dict[str, Any],
    *,
    before: pd.DataFrame,
    existing,
    first_rank: int,
) -> dict[str, Any]:
    """The deposit-body holes, brightest body first, each searched keeping clear of
    ``existing`` (the drilled and context holes and the holes proposed before it) and ranked
    from ``first_rank``; ``before`` holds the holes proposed before the tier (target and
    near-miss holes), which may already test a body. Returns the proposed holes, their options
    and predicted outcomes, their grounds as regions (``DB01``, ...), every body ground searched
    as a hole declared at it is scored (``drill_regions``, ``drill_declared.DrillRegion``), the
    rows of ``Hole_Tier_Grounds.csv`` and of ``Deposit_Body_Holes.csv``, each body read with its row
    (``read``, which the trench design's deposit-body tier takes), and the tier's record."""

    from mining_pipeline.core.drilling.body_holes import BODY_BASES, BODY_RULE, brightest_first
    from mining_pipeline.products.deposit_hypotheses import read_results

    source = body_source(ctx.spec, ctx.path)
    if source is None:
        return _none(
            "No deposit-body hole: the specification declares no deposit-type link "
            f"({LINKED}) and names no deposit-hypotheses run for the tier ({DECLARED}), so the "
            "calculation reads no body that glows in the 3-D view.",
            hypotheses_run=None,
        )
    hypotheses = read_results(Path(source["folder"]))
    area, only = _target_area(source["target"], hypotheses)
    bodies = brightest_first(linked_bodies(hypotheses, area, only))
    record: dict[str, Any] = {
        "hypotheses_run": hypotheses.run_id,
        "source": source["from"],
        **({"declared_basis": source["basis"]} if "basis" in source else {}),
        "area": area,
        "rule": BODY_RULE,
        "bases": BODY_BASES,
        "bodies": len(bodies),
        "glowing": [body.target for body in bodies if body.glows],
        "aimed_at": [body.target for body in bodies if body.aimed],
        "barren_first": [body.target for body in bodies if body.aimed and body.barren_first],
        "file": BODIES_FILE,
    }
    found = _search_bodies(ctx, targets, designs, bodies, before, existing, first_rank)
    proposed = _forecast_crossings(ctx, designs, found["proposed"], hypotheses, bodies)
    variants, crossings = _variant_crossings(designs, proposed, hypotheses, bodies)
    record |= {
        "variant_file": VARIANTS_FILE,
        "variant_crossings": crossings,
        "holes": proposed["drill_hole_id"].astype(str).tolist() if len(proposed) else [],
        "barren_first_holes": [
            row["hole"] for row in found["rows"] if row[BODY_FLAG] and row["hole"]
        ],
        "tested_by_other_holes": {
            row["target"]: row["tested_by"] for row in found["rows"] if row["tested_by"]
        },
        "not_drilled": {
            row["target"]: f"{row['status']}: {row['reason']}"
            for row in found["rows"]
            if row["aimed_at"] and not row["hole"] and not row["tested_by"]
        },
    }
    record["why"] = _why(hypotheses.run_id, area, bodies, proposed, found["rows"])
    return {
        "proposed": proposed,
        "options": found["options"],
        "outcomes": found["outcomes"],
        "regions": found["regions"],
        "drill_regions": found["drill_regions"],
        "grounds": found["grounds"],
        "bodies": found["rows"],
        "variants": variants,
        "read": list(zip(bodies, found["rows"], strict=True)),
        "record": record,
    }


def _variant_crossings(designs, proposed: pd.DataFrame, hypotheses, bodies):
    """Each proposed hole measured against its body in each of the body's inventory variants
    (``body_holes.variant_metres``, from the run's variant cells), as the rows of
    :data:`VARIANTS_FILE`, and per hole the variants that test something, those the body is
    present in, those its planned path runs through and their share, and those where the body
    split or merged (audit finding GEO-04). A record beside the ranking, which it changes
    nowhere; where a hole's body has no variant cells, the record says why."""

    from mining_pipeline.core.drilling.body_holes import variant_metres

    if proposed.empty:
        return [], {}
    table = hypotheses.body_variant_cells
    unrecorded = (
        f"{hypotheses.run_id} recorded no variant cells (a run written before 15 December 2026)"
        if table is None
        else "its body was drawn without variants"
    )
    search = designs["search"]
    by_target = {body.target: body for body in bodies}
    owned = (
        {}
        if table is None
        else {str(key): part for key, part in table.groupby(table["target"].astype(str))}
    )
    rows: list[dict] = []
    found: dict[str, Any] = {}
    for k in range(len(proposed)):
        hole = proposed.iloc[[k]]
        name, target = str(hole["drill_hole_id"].iloc[0]), str(hole["body_target"].iloc[0])
        own = owned.get(target)
        if own is None:
            found[name] = {"body": target, "why": unrecorded}
            continue
        measured = variant_metres(
            hole, by_target[target], own, _trace_step(), exact=bool(search.exact_crossings)
        )
        rows.extend(
            measured.drop(columns="design_id")
            .assign(hole=name, body_target=target)
            .to_dict("records")
        )
        tested = measured[measured["tests"]]
        crossed = tested[tested["body_m"] > 0]
        moved = tested[tested["topology"].isin(("split", "merged", "split and merged"))]
        found[name] = {
            "body": target,
            "variants_tested": int(len(tested)),
            "variants_present": int(tested["present"].sum()),
            "variants_crossed": int(len(crossed)),
            "crossed_share": float(len(crossed) / len(tested)) if len(tested) else None,
            "absent_in": tested.loc[~tested["present"], "variant"].astype(str).tolist(),
            "split_or_merged_in": moved["variant"].astype(str).tolist(),
        }
    return rows, found


def _search_bodies(ctx: Context, targets, designs, bodies, before, existing, first_rank):
    """Each body in turn: not glowing, tested by a hole proposed before it, out of reach, or
    searched for its hole, which every later body's search keeps clear of. A body whose run
    ranks barren ground first is taken after the others and its ground numbered after every
    code theirs take, their holes' and their trenches' alike (``body_trenches``), so the holes
    and codes of the bodies with a deposit model ranked first are what they would be without
    it."""

    from mining_pipeline.core.drilling import body_holes as rules
    from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, TIER_CODES
    from mining_pipeline.core.drilling.planning import HoleEnd, declared_geometry

    model, search = targets["model"], designs["search"]
    depth, eligible = designs["depth"], designs["eligible"]
    minimum = float(search.minimum_target_m)
    step = _trace_step()
    exact = bool(search.exact_crossings)
    seen = model_support(model)
    per_region = int(ctx.spec["designs"]["designs_per_region"])
    held = before.copy() if len(before) else pd.DataFrame()
    rows, grounds, options, chosen = [], [], [], []
    outcomes, regions, searched = {}, {}, {}
    count = 0
    second = False
    for body in bodies:
        row = body.record()
        rows.append(row)
        if not body.aimed:
            factor = "no deposit model ranked" if body.factor is None else f"{body.factor:.3g}"
            row.update(
                status=rules.NOT_GLOWING,
                reason=f"its run ranks barren ground first and its leading support ratio "
                f"against barren ground is {factor}, below 3"
                if body.barren_first
                else f"its leading weighted support ratio against barren ground is {factor}, below 3",
            )
            continue
        if body.barren_first and not second:
            # Every body of the first group without a ground of its own takes the next code as
            # its trench's ground (body_trenches), so the second group's codes start after those.
            second = True
            count += sum(1 for other in rows[:-1] if other["aimed_at"] and not other["region_id"])
        tested = rules.tested_by(held, body, step, minimum, exact=exact)
        if tested is not None:
            row.update(
                status=rules.TESTED,
                tested_by=tested["hole"],
                from_m=tested["from_m"],
                to_m=tested["to_m"],
                metres=tested["metres"],
                reason=f"{tested['hole']} runs {tested['metres']:.0f} m through its own cells "
                f"({tested['from_m']:.0f}-{tested['to_m']:.0f} m along the hole)",
            )
            continue
        cells, reach = rules.ground_cells(model, body, depth, eligible)
        row.update(grid_cells=int(len(cells)), reachable_cells=int(len(reach)))
        if not len(cells):
            row.update(
                status=rules.NOT_IN_GROUND,
                reason="none of its cells lies in the calculation's grid, the ground its "
                "declared evidence reaches",
            )
            continue
        if not len(reach):
            row.update(
                status=rules.TOO_SHALLOW,
                reason=f"none of its {len(cells)} grid cells lies below ground at or below the "
                f"minimum target depth of {float(ctx.spec['designs']['minimum_target_depth_m']):g} "
                "m",
            )
            continue
        count += 1
        region_id = f"{TIER_CODES[DEPOSIT_BODY]}{count:02d}"
        ground: dict[str, Any] = {
            "region_id": region_id,
            "cells": reach,
            "centroid": model.centres()[reach].mean(axis=0),
        }
        screen = np.zeros(model.grid.count)
        screen[reach] = 1.0
        declared_geometry(model, ground, designs.get("plane"))
        planar = bool(getattr(ground.get("geometry"), "declared", False))
        own = np.zeros(model.grid.count, bool)
        own[cells] = True
        # A body hole stops past the body's exit by the tail, or at the deepest ground a
        # geophysical model sees, whichever is farther: beyond both it reads ground none of the
        # calculation's evidence speaks for. The length to the ground's bounding sphere is kept
        # as the extension the core may call for (planning.search_region's ends).
        ends = (HoleEnd(own, float(search.tail_m)), *((HoleEnd(seen, 0.0),) if seen.any() else ()))

        def through(table, body=body, planar=planar):
            return _through(table, body, step, minimum, planar=planar, exact=exact)

        def measure(table, body=body, planar=planar):
            return _body_measure(table, body, step, planar=planar, exact=exact)

        found, scored = search_ground(
            ctx, model, ground, designs, existing, screen, tier=DEPOSIT_BODY, usable=through,
            every_limit=True, named=held.to_dict("records") if len(held) else (), ends=ends,
        )  # fmt: skip
        searched[region_id] = DrillRegion(
            ground, DEPOSIT_BODY, eligible, rules.rank_body_designs, rules.BODY_DESIGN_ORDER,
            pd.DataFrame(), measure,
            {**_fields(body), "tier": DEPOSIT_BODY, "aim_measure": "deposit body"},
        )  # fmt: skip
        grounds.append(_ground(model, depth, body, ground, region_id, len(found)))
        row.update(region_id=region_id, feasible_designs=int(len(found)))
        # Where the search with every limit but the licence boundary set aside gave no design
        # through the body either, that is what stops it.
        beyond = (
            f"; {beyond_reason(ground['limits_search'], minimum)}"
            if "limits_search" in ground
            else ""
        )
        if found.empty:
            row.update(status=rules.NO_COLLAR, reason=designs["sites"].no_collar_reason() + beyond)
            grounds[-1].update(status=rules.NO_COLLAR, reason=row["reason"])
            continue
        crossing = through(found)
        row["crossing_designs"] = int(len(crossing))
        if crossing.empty:
            row.update(
                status=rules.NO_CROSSING,
                reason=f"none of its {len(found)} feasible designs runs {minimum:g} m through "
                f"the body's own cells{beyond}",
            )
            grounds[-1].update(status=rules.NO_CROSSING, reason=row["reason"])
            continue
        ranked = rules.rank_body_designs(crossing).head(per_region).assign(**_fields(body))
        outcomes.update({key: scored[key] for key in ranked.design_id})
        options.append(ranked.assign(tier=DEPOSIT_BODY, aim_measure="deposit body"))
        searched[region_id].designs = options[-1]
        hole = ranked.iloc[[0]].assign(
            drill_hole_id=f"{search.hole_id_prefix}-{region_id}",
            programme_rank=first_rank + len(chosen),
            stage="DEPOSIT BODY",
            tier=DEPOSIT_BODY,
            aim_measure="deposit body",
            ground_from_m=ranked.iloc[0]["body_from_m"],
            ground_to_m=ranked.iloc[0]["body_to_m"],
        )
        chosen.append(hole)
        regions[region_id] = ground
        existing = kept_apart(existing, hole, search)
        held = pd.concat([frame for frame in (held, hole) if len(frame)], ignore_index=True)
        name = str(hole["drill_hole_id"].iloc[0])
        grounds[-1]["holes"] = name
        chosen_row = hole.iloc[0].to_dict()
        row.update(
            status=BEYOND_LIMITS
            if beyond_limits(chosen_row)
            else NO_ACCESSIBLE_SITE
            if flagged(chosen_row)
            else rules.PROPOSED,
            reason="",
            hole=name,
            site_flag=chosen_row[SITE_FLAG] if flagged(chosen_row) else None,
            from_m=float(hole["body_from_m"].iloc[0]),
            to_m=float(hole["body_to_m"].iloc[0]),
            metres=float(hole["body_m"].iloc[0]),
        )
    return {
        "proposed": pd.concat(chosen, ignore_index=True) if chosen else pd.DataFrame(),
        "options": pd.concat(options, ignore_index=True) if options else pd.DataFrame(),
        "outcomes": outcomes,
        "regions": regions,
        "drill_regions": searched,
        "grounds": grounds,
        "rows": rows,
    }


def _trace_step() -> float:
    from mining_pipeline.core.drilling.crossings import TRACE_STEP_M

    return float(TRACE_STEP_M)


def _through(
    found: pd.DataFrame,
    body,
    step: float,
    minimum: float,
    *,
    planar: bool = False,
    exact: bool = False,
) -> pd.DataFrame:
    """The designs of ``found`` that run at least ``minimum`` metres through the body's own cells,
    with those metres: the designs a deposit-body hole is chosen from."""

    crossing = _body_measure(found, body, step, planar=planar, exact=exact)
    return crossing[crossing["body_m"] >= minimum] if len(crossing) else crossing


def _body_measure(
    found: pd.DataFrame, body, step: float, *, planar: bool = False, exact: bool = False
) -> pd.DataFrame:
    """``found`` with how far each design runs through the body's own cells, from where to where
    along the hole and how near it passes the body's centre (``body_holes.body_metres``), and,
    where the body's ground crosses a declared plane of the mineralisation (``planar``), the true
    thickness of the body along the hole (``body_true_m``: its metres times the sine of the
    crossing angle), which the body's designs are ranked by first (``BODY_DESIGN_ORDER``)."""

    from mining_pipeline.core.drilling import body_holes as rules

    if found.empty:
        return found
    measured = found.merge(rules.body_metres(found, body, step, exact=exact), on="design_id")
    measured["body_true_m"] = (
        measured["body_m"] * measured["true_thickness_factor"] if planar else np.nan
    )
    return measured


def model_support(model) -> np.ndarray:
    """The cells a geophysical source of the calculation sees (flat): where the IP or the
    magnetics commits any target mass in some realisation. A member commits target mass only in
    the cells it supports, above its depth of investigation and inside its reach; below it the
    body test can commit mass against a target, never for one, so those cells are not seen."""

    from mining_pipeline.core.interpretation.evidence_sources import GEOPHYSICAL_SOURCES

    seen = np.zeros(model.grid.count, bool)
    for name in GEOPHYSICAL_SOURCES:
        target = model.source_target_mean.get(name)
        if target is not None:
            seen |= np.asarray(target, float).reshape(-1) > 0
    return seen


def _fields(body) -> dict[str, Any]:
    """The body a deposit-body design tests, on each of its rows."""

    return dict(
        zip(
            BODY_FIELDS,
            (
                body.target,
                body.body,
                body.area,
                body.rank,
                body.ranked,
                body.model,
                body.label,
                body.factor,
                body.band,
                body_flag(body),
            ),
            strict=True,
        )
    )


def _ground(model, depth, body, ground, region_id: str, feasible: int) -> dict[str, Any]:
    """The row of ``Hole_Tier_Grounds.csv`` of a body's ground."""

    from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, ground_row

    cells = ground["cells"]
    persistence = np.asarray(model.persistence, float)
    centroid = ground["centroid"]
    return ground_row(
        model,
        depth,
        cells,
        region_id=region_id,
        tier=DEPOSIT_BODY,
        ground_status="glowing body",
        focus_id="",
        holds=body.target,
        deep_cells=int(len(cells)),
        expected_target_cells=float(persistence[cells].sum()),
        aim_measure="deposit body",
        aim_peak=body.factor,
        aim_floor=3.0,
        centroid_easting=float(centroid[0]),
        centroid_northing=float(centroid[1]),
        centroid_elevation_m=float(centroid[2]),
        status="searched",
        reason="",
        feasible_designs=int(feasible),
    )


def _forecast_crossings(ctx: Context, designs, proposed: pd.DataFrame, hypotheses, bodies):
    """``proposed`` with each hole's share of deviated paths through the body it tests, drawn
    from the generator its forecast draws them from (``(seed, STREAM, k)``), and every other body
    of the run its planned path crosses (``bodies_crossed``, JSON: each body's key, id, leading
    model, band and stretch along the hole)."""

    import json

    from mining_pipeline.core.drilling.body_holes import deviated_crossing, path_crossings

    if proposed.empty:
        return proposed
    search = designs["search"]
    by_target = {body.target: body for body in bodies}
    every = {body.target: body for body in every_body(hypotheses)}
    crossings = path_crossings(
        proposed, list(every.values()), _trace_step(), exact=bool(search.exact_crossings)
    )
    extra, crossed = [], []
    for k, row in enumerate(proposed.to_dict("records")):
        body = by_target[str(row["body_target"])]
        extra.append(
            deviated_crossing(
                row,
                body,
                search,
                rng=np.random.default_rng((ctx.seed, STREAM, k)),
                minimum_m=float(search.minimum_target_m),
            )
        )
        mine = crossings[
            (crossings["hole_id"].astype(str) == str(row["design_id"]))
            & (crossings["target"].astype(str) != body.target)
        ]
        crossed.append(
            json.dumps(
                [
                    {
                        "target": str(item["target"]),
                        "body": every[str(item["target"])].body,
                        "model": every[str(item["target"])].label,
                        "band": every[str(item["target"])].band,
                        "from_m": round(float(item["from_m"]), 1),
                        "to_m": round(float(item["to_m"]), 1),
                    }
                    for item in mine.to_dict("records")
                ]
            )
        )
    return pd.concat([proposed, pd.DataFrame(extra)], axis=1).assign(bodies_crossed=crossed)


def _hole_words(row: dict) -> str:
    from mining_pipeline.core.datasets.values import as_float
    from mining_pipeline.core.drilling.body_holes import body_evidence

    chance = as_float(row.get("deviated_hit_fraction"))
    if not math.isfinite(chance):
        chance = as_float(row.get("hit_fraction"))
    return (
        f"{marked(row['drill_hole_id'], row)} through {body_evidence(row)}, "
        f"{as_float(row['body_from_m']):.0f}-{as_float(row['body_to_m']):.0f} m along the hole "
        f"(chance of meeting the calculation's target {chance:.2f})"
    )


def _why(run_id: str, area, bodies, proposed: pd.DataFrame, rows) -> str:
    """The run's note on its deposit-body holes, in plain words."""

    where = f"{area}" if area else "no area"
    if not any(body.aimed for body in bodies):
        best = max((body.factor for body in bodies if body.factor is not None), default=None)
        strongest = f"; the strongest leading support ratio is {best:.3g}" if best else ""
        return (
            f"No deposit-body hole: no body of {run_id} in {where} glows in the 3-D view "
            f"({len(bodies)} bodies; none has a leading deposit model with a support ratio of at "
            f"least 3 against barren ground{strongest})."
        )
    left = [
        f"{row['body']} ({row['status']}"
        + (f" {row['tested_by']}" if row["tested_by"] else f": {row['reason']}")
        + ")"
        for row in rows
        if row["aimed_at"] and not row["hole"]
    ]
    rest = f" Glowing bodies that get no hole of their own: {'; '.join(left)}." if left else ""
    if proposed.empty:
        return (
            f"No deposit-body hole: every body of {run_id} in {where} glowing in the 3-D view "
            f"is tested by a hole proposed before it or cannot be drilled.{rest}"
        )
    holes = "; ".join(_hole_words(row) for row in proposed.to_dict("records"))
    barren = sum(1 for row in rows if row[BODY_FLAG] and row["hole"])
    second = (
        f" {barren} of them run through bodies whose run still ranks barren ground first, "
        "drilled on their evidence after the others (the owner's decision of 8 December 2026)."
        if barren
        else ""
    )
    return (
        "DEPOSIT-BODY HOLES, EACH TESTING A DEPOSIT-HYPOTHESIS BODY: through the bodies of "
        f"{run_id} in {where} glowing in the 3-D view (a leading deposit model with a support "
        "ratio of at least 3 against barren ground), brightest first, those whose run ranks a "
        "deposit model first before those whose run ranks barren ground first, the run proposes "
        f"{len(proposed)} hole(s), ranked after the target and near-miss holes, and with them no "
        f"best exploration hole: {holes}.{second}{rest}"
    )
