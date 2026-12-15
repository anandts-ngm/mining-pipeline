"""One reading per place: where several models fitted to the same readings interpret one place,
which of them that place is read from (:func:`one_per_place`), by the rule a deposit
specification's ``ownership`` names (``evidence_inputs.OWNERSHIP``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.evidence_inputs import (
    OWNERSHIP,
    Cells,
    Ownership,
    cell_xyz,
)

__all__ = ["one_per_place"]


def one_per_place(models: Sequence[Cells], ownership: Ownership = "provisional") -> list[Cells]:
    """``models`` with every place that several of them interpret from the same readings owned
    by one of them (:attr:`Cells.owner`).

    Eligibility comes before any rule: only a model admitted for its fit and its depth of
    investigation is given here at all (the workflow's ``_withheld`` leaves the rest out),
    and only the places it interprets, inside its depth of investigation, core and qualified
    support (``supported``), take part, so a cell outside them neither owns a place nor gives
    one up, and no rule hands ground to a model that does not interpret it.

    Two models stand for the same readings where they were fitted to a common source file
    (:attr:`Cells.readings`): a joint 3-D model and the 2.5-D section of one of its lines, or
    two magnetic models inverted from one survey over overlapping ground. Read both, the same
    readings would corroborate themselves and the place would count twice, so a place where
    an interpreted cell of one holds the centre of an interpreted cell of the other (both
    inside their depth of investigation and core) is owned by one, by this rule, in order:

    1. a 3-D model before a 2.5-D section: it inverted the readings of every line around the
       place together, where a section sees its own line's plane alone;
    2. the model whose own inversion cell there is finer (:attr:`Cells.model_cell_m`): a
       deterministic tie-break between models the first key leaves level, not a judgement that
       the finer cell resolves the place better (a cell's size is the inversion's
       discretisation; what a model resolves depends on the readings, their geometry and the
       regularisation, which no key here measures);
    3. the model whose core's centre lies nearest the place in plan: the farther from it, the
       nearer the edge of the model, where its data end and its padding begins;
    4. the model's name, so the owner never depends on the order the models were read in.

    Models fitted to different readings, independent acquisitions such as a flown and a walked
    survey or two lines, keep every place they interpret: each is evidence of its own. The rule
    acts on the finished models alone and changes no inversion.

    Sharing some readings is not holding the same information: a joint model of three lines
    and the section of one of them share that line's readings alone, and two magnetic models
    of overlapping blocks share the survey files of the overlap. The rule treats any shared
    readings as one acquisition for the places both models interpret, a recorded limitation
    (BACKLOG) rather than a measure of how much the two depend on each other.

    The rule is provisional, for the owner's comparison (the owner's target order, in BACKLOG,
    puts acquisition geometry and demonstrated local resolution before cell size). ``ownership``
    ``reversed`` takes the first three keys the other way (a section before a 3-D model, the
    coarser cell, the farther core centre), the name still last, for the sensitivity of the
    results to the rule; ``off``, the method of record, gives no place to one model and returns
    ``models`` as they are, every place read by every model that interprets it. Each place
    another model owns records which key gave it that place (:attr:`Cells.owner_rule`), and the
    other model's reading there is kept beside the one scored (``Observation.representation``).
    """

    from scipy.spatial import KDTree

    if ownership == "off":
        return list(models)
    if ownership not in OWNERSHIP:
        raise ValueError(f"ownership is one of {sorted(OWNERSHIP)}, not {ownership!r}")
    sign = -1.0 if ownership == "reversed" else 1.0
    models = list(models)
    shared = [
        [
            j
            for j, other in enumerate(models)
            if j != i and set(cells.readings) & set(other.readings)
        ]
        for i, cells in enumerate(models)
    ]
    if not any(shared):
        return models
    order = sorted(range(len(models)), key=lambda i: (models[i].source, i))
    named = np.empty(len(models))
    named[order] = np.arange(len(models))
    interpreted = [cells.supported & np.isfinite(cells.value) for cells in models]
    centres = [_core_centre(cells, held) for cells, held in zip(models, interpreted, strict=True)]
    trees: dict[int, tuple[Any, np.ndarray]] = {}

    def holder(j: int, points: np.ndarray) -> np.ndarray:
        # The interpreted cell of model j whose cube holds each point, -1 for none.
        if j not in trees:
            index = np.flatnonzero(interpreted[j])
            tree = KDTree(cell_xyz(models[j], interpreted[j])) if index.size else None
            trees[j] = (tree, index)
        tree, index = trees[j]
        found = np.full(len(points), -1, dtype=np.int64)
        if tree is None or not len(points):
            return found
        half = _edges(models[j])[index] / 2.0
        reach = _reach(float(half.max()))
        if half.min() == half.max():
            # Cells of one size: the nearest centre's cube is the one that holds the point.
            distance, nearest = tree.query(points, k=1, p=np.inf, distance_upper_bound=reach)
            hit = np.isfinite(distance)
            hit[hit] = distance[hit] <= _reach(half[nearest[hit]])
            found[hit] = index[nearest[hit]]
            return found
        # Cells of several sizes: a smaller neighbour's centre can lie nearer a point than the
        # centre of the larger cell that holds it, so every cell near enough to hold it is
        # tested, and of the cells that do (two share a face) the nearest, then the first.
        centres = tree.data
        for row, near in enumerate(tree.query_ball_point(points, reach, p=np.inf)):
            if not near:
                continue
            near = np.asarray(sorted(near))
            apart = np.abs(centres[near] - points[row]).max(axis=1)
            holds = apart <= _reach(half[near])
            if holds.any():
                found[row] = index[near[holds][np.argmin(apart[holds])]]
        return found

    def rank(j: int, points: np.ndarray, held: np.ndarray) -> tuple[np.ndarray, ...]:
        cells, count = models[j], len(points)
        apart = np.hypot(points[:, 0] - centres[j][0], points[:, 1] - centres[j][1])
        return (
            np.full(count, sign * (1.0 if cells.section else 0.0)),
            sign * np.round(_inversion_cell(cells)[held], 6),
            sign * np.round(apart, 6),
            np.full(count, named[j]),
        )

    found = []
    for i, cells in enumerate(models):
        if not shared[i]:
            found.append(cells)
            continue
        index = np.flatnonzero(interpreted[i])
        points = cell_xyz(cells, interpreted[i])
        mine = rank(i, points, index)
        best = tuple(key.copy() for key in mine)
        owner = np.full(cells.value.size, -1, dtype=np.int64)
        place = np.full(index.size, -1, dtype=np.int64)
        ahead = np.zeros((len(shared[i]), cells.value.size), dtype=bool)
        for k, j in enumerate(shared[i]):
            held = holder(j, points)
            hit = np.flatnonzero(held >= 0)
            if not hit.size:
                continue
            theirs = rank(j, points[hit], held[hit])
            ahead[k, index[hit]] = _before(theirs, tuple(key[hit] for key in mine))
            better = _before(theirs, tuple(key[hit] for key in best))
            where = hit[better]
            place[where] = k
            for key, their in zip(best, theirs, strict=True):
                key[where] = their[better]
        owner[index] = place
        rule = np.full(cells.value.size, -1, dtype=np.int64)
        rule[index] = _deciding_key(best, mine, place >= 0)
        owners = tuple(models[j].source for j in shared[i])
        found.append(
            replace(
                cells,
                owner=owner,
                owners=owners,
                owner_rule=rule,
                ownership=ownership,
                ahead=ahead,
            )
        )
    return found


def _deciding_key(
    owner: Sequence[np.ndarray], own: Sequence[np.ndarray], taken: np.ndarray
) -> np.ndarray:
    """For each place another model owns (``taken``), the first key of the rule at which its
    owner's rank (``owner``) differs from this model's own (``own``): the key that decided it.
    -1 elsewhere."""

    found = np.full(taken.shape, -1, dtype=np.int64)
    for key in reversed(range(len(own))):
        found[taken & (owner[key] != own[key])] = key
    return found


def _reach(half):
    # A lattice puts centres at exact multiples of its cell, which floating point need not
    # reproduce exactly; a centre on a cell's face is held by it.
    return half * (1.0 + 1e-9) + 1e-9


def _edges(cells: Cells) -> np.ndarray:
    if cells.cell_m is None:
        return np.zeros(cells.value.size)
    return np.broadcast_to(np.asarray(cells.cell_m, dtype=float), (cells.value.size,))


def _inversion_cell(cells: Cells) -> np.ndarray:
    if cells.model_cell_m is not None:
        return np.asarray(cells.model_cell_m, dtype=float)
    return _edges(cells)


def _core_centre(cells: Cells, interpreted: np.ndarray) -> tuple[float, float]:
    """The centre in plan of the ground a model interprets, its core inside its depth of
    investigation: the padding around a core holds cells too, which would pull the centre
    toward whichever side was padded more."""

    held = interpreted if interpreted.any() else np.ones(cells.value.size, dtype=bool)
    x, y = cells.x[held], cells.y[held]
    return float((x.min() + x.max()) / 2.0), float((y.min() + y.max()) / 2.0)


def _before(first: Sequence[np.ndarray], second: Sequence[np.ndarray]) -> np.ndarray:
    """Where the rank ``first`` comes before ``second``, compared key by key."""

    before = np.zeros(first[0].shape, dtype=bool)
    decided = np.zeros(first[0].shape, dtype=bool)
    for a, b in zip(first, second, strict=True):
        before |= ~decided & (a < b)
        decided |= a != b
    return before
