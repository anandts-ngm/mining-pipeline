"""Holes proposed outside the search (``designs.declared``), a hole sketched in the 3-D view
among them, each scored on the ground it names as the run's own designs on that ground were.

A drill calculation searches for holes at four kinds of ground (``core.drilling.hole_tiers``): its
target volumes (``TV``), the near misses beside them (``NM``), the deposit-hypothesis bodies that
glow (``DB``) and, where none of these gives a hole, the ground closest to being a target
(``EX``). Every ground it searches leaves a :class:`DrillRegion`: the ground as the search left
it, the cells whose target metres its designs count, the tier's own measures and ranking and the
designs it ranked. A declared hole names one of those grounds (``region_id``) and is scored by the
code that scored the searched designs there (``planning.declared_design``, then the tier's
measures), placed in the tier's ranking among them, and listed beside the best of them in
``Declared_Designs.csv``; an id no ground of the run carries is listed with that reason.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context, record_in_summary
from mining_pipeline.engine.workflows.drill_records import log_rows, programme_grades

__all__ = [
    "DECLARED_HOLE_KEYS",
    "DrillRegion",
    "check_declared",
    "declared_designs",
    "declared_holes",
]

#: What every declared hole must state (``designs.declared``), besides the drill region it is
#: aimed at (``region_id``).
DECLARED_HOLE_KEYS = ("hole_id", "easting", "northing", "azimuth_deg", "dip_deg", "length_m")
#: The status of a declared hole the run scored, and of the searched design listed beside it.
EVALUATED, BEST = "evaluated", "best searched design of its region"
#: The status of a declared hole whose ``region_id`` names no ground the run searched.
UNKNOWN_REGION = "region not among this run's drill regions"
#: Marks the declared hole among the searched designs it is ranked with; never written.
_DECLARED = "__declared__"


def _unchanged(table: pd.DataFrame) -> pd.DataFrame:
    return table


@dataclass
class DrillRegion:
    """One ground the run searched for holes, as a hole declared at it is scored: the ground as
    the search left it (``region``: its ``region_id``, cells, scoring mask, normals and geometry),
    the ``tier`` it was searched for, the cells whose target metres its designs count
    (``eligible``), the tier's ranking (``rank``) and the designs the tier ranked together, in the
    order the run lists them in ``Design_Options.csv`` (``order``, each column with whether it
    ascends; ``designs``: every target volume's for a
    target volume and the best exploration grounds', each other ground's own), the tier's own
    measures added to a table of designs before they are ranked (``measure``: the aim along a
    near-miss or best exploration design, how far a deposit-body design runs through its body),
    what the tier writes on each of its designs (``fields``: its tier, what it is aimed at, a
    deposit-body design's body) and the proposed holes among the designs (``holes``, the run's
    hole id by design id)."""

    region: dict[str, Any]
    tier: str
    eligible: np.ndarray
    rank: Callable[[pd.DataFrame], pd.DataFrame]
    order: Sequence[tuple[str, bool]]
    designs: pd.DataFrame
    measure: Callable[[pd.DataFrame], pd.DataFrame] = _unchanged
    fields: dict[str, Any] = field(default_factory=dict)
    holes: dict[str, str] = field(default_factory=dict)

    @classmethod
    def target(cls, region, eligible, search, designs=None, holes=None) -> DrillRegion:
        """A target volume as the designs stage searched it: its designs count target metres at
        its cells at or below the minimum target depth (``eligible``) and are ranked, pooled with
        every target volume's (``designs``), by the programme's utility
        (``planning.rank_designs``)."""

        from mining_pipeline.core.drilling.hole_tiers import TARGET
        from mining_pipeline.core.drilling.planning import DESIGN_ORDER, rank_designs

        return cls(
            region,
            TARGET,
            eligible,
            lambda table: rank_designs(table, search),
            DESIGN_ORDER,
            pd.DataFrame() if designs is None else designs,
            fields={"tier": TARGET},
            holes=dict(holes or {}),
        )

    @property
    def region_id(self) -> str:
        return str(self.region["region_id"])

    def own(self) -> pd.DataFrame:
        """The ground's own designs, best first as the tier ranked them."""

        if not len(self.designs):
            return self.designs
        return self.designs[self.designs["region_id"].astype(str) == self.region_id]

    def scored(self, row: dict[str, Any]) -> dict[str, Any]:
        """``row``, a declared hole scored on the ground (``planning.declared_design``), with the
        tier's measures and fields; the columns the tier's ranking gives a design, as the ranking
        gives them to the hole ranked together with the designs it ranked (``pareto_optimal``;
        ``top_k_share`` and ``utility_median`` on target and near-miss ground); where it then
        stands among the ground's own designs as the run listed them (``rank_in_region``: one
        more than how many of its ``designs_in_region`` come before it in the tier's order); and
        the best of them (``best_design_id``). The row's own values are kept as they are."""

        from mining_pipeline.core.drilling.planning import in_order

        table = self.measure(pd.DataFrame([row])).assign(**self.fields)
        given = [c for c in self.rank(table).columns if c not in table.columns]
        # Every order ends on the design id, and the empty id comes first: a declared hole that
        # ties with searched designs on every measure stands before them, so a searched design's
        # path declared as a hole ranks where that design does.
        probe = table.assign(design_id="", **{_DECLARED: True})
        joint = self.rank(
            pd.concat([f for f in (self.designs, probe) if len(f)], ignore_index=True)
        )
        values = {c: joint[joint[_DECLARED].eq(True)].iloc[0][c] for c in given}
        # Placed among the designs with the values the run ranked them by: ranked again beside
        # the hole, a design whose path it repeats would share its place and push the others'
        # shares of the top designs down.
        own = self.own()
        placed = in_order(
            pd.concat([f for f in (own, probe.assign(**values)) if len(f)], ignore_index=True),
            self.order,
        )
        at = int(np.flatnonzero(placed[_DECLARED].eq(True).to_numpy())[0])
        measured = {str(k): v for k, v in table.iloc[0].items() if k not in row}
        return {
            **row,
            **measured,
            **values,
            "rank_in_region": at + 1,
            "designs_in_region": int(len(own)),
            "best_design_id": str(own["design_id"].iloc[0]) if len(own) else "",
        }

    def best(self, declared_id: str) -> dict[str, Any] | None:
        """The ground's best design as the run lists it, as the row listed beside the declared
        hole ``declared_id``; None where the tier kept no design there."""

        own = self.own()
        if not len(own):
            return None
        row = {str(k): v for k, v in own.iloc[0].items()}
        return {
            **row,
            "drill_hole_id": self.holes.get(str(row["design_id"]), ""),
            "status": BEST,
            "compared_with": declared_id,
        }


