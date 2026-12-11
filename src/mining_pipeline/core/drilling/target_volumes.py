"""A finished drill calculation's target and undecided volumes, as its readers take them.

The drill and trench packages, the package comparison and the hole values read a run's volumes
here: the numbers the run stored in its ``Target_Model.npz``, or for a run made before it stored
them, the volumes outlined again by the calculation's own rule
(``target_model.stored_volume_labels``), each checked by its cell count against the run's table.
"""

from __future__ import annotations

from typing import Any

import numpy as np

__all__ = ["checked_volumes", "region_ranks", "run_volumes"]


def run_volumes(
    spec: dict[str, Any], model, overrides=None
) -> tuple[np.ndarray, np.ndarray | None]:
    """A run's target and undecided volume numbers, flat (``target_model.stored_volume_labels``):
    as the run stored them in ``model`` (its ``Target_Model.npz``), else outlined again by its
    own rule with the bar and minimum cells of its specification, a sensitivity variant's
    ``targets.`` overrides laid over it."""

    from mining_pipeline.core.interpretation.target_model import stored_volume_labels

    targets = dict(spec["targets"])
    for key, value in (overrides or {}).items():
        if key.startswith("targets.") and key.count(".") == 1:
            targets[key.split(".", 1)[1]] = value
    return stored_volume_labels(
        model,
        persistence_threshold=float(targets["persistence_threshold"]),
        minimum_cells=int(targets["minimum_cells"]),
    )


def checked_volumes(number: np.ndarray, table, prefix: str, file: str) -> None:
    """Refuse volume numbers whose volume ``<prefix><r>`` holds another count of cells than the
    run's ``file`` records for it (``table``)."""

    if not len(table):
        return
    counts = np.bincount(number, minlength=int(number.max(initial=0)) + 1)
    for r in range(1, len(counts)):
        region_id = f"{prefix}{r:02d}"
        own = table.region_id == region_id
        if own.any() and int(table.loc[own, "cells"].iloc[0]) != int(counts[r]):
            raise ValueError(
                f"{region_id}: {int(counts[r])} cells read, "
                f"{int(table.loc[own, 'cells'].iloc[0])} in {file}"
            )


def region_ranks(spec: dict[str, Any], model, table, overrides=None) -> np.ndarray:
    """A run's target volumes: each cell's rank r of volume TV<r>, as the run numbers them, and
    zero outside every volume (:func:`run_volumes`), each checked by its cells against the run's
    Target_Regions.csv (``table``)."""

    rank = run_volumes(spec, model, overrides)[0].astype(np.int16)
    checked_volumes(rank, table, "TV", "Target_Regions.csv")
    return rank
