"""The chargeability fits of a joint 3-D DC/IP model, one per decay window its lines measured.

Resistivity is one physical quantity whatever receiver measured it, so every line of a joint
model joins its one DC fit. Chargeability is not: a receiver reports the decay averaged over its
own window after turn-off, and two windows give two quantities that one fit would mix. The lines
are therefore grouped by the window their receivers record (each line's ``chargeability``), and
each group's readings are fitted on their own on the model's one conductivity
(``inversion.solve_chargeability``).

Each fit speaks for its own ground: the convex hull of its lines' electrodes, widened as a
model's footprint is and kept within the resistivity's, less, where two fits' grounds overlap,
the part nearer the other fit's electrodes (``partition``). A model cell takes the chargeability
of the fit whose ground holds its column, and beyond every ground that of the fit with the
nearest electrode (``owners``), so the model's chargeability field holds each fit's values in
that fit's ground. The values of two fits are never compared: each has its own chargeable
threshold, shells, depth slices and record, and every reader takes the model fit by fit
(``contracts.chargeability_views``).

The chargeable ground is also split by the resistivity around it (``class_ratios``): the
chargeability over its own fit's threshold, in the cells below the model's resistivity split and
in those at or above it, so a shell of either at 1 is the chargeable ground of that kind,
whichever fit's ground it lies in.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

import numpy as np

from mining_pipeline.core.model_support import (
    DECISION_ELIGIBLE,
    DIAGNOSTIC_ONLY,
    ModelSupport,
)

from .contracts import CHARGEABLE_CONDUCTIVE, CHARGEABLE_RESISTIVE, chargeability_scope

__all__ = [
    "ChargeabilityGroup",
    "chargeability_groups",
    "class_ratios",
    "footprint_width",
    "merged",
    "owners",
    "partition",
    "resistivity_split",
    "run_support",
]


def footprint_width(separations: Sequence[dict[str, Any]], spacing: float) -> tuple[float, float]:
    """How far beside its lines a model's ground reaches, in metres, and the spacing between
    lines it was taken from (``nan`` where no line has a separated neighbour).

    It is half the median spacing between neighbouring lines (each line's distance to the
    nearest line apart from it, from ``separations``), so the model is trusted as far beside an
    outer line as the ground midway between two lines is from either of them. A line that
    crosses or touches another (a tie line), or passes within half an electrode ``spacing`` of
    it (two lines of one traverse, as Altan Jim's AJ-2-L1 and AJ-1-L1, 9 m apart), says nothing
    of the spacing, so those pairs are left out. The width stays between half an electrode
    spacing and two, beyond which no reading of an outer line reaches. Lines with no separated
    neighbour (one line, or one traverse split between files) reach one electrode spacing."""

    nearest: dict[str, float] = {}
    for pair in separations:
        if float(pair["nearest_m"]) >= spacing / 2.0:
            for line in pair["lines"]:
                nearest[line] = min(nearest.get(line, np.inf), float(pair["nearest_m"]))
    if not nearest:
        return float(spacing), float("nan")
    between = float(np.median(list(nearest.values())))
    return float(np.clip(between / 2.0, spacing / 2.0, 2.0 * spacing)), between


#: How the resistivity split is drawn, as the run records it.
SPLIT_BASIS = (
    "volume-weighted median resistivity of the model's core cells inside the resistivity's "
    "depth of investigation and not held at a bound"
)


class ChargeabilityGroup(NamedTuple):
    """The lines one chargeability fit takes: those whose receivers measured it over one
    decay window."""

    number: int
    scope: str
    definition: str
    lines: tuple[str, ...]


def chargeability_groups(line_facts, resistivity_only) -> tuple[ChargeabilityGroup, ...]:
    """The model's chargeability fits: the lines not inverted for resistivity only, grouped by
    the decay window their chargeability covers, the group of most lines first (ties by the
    window's words). A model of one window has one fit, under ``IP3D_SCOPE`` as before; where
    there are several, each line's record names its fit (``chargeability_group``)."""

    windows: dict[str, list[str]] = {}
    for facts in line_facts:
        line = str(facts.get("line_id"))
        if line not in resistivity_only:
            windows.setdefault(str(facts.get("chargeability") or ""), []).append(line)
    ordered = sorted(windows.items(), key=lambda item: (-len(item[1]), item[0]))
    groups = tuple(
        ChargeabilityGroup(number, chargeability_scope(number), window, tuple(lines))
        for number, (window, lines) in enumerate(ordered, 1)
    )
    if len(groups) > 1:
        number = {line: group.number for group in groups for line in group.lines}
        for facts in line_facts:
            if str(facts.get("line_id")) in number:
                facts["chargeability_group"] = number[str(facts.get("line_id"))]
    return groups


def partition(outlines: Sequence[Any], electrodes: Sequence[np.ndarray]) -> list[Any]:
    """Each fit's ground: the part of its ``outline`` where no other fit whose outline also
    holds the ground has an electrode nearer (``electrodes``, easting and northing first, one
    array per fit). Two fits' grounds meet along the line midway between their nearest
    electrodes, the grounds together cover every outline, and a third fit's electrodes, nearer
    or not, take nothing outside its own outline.

    Fits are compared two at a time, each pair over its own electrodes only. An electrode two
    fits share is the first's, the fit of most lines (``chargeability_groups``)."""

    if len(outlines) < 2:
        return list(outlines)
    from shapely import MultiPoint, voronoi_polygons
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    envelope = unary_union(list(outlines)).envelope

    def nearer(first: int, second: int) -> tuple[Any, Any]:
        points: list[tuple[float, float]] = []
        owner: list[int] = []
        seen: set[tuple[float, float]] = set()
        for index in (first, second):
            for x, y in np.round(np.asarray(electrodes[index], float)[:, :2], 3):
                if (x, y) not in seen:
                    seen.add((x, y))
                    points.append((float(x), float(y)))
                    owner.append(index)
        if len(set(owner)) < 2:
            mine = owner[0] == first
            return (envelope, Polygon()) if mine else (Polygon(), envelope)
        cells = voronoi_polygons(MultiPoint(points), extend_to=envelope, ordered=True)
        return tuple(
            unary_union([cell for cell, own in zip(cells.geoms, owner, strict=True) if own == i])
            for i in (first, second)
        )

    regions: dict[tuple[int, int], Any] = {}
    for first in range(len(outlines)):
        for second in range(first + 1, len(outlines)):
            mine, theirs = nearer(first, second)
            regions[first, second], regions[second, first] = mine, theirs
    grounds = []
    for index, outline in enumerate(outlines):
        taken = [
            other.difference(regions[index, position])
            for position, other in enumerate(outlines)
            if position != index
        ]
        grounds.append(outline.difference(unary_union(taken)))
    return grounds


def owners(x, y, grounds: Sequence[Any], electrodes: Sequence[np.ndarray]) -> np.ndarray:
    """The fit each cell takes its chargeability from, numbered from 1: the one whose ground
    holds the cell's column; on the edge two or more grounds share, the one of those with the
    electrode nearest it (the first on a tie); else the one with the electrode nearest it."""

    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(grounds) == 1:
        return np.ones(len(x), dtype=int)
    from scipy.spatial import KDTree
    from shapely import contains_xy, intersects_xy

    distances = np.array(
        [
            KDTree(np.asarray(positions, float)[:, :2]).query(np.c_[x, y])[0]
            for positions in electrodes
        ]
    )
    # The first of equally near fits, as a strict comparison fit by fit keeps it.
    owner = np.argmin(distances, axis=0) + 1
    inside = np.array([contains_xy(ground, x, y) for ground in grounds])
    edge = ~inside.any(axis=0)
    covering = np.array([intersects_xy(ground, x[edge], y[edge]) for ground in grounds])
    shared = np.flatnonzero(edge)[covering.sum(axis=0) >= 2]
    if shared.size:
        eligible = covering[:, covering.sum(axis=0) >= 2]
        owner[shared] = np.argmin(np.where(eligible, distances[:, shared], np.inf), axis=0) + 1
    for number, held in enumerate(inside, 1):
        owner[held] = number
    return owner


def merged(owner: np.ndarray, values: Sequence[np.ndarray | None]) -> np.ndarray | None:
    """One field from each fit's ``values``, each in the cells the fit owns; ``None`` where a
    fit has none."""

    if any(value is None for value in values):
        return None
    out = np.full(len(owner), np.nan)
    for number, value in enumerate(values, 1):
        own = owner == number
        out[own] = np.asarray(value, float)[own]
    return out


def resistivity_split(resistivity: np.ndarray, keep: np.ndarray, volumes: np.ndarray):
    """The resistivity dividing conductive from resistive chargeable ground: the
    volume-weighted median of the ``keep`` cells (``SPLIT_BASIS``), ``None`` without any."""

    rho = np.asarray(resistivity, float)[keep]
    weights = np.asarray(volumes, float)[keep]
    usable = np.isfinite(rho) & (rho > 0) & np.isfinite(weights) & (weights > 0)
    if not usable.any():
        return None
    order = np.argsort(rho[usable])
    cumulative = np.cumsum(weights[usable][order])
    return float(rho[usable][order][np.searchsorted(cumulative, cumulative[-1] / 2.0)])


def class_ratios(
    chargeability_mv_v: np.ndarray,
    threshold_mv_v: np.ndarray,
    resistivity_ohm_m: np.ndarray,
    split_ohm_m: float,
    keep: np.ndarray,
) -> dict[str, np.ndarray]:
    """Each cell's chargeability over its own fit's chargeable threshold, by the kind of ground
    it lies in: below the resistivity split (``CHARGEABLE_CONDUCTIVE``) or at or above it
    (``CHARGEABLE_RESISTIVE``). Every other cell, and every cell outside ``keep``, is blank, which
    a shell counts as below its level, so a shell closes where the kind of ground changes."""

    ratio = np.asarray(chargeability_mv_v, float) / np.asarray(threshold_mv_v, float)
    rho = np.asarray(resistivity_ohm_m, float)
    known = np.asarray(keep, dtype=bool) & np.isfinite(ratio) & np.isfinite(rho)
    return {
        CHARGEABLE_CONDUCTIVE: np.where(known & (rho < split_ohm_m), ratio, np.nan),
        CHARGEABLE_RESISTIVE: np.where(known & (rho >= split_ohm_m), ratio, np.nan),
    }


def run_support(supports: Sequence[ModelSupport]) -> ModelSupport:
    """The decision state of a model with several chargeability fits: eligible only when every
    fit is, each fit's state named in turn."""

    if len(supports) == 1:
        return supports[0]
    states = [support.doi_state for support in supports]
    eligible = all(support.eligible for support in supports)
    named = [
        f"chargeability fit {number}: {support.decision_basis}"
        for number, support in enumerate(supports, 1)
        if eligible or not support.eligible
    ]
    return ModelSupport(
        fit_status="; ".join(
            f"fit {number}: {support.fit_status}" for number, support in enumerate(supports, 1)
        ),
        doi_state=next((state for state in states if state != "computed"), states[0]),
        decision_use=DECISION_ELIGIBLE if eligible else DIAGNOSTIC_ONLY,
        decision_basis=" ".join(named),
    )