def check_declared(declared: object) -> None:
    """Refuse a ``designs.declared`` list the designs stage could not score: one that is not a
    list of objects, repeats a ``hole_id``, leaves out a :data:`DECLARED_HOLE_KEYS` key or the
    ``region_id``, or gives a dip outside [-90, 0) (negative down) or a length that is not
    positive. The run checks it before its first stage, so a mistyped hole (one sketched in the
    3-D view among them) is refused before the hours of geology rather than after them."""

    holes = (
        [cast(dict[str, Any], item) for item in declared if isinstance(item, dict)]
        if isinstance(declared, list)
        else []
    )
    if not isinstance(declared, list) or len(holes) != len(declared):
        raise ValueError("designs.declared must be a list of holes, each a JSON object")
    ids = [str(item.get("hole_id")) for item in holes]
    if len(set(ids)) != len(ids):
        raise ValueError(f"designs.declared repeats a hole_id: {ids}")
    for index, item in enumerate(holes):
        missing = [key for key in (*DECLARED_HOLE_KEYS, "region_id") if key not in item]
        if missing:
            raise ValueError(f"designs.declared[{index}] lacks {missing}")
        # A positive dip would be scored as a hole rising from its collar, while the package
        # draws every hole going down.
        if not -90.0 <= float(item["dip_deg"]) < 0.0 or float(item["length_m"]) <= 0.0:
            raise ValueError(
                f"designs.declared[{index}] ({item['hole_id']}): dip_deg must lie in [-90, 0) "
                "(negative down) and length_m must be positive"
            )


