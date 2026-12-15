"""What the models of a licence's 3-D view read in each body it draws.

A body's characteristics (``core.interpretation.body_characteristics``) include its physical
properties: the median and the 10th to 90th percentiles of each model's values over the body's
cells, from every model of the view that interprets at least one of them, named with its run. A
model is read as the body inventory paints it (``body_inventory.painted``, read through
``body_coincidence.PaintedModel``): each cell takes the value of the model cell it lies in, only
where the model interprets that cell (its judged depth of investigation, sensitivity floor and
depth core, a cell its fit held at a bound left out), so a value is never read where the model's
data do not reach. A joint 3-D IP model gives each chargeability fit's chargeability and, once,
its resistivity, read as the deposit evidence reads it (``deposit_sources.resistivity_layer``):
over every fit's ground and the resistivity-only lines' alike, where the model's own DC fit sees
the ground (its depth of investigation and core, on the model's own record; the DC fit's
sensitivity floor is a setting of the deposit evidence, and the view reads with the processing
standard's value, on since 15 December 2026);
a magnetic model gives its susceptibility or MVI amplitude. The models are painted one at a
time, so the view holds one painted model at once.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_characteristics import NOT_GIVEN

__all__ = ["CHARACTERISTICS_NOTE", "QUANTITIES", "read_properties", "run_models"]

#: How the view reads each body's characteristics, behind About and in ``Scene_Facts.json``.
CHARACTERISTICS_NOTE = (
    "Each body's details give its characteristics, read from its own cells as the body inventory "
    "reads its bodies: where it lies; its shape from its spans along its principal axes (tabular "
    "and pipe-like at three times the next span, a judgement; lenticular and equant after Zingg, "
    "1935); its strike, dip, dip direction, extents and true thickness only where it is tabular "
    "and not cut flat by the depth of investigation; the plunge and trend of its long axis only "
    "where it has one; what each model of the view reads in its cells; and how far it can be "
    "trusted. A deposit-hypothesis body is an interpreted geological body and a coincidence "
    "volume a geophysical anomaly body; a piece of a shell is the model drawn at the shell's "
    "level, not an anomaly body. None is a mineralized body, which only drilled and assayed "
    "intervals define. " + NOT_GIVEN
)

#: The page's name for each quantity a model is read for (``SceneInspection.QUANTITY_NAMES``).
QUANTITIES = {
    "susceptibility": "susceptibility",
    "magnetisation amplitude": "mvi_amplitude",
    "chargeability": "chargeability",
    "resistivity": "resistivity",
}


def run_models(kind: str, run: Path) -> Iterator[Any]:
    """The models of a magnetic run's inversion scopes (``kind`` ``magnetic``) or of a joint 3-D
    IP run's chargeability fits (``electrical``), as the body inventory reads them."""

    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.interpretation.target_table import block_models

    if kind == "magnetic":
        for scope, paths, metadata in block_models(run):
            yield from inventory_volumes.magnetic_models(scope, paths, metadata)
        return
    model, metadata = _joint_record(run)
    yield from inventory_volumes.ip_volume_models(model, metadata)


def _joint_record(run: Path) -> tuple[Path, dict[str, Any]]:
    """A joint 3-D IP run's model file and the model's own inversion record."""

    from mining_pipeline.core.ip.contracts import IP3D_SCOPE

    folder = run / "inversion" / IP3D_SCOPE
    record = folder / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    metadata = json.loads(record.read_text(encoding="utf-8"))
    return folder / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu", metadata


def read_properties(
    bodies: Sequence[tuple[dict[str, Any], np.ndarray]],
    magnetics_runs: Sequence[tuple[str, Path]],
    ip_volume_runs: Sequence[tuple[str, Path]],
) -> dict[str, str]:
    """Give each body its physical properties: each is given as its characteristics (the record
    the page reads them in, which gains ``properties``) and its cells' centres (easting, northing,
    elevation), and every model of the view's magnetic and joint 3-D IP runs (each given as its
    run id and its scientific folder) that interprets at least one of its cells adds what it reads
    there (``body_characteristics.property_summary``), in the order of the view's runs. Returns
    the runs and models that could not be read, with why."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.body_coincidence import PaintedModel
    from mining_pipeline.core.interpretation.deposit_sources import resistivity_layer

    unread: dict[str, str] = {}
    centres = [np.asarray(points, dtype=float).reshape(-1, 3) for _, points in bodies]
    for record, _ in bodies:
        record["properties"] = []
    held = [points for points in centres if len(points)]
    if not held:
        return unread
    low = np.min([points.min(axis=0) for points in held], axis=0)
    high = np.max([points.max(axis=0) for points in held], axis=0)
    for kind, runs in (("magnetic", magnetics_runs), ("electrical", ip_volume_runs)):
        for run_id, run in runs:
            try:
                models = list(run_models(kind, Path(run)))
                metadata = _joint_record(Path(run))[1] if kind == "electrical" else None
            except (OSError, ValueError, KeyError) as error:
                unread[run_id] = str(error)
                continue
            for model in models:
                if not _overlaps(model, low, high):
                    continue
                label = f"{run_id}: {model.key}"
                try:
                    painted = PaintedModel(label, model, inventory.painted(model))
                    _summarise(bodies, centres, painted, None, model.key, run_id)
                    del painted
                except ValueError as error:
                    unread[label] = str(error)
            # The fits of a joint model share its one resistivity, read once over all of them.
            if metadata is None or not models or not _overlaps(models[0], low, high):
                continue
            label = f"{run_id}: {models[0].scope} resistivity"
            try:
                layer = resistivity_layer(models[0], metadata)
                if layer is not None:
                    model, painting, keep = layer
                    painted = PaintedModel(label, model, painting)
                    _summarise(bodies, centres, painted, keep, model.scope, run_id)
                    del painted
            except ValueError as error:
                unread[label] = str(error)
    return unread


def _summarise(bodies, centres, painted, keep, name: str, run_id: str) -> None:
    """Give each body what ``painted`` reads in its cells (``centres``) to its properties:
    in the model cells ``keep`` marks, or the ground the model interprets where ``None``."""

    from mining_pipeline.core.interpretation.body_characteristics import property_summary

    model = painted.model
    for (record, _), points in zip(bodies, centres, strict=True):
        if not len(points):
            continue
        summary = property_summary(
            painted.values_at(points, keep=keep),
            quantity=QUANTITIES.get(model.quantity, model.quantity),
            unit=model.unit,
            model=name,
            run=run_id,
        )
        if summary is not None:
            record["properties"].append(summary)


def _overlaps(model, low: np.ndarray, high: np.ndarray) -> bool:
    """Whether a model's cells reach the box from ``low`` to ``high``, which every body read lies
    in, so a model far from every body is not painted."""

    half = np.asarray(model.widths, dtype=float) / 2.0
    centres = np.asarray(model.centres, dtype=float)
    return bool(
        np.all(centres.min(axis=0) - half.max(axis=0) <= high)
        and np.all(centres.max(axis=0) + half.max(axis=0) >= low)
    )
