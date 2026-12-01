"""The trenches a drill calculation designed, why it designed no hole or no trench, and the
ground that came close to a target, read for its drill and trench packages.

The trenches are the run's ``06_designs/Trench_Designs.csv`` (``core.drilling.trench_design``),
its programme first, with what its designs stage recorded of the search for each target volume
(``Designs_Summary.json``); why no hole was designed is ``core.drilling.no_hole``'s reading of the
run's records, and why no trench was, :func:`why_no_trench`'s; the near-miss ground is every
column whose persistence reaches the package's ``near_miss_persistence`` somewhere down it (in a
package of no hole), and the undecided volumes are rebuilt from the run's persistence interval the
way the calculation outlined them and checked against ``Undecided_Regions.csv``. Nothing is
recalculated.

One loaded scene serves both packages, each drawing its own programme from it:
:func:`drill_view` the holes and :func:`trench_view` the trenches.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from shapely.geometry import LineString

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = ["drill_view", "read_trench_designs", "trench_profile", "trench_view", "why_no_trench"]


def _variant_spec(S: PackageScene) -> dict[str, Any]:
    """The specification as the drawn targets were made with it: the run's own, with a sensitivity
    variant's overrides laid over it."""

    spec = copy.deepcopy(S.spec)
    for dotted, value in (S.variant_overrides or {}).items():
        node = spec
        *parents, leaf = dotted.split(".")
        for key in parents:
            node = node.setdefault(key, {})
        node[leaf] = value
    return spec


def read_trench_designs(S: PackageScene, azimuths: Callable[..., dict[str, float]]) -> None:
    """``S.trench_designs`` (each drawn trench, the programme in its order first, then the other
    options by region), ``S.trench_record`` (the trench search the run recorded: its programme,
    settings and method, and each target volume's ``regions`` record with its ``status`` and
    ``reason``), ``S.no_hole`` (why the run designed no hole, or what it designed),
    ``S.near_miss`` (the near-miss columns) and ``S.undecided`` (the undecided volumes' cells).

    ``azimuths`` is the scene's ``collar_azimuths``: each trench end's longitude and latitude and
    the trench's true and magnetic azimuth come from it, as a collar's do.
    """

    from mining_pipeline.core.drilling.no_hole import why_no_hole
    from mining_pipeline.core.drilling.trench_design import CONSIDERED

    spec = _variant_spec(S)
    S.no_hole = why_no_hole(S.design_root, spec)
    folder = S.design_root / "06_designs"
    path = folder / "Trench_Designs.csv"
    S.trench_designs = []
    summary = folder / "Designs_Summary.json"
    S.trench_record = {}
    if summary.is_file():
        S.inputs.append(("designs: Designs_Summary.json", summary, True))
        S.trench_record = json.loads(summary.read_text(encoding="utf-8")).get("trenches") or {}
    if path.is_file():
        S.inputs.append(("designs: Trench_Designs.csv", path, True))
        table = pd.read_csv(path)
        rank = pd.to_numeric(table["programme_rank"], errors="coerce").fillna(np.inf)
        table = table.assign(_rank=rank).sort_values(
            ["_rank", "region_id", "option_rank"], kind="stable"
        )
        for row in table.drop(columns="_rank").to_dict("records"):
            # A line of a ground whose best trench would settle nothing is not proposed and is
            # not drawn; the summary names its ground with the reason.
            if _text(row.get("status")) == CONSIDERED:
                continue
            programme = str(row.get("programme")).lower() == "true"
            start = (float(row["start_easting"]), float(row["start_northing"]))
            end = (float(row["end_easting"]), float(row["end_northing"]))
            at_start = azimuths(S, *start, float(row["start_rl_m"]), float(row["azimuth_deg"]))
            at_end = azimuths(S, *end, float(row["end_rl_m"]), float(row["azimuth_deg"]))
            S.trench_designs.append(
                {
                    "name": str(row["trench_id"]) if programme else str(row["design_id"]),
                    "design_id": str(row["design_id"]),
                    "region_id": str(row["region_id"]),
                    # A run made before trenches were aimed at near misses and shared anomalies
                    # trenched target volumes only, and dug each line whole.
                    "kind": _text(row.get("ground_kind")) or "target",
                    "pieces": _listed(row.get("pieces")),
                    "pits": _listed(row.get("pit_chainages_m")),
                    "programme": programme,
                    "rank": int(row["programme_rank"]) if programme else None,
                    "row": row,
                    "line": LineString([start, end]),
                    "azimuth_grid": float(row["azimuth_deg"]),
                    "azimuth_true": at_start["azimuth_true"],
                    "azimuth_magnetic": at_start["azimuth_magnetic"],
                    "ends": [
                        {"end": "start", "e": start[0], "n": start[1], "z": float(row["start_rl_m"]),
                         "lon": at_start["lon"], "lat": at_start["lat"]},
                        {"end": "end", "e": end[0], "n": end[1], "z": float(row["end_rl_m"]),
                         "lon": at_end["lon"], "lat": at_end["lat"]},
                    ],
                }
            )  # fmt: skip
    _read_near_miss(S, spec)