def declared_holes(
    ctx: Context,
    targets: dict[str, Any],
    designs: dict[str, Any],
    tiers: Mapping[str, DrillRegion] | None = None,
) -> dict[str, Any]:
    """The declared holes of the run's specification scored on the target volumes the designs
    stage searched (``designs``, ``drill_targeting.design_programme``'s result) and the grounds
    the tiers searched (``tiers``, ``drill_tiers.hole_tiers``' ``regions``; none in a
    sensitivity variant, which proposes target holes alone), after both, with the run's notes
    on them added to ``Designs_Summary.json``. Returns the table and the predicted logs as the
    contingent plans and the economic layer read them (``declared``, ``declared_outcomes``);
    nothing where the specification declares no hole, so such a run writes nothing here."""

    declared = (ctx.spec.get("designs") or {}).get("declared")
    if not declared:
        return {}
    table, outcomes = declared_designs(
        ctx,
        declared,
        {**designs["drill_regions"], **(tiers or {})},
        targets["model"],
        targets.get("grade"),
        boundary=designs["boundary"],
        rigs=designs["rigs"],
        search=designs["search"],
        channel=designs["channel"],
        sites=designs["sites"],
        out=ctx.stage("06_designs"),
    )
    record_in_summary(ctx, {"notes": ctx.notes})
    return {"declared": table, "declared_outcomes": outcomes}


def declared_designs(
    ctx: Context,
    declared: list[dict[str, Any]],
    regions: Mapping[str, DrillRegion],
    model,
    grade,
    *,
    boundary,
    rigs,
    search,
    channel,
    sites,
    out: Path,
) -> tuple[pd.DataFrame, dict[str, np.ndarray]]:
    """Holes proposed outside the search (``declared``), forecast as programme holes are.

    Each declared hole names the drill region it is aimed at (``region_id``, a key of
    ``regions``) and is scored on it as a searched design there was (:func:`planning.declared_
    design` on the region's scoring mask, then the tier's measures, :meth:`DrillRegion.scored`),
    then over its plausible deviated paths, its predicted log and, with a grade model, its
    predicted grades; the best of the region's searched designs is listed after it. A hole whose
    region the run did not make is recorded with that reason instead. Its collar stands where it
    is declared, on the run's ``sites`` terrain; where an access is declared a hole that breaks
    it is not moved but says how in its ``access_status``, a hole no vehicle can reach says so in
    its ``reachable``, and the run's notes name both. A declared hole's information gain is that
    of its log read through the run's ``channel``, estimated on the run's one stream, which no
    estimate uses up, and its deviated paths and grades are drawn from generators of its own, so
    declaring holes changes no other result of the run. Returns the table and each evaluated
    hole's predicted log in every realisation, by its id.
    """

    from mining_pipeline.core.drilling.planning import declared_design, deviation_intervals

    rows, listed, logs, grade_bins, grade_runs, outcomes = [], [], [], [], [], {}
    check_declared(declared)
    for index, item in enumerate(declared):
        ground = regions.get(str(item["region_id"]))
        if ground is None:
            row = {
                "design_id": str(item["hole_id"]),
                "region_id": str(item["region_id"]),
                "status": UNKNOWN_REGION,
                "basis": str(item.get("basis", "")),
            }
            rows.append(row)
            listed.append(row)
            continue
        row, outcome = declared_design(
            model,
            ground.region,
            item,
            eligible=ground.eligible,
            terrain=sites.terrain,
            boundary=boundary,
            rigs=rigs,
            search=search,
            seed=ctx.information_seed,
            channel=channel,
            access=sites.access,
            reach=sites.reach,
        )
        row = ground.scored(row)
        row["drill_hole_id"] = row["design_id"]
        row.update(
            deviation_intervals(
                model, row, ground.region, search, rng=np.random.default_rng((ctx.seed, 62, index))
            )
        )
        row["status"] = EVALUATED
        rows.append(row)
        listed.append(row)
        best = ground.best(row["design_id"])
        if best is not None:
            listed.append(best)
        outcomes[row["design_id"]] = outcome
        if grade is not None and grade.models:
            bins, runs = programme_grades(ctx, grade, row, search, index=index, stream=63)
            grade_bins.append(bins)
            grade_runs.append(runs)
        logs += log_rows(model, row["drill_hole_id"], outcome, search)
    ctx.notes += sites.declared_notes(rows)
    ctx.notes.append(_note(rows, regions, search.maximum_terrain_slope_deg))
    table = pd.DataFrame(listed)
    table.to_csv(out / "Declared_Designs.csv", index=False)
    pd.DataFrame(logs).to_csv(out / "Declared_Predicted_Logs.csv", index=False)
    if grade_bins:
        pd.concat(grade_bins, ignore_index=True).to_csv(
            out / "Declared_Predicted_Grades.csv", index=False
        )
        pd.concat(grade_runs, ignore_index=True).to_csv(
            out / "Declared_Predicted_Grade_Intervals.csv", index=False
        )
    return table, outcomes


