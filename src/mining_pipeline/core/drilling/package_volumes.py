"""The joint 3-D DC/IP models a drill calculation reads as IP evidence, read for its package.

A specification lists them in ``geophysics.ip.volume_models``. The calculation reads a joint
model only beside the lines whose chargeability it fitted: within ``lateral_support_m`` of their
grounded electrodes and between the perpendiculars at each line's first and last such electrode
(``geophysical_members.ip_volume_members``), because between lines the model only interpolates.
The package draws a joint model on that ground alone, by the calculation's own rule, so what it
draws is what the calculation read. Each model is read from its run's verified 3-D collection
(``core.ip.package.read_volumes``), one volume per chargeability fit, with the fitted readings
that place its lines.
"""

from __future__ import annotations

import glob
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

__all__ = ["JointModel", "joint_columns", "read_joint_models"]


@dataclass(eq=False)
class JointModel:
    """One joint 3-D DC/IP model a specification lists: its cell model (``path``), each of its
    chargeability fits (``volumes``, ``core.ip.package.PackageVolume``) and, for each line whose
    chargeability a fit holds, the grounded electrodes of the readings that fit used, east and
    north in chainage order (``traces``), which bound the ground the calculation reads it in."""

    path: Path
    run_id: str
    volumes: list[Any]
    traces: dict[str, np.ndarray]

    def fit_of(self, line_id: str) -> Any | None:
        """The chargeability fit holding the line's chargeability, none for a line the model
        fitted for resistivity alone."""

        return next((v for v in self.volumes if line_id in v.chargeability_lines), None)


def read_joint_models(spec: dict[str, Any], resolve, inputs: list) -> list[JointModel]:
    """Every joint 3-D model ``spec``'s ``geophysics.ip.volume_models`` lists, resolved by
    ``resolve``, each file read added to ``inputs`` as the package's other inputs are
    (``PackageScene.inputs``). A model is read in its run's ``inversion/IP_3D`` collection,
    which must verify; none where the specification lists none."""

    from mining_pipeline.core.interpretation.geophysical_members import (
        VOLUME_TRACE_COLUMNS,
        _chargeability_traces,
        volume_model_files,
        volume_model_patterns,
    )
    from mining_pipeline.core.ip.contracts import IP3D_SCOPE
    from mining_pipeline.core.ip.package import read_volumes
    from mining_pipeline.core.ip.storage import MANIFEST

    models = []
    ip = spec.get("geophysics", {}).get("ip", {})
    for pattern in volume_model_patterns(ip):
        for name in sorted(glob.glob(str(resolve(pattern)))):
            path = Path(name).resolve()
            if (path.parent.name, path.parents[1].name) != (IP3D_SCOPE, "inversion"):
                raise ValueError(f"{path} is not a joint 3-D model in a run's inversion/IP_3D")
            volumes = read_volumes(path.parents[2])
            metadata, data = volume_model_files(path)
            traces = _chargeability_traces(
                pd.read_parquet(data, columns=list(VOLUME_TRACE_COLUMNS))
            )
            model = JointModel(path, volumes[0].run_id, volumes, traces)
            models.append(model)
            inputs += [
                (f"IP joint 3-D model ({model.run_id})", path, True),
                (f"IP joint 3-D record ({model.run_id})", metadata, True),
                (f"IP joint 3-D fitted readings ({model.run_id})", data, True),
                (f"IP joint 3-D collection ({model.run_id})", path.parent / MANIFEST, True),
            ]
    return models


def joint_columns(
    models: list[JointModel], lateral_m: float, e, n
) -> tuple[np.ndarray, list[tuple[int, str, Any]]]:
    """Per column at (``e``, ``n``), the joint model and line the drill calculation reads it
    beside: the nearest line whose chargeability a fit holds, within ``lateral_m`` of its
    electrodes and between the perpendiculars at its first and last
    (``geophysical_members``' own rule). Returns each column's index into the second list, -1
    where no model is read, and each (model index, line, fit) drawn, in the models' order."""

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
    used = sorted(set(owner[owner >= 0].tolist()))
    pick = np.full(len(points), -1)
    for index, candidate in enumerate(used):
        pick[owner == candidate] = index
    return pick, [candidates[i] for i in used]
