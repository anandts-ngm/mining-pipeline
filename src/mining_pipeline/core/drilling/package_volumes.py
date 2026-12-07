"""The joint 3-D DC/IP models a drill calculation reads as IP evidence, read for its package.

A specification lists them in ``geophysics.ip.volume_models``. The calculation reads a joint
model only beside the lines whose chargeability it fitted: within ``lateral_support_m`` of their
grounded electrodes and between the perpendiculars at each line's first and last such electrode
(``geophysical_members.ip_volume_members``), because between lines the model only interpolates.
The package draws a joint model on that ground alone, by the calculation's own rule, so what it
draws is what the calculation read; a hole's section also draws a strip between two lines' reach
narrower than one of the model's cells, every cell of which the calculation read beside a line
(:func:`bridged_columns`). Each model is read from its run's verified 3-D collection
(``core.ip.package.read_volumes``), one volume per chargeability fit, with the fitted readings
that place its lines; a model the calculation leaves out is not read (``package_ip``). Where no
2.5-D line's electrode spread reaches a point of a planned path and a joint model does, the hole
quotes its IP there from that model's cells (:func:`joint_trace`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "QUOTED_FIELDS",
    "JointModel",
    "bridged_columns",
    "joint_columns",
    "joint_trace",
    "read_joint_model",
]


@dataclass(eq=False)
class JointModel:
    """One joint 3-D DC/IP model a specification lists: its cell model (``path``), each of its
    chargeability fits (``volumes``, ``core.ip.package.PackageVolume``) and, for each line whose
    chargeability a fit holds, the grounded electrodes of the readings that fit used, east and
    north in chainage order (``traces``), which bound the ground the calculation reads it in.
    ``decision`` is its decision state as its run recorded it, with the specification's basis
    where it admits a diagnostic model (``package_ip``); ``core_cell_m`` the side of its mesh's
    core cells as its run recorded them (``mesh.core_cell_m``), nought where it recorded none."""

    path: Path
    run_id: str
    volumes: list[Any]
    traces: dict[str, np.ndarray]
    decision: dict[str, Any] = field(default_factory=dict)
    core_cell_m: float = 0.0

    def fit_of(self, line_id: str) -> Any | None:
        """The chargeability fit holding the line's chargeability, none for a line the model
        fitted for resistivity alone."""

        return next((v for v in self.volumes if line_id in v.chargeability_lines), None)


def read_joint_model(path: Path, inputs: list) -> JointModel:
    """The joint 3-D model at ``path`` (a ``geophysics.ip.volume_models`` file), read in its
    run's ``inversion/IP_3D`` collection, which must verify, each file read added to ``inputs``
    as the package's other inputs are (``PackageScene.inputs``)."""

    from mining_pipeline.core.interpretation.geophysical_members import (
        VOLUME_TRACE_COLUMNS,
        _chargeability_traces,
        volume_model_files,
    )
    from mining_pipeline.core.ip.contracts import IP3D_SCOPE
    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.core.ip.storage import MANIFEST

    path = Path(path).resolve()
    if (path.parent.name, path.parents[1].name) != (IP3D_SCOPE, "inversion"):
        raise ValueError(f"{path} is not a joint 3-D model in a run's inversion/IP_3D")
    volumes = read_volumes(path.parents[2])
    metadata, data = volume_model_files(path)
    traces = _chargeability_traces(pd.read_parquet(data, columns=list(VOLUME_TRACE_COLUMNS)))
    mesh = json.loads(metadata.read_text(encoding="utf-8")).get("mesh", {})
    model = JointModel(
        path, volumes[0].run_id, volumes, traces, core_cell_m=float(mesh.get("core_cell_m") or 0.0)
    )
    inputs += [
        (f"IP joint 3-D model ({model.run_id})", path, True),
        (f"IP joint 3-D record ({model.run_id})", metadata, True),
        (f"IP joint 3-D fitted readings ({model.run_id})", data, True),
        (f"IP joint 3-D collection ({model.run_id})", path.parent / MANIFEST, True),
    ]
    return model


#: The quantities a joint model is quoted in along a hole, each by the name of the 2.5-D
#: sections' field it stands in for, and the fields marking the cells its run held at a bound.
QUOTED_FIELDS = {
    "chargeability_mv_v": "chargeability",
    "resistivity_ohm_m": "resistivity",
    "doi_ip_index": "doi_ip",
    "doi_dc_index": "doi_dc",
}


def _beside(
    models: list[JointModel], lateral_m: float, e, n
) -> tuple[np.ndarray, np.ndarray, list[tuple[int, str, Any]]]:
    """Per point at (``e``, ``n``), the index of the (model index, line, fit) it is read beside
    and its distance across from that line's electrodes, by :func:`joint_columns`' rule, with
    every such candidate, used or not."""

    from mining_pipeline.core.interpretation.geophysical_members import _beside_trace

    points = np.c_[np.atleast_1d(np.asarray(e, float)), np.atleast_1d(np.asarray(n, float))]
    nearest = np.full(len(points), np.inf)
    owner = np.full(len(points), -1)
    candidates: list[tuple[int, str, Any]] = []
    for k, model in enumerate(models):
        for line_id, trace in model.traces.items():
            volume = model.fit_of(line_id)
            if volume is None:
                continue
            across = _beside_trace(points, trace, lateral_m)
            better = across < nearest
            nearest[better], owner[better] = across[better], len(candidates)
            candidates.append((k, line_id, volume))
    return owner, nearest, candidates


