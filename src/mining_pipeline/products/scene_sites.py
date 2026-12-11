"""What a drill programme asks of a collar and a hole, for the licence 3-D view's hole sketch.

Each drill run given to ``interpretation.scene`` gives the view's hole sketch its collar rules
(:func:`collar_rules`), so the sketch reads a sketched hole by the run's rules rather than its
own: the steepest collar the run took and the rigs the run declared (its ``equipment`` file as
the run read it, ``run_file``), each with the inclinations it drills between and the length it
drills at the run's core size (``contracts.Rig.limit``), the bounds ``Rig.accepts`` holds a hole
to. The view lays no raster on its ground (the owner's decision of 9 December 2026), so the
vehicle reach the run wrote and the collar slope are not drawn: they stay in the drill package.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

__all__ = ["collar_rules", "rule_paths"]


def collar_rules(drill_runs: Sequence[Path]) -> list[dict]:
    """What each run asks of a collar and a hole, for the view's hole sketch: its id; its slope
    limit; its core size; and its rigs, each with the inclinations below horizontal it drills
    between and the length it drills at that core size. ``rigs`` is None where the equipment
    file is not the one the run read, and ``rigs_note`` says why."""

    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.core.drilling.contracts import TrajectorySearch

    found = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        spec = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
        search = TrajectorySearch.declared(((spec.get("designs") or {}).get("search")) or {})
        rigs, note = _rigs(folder, spec, search.core_size)
        found.append(
            {
                "run_id": run_id,
                "maximum_terrain_slope_deg": _slope_limit(_site_record(folder), spec),
                "core_size": search.core_size,
                "rigs": rigs,
                **({"rigs_note": note} if note else {}),
            }
        )
    return found


def rule_paths(drill_run: Path) -> list[Path]:
    """The equipment file the rigs of :func:`collar_rules` are read from, where it is the one
    the run read, which the view's run binds."""

    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.core.datasets.run_specification import run_file

    folder, _ = run_folder(Path(drill_run), "drilling.calculate", "Operation_Native_Spec.json")
    spec = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    try:
        return [run_file(folder, spec["equipment"])] if spec.get("equipment") else []
    except ValueError:
        return []


def _rigs(folder: Path, spec: dict[str, Any], core_size: str) -> tuple[list[dict] | None, str]:
    """The rigs the run declared, read as ``contracts.Rig`` reads them, each with the bounds
    ``Rig.accepts`` holds a hole to at ``core_size``; None and why where they cannot be read as
    the run read them."""

    from mining_pipeline.core.datasets.run_specification import run_file
    from mining_pipeline.core.drilling.contracts import Rig

    if not spec.get("equipment"):
        return None, "the run names no equipment file"
    try:
        path = run_file(folder, spec["equipment"])
    except ValueError:
        # The refusal names the run's paths, which a published page does not carry.
        return None, f"{Path(spec['equipment']).name} on this machine is not the file the run read"
    rigs = [Rig(**item) for item in json.loads(path.read_text(encoding="utf-8"))["rigs"]]
    return [
        {
            "name": rig.name,
            "minimum_inclination_deg": float(rig.minimum_inclination_deg),
            "maximum_inclination_deg": float(rig.maximum_inclination_deg),
            "depth_limit_m": float(rig.limit(core_size)),
        }
        for rig in rigs
    ], ""


def _slope_limit(sites: dict[str, Any], spec: dict[str, Any]) -> float:
    """The steepest collar the run took: as its collar-site record gives it, else as its
    search declares it."""

    from mining_pipeline.core.drilling.contracts import TrajectorySearch

    recorded = sites.get("maximum_terrain_slope_deg")
    if recorded is not None:
        return float(recorded)
    search = ((spec.get("designs") or {}).get("search")) or {}
    return float(TrajectorySearch.declared(search).maximum_terrain_slope_deg)


def _site_record(folder: Path) -> dict[str, Any]:
    path = folder / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return summary.get("collar_sites") or {}
