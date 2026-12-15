"""Why a finished drill calculation designed the holes it did, or none, in plain words.

Read from the run's own records: the persistence each cell reached (``Target_Model.npz``), the
target and undecided volumes (``Target_Regions.csv``, ``Undecided_Regions.csv``), the rule that
decided them (``Target_Summary.json``), what the search did with each volume
(``Search_Coverage.csv``), its programme (``Drill_Programme.csv``) and its trenches
(``Designs_Summary.json``). A programme of near-miss or best exploration holes
(``hole_tiers``) holds no target hole: the run is said to have designed no target hole, and the
tier of the holes it proposes instead is named. A run whose specification switched the best
exploration holes off (``designs.tiers.exploration_holes`` 0) and that proposes no hole says so,
quoting the basis its specification states, from the tiers' record in ``Designs_Summary.json``
(``hole_tiers.exploration_switched_off``). Whether the declared sources could reach the
belief cutoff at all is the run's own record (``Target_Summary.json``'s
``target_attainability``, :func:`attainability`), said beside the persistence where no target
volume was outlined. The drill package's summary saying why no hole was
designed, the empty valuation of ``drilling.hole-value`` and the 3-D view's note all say it from
here, so they say the same thing; the trench package's page saying why no trench was designed
takes its sentences on the persistence and the undecided volumes from here too. Nothing is
recalculated.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.renamed_keys import read_record, read_table
from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.drilling.package_tiers import expected_target

__all__ = ["attainability", "persistence_reason", "undecided_reasons", "why_no_hole"]


def _table(path: Path) -> pd.DataFrame:
    try:
        return read_table(path) if path.is_file() else pd.DataFrame()
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _json(path: Path) -> dict[str, Any]:
    return read_record(path) if path.is_file() else {}


def attainability(folder: Path) -> dict[str, Any] | None:
    """Whether the declared sources of the drill calculation in ``folder`` (its scientific
    folder, or a sensitivity variant's) could reach the belief cutoff, as the run recorded it
    (``core.interpretation.attainability``); None for a run made before it was recorded. Its
    ``statement`` is written again from the recorded numbers, so a run sealed before a change
    of wording reads in the current words on every page drawn from it."""

    return _attainability(_json(Path(folder) / "05_targets" / "Target_Summary.json"))


def _attainability(summary: dict[str, Any]) -> dict[str, Any] | None:
    from mining_pipeline.core.interpretation.attainability import statement

    record = summary.get("target_attainability")
    return None if record is None else {**record, "statement": statement(record)}


def why_no_hole(folder: Path, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the drill calculation whose ``05_targets`` and ``06_designs`` lie in ``folder`` (its
    scientific folder, or a sensitivity variant's) designed and why it designed no hole.

    ``spec`` is the specification the run was made with, its ``Operation_Native_Spec.json``
    where it is not given (a variant takes its overrides in it). Returns ``designed`` (whether
    the programme holds a target hole), ``proposed_tier`` and ``proposed`` (the tier and ids of
    the near-miss or best exploration holes proposed instead, None and empty where none),
    ``exploration_switched_off`` (the sentence saying that the specification switched the best
    exploration holes off, with its basis; None where it did not), ``statement`` (one sentence,
    and where the run proposes no hole and the best exploration holes are switched off, that
    sentence after it), ``reasons`` (one sentence per finding), the persistence the area
    reached against its bar, each target volume with what the search made of it, the undecided
    volumes and ``attainability`` (:func:`attainability`).
    """

    from mining_pipeline.core.drilling.hole_tiers import (
        TARGET,
        exploration_switched_off,
        tier_of,
    )

    folder = Path(folder)
    if spec is None:
        spec = _json(folder / "Operation_Native_Spec.json")
    targets_spec = spec["targets"]
    bar = float(targets_spec["persistence_threshold"])
    minimum_cells = int(targets_spec["minimum_cells"])
    depth = finite_float(spec.get("designs", {}).get("minimum_target_depth_m"))
    summary = _json(folder / "05_targets" / "Target_Summary.json")
    rule = summary.get("persistence_decision", {})
    realisations = int(summary.get("realisations", 0) or 0)
    model_path = folder / "05_targets" / "Target_Model.npz"
    best = best_lower = float("nan")
    decided = 0
    if model_path.is_file():
        with np.load(model_path) as model:
            persistence = np.asarray(model["persistence"], float)
            lower = (
                np.asarray(model["persistence_lower"], float)
                if "persistence_lower" in model.files
                else persistence
            )
        best, best_lower = float(persistence.max()), float(lower.max())
        decided = int((lower >= bar).sum())
    regions = _table(folder / "05_targets" / "Target_Regions.csv")
    undecided = _table(folder / "05_targets" / "Undecided_Regions.csv")
    coverage = _table(folder / "06_designs" / "Search_Coverage.csv")
    programme = _table(folder / "06_designs" / "Drill_Programme.csv")
    designs = _json(folder / "06_designs" / "Designs_Summary.json")
    if np.isnan(depth):
        depth = finite_float(designs.get("minimum_target_depth_m"))
    trenches = designs.get("trenches") or {}
    trench_of = {str(record["region_id"]): record for record in trenches.get("regions", []) or []}
    programme_trenches = {str(row["trench_id"]): row for row in trenches.get("programme", []) or []}
    confidence = finite_float(rule.get("confidence"), 0.95)
    found = []
    for row in coverage.to_dict("records") if len(coverage) else []:
        region = str(row["region_id"])
        own = regions[regions.region_id.astype(str) == region] if len(regions) else regions
        trench = trench_of.get(region, {})
        found.append(
            {
                "region_id": region,
                "cells": int(row.get("cells", 0) or 0),
                "deep_cells": int(row.get("deep_cells", 0) or 0),
                "persistence_max": finite_float(own["persistence_max"].iloc[0])
                if len(own) and "persistence_max" in own
                else float("nan"),
                "status": str(row.get("status", "")),
                "reason": "" if pd.isna(row.get("reason")) else str(row.get("reason", "")),
                "feasible_designs": finite_float(row.get("feasible_designs")),
                "trench": trench.get("programme_trench") or "",
                # A ground with a strike may hold further trenches along it, named after its
                # first (``trench_design``); a run made before them records none.
                "trenches": [
                    name
                    for name in str(trench.get("programme_trenches") or "").split("; ")
                    if name and name != trench.get("programme_trench")
                ],
                "trench_status": trench.get("status", ""),
                "trench_reason": trench.get("reason", ""),
            }
        )
    tiers = (
        [tier_of(value) for value in programme["tier"]]
        if "tier" in programme
        else [TARGET] * len(programme)
    )
    others = [
        str(hole)
        for hole, tier in zip(programme.get("drill_hole_id", []), tiers, strict=False)
        if tier != TARGET
    ]
    record = {
        "designed": TARGET in tiers,
        "proposed_tier": next((tier for tier in tiers if tier != TARGET), None),
        "proposed": others,
        "persistence_threshold": bar,
        "minimum_cells": minimum_cells,
        "minimum_target_depth_m": depth,
        "realisations": realisations,
        "confidence": confidence,
        "persistence_max": best,
        "persistence_lower_max": best_lower,
        "decided_cells": decided,
        "regions": found,
        "undecided": undecided.to_dict("records") if len(undecided) else [],
        "trenches": sorted(programme_trenches),
        "attainability": _attainability(summary),
        "exploration_switched_off": exploration_switched_off(designs.get("hole_tiers")),
    }
    record["reasons"] = _reasons(record, programme_trenches)
    record["statement"] = _statement(record)
    if not record["designed"] and not others and record["exploration_switched_off"]:
        record["statement"] += " " + record["exploration_switched_off"]
    return record


def _statement(record: dict[str, Any]) -> str:
    regions = record["regions"]
    if record["designed"]:
        return "The calculation designed holes."
    # A run that proposes near-miss or best exploration holes designed no target hole.
    subject = "No target hole was designed" if record["proposed"] else "No hole was designed"
    if not regions:
        return (
            f"{subject} because the evidence outlines no target volume: no group of "
            f"{record['minimum_cells']} or more cells reached the persistence bar of "
            f"{record['persistence_threshold']:g}."
        )
    if all(region["status"] == "trench_target" for region in regions):
        names = ", ".join(region["region_id"] for region in regions)
        return (
            f"{subject} because every target volume ({names}) lies too near the "
            f"surface for a hole: each has fewer than {record['minimum_cells']} cells deeper "
            f"than the minimum target depth of {record['minimum_target_depth_m']:g} m, so it is "
            "tested by trenching."
        )
    return (
        f"{subject}: no target volume has a collar and path that meets the search's limits, or "
        "each lies too near the surface for a hole."
    )


def persistence_reason(record: dict[str, Any]) -> str | None:
    """Why the evidence outlines no target volume, from a :func:`why_no_hole` record: the area's
    most persistent cell against the bar; None where the run outlined a volume or recorded no
    persistence."""

    bar, cells = record["persistence_threshold"], record["minimum_cells"]
    if record["regions"] or not np.isfinite(record["persistence_max"]):
        return None
    return (
        f"A cell counts towards a target volume where its persistence, the share of the "
        f"{record['realisations']:,} plausible models in which the evidence there coincides "
        f"enough to call it target, reaches {bar:g} at the lower end of its "
        f"{100 * record['confidence']:g} % interval, and a volume needs {cells} such cells "
        "together. The most persistent cell of the area reached "
        f"{record['persistence_max']:.2f} ({record['persistence_lower_max']:.2f} at the "
        "lower end of its interval)"
        + (
            f"; {record['decided_cells']} cells reached the bar, too few or too scattered "
            "to make a volume."
            if record["decided_cells"]
            else f", short of the bar of {bar:g}."
        )
    )


def undecided_reasons(record: dict[str, Any], design: str = "hole") -> list[str]:
    """One sentence per undecided volume of a :func:`why_no_hole` record: none is decided, so no
    target ``design`` (a hole or a trench) is made for it; it is tested as a near miss
    (``hole_tiers``, ``trench_design``)."""

    return [
        f"{row['region_id']}, {int(row['cells'])} cells (persistence up to "
        f"{finite_float(row.get('persistence_max')):.2f}), could reach the bar of "
        f"{record['persistence_threshold']:g} but is not decided to by the realisations; it is "
        f"no target volume, so no target {design} is designed for it, and it is tested as a "
        f"near miss where a near-miss {design} can reach it."
        for row in record["undecided"]
    ]


def _reasons(record: dict[str, Any], trenches: dict[str, dict]) -> list[str]:
    """One plain sentence per finding: the area's best persistence against its bar, each target
    volume and what became of it, and each undecided volume."""

    from mining_pipeline.core.drilling.trench_design import CONSIDERED

    cells = record["minimum_cells"]
    found = persistence_reason(record)
    out = [found] if found else []
    attained = record.get("attainability")
    if found and attained:
        out.append(str(attained["statement"]))
    for region in record["regions"]:
        top = (
            f" (persistence up to {region['persistence_max']:.2f})"
            if np.isfinite(region["persistence_max"])
            else ""
        )
        name = f"{region['region_id']}, {region['cells']} cells{top},"
        if region["status"] == "trench_target":
            text = (
                f"{name} lies too near the surface for a hole: {region['deep_cells']} of its "
                f"cells lie deeper than the minimum target depth of "
                f"{record['minimum_target_depth_m']:g} m, and a hole is designed only for a "
                f"volume with at least {cells} cells that deep. It is a trench target"
            )
        elif region["status"] == "searched" and region["feasible_designs"] == 0:
            text = (
                f"{name} was searched for holes, but {region['reason'] or 'no design was feasible'}"
            )
        elif region["status"] == "searched":
            text = f"{name} was searched for holes and has designs"
        else:
            text = f"{name} was not searched for holes: {region['reason']}"
        trench = trenches.get(region["trench"])
        if trench:
            text += (
                f"; trench {region['trench']} crosses it ({float(trench['length_m']):.0f} m at "
                f"azimuth {float(trench['azimuth_deg']):.0f}, "
                f"{expected_target(trench['expected_target_m'])})"
            )
            further = region.get("trenches") or []
            if further:
                text += f", with {', '.join(further)} along its strike"
        elif region["trench_status"] == CONSIDERED:
            text += f"; its trench is considered, not proposed: {region['trench_reason']}"
        elif region["trench_status"] and region["trench_status"] != "trenched":
            text += f"; no trench is designed for it: {region['trench_reason']}"
        out.append(text + ".")
    return out + undecided_reasons(record)