def _text(value) -> str:
    return "" if value is None or (isinstance(value, float) and value != value) else str(value)


def _listed(value) -> list | None:
    """A JSON list the run wrote in a table cell, None where it wrote none."""

    text = _text(value)
    return json.loads(text) if text else None


def _read_near_miss(S: PackageScene, spec: dict[str, Any]) -> None:
    from mining_pipeline.core.interpretation.volume_stack import target_components

    shape = S.grid.shape
    persistence = np.asarray(S.target["persistence"], float).reshape(shape)
    column = persistence.max(axis=2)
    floor = float(S.settings.near_miss_persistence)
    # Only a package of no target hole shows how near the area came, with the near-miss or best
    # exploration holes it proposes instead; one of target holes draws its holes.
    i, j = np.nonzero((column >= floor) & (not S.no_hole["designed"]))
    S.near_miss = {"floor": floor, "i": i, "j": j, "persistence": column[i, j]}
    S.undecided = []
    if "persistence_upper" not in S.target.files:
        return
    targets = spec.get("targets", {})
    bar = float(targets.get("persistence_threshold", 0.5))
    minimum = int(targets.get("minimum_cells", 8))
    upper = np.asarray(S.target["persistence_upper"], float).reshape(shape)
    labels, kept = target_components(upper >= bar, minimum_cells=minimum)
    table = S.design_root / "05_targets" / "Undecided_Regions.csv"
    try:
        recorded = pd.read_csv(table) if table.is_file() else pd.DataFrame()
    except pd.errors.EmptyDataError:
        recorded = pd.DataFrame()
    decided = S.region.reshape(shape) > 0
    for value in kept:
        cells = labels == value
        if decided[cells].any():
            continue
        region_id = f"UV{len(S.undecided) + 1:02d}"
        flat = np.flatnonzero(cells.ravel())
        if len(recorded) and (recorded.region_id == region_id).any():
            row = recorded[recorded.region_id == region_id].iloc[0].to_dict()
            if int(row["cells"]) != len(flat):
                raise ValueError(
                    f"{region_id}: {len(flat)} cells rebuilt, {int(row['cells'])} in "
                    "Undecided_Regions.csv"
                )
        else:
            row = {"region_id": region_id, "cells": len(flat)}
        S.undecided.append({"region_id": region_id, "cells": flat, "row": row})


def drill_view(S: PackageScene) -> PackageScene:
    """The scene as the drill package draws it: its holes and evidence without the trench
    programme, which the trench package draws."""

    view = copy.copy(S)
    view.trench_designs = []
    return view


def trench_view(S: PackageScene) -> PackageScene:
    """The scene as the trench package draws it: the trench designs over the target volumes and
    the evidence, without the holes, the undecided volumes or the ground that came near a target,
    which belong to the drill package."""

    view = copy.copy(S)
    view.designs, view.undecided = [], []
    view.near_miss = {
        **S.near_miss,
        "i": np.array([], int),
        "j": np.array([], int),
        "persistence": np.array([], float),
    }
    return view


