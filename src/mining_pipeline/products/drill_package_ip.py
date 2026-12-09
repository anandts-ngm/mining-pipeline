"""What a drill design package says of the IP models it reads.

``core.drilling.package_ip`` reads the specification's 2.5-D sections and joint 3-D models as
the drill calculation reads them, leaving out those the calculation leaves out. This module
states that in the package's Methods and Facts, and makes a hole quote its IP point by point:
from a 2.5-D section where a line's lateral support reaches the point inside its electrode
spread, else from a joint 3-D model where the calculation reads it
(``package_volumes.joint_trace``). The values along the planned path, the expected intervals,
the "what it should cut" statements, the value boxes and the hole data each name the model a
stretch is read from; the hole's section draws the joint model in the same columns
(``drill_package_joint``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.products.drill_package_joint import JointSource, joint_source
from mining_pipeline.products.drill_package_sections import PackageDrawing

__all__ = ["ip_reading_facts", "ip_reading_methods", "quote_joint_models", "write_joint_cells"]


def _joint_sources(d: dict) -> list[JointSource]:
    return [source for source in d.get("ip_sources") or () if isinstance(source, JointSource)]


def quote_joint_models(D: PackageDrawing) -> None:
    """Make every drawn hole quote its IP point by point by the drill calculation's own rule:
    from the 2.5-D section of a line whose lateral support reaches the point inside the line's
    electrode spread; else from the joint model beside a line whose chargeability it fitted,
    within that line's lateral support and between its end perpendiculars
    (``package_volumes.joint_trace``); else from nothing.

    The 2.5-D values the hole read stand where a line reaches; past every line's spread, where
    a joint model reaches, the hole reads the model's cells, a cell its run held at a bound not
    resolved, and what it should cut is stated again (``package_scene.design_expectations``),
    each stretch named after the model it is read from. Inside a line's spread, where a joint
    model also reaches, the joint model's chargeability is kept beside the line's
    (``beside_charge_q``, ``beside_pick``, ``beside_doi_ip``) for the expected intervals to quote
    the two side by side. Its sources are then the package's 2.5-D lines followed by the joint
    fits it reads (``joint_source``, shared with the sections), and a hole no joint model
    reaches is left as it was."""

    from mining_pipeline.core.drilling.package_models import ip_columns, within_spread
    from mining_pipeline.core.drilling.package_scene import design_expectations
    from mining_pipeline.core.drilling.package_volumes import QUOTED_FIELDS, joint_trace

    S = D.scene
    if not S.joint_models:
        return
    for d in S.designs:
        read, found = joint_trace(S.joint_models, S.lateral, d["e"], d["n"], d["z"])
        line, station, _ = ip_columns(S.ip_lines, S.lateral, d["e"], d["n"])
        spread = within_spread(S.ip_lines, line, station)
        joint = (read["pick"] >= 0) & ~spread
        # Where a line's spread reaches the point and a joint model holds it too, the joint
        # model's chargeability is quoted beside the line's (the review of 9 December 2026).
        beside = (read["pick"] >= 0) & spread
        if not (joint | beside).any():
            continue
        fits = {
            i: joint_source(D, found[i][0], found[i][2])
            for i in sorted(set(read["pick"][joint | beside].tolist()))
        }
        quoted = list({id(source): source for source in fits.values()}.values())
        sources: list[Any] = [*S.ip_lines, *quoted]
        index = np.full(len(found), -1)
        for i, source in fits.items():
            index[i] = len(S.ip_lines) + next(j for j, s in enumerate(quoted) if s is source)
        held = joint & read["held"]
        v = d["values"]
        for name in QUOTED_FIELDS:
            v[name] = np.where(joint, read[name], v[name])
        v["metal_factor"] = np.where(joint, np.nan, v["metal_factor"])
        v["ip_pick"] = np.where(joint, index[np.maximum(read["pick"], 0)], v["ip_pick"])
        v["ip_offset"] = np.where(joint, read["offset"], v["ip_offset"])
        v["ip_at_bound"] = np.where(joint, held, v["ip_at_bound"])
        v["ip_unknown"] = np.where(joint, held, v["ip_unknown"])
        v["charge_q"] = np.where(
            joint, np.where(held, np.nan, read["chargeability_mv_v"]), v["charge_q"]
        )
        v["rho_q"] = np.where(joint, np.where(held, np.nan, read["resistivity_ohm_m"]), v["rho_q"])
        v["beside_pick"] = np.where(beside, index[np.maximum(read["pick"], 0)], -1)
        v["beside_charge_q"] = np.where(beside & ~read["held"], read["chargeability_mv_v"], np.nan)
        v["beside_doi_ip"] = np.where(beside, read["doi_ip_index"], np.nan)
        d["ip_sources"] = sources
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
            f"Holes reading a joint 3-D model along part or all of their path ({', '.join(quoting)}) "
            "quote their IP point by point, as the drill calculation reads it: from the 2.5-D "
            f"section of a line within {S.lateral:.0f} m whose electrode spread reaches the "
            "point, else from the joint model's cells where one of its fitted lines' lateral "
            "support reaches it, a cell its run held at an inversion bound not resolved, else "
            "from no IP model. Where a line's spread and a joint model both reach a point, the "
            "joint model's chargeability is quoted beside the line's in the expected intervals, "
            "so the 2.5-D and 3-D readings stand side by side. The values along the hole, the "
            "expected intervals, what each should cut, the value boxes and the hole data name "
            "the model each stretch is read from, and the hole's section draws the joint model "
            "in the same columns."
        )
    halved = sorted(
        {
            source.line_id
            for d in S.designs
            for source in _joint_sources(d)
            if not source.weak_recorded
        }
    )
    if halved:
        out.append(
            f"The runs of {', '.join(halved)} were written before 20 November 2026 and record no "
            "weakly chargeable threshold, so half their chargeable threshold stands for it."
        )
    return out


def ip_stretches(d: dict) -> list[dict[str, Any]]:
    """The stretches of a hole's planned path read from each IP model, in order along it, each
    from its first sample to its last."""

    from mining_pipeline.core.drilling.package_models import runs_of

    sources = d.get("ip_sources") or ()
    pick, md = d["values"]["ip_pick"], d["md"]
    found = [
        {"model": source.model_name, "from_m": round(a, 1), "to_m": round(b, 1)}
        for k, source in enumerate(sources)
        for a, b in runs_of(pick == k, md)
    ]
    return sorted(found, key=lambda item: item["from_m"])


def ip_reading_facts(S: PackageScene) -> dict[str, Any]:
    """What the facts record of the IP models read: those left out with why, as the drill
    calculation records them, and each hole that quotes a joint model with the models it
    quotes and the stretches it reads from each model."""

    quoting = [d for d in S.designs if _joint_sources(d)]
    return {
        "ip_left_out": S.ip_left_out,
        "joint_ip_quoted": {
            d["name"]: [source.line_id for source in _joint_sources(d)] for d in quoting
        },
        "ip_stretches": {d["name"]: ip_stretches(d) for d in quoting},
    }
