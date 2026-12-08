"""What the models of a licence's 3-D view read in each body it draws.

A body's characteristics (``core.interpretation.body_characteristics``) include its physical
properties: the median and the 10th to 90th percentiles of each model's values over the body's
cells, from every model of the view that interprets at least one of them, named with its run. A
model is read as the body inventory paints it (``body_inventory.painted``, read through
``body_coincidence.PaintedModel``): each cell takes the value of the model cell it lies in, only
where the model interprets that cell (its judged depth of investigation, sensitivity floor and
depth core, a cell its fit held at a bound left out), so a value is never read where the model's
data do not reach. A joint 3-D IP model gives each chargeability fit's chargeability and, once,
its resistivity where its resistivity's depth of investigation admits it
(``deposit_sources.resistivity_keep``); a magnetic model its susceptibility or MVI amplitude.
The models are painted one at a time, so the view holds one painted model at once.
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
    "trusted. A deposit-hypothesis body is an interpreted geological body and any other a "
    "geophysical anomaly body; none is a mineralized body, which only drilled and assayed "
    "intervals define. " + NOT_GIVEN
)

#: The page's name for each quantity a model is read for (``SceneInspection.QUANTITY_NAMES``).
QUANTITIES = {
    "susceptibility": "susceptibility",
    "magnetisation amplitude": "mvi_amplitude",
    "chargeability": "chargeability",
    "resistivity": "resistivity",
}
RESISTIVITY_FIELD = "resistivity_ohm_m"


def run_models(kind: str, run: Path) -> Iterator[tuple[Any, dict | None]]:
    """The models of a magnetic run's inversion scopes (``kind`` ``magnetic``) or of a joint 3-D
    IP run's chargeability fits (``electrical``), as the body inventory reads them, each with the
    record of its fit (``ip.contracts.chargeability_views``; ``None`` for a magnetic model)."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.target_table import block_models
    from mining_pipeline.core.ip.contracts import IP3D_SCOPE, chargeability_views

    if kind == "magnetic":
        for scope, paths, metadata in block_models(run):
            for model in inventory.magnetic_models(scope, paths, metadata):
                yield model, None
        return
    folder = run / "inversion" / IP3D_SCOPE
    record = folder / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    metadata = json.loads(record.read_text(encoding="utf-8"))
    models = inventory.ip_volume_models(
        folder / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu", metadata
    )
    yield from zip(models, chargeability_views(metadata), strict=False)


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
    from mining_pipeline.core.interpretation.body_characteristics import property_summary
    from mining_pipeline.core.interpretation.body_coincidence import PaintedModel
    from mining_pipeline.core.interpretation.deposit_sources import resistivity_keep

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
            except (OSError, ValueError, KeyError) as error:
                unread[run_id] = str(error)
                continue
            resistivity_read = False
            for model, view in models:
                if not _overlaps(model, low, high):
                    continue
                try:
                    painted = PaintedModel(
                        f"{run_id}: {model.key}", model, inventory.painted(model)
                    )
                except ValueError as error:
                    unread[f"{run_id}: {model.key}"] = str(error)
                    continue
                fields = [(model.field, model.quantity, model.unit, None, model.key)]
                # Every fit of a joint model shares its one resistivity, read once.
                if view is not None and not resistivity_read and RESISTIVITY_FIELD in model.arrays:
                    keep = resistivity_keep(model, view)
                    fields.append((RESISTIVITY_FIELD, "resistivity", "ohm m", keep, model.scope))
                    resistivity_read = True
                for field, quantity, unit, keep, name in fields:
                    for (record, _), points in zip(bodies, centres, strict=True):
                        if not len(points):
                            continue
                        summary = property_summary(
                            painted.values_at(points, field=field, keep=keep),
                            quantity=QUANTITIES.get(quantity, quantity),
                            unit=unit,
                            model=name,
                            run=run_id,
                        )
                        if summary is not None:
                            record["properties"].append(summary)
                del painted
    return unread


def _overlaps(model, low: np.ndarray, high: np.ndarray) -> bool:
    """Whether a model's cells reach the box from ``low`` to ``high``, which every body read lies
    in, so a model far from every body is not painted."""

    half = np.asarray(model.widths, dtype=float) / 2.0
    centres = np.asarray(model.centres, dtype=float)
    return bool(
        np.all(centres.min(axis=0) - half.max(axis=0) <= high)
        and np.all(centres.max(axis=0) + half.max(axis=0) >= low)
    )