def why_no_trench(S: PackageScene) -> dict[str, Any] | None:
    """Why the run designed no trench, from what it recorded: ``statement``, one sentence, and
    ``reasons``, one per finding (each target volume searched and why it has none, or why the
    evidence outlines no volume, and each undecided volume); None where it designed one."""

    from mining_pipeline.core.drilling.no_hole import persistence_reason, undecided_reasons
    from mining_pipeline.core.drilling.trench_design import CONSIDERED

    if any(t["programme"] for t in S.trench_designs):
        return None
    designs = S.design_root / "06_designs" / "Trench_Designs.csv"
    if not S.trench_record and not designs.is_file():
        return {
            "statement": "No trench was designed: the run records no trench search (its designs "
            "stage wrote no Trench_Designs.csv).",
            "reasons": [],
        }
    regions = S.trench_record.get("regions") or []
    names = ", ".join(str(region["region_id"]) for region in regions)
    considered = [str(r["region_id"]) for r in regions if r.get("status") == CONSIDERED]
    others = [str(r["region_id"]) for r in regions if r.get("status") != CONSIDERED]
    if considered:
        statement = (
            f"No trench is proposed: the trenches across {', '.join(considered)} would settle "
            "nothing in the models, so they are considered and not proposed"
            + (
                f", and no other ground ({', '.join(others)}) has a trench that can be dug "
                "across it within the search's limits"
                if others
                else ""
            )
            + "."
        )
    elif not regions:
        aimed = (S.trench_record.get("deposit_bodies") or {}).get("aimed_at") or []
        bodies = (
            f", none of the {len(aimed)} glowing deposit-hypothesis bodies a hole aims at comes "
            "within the trench's reach"
            if aimed
            else ""
        )
        statement = (
            "No trench was designed because the evidence outlines no ground to trench: no group "
            f"of {S.no_hole['minimum_cells']} or more cells reached the persistence bar of "
            f"{S.no_hole['persistence_threshold']:g}, no near miss reaches the ground{bodies} and "
            "no shared surface anomaly was found."
        )
    else:
        statement = (
            f"No trench was designed: no ground ({names}) has a trench that can be dug across it "
            "within the search's limits."
        )
    found = None if regions else persistence_reason(S.no_hole)
    reasons = [found] if found else []
    reasons += [
        f"{region['region_id']}: {region.get('status') or 'not searched'}"
        + (f", {region['reason']}" if region.get("reason") else "")
        + "."
        for region in regions
    ]
    return {
        "statement": statement,
        "reasons": reasons + undecided_reasons(S.no_hole, "trench"),
    }


def trench_profile(S: PackageScene, trench: dict, step_m: float = 1.0) -> dict[str, Any]:
    """The ground and the run's cells along a trench, every ``step_m`` of chainage from its
    start: the ground the package draws on (``S.ground``), and in each column the uppermost
    ground cell the trench reads, drawn up to the ground as the calculation reads it
    (``trench_design.reach_cells``: the model holds nothing above it, and the surface evidence
    enters there). ``persistence(z)`` and ``region(z)`` give each chainage's cell values at the
    elevations ``z`` (NaN, and 0, above the ground); ``region_bottom`` is the base of the lowest
    target volume cell in the columns the trench crosses (NaN where it crosses none)."""

    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain

    line = trench["line"]
    length = float(line.length)
    s = np.arange(0.0, length + step_m / 2, step_m)
    start, end = np.asarray(line.coords[0]), np.asarray(line.coords[-1])
    xy = start[None, :] + (s / length)[:, None] * (end - start)[None, :]
    ground = S.ground(xy[:, 0], xy[:, 1])
    grid = S.grid
    nx, ny, nz = grid.shape
    i = np.floor((xy[:, 0] - grid.origin[0]) / grid.cell).astype(int)
    j = np.floor((xy[:, 1] - grid.origin[1]) / grid.cell).astype(int)
    inside = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
    e, n, z = grid.centres()
    # The calculation stands each column on its terrain read at the column's centre, in the
    # containing raster cell; its uppermost ground cell is the highest one centred below it.
    column_ground = SceneRasterTerrain(S.terrain_path, epsg=S.epsg, fallback=np.nan)(
        e[np.clip(i, 0, nx - 1)], n[np.clip(j, 0, ny - 1)]
    )
    below = z[None, :] < np.asarray(column_ground, float)[:, None]
    top = np.where(below.any(axis=1), nz - 1 - np.argmax(below[:, ::-1], axis=1), -1)
    top = np.where(inside, top, -1)
    persistence = np.asarray(S.target["persistence"], float).reshape(grid.shape)
    region = np.asarray(S.region).reshape(grid.shape)

    def cell_of(elevation: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        k = np.floor((np.asarray(elevation, float)[:, None] - grid.origin[2]) / grid.cell)
        k = np.minimum(k.astype(int), top[None, :])
        ok = (k >= 0) & (top[None, :] >= 0) & (np.asarray(elevation)[:, None] <= ground[None, :])
        return np.where(ok, k, 0), ok

    def values(field: np.ndarray, elevation, empty) -> np.ndarray:
        k, ok = cell_of(elevation)
        ci, cj = np.clip(i, 0, nx - 1)[None, :], np.clip(j, 0, ny - 1)[None, :]
        return np.where(ok, field[ci, cj, k], empty)

    crossed = region[np.clip(i, 0, nx - 1)[inside], np.clip(j, 0, ny - 1)[inside], :] > 0
    levels = np.flatnonzero(crossed.any(axis=0))
    return {
        "region_bottom": float(grid.origin[2] + levels.min() * grid.cell)
        if len(levels)
        else float("nan"),
        "s": s,
        "e": xy[:, 0],
        "n": xy[:, 1],
        "ground": ground,
        "length": length,
        "persistence": lambda elevation: values(persistence, elevation, np.nan),
        "region": lambda elevation: values(region, elevation, 0),
    }
