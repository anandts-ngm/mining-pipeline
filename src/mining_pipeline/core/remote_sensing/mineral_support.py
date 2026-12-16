"""Where a mineral system can be seen in an area: per cell, how many of its groups are anomalous
and observed (:func:`system_support`), the most that could count once (its capacity), the shares
of the area observed, observable and testable (:func:`support_states`), each cell's state
(:func:`support_state`) and the cells a coverage is counted over (:func:`covered_cells`). The
mapping (``mineral_systems.map_mineral_systems``) writes and records them."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from mining_pipeline.core.remote_sensing.mineral_features import (
    GroupMap,
    capacity_support,
    feature_support,
)
from mining_pipeline.core.remote_sensing.mineral_inputs import Grid

if TYPE_CHECKING:
    from mining_pipeline.core.remote_sensing.mineral_systems import System

__all__ = [
    "SUPPORT_STATES_BASIS",
    "SUPPORT_STATE_CLASSES",
    "covered_cells",
    "support_state",
    "support_states",
    "system_support",
]


def system_support(system: System, maps: dict[str, GroupMap], grid: Grid):
    """Per cell, how many of the system's groups are anomalous, each feature and acquisition
    counted once (255 where none is observed), and how many are observed."""

    shape = (grid.height, grid.width)
    support = feature_support(system.groups, maps, shape)
    observable = np.zeros(shape, np.int16)
    for group in system.groups:
        observable += maps[group].observed
    raster = np.where((observable > 0) & grid.inside, support, 255).astype(np.uint8)
    return raster, observable


#: What each share of :func:`support_states` measures, which the record repeats.
SUPPORT_STATES_BASIS = (
    "Shares of the area: any_group_observed where any of the system's groups has a value (the "
    "coverage the system raster and the chance test use under the method of record); "
    "groups_observable where at least the system's minimum of groups has a value; testable where "
    "at least that many groups could count once each were the cell to hold every group's "
    "response, each group answered by any reading that could answer it there (the first that "
    "observes the cell and detects anything in the area, or one before it that detects nothing) "
    "(capacity/<system>.tif, mineral_features.capacity_support; the "
    "coverage under system_coverage testable). Only a testable cell can show the system; elsewhere "
    "its absence is untested, and even a testable cell without it is not shown to lack it, "
    "since a group anomalous only relative to the area may be present below its floor."
)


def support_states(system: System, maps: dict[str, GroupMap], grid: Grid, observable):
    """The system's capacity raster (the most groups that could count once each; 255 where
    none is observed) and the shares of the area observed, observable and testable."""

    shape = (grid.height, grid.width)
    capacity = capacity_support(system.groups, maps, shape)
    seen = (observable > 0) & grid.inside
    inside = max(int(grid.inside.sum()), 1)

    def share(cells):
        return round(float((cells & grid.inside).sum()) / inside, 4)

    states = {
        "any_group_observed": share(seen),
        "groups_observable": share(observable >= system.minimum_groups),
        "testable": share(capacity >= system.minimum_groups),
        "basis": SUPPORT_STATES_BASIS,
    }
    return np.where(seen, capacity, 255).astype(np.uint8), states


#: Each cell's support for a system (``support/<system>.tif``, :func:`support_state`): the
#: three states :data:`SUPPORT_STATES_BASIS` measures, kept apart cell by cell. Only a testable
#: cell can show the system or fail to; the others say why its absence there is untested.
SUPPORT_STATE_CLASSES = {
    1: "a group observed, fewer than the system's minimum of groups observed",
    2: "the minimum of groups observed, but fewer could count once each (not testable)",
    3: "testable: at least the minimum of groups could count once each",
    255: "none of the system's groups observed",
}


def support_state(system: System, capacity: np.ndarray, observable: np.ndarray) -> np.ndarray:
    """:data:`SUPPORT_STATE_CLASSES` of each cell, from the system's capacity raster
    (:func:`support_states`, 255 where none of its groups is observed) and how many of its
    groups observe each cell. A group counts in the capacity only where it is observed, so the
    states nest: every testable cell has its minimum of groups observed."""

    seen = capacity != 255
    state = np.where(seen, 1, 255)
    state = np.where(seen & (observable >= system.minimum_groups), 2, state)
    state = np.where(seen & (capacity >= system.minimum_groups), 3, state)
    return state.astype(np.uint8)


def covered_cells(system: System, raster: np.ndarray, capacity: np.ndarray, rule: str):
    """The cells a system's coverage is counted over: those its raster observes (any of its
    groups has a value), or, under the ``testable`` rule (audit SAT-02), only those where at
    least its minimum of groups could count once (``capacity``, :func:`support_states`). A cell
    that shows the system is always testable, so the rule moves only the denominator of a
    coverage, never a cell that reaches the minimum."""

    seen = raster != 255
    if rule == "testable":
        return seen & (capacity != 255) & (capacity >= system.minimum_groups)
    return seen