def joint_columns(
    models: list[JointModel], lateral_m: float, e, n
) -> tuple[np.ndarray, list[tuple[int, str, Any]]]:
    """Per column at (``e``, ``n``), the joint model and line the drill calculation reads it
    beside: the nearest line whose chargeability a fit holds, within ``lateral_m`` of its
    electrodes and between the perpendiculars at its first and last
    (``geophysical_members``' own rule). Returns each column's index into the second list, -1
    where no model is read, and each (model index, line, fit) drawn, in the models' order."""

    owner, _nearest, candidates = _beside(models, lateral_m, e, n)
    return _picked(owner, candidates)


def bridged_columns(
    pick: np.ndarray, found: list[tuple[int, str, Any]], models: list[JointModel], x
) -> np.ndarray:
    """``pick`` (:func:`joint_columns`, at the section's columns ``x``) with each gap between two
    stretches one joint model holds given to the stretches beside it, each column to the nearer,
    where the gap spans less than one of the model's core cells (``JointModel.core_cell_m``).

    Two of a model's lines farther apart than twice the reach leave a strip between them that
    the calculation reads beside neither, a column or two wide on a section. A cell is wider
    than such a strip, so every cell under it also lies under a column the calculation reads
    beside a line: drawing the strip shows only cells the calculation read, where leaving it out
    would draw a sliver of no model through the middle of the model."""

    pick, x = np.array(pick), np.asarray(x, float)
    held = np.flatnonzero(pick >= 0)
    for i, j in zip(held[:-1], held[1:], strict=True):
        k = found[pick[i]][0]
        if j - i < 2 or found[pick[j]][0] != k or x[j] - x[i] > models[k].core_cell_m:
            continue
        middle = i + 1 + (j - i) // 2
        pick[i + 1 : middle], pick[middle:j] = pick[i], pick[j]
    return pick


def _picked(owner: np.ndarray, candidates: list) -> tuple[np.ndarray, list]:
    used = sorted(set(owner[owner >= 0].tolist()))
    pick = np.full(len(owner), -1)
    for index, candidate in enumerate(used):
        pick[owner == candidate] = index
    return pick, [candidates[i] for i in used]


def joint_trace(
    models: list[JointModel], lateral_m: float, e, n, z
) -> tuple[dict[str, np.ndarray], list[tuple[int, str, Any]]]:
    """The joint models' cells along a planned path (points ``e``, ``n``, ``z``), read where
    the drill calculation reads them (:func:`joint_columns`), each point the value of the cell
    holding it as inverted: per point the index into the second list of the (model index, line,
    fit) it is read beside (``pick``, -1 where none), its distance across from that line's
    electrodes (``offset``), each of :data:`QUOTED_FIELDS` and whether its cell is held at a
    resistivity bound or the chargeability ceiling by the rule the drill calculation applies to
    a joint model's base cells (``section_cells.volume_set_aside``: the cells its run marked)
    (``held``)."""

    from mining_pipeline.core.drilling.package_models import sample_cells
    from mining_pipeline.core.interpretation.section_cells import (
        CHARGEABILITY_AT_BOUND,
        RESISTIVITY_AT_BOUND,
        volume_set_aside,
    )
    from mining_pipeline.core.ip.package import VOLUME_FIELDS

    points = np.c_[np.asarray(e, float), np.asarray(n, float), np.asarray(z, float)]
    owner, across, candidates = _beside(models, lateral_m, e, n)
    pick, found = _picked(owner, candidates)
    out = {
        "pick": pick,
        "offset": np.where(pick >= 0, across, np.nan),
        **{name: np.full(len(points), np.nan) for name in QUOTED_FIELDS},
        "held": np.zeros(len(points), bool),
    }
    marks = (RESISTIVITY_AT_BOUND, CHARGEABILITY_AT_BOUND)
    fields = {**VOLUME_FIELDS, **{name: (name,) for name in marks}}
    for k, model in enumerate(models):
        mine = np.isin(pick, [i for i, item in enumerate(found) if item[0] == k])
        if not mine.any():
            continue
        read = sample_cells([model.path], {"trace": points[mine]}, fields)["trace"]
        for name, source in QUOTED_FIELDS.items():
            out[name][mine] = read[source]
        # A model that marks no held cell reads NaN in both fields, which holds none.
        marked = {name: np.nan_to_num(read[name]) for name in marks}
        out["held"][mine] = volume_set_aside(marked, int(mine.sum())).cells
    return out, found