def _breaks(row: dict[str, Any], slope_limit: float) -> str:
    """What a declared hole breaks of the rules every searched design meets: a rig that drills
    it, a trace inside the boundary and a collar no steeper than the slope limit (an access or
    a vehicle reach it breaks has a note of its own, ``Sites.declared_notes``). Its rank among
    the searched designs is by the tier's measures alone, so a hole no rig can drill may rank
    first; the note says so beside the rank."""

    broken = []
    if not row.get("rig"):
        broken.append(
            f"no declared rig drills it at {row['dip_deg']:g} degrees and "
            f"{row['planned_depth_m']:g} m"
        )
    if not bool(row.get("inside_boundary", True)):
        broken.append("its trace leaves the boundary")
    slope = float(row.get("terrain_slope_deg", np.nan))
    if slope > slope_limit:
        broken.append(
            f"its collar slope of {slope:.1f} degrees is above the {slope_limit:g} degree limit"
        )
    return f" (unlike the searched designs: {'; '.join(broken)})" if broken else ""


def _note(
    rows: list[dict[str, Any]], regions: Mapping[str, DrillRegion], slope_limit: float
) -> str:
    """The run's note on its declared holes: each with the ground it is scored on, its tier,
    where it stands among the ground's own designs, what it breaks of the rules they all meet,
    and the best of them."""

    def said(row: dict[str, Any]) -> str:
        if row["status"] != EVALUATED:
            return f"{row['design_id']} on {row['region_id']}: {row['status']}"
        ground = regions[str(row["region_id"])]
        best = row["best_design_id"]
        hole = ground.holes.get(best, "")
        beside = (
            f", beside the best searched design {best}" + (f" ({hole})" if hole else "")
            if best
            else ", where the tier kept no searched design"
        )
        return (
            f"{row['design_id']} on {row['region_id']} ({ground.tier}) ranks "
            f"{row['rank_in_region']} of {row['designs_in_region'] + 1}"
            f"{_breaks(row, slope_limit)}{beside}"
        )

    return (
        "Declared holes (designs.declared), each scored as the run's own designs on the ground "
        "it names were scored, ranked among them by that ground's tier and listed beside the "
        "best of them (Declared_Designs.csv): " + "; ".join(said(row) for row in rows) + "."
    )
