"""What a drill design package says of the IP models it reads.

``core.drilling.package_ip`` reads the specification's 2.5-D sections and joint 3-D models as
the drill calculation reads them, leaving out those the calculation leaves out. This module
states that in the package's Methods and Facts, and makes a hole whose IP panels draw a joint
3-D model (``drill_package_joint``) quote its IP from that model: its values along the planned
path, the "what it should cut" statements, the value boxes and its hole data are read from the
model's cells where the calculation reads it (``package_volumes.joint_trace``), not from the
2.5-D sections, which do not reach it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.products.drill_package_joint import JointSource
from mining_pipeline.products.drill_package_sections import PackageDrawing, Section

__all__ = ["ip_reading_facts", "ip_reading_methods", "quote_joint_models", "write_joint_cells"]


def _joint_sources(d: dict) -> list[JointSource]:
    return [source for source in d.get("ip_sources") or () if isinstance(source, JointSource)]


def quote_joint_models(D: PackageDrawing, sections: dict[str, Section]) -> None:
    """Make every drawn hole whose section's IP panels draw a joint model quote that model.

    Its section drew the joint models because no 2.5-D line reaches it, so the hole read no
    2.5-D value; its IP values along the path are read again, each point from the model and fit
    its section draws there, a cell the run held at a bound not resolved, and what it should cut
    is stated again from them (``package_scene.design_expectations``)."""

    from mining_pipeline.core.drilling.package_scene import design_expectations
    from mining_pipeline.core.drilling.package_volumes import QUOTED_FIELDS, joint_trace

    S = D.scene
    for d in S.designs:
        sec = sections.get(d["name"])
        if sec is None or not any(isinstance(s, JointSource) for s in sec.ip_sources):
            continue
        read, found = joint_trace(S.joint_models, S.lateral, d["e"], d["n"], d["z"])
        drawn = [
            next(
                (
                    index
                    for index, source in enumerate(sec.ip_sources)
                    if source.model is S.joint_models[k] and source.volume is volume
                ),
                -1,
            )
            for k, _line, volume in found
        ]
        pick = np.array([drawn[i] if i >= 0 else -1 for i in read["pick"]], int)
        held = (pick >= 0) & read["held"]
        v = d["values"]
        for name in QUOTED_FIELDS:
            v[name] = np.where(pick >= 0, read[name], np.nan)
        v["metal_factor"] = np.full(len(pick), np.nan)
        v["ip_pick"], v["ip_offset"] = pick, np.where(pick >= 0, read["offset"], np.nan)
        v["ip_at_bound"] = v["ip_unknown"] = held
        v["charge_q"] = np.where(held, np.nan, v["chargeability_mv_v"])
        v["rho_q"] = np.where(held, np.nan, v["resistivity_ohm_m"])
        d["ip_sources"] = sec.ip_sources
        design_expectations(S, d)


def write_joint_cells(S: PackageScene, d: dict, folder: Path, reach_m: float) -> list[str]:
    """For a hole that quotes a joint model, the model's cells within ``reach_m`` of its path
    and the model's inversion record, into the hole's data ``folder``; the names of the models
    written."""

    import shutil

    import pyvista as pv
    from scipy.spatial import KDTree

    from mining_pipeline.core.interpretation.geophysical_members import volume_model_files

    path = np.c_[d["e"], d["n"], d["z"]]
    written = []
    for model in dict.fromkeys(source.model for source in _joint_sources(d)):
        mesh = pv.read(model.path)
        centres = np.asarray(mesh.cell_centers().points, float)
        near = KDTree(path).query(centres)[0] <= reach_m
        names = [name for name in mesh.cell_data if np.ndim(mesh.cell_data[name]) == 1]
        cells = pd.DataFrame(
            {
                "easting": centres[near, 0],
                "northing": centres[near, 1],
                "elevation_m": centres[near, 2],
                **{name: np.asarray(mesh.cell_data[name])[near] for name in names},
            }
        )
        cells.to_csv(
            folder / f"IP_{model.run_id}_Joint_3D_Model_Cells_within_{reach_m:.0f}m.csv",
            index=False,
            encoding="utf-8-sig",
        )
        record, _readings = volume_model_files(model.path)
        shutil.copy(record, folder / f"IP_{model.run_id}_Joint_3D_Inversion_Record.json")
        written.append(model.run_id)
    return written


def _named(record: dict[str, Any]) -> str:
    return record.get("line_id") or f"joint 3-D model {record.get('volume_id')}"


def ip_reading_methods(S: PackageScene) -> list[str]:
    """The Methods statements on the IP models the package reads as the drill calculation does:
    those it leaves out and why, those it reads although their runs record them diagnostic only,
    and the holes that quote a joint model; none where there is nothing to say."""

    out = []
    if S.ip_left_out:
        named = "; ".join(
            f"{_named(item)} ({item['reason']}: {item['decision_basis']})" for item in S.ip_left_out
        )
        out.append(
            "IP models left out, as the drill calculation leaves them out: "
            f"{named}. A model its run records as diagnostic only is no decision evidence "
            "unless the specification admits it with a basis (geophysics.ip.admit_diagnostic); "
            "one whose sensitivity ensemble kept no member, or a joint model without an ensemble "
            "whose base fit missed, gives the calculation no member. None of them is drawn or "
            "quoted."
        )
    admitted = [
        (name, item)
        for name, item in [
            *((line.line_id, line.decision) for line in S.ip_lines),
            *((f"joint 3-D model {model.run_id}", model.decision) for model in S.joint_models),
        ]
        if "admitted_diagnostic" in item
    ]
    if admitted:
        out.append(
            "IP models read although their runs record them as diagnostic only, because the "
            "specification admits them, as the drill calculation reads them: "
            + "; ".join(
                f"{name} ({item['decision_basis']}; admitted: {item['admitted_diagnostic']})"
                for name, item in admitted
            )
            + "."
        )
    quoting = [d["name"] for d in S.designs if _joint_sources(d)]
    if quoting:
        out.append(
            f"Holes whose IP panels draw a joint 3-D model ({', '.join(quoting)}) quote their IP "
            "from it: the values along the hole, the expected intervals, what each should cut "
            "and the hole data are the model's cells along the planned path where the drill "
            "calculation reads it, a cell its run held at an inversion bound not resolved. A "
            "joint fit records no weakly chargeable threshold, so half its chargeable threshold "
            "stands for it."
        )
    return out


def ip_reading_facts(S: PackageScene) -> dict[str, Any]:
    """What the facts record of the IP models read: those left out with why, as the drill
    calculation records them, and each hole that quotes a joint model with the models it
    quotes."""

    return {
        "ip_left_out": S.ip_left_out,
        "joint_ip_quoted": {
            d["name"]: [source.line_id for source in _joint_sources(d)]
            for d in S.designs
            if _joint_sources(d)
        },
    }
