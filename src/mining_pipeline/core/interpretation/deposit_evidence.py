"""What each target shows of every kind of evidence, as the catalogue's levels, and its ranking.

A target is a declared detail area or a 3-D body: a plan footprint and the depths it spans. Its
evidence is read from inputs already put in a common form (``deposit_sources``): the cells of the
magnetic and IP models with the ground each interprets, the judged surface samples, the system
rasters of a mineral-systems run and the rock units of the declared maps. Every measurement is
turned into a level by the cut values the catalogue or the licence declares
(``deposit_models.CompiledHypotheses.cuts``); nothing here holds a number of its own.

A kind of evidence the target does not show is left out with the reason, never scored as absent:
an IP line that does not cross an area says nothing about its chargeability. Where a measurement
narrows the level only partly, the observation names every level it allows, and the scorer sums
their likelihoods.

Each kind of evidence is read by one reader here, into the observation of the evidence contract
(:mod:`~mining_pipeline.core.interpretation.evidence_contract`) that every operation scoring an
observation reads through: the deposit hypotheses (areas and bodies) and the deposit maps (each
cell a window), the deposit check, the update after drilling, the stability of the ranking and
the value of information.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import numpy as np

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.deposit_models import LEVELS, SINGLE, CompiledHypotheses
from mining_pipeline.core.interpretation.evidence_contract import (
    SATELLITE_SET_ASIDE,
    SPLIT_BY_RESISTIVITY,
    Observation,
    Support,
)
from mining_pipeline.core.interpretation.proximity import halo, within

__all__ = [
    "AREA",
    "BODY",
    "OWNERSHIP",
    "REPRESENTATION",
    "SECTION_METHODS",
    "Cells",
    "EvidenceInputs",
    "Geology",
    "SystemRaster",
    "Target",
    "assemble",
    "barren_from_map",
    "body_levels",
    "conditioned",
    "coverage",
    "geochemistry_levels",
    "geology_levels",
    "given_selection",
    "ip_level",
    "magnetic_level",
    "MagneticBackground",
    "Ownership",
    "ReadingRule",
    "magnetic_background",
    "mapped_shares",
    "one_per_place",
    "rock_levels",
    "rock_suite_levels",
    "mineral_system_levels",
    "resistivity_level",
    "suite_levels",
]

AREA, BODY = "area", "body"


@dataclass(frozen=True)
class Target:
    """An area or a body: its plan ``footprint`` in the licence's CRS and the depths below ground
    it spans. ``area`` is the detail area it lies in (an area's own name). ``geometry`` holds a
    body's shape class, dip, plan length and depth to top, and is empty for an area.

    A body also carries its own cell centres (``points``: easting, northing, elevation), their
    size (``cell_m``) and, where its inventory gave them, each centre's depth below the model's
    ground (``depths``), and the models are read in those cells: the prism of a dipping sheet's
    footprint between its top and base holds far more ground than the sheet.

    ``selected`` names the kind of evidence a body was drawn for and the levels drawing it
    implies (``deposit_sources.SELECTED_BY``); an area was drawn for nothing.
    """

    key: str
    kind: str
    name: str
    area: str | None
    footprint: Any
    depth_from_m: float
    depth_to_m: float
    geometry: Mapping[str, Any] = field(default_factory=dict)
    points: np.ndarray | None = None
    cell_m: float = 0.0
    selected: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    depths: np.ndarray | None = None


def _unobserved(reason: str, **measure) -> Observation:
    return Observation(None, reason, measure)


#: The methods whose cells are a 2.5-D section's: each stands for an area in its line's plane,
#: not a volume.
SECTION_METHODS = frozenset({"ip_2d"})
#: What the evidence calls each method's model where it names the representation it scored.
REPRESENTATION = {
    "magnetic": "3-D magnetic model",
    "ip_3d": "joint 3-D model",
    "ip_2d": "2.5-D section",
    "resistivity_3d": "joint 3-D model's resistivity",
}

#: How a place several models of the same readings interpret is read: by every model that
#: interprets it (``off``, the method of record), or by one of them (:func:`one_per_place`),
#: given by the provisional rule or by its reverse, for the sensitivity of the results to the
#: rule (the owner's decision of 10 December 2026: the rule is provisional, for the comparison
#: only; reading each place once is a scientific-method change, off until the owner approves
#: it). The specifications of deposit hypotheses and deposit maps choose it (``ownership``,
#: ``off`` by default).
Ownership = Literal["off", "provisional", "reversed"]
#: The keys of each rule in the order they are compared, as each is recorded with the places it
#: decided (:attr:`Cells.owner_rule`).
OWNERSHIP: dict[str, tuple[str, ...]] = {
    "provisional": (
        "3-D model before 2.5-D section",
        "finer inversion cell",
        "nearer core centre",
        "model name",
    ),
    "reversed": (
        "2.5-D section before 3-D model",
        "coarser inversion cell",
        "farther core centre",
        "model name",
    ),
}


@dataclass(frozen=True)
class Cells:
    """One model's cells in a common form.

    ``value`` is the model's own quantity: susceptibility in SI for a magnetic model,
    chargeability in mV/V for an IP one, resistivity in ohm m for a joint 3-D model's resistivity
    (``method`` ``resistivity_3d``); ``supported`` marks the cells its depth of investigation and
    support admit for it. An IP model also carries its ``resistivity`` (ohm m) with the cells its
    resistivity DOI admits (``dc_supported``), its run's chargeable threshold and the resistivity
    dividing conductive from resistive chargeable cells; a joint model's resistivity carries the
    levels of the conductor and resistor shells its run drew (``None`` where it drew none).
    ``z`` is each cell centre's elevation, by which a body's own cells are found and every
    distance in three dimensions is measured.

    ``cell_m`` is each cell's edge (a lattice cell's, a section cell's; one number or one per
    cell): a cell's physical support is its volume, or for a 2.5-D section its area in the
    line's plane (:meth:`support`), so a model's share of anything is a share of ground and not
    of cells. ``model_cell_m`` is the edge of the inversion's own cell each was read from, the
    inversion's discretisation there, which says nothing of what the model resolves.
    ``readings`` names the readings the model was fitted to (each
    source file by its hash), by which two models are known to stand for the same readings.
    Where they do, ``owner`` says which of this model's places another of them owns
    (:func:`one_per_place`): -1 where this model owns the place, else the index in ``owners`` of
    the model that does; ``None`` where no other model stands for its readings. ``owner_rule``
    says, for each place another model owns, which key of the rule in force (``ownership``,
    :data:`OWNERSHIP`) gave it that place, -1 elsewhere.
    """

    source: str
    method: str
    x: np.ndarray
    y: np.ndarray
    depth: np.ndarray
    value: np.ndarray
    supported: np.ndarray
    resistivity: np.ndarray | None = None
    dc_supported: np.ndarray | None = None
    chargeable_mv_v: float | None = None
    resistivity_split_ohm_m: float | None = None
    conductor_ms_m: float | None = None
    resistor_ohm_m: float | None = None
    z: np.ndarray | None = None
    cell_m: Any = None
    model_cell_m: np.ndarray | None = None
    readings: tuple[str, ...] = ()
    owner: np.ndarray | None = None
    owners: tuple[str, ...] = ()
    owner_rule: np.ndarray | None = None
    ownership: Ownership = "provisional"

    @property
    def section(self) -> bool:
        return self.method in SECTION_METHODS

    def support(self) -> np.ndarray:
        """Each cell's physical support: its volume in m³, or a section cell's area in m²
        (equal where no cell size is given)."""

        count = self.value.size
        if self.cell_m is None:
            return np.ones(count)
        edge = np.broadcast_to(np.asarray(self.cell_m, dtype=float), (count,))
        return edge ** (2 if self.section else 3)

    def owned(self, judging: Collection[str] | None = None) -> np.ndarray:
        """The cells this model scores: those whose place it owns, and, where ``judging`` names
        the models that judge the present target, those whose owner does not judge it (a model
        of which the target holds most, say), so that ground is read by the next representation
        of the same readings rather than by none."""

        count = self.value.size
        if self.owner is None:
            return np.ones(count, dtype=bool)
        mine = self.owner < 0
        if judging is None:
            return mine
        silent = np.array([name not in judging for name in self.owners], dtype=bool)
        index = np.where(mine, 0, self.owner)
        return mine | (silent[index] if silent.size else mine)

    def owned_by(self, mask: np.ndarray) -> list[dict[str, Any]]:
        """Which models own the places of the cells ``mask`` marks, each with the key of the
        rule that gave them those places (:attr:`owner_rule`) and how many cells: one entry per
        model and key, in the order of their names. Empty where no other model stands for this
        model's readings."""

        if self.owner is None:
            return []
        taken = np.asarray(mask, dtype=bool) & (self.owner >= 0)
        rule = self.owner_rule if self.owner_rule is not None else np.full(self.owner.size, -1)
        keys = OWNERSHIP[self.ownership]
        found = Counter(zip(self.owner[taken].tolist(), rule[taken].tolist(), strict=True))
        return [
            {"model": self.owners[k], "rule": keys[r] if r >= 0 else None, "cells": count}
            for (k, r), count in sorted(
                found.items(), key=lambda item: (self.owners[item[0][0]], item[0][1])
            )
        ]


@dataclass(frozen=True)
class SystemRaster:
    """A mineral-systems run's raster of one system: the groups anomalous in each cell (255 where
    none is observed), its grid, the run's minimum number of groups for the system and the share
    of the run's observed cells that reach it."""

    system: str
    counts: np.ndarray
    transform: Any
    minimum_groups: int
    run_share: float
    source: str


#: A system raster's value where no group is observed.
NOT_OBSERVED = 255


@dataclass(frozen=True)
class Geology:
    """The rock units of the declared maps: ``units`` holds each polygon's ``map``, ``area`` (the
    detail area its map belongs to, ``None`` for a licence map), ``host`` (a catalogue host class,
    ``None`` for cover) and ``intrusive``.

    ``governing`` is the map the evidence reads: every detail area's maps where they cover, and
    the licence maps on the ground no area map covers (each licence polygon cut to that ground).
    The more detailed map decides wherever it is drawn, and both the host classes and the
    intrusions come from it, so the two kinds of geological evidence never read two maps that
    disagree: a target an area map draws as carbonate is not also inside the licence map's
    granite. ``intrusive`` is the union of the governing map's intrusive polygons."""

    units: Any
    governing: Any
    intrusive: Any
    coverage: Any
    #: What every target reads alike (the host units, the intrusions' buffers), built once: a
    #: licence-wide map scores thousands of windows against the same maps.
    _kept: dict = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def of(cls, units) -> Geology:
        import pandas as pd
        from shapely import difference, union_all

        detailed = units[units["area"].notna()]
        licence = units[units["area"].isna()]
        governing = units
        if len(detailed) and len(licence):
            drawn = union_all(detailed.geometry.to_numpy())
            # Only the licence polygons that reach an area map need cutting.
            reach = np.zeros(len(licence), dtype=bool)
            reach[licence.sindex.query(drawn, predicate="intersects")] = True
            geometry = licence.geometry.to_numpy().copy()
            geometry[reach] = difference(geometry[reach], drawn)
            cut = licence.set_geometry(list(geometry), crs=licence.crs)
            cut = cut[~cut.geometry.is_empty & (cut.geometry.area > 0)]
            governing = pd.concat([detailed, cut]).reset_index(drop=True)
        intrusive = governing[governing["intrusive"].astype(bool)]
        return cls(
            units=units,
            governing=governing,
            intrusive=union_all(intrusive.geometry.to_numpy()) if len(intrusive) else None,
            coverage=union_all(units.geometry.to_numpy()),
        )

    def host_units(self):
        """The governing map's classed rock (cover left out), which every target reads its host
        from."""

        if "host" not in self._kept:
            governing = self.governing
            self._kept["host"] = governing[governing["host"].notna()]
        return self._kept["host"]

    def intrusions_within(self, distance: float):
        """The ground within ``distance`` of a mapped intrusion."""

        key = ("buffer", float(distance))
        if key not in self._kept:
            self._kept[key] = self.intrusive.buffer(distance)
        return self._kept[key]


@dataclass(frozen=True)
class ReadingRule:
    """How the geophysical readers count model cells, where the method of record and a change
    of the external review of 10 December 2026 differ. Each change is a scientific-method change,
    off until the owner approves it, and is set by the deposit specifications' setting of the
    same name.

    ``ground_weighting`` (fix 6): within a model every cell counts by its physical support (a
    volume, a 2.5-D section cell's area; :meth:`Cells.support`), models are pooled by the share
    of a target's plan each sees, and a magnetic run's levels are percentiles of its ground by
    volume (``section_products.weighted_percentile``); off, every cell counts once, the models'
    cells are pooled as one population, and a run's levels are percentiles of its cells
    (``numpy.percentile``, linear between ranks).

    ``ip_partial_coverage``: the IP counts as the share of a target's plan its fits see, however
    small; off, it is not observed where they see less than the catalogue's
    ``minimum_coverage`` of it.

    ``resistivity_sensitivity_floor`` says whether the resistivity layers were cut to their DC
    fit's sensitivity floor (``deposit_sources.resistivity_keep``), which the workflow does
    before the readers see them; the resistivity reader only names it when it says why it read
    nothing."""

    ground_weighting: bool = False
    ip_partial_coverage: bool = False
    resistivity_sensitivity_floor: bool = False

    def weights(self, cells: Cells, keep: np.ndarray) -> np.ndarray:
        """Each cell's weight in its model's shares: its physical support, or 1, and 0 outside
        ``keep``."""

        return np.where(keep, cells.support() if self.ground_weighting else 1.0, 0.0)


@dataclass
class EvidenceInputs:
    """Every input the evidence is read from; ``missing`` says why an absent one is absent.

    ``ip`` holds the chargeability fits and the 2.5-D sections, ``resistivity`` each joint 3-D
    model's resistivity, read once per model as a layer of its own whatever its chargeability
    fits (``deposit_sources.resistivity_cells``). ``rule`` says how the geophysical readers
    count cells (:class:`ReadingRule`)."""

    magnetic: Sequence[Cells] = ()
    ip: Sequence[Cells] = ()
    resistivity: Sequence[Cells] = ()
    samples: Any = None
    rocks: Any = None
    systems: Mapping[str, SystemRaster] = field(default_factory=dict)
    geology: Geology | None = None
    missing: Mapping[str, str] = field(default_factory=dict)
    #: Why an element of the soils (``geochemistry``) or the rock chips (``rock_geochemistry``)
    #: can be judged in none of its populations, licence-wide (no fence and no usable
    #: percentile, every result below a detection limit above the fence, held out by the pXRF
    #: gate), which each suite's observation records for its elements judged nowhere in it.
    unjudged: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: Each magnetic run's background, computed once and kept between targets.
    cache: dict = field(default_factory=dict)
    rule: ReadingRule = ReadingRule()


# --------------------------------------------------------------------------- shared geometry


def _inside(footprint, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    import shapely

    found = np.zeros(len(x), dtype=bool)
    if not len(x) or footprint is None or footprint.is_empty:
        return found
    west, south, east, north = footprint.bounds
    box = (x >= west) & (x <= east) & (y >= south) & (y <= north)
    found[box] = shapely.contains_xy(footprint, x[box], y[box])
    return found


def _within(footprint, x: np.ndarray, y: np.ndarray, distance: float) -> np.ndarray:
    import shapely

    found = np.zeros(len(x), dtype=bool)
    if not len(x):
        return found
    west, south, east, north = footprint.bounds
    box = (x >= west - distance) & (x <= east + distance)
    box &= (y >= south - distance) & (y <= north + distance)
    found[box] = shapely.dwithin(shapely.points(x[box], y[box]), footprint, distance)
    return found


def _under(cells: Cells, target: Target, mask: np.ndarray) -> np.ndarray:
    points, z = target.points, cells.z
    selected = mask.copy()
    if points is None or z is None:
        selected &= (cells.depth >= target.depth_from_m) & (cells.depth <= target.depth_to_m)
    selected[selected] = _inside(target.footprint, cells.x[selected], cells.y[selected])
    if points is None or z is None or not selected.any():
        return selected
    from scipy.spatial import KDTree

    # A body's own ground: the model cells whose centres lie inside one of its cells.
    centres = np.column_stack((cells.x[selected], cells.y[selected], z[selected]))
    distance, _ = KDTree(np.asarray(points, float)).query(
        centres, k=1, p=np.inf, distance_upper_bound=target.cell_m / 2.0 + 1e-6
    )
    selected[selected] = np.isfinite(distance)
    return selected


def _near(cells: Cells, target: Target, mask: np.ndarray, distance: float) -> np.ndarray:
    """The cells of ``mask`` within ``distance`` of the target. A body's distance is measured in
    three dimensions from its own cells, each centre standing for its whole cell, so half a cell
    farther; an area's within ``distance`` of its footprint in plan and of its depths below
    ground, since an area is itself a slab that follows the ground."""

    if target.points is not None and cells.z is not None:
        reach = distance + target.cell_m / 2.0
        selected = mask.copy()
        selected[selected] = _within(target.footprint, cells.x[selected], cells.y[selected], reach)
        selected[selected] = within(_xyz(cells, selected), np.asarray(target.points, float), reach)
        return selected
    in_depth = (cells.depth >= target.depth_from_m - distance) & (
        cells.depth <= target.depth_to_m + distance
    )
    selected = mask & in_depth
    selected[selected] = _within(target.footprint, cells.x[selected], cells.y[selected], distance)
    return selected


def _xyz(cells: Cells, mask: np.ndarray | None = None) -> np.ndarray:
    """Easting, northing and elevation of the cells of ``mask`` (all where ``None``). Distances
    in three dimensions are measured in elevation, never in depth below ground: under sloping
    ground two cells at one depth can lie far apart, and two at different depths side by side."""

    if cells.z is None:
        raise ValueError(
            f"{cells.source}: its cells carry no elevation, so no distance in three dimensions "
            "can be measured between them"
        )
    if mask is None:
        return np.column_stack((cells.x, cells.y, cells.z))
    return np.column_stack((cells.x[mask], cells.y[mask], cells.z[mask]))


def coverage(footprint, xy: np.ndarray, within: float) -> float:
    """The share of ``footprint``'s plan within ``within`` of a cell of ``xy`` (plan positions
    of the cells a reader judged under it): the share of the target the source sees.

    The footprint is sampled on a square lattice of half ``within``, so that every point of it
    lies within a third of ``within`` of a sample; a footprint too thin to hold a lattice point
    is sampled at its representative point."""

    import shapely
    from scipy.spatial import KDTree

    if not len(xy) or footprint is None or footprint.is_empty:
        return 0.0
    step = within / 2.0
    west, south, east, north = footprint.bounds
    xx, yy = np.meshgrid(
        np.arange(west + step / 2.0, east, step), np.arange(south + step / 2.0, north, step)
    )
    inside = shapely.contains_xy(footprint, xx, yy)
    points = np.column_stack((xx[inside], yy[inside]))
    if not len(points):
        points = np.array([footprint.representative_point().coords[0]])
    distance, _ = KDTree(np.asarray(xy, dtype=float)).query(
        points, k=1, distance_upper_bound=within
    )
    return float(np.isfinite(distance).mean())


def _covered(
    target: Target, xy: Sequence[np.ndarray], cuts: Mapping[str, float], cells: int, what: str
) -> Support | None:
    """The support of a level read from ``cells`` model cells at the plan positions ``xy``: the
    share of the target's plan they see, which the observation counts as (a power prior whose
    weight is that share; Ibrahim and Chen 2000), however small. ``None`` where they see none
    of it."""

    seen = np.concatenate(xy) if xy else np.empty((0, 2))
    share = coverage(target.footprint, seen, cuts["coverage_within_m"])
    if share <= 0:
        return None
    return Support(
        count=float(cells),
        unit="cells",
        weight=share,
        covered_share=share,
        basis=(
            f"the {what} see {100 * share:.0f} % of its plan within "
            f"{cuts['coverage_within_m']:g} m of a cell they interpret, and it counts as that "
            "share of one observation"
        ),
    )


# --------------------------------------------------------------------------- one representation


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
            tree = KDTree(_xyz(models[j], interpreted[j])) if index.size else None
            trees[j] = (tree, index)
        tree, index = trees[j]
        found = np.full(len(points), -1, dtype=np.int64)
        if tree is None or not len(points):
            return found
        half = _edges(models[j])[index] / 2.0
        distance, nearest = tree.query(
            points, k=1, p=np.inf, distance_upper_bound=_reach(float(half.max()))
        )
        hit = np.isfinite(distance)
        hit[hit] = distance[hit] <= _reach(half[nearest[hit]])
        found[hit] = index[nearest[hit]]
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
        points = _xyz(cells, interpreted[i])
        mine = rank(i, points, index)
        best = tuple(key.copy() for key in mine)
        owner = np.full(cells.value.size, -1, dtype=np.int64)
        place = np.full(index.size, -1, dtype=np.int64)
        for k, j in enumerate(shared[i]):
            held = holder(j, points)
            hit = np.flatnonzero(held >= 0)
            if not hit.size:
                continue
            theirs = rank(j, points[hit], held[hit])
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
            replace(cells, owner=owner, owners=owners, owner_rule=rule, ownership=ownership)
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


@dataclass(frozen=True)
class _Part:
    """One model's cells under a target as a reading pools them: ``mask`` the cells, ``weight``
    each cell's weight in its model's shares (:meth:`ReadingRule.weights`: its physical support,
    or 1, and zero outside the model's interpretable ground) and ``plan`` the share of the
    target's plan they see within ``coverage_within_m``. ``flags`` marks, for each kind of
    ground the reading counts, which of the model's cells are of it, ``expected`` the model's
    own share of that ground outside the target, and ``record`` the model's facts.

    By ground (``by_ground``, :attr:`ReadingRule.ground_weighting`), within a model each cell
    counts by its support, so refining a mesh changes no share, and models are pooled by
    ``plan``, the ground of the target each sees, so a model counts by what it sees of the
    target and not by how many cells it has there. Otherwise, the method of record, every cell
    counts once and the models' cells are pooled as one population."""

    cells: Cells
    mask: np.ndarray
    weight: np.ndarray
    plan: float
    flags: Mapping[str, np.ndarray]
    expected: Mapping[str, float]
    record: Mapping[str, Any]
    by_ground: bool = False

    @property
    def count(self) -> int:
        return int(self.mask.sum())

    @property
    def support(self) -> float:
        return float(self.weight[self.mask].sum())

    def amount(self, name: str) -> float:
        """The weight of the part's cells of the ground ``name``."""

        return float((self.weight[self.mask] * self.flags[name][self.mask]).sum())

    def share(self, name: str) -> float:
        weight = self.weight[self.mask]
        return float((weight * self.flags[name][self.mask]).sum() / weight.sum())

    def xy(self) -> np.ndarray:
        return np.column_stack((self.cells.x[self.mask], self.cells.y[self.mask]))

    def entry(self) -> dict[str, Any]:
        cells = self.cells
        sized = self.by_ground and cells.cell_m is not None
        unit = "m2" if sized and cells.section else "m3" if sized else "cells"
        return {
            "model": cells.source,
            "kind": REPRESENTATION.get(cells.method, cells.method),
            "cells": self.count,
            "support": self.support,
            "support_unit": unit,
            "plan_share": self.plan,
        }


def _part(
    target: Target,
    cells: Cells,
    mask: np.ndarray,
    weight: np.ndarray,
    flags: Mapping[str, np.ndarray],
    expected: Mapping[str, float],
    record: Mapping[str, Any],
    cuts: Mapping[str, float],
    rule: ReadingRule,
) -> _Part:
    xy = np.column_stack((cells.x[mask], cells.y[mask]))
    plan = coverage(target.footprint, xy, cuts["coverage_within_m"])
    return _Part(cells, mask, weight, plan, flags, expected, record, rule.ground_weighting)


def _pool(parts: Sequence[_Part], value: Callable[[_Part], float]) -> float:
    """``value`` of each part, pooled over the parts by the share of the target's plan each
    sees."""

    total = sum(part.plan for part in parts)
    return sum(part.plan * value(part) for part in parts) / total if total > 0 else 0.0


def _share(parts: Sequence[_Part], name: str, by_ground: bool) -> float:
    """The share of the parts' ground of the kind ``name``: by ground, each part's own share
    pooled by the share of the target's plan it sees (:func:`_pool`); otherwise the share of
    the parts' cells, pooled as one population."""

    if by_ground:
        return _pool(parts, lambda part: part.share(name))
    total = sum(part.support for part in parts)
    return sum(part.amount(name) for part in parts) / total if total > 0 else 0.0


def _expected(parts: Sequence[_Part], name: str, by_ground: bool) -> float:
    """The parts' own models' shares of the ground ``name`` outside the target, pooled as
    :func:`_share` pools the target's: by the plan each sees, or by its cells."""

    if by_ground:
        return _pool(parts, lambda part: part.expected[name])
    total = sum(part.count for part in parts)
    return sum(part.count * part.expected[name] for part in parts) / total if total else 0.0


def _ground(rule: ReadingRule) -> str:
    # A share of ground where cells count by their size, else a share of the cells themselves.
    return "the ground of " if rule.ground_weighting else ""


def _its(rule: ReadingRule) -> str:
    return "its ground lies" if rule.ground_weighting else "its cells lie"


def _cell_weights(parts: Sequence[_Part], pick: Callable[[_Part], np.ndarray]) -> np.ndarray:
    """Each cell's weight in the pooled reading, for the cells ``pick`` takes from each part:
    its part's plan share spread over the part's cells by their support, as :func:`_pool`
    weighs them."""

    found = []
    for part in parts:
        own = part.weight[part.mask].sum()
        found.append(part.plan * part.weight[pick(part)] / own if own > 0 else np.zeros(0))
    return np.concatenate(found) if found else np.empty(0)


def _readings(
    reads: Sequence[tuple[Cells, np.ndarray]], build: Callable[[Cells, np.ndarray], _Part]
) -> tuple[list[_Part], list[_Part]]:
    """The scored and the unscored parts of the models that judge a target (``reads``, each
    model with its interpreted cells under the target): a model scores the places it owns, and
    those whose owner does not judge the target (:meth:`Cells.owned`); the rest are another
    representation's, recorded and not scored. ``build(cells, mask)`` makes a part.

    Where every cell under the target lies in places another representation owns, and that
    representation's own cells there fall just outside the target, the cells are scored as they
    are rather than leaving the ground unread."""

    judging = {cells.source for cells, _ in reads}
    scored: list[_Part] = []
    unscored: list[_Part] = []
    for cells, under in reads:
        owned = cells.owned(judging)
        if (under & owned).any():
            scored.append(build(cells, under & owned))
        if (under & ~owned).any():
            unscored.append(build(cells, under & ~owned))
    if not scored:
        return unscored, []
    return scored, unscored


def _read_from(parts: Sequence[_Part]) -> tuple[str, ...]:
    """The readings the scored models were fitted to, each once (``Observation.readings``)."""

    return tuple(sorted({reading for part in parts for reading in part.cells.readings}))


def _representation(
    scored: Sequence[_Part], unscored: Sequence[_Part], level: Callable[[Sequence[_Part]], str]
) -> dict[str, Any]:
    """Which representation was scored under the target, each model with its weight in the
    pooled reading, and which was not: the models whose cells there another representation of
    the same readings owns, what those cells alone would read (``level``) and whether that
    differs from what was scored. A record only: nothing here is scored."""

    def pooled(part: _Part) -> float:
        return part.plan if part.by_ground else float(part.count)

    total = sum(pooled(part) for part in scored)
    found: dict[str, Any] = {
        "scored": [
            {**part.entry(), "weight": pooled(part) / total if total else 0.0} for part in scored
        ],
        "scored_level": level(scored),
        "unscored": [
            {**part.entry(), "owned_by": part.cells.owned_by(part.mask)} for part in unscored
        ],
        "unscored_level": None,
        "disagrees": None,
    }
    if unscored and sum(part.plan for part in unscored) > 0:
        found["unscored_level"] = level(unscored)
        found["disagrees"] = found["unscored_level"] != found["scored_level"]
    return found


# --------------------------------------------------------------------------- geophysics


def magnetic_level(
    target: Target,
    models: Sequence[Cells],
    cuts: Mapping[str, float],
    cache: dict | None = None,
    *,
    rule: ReadingRule = ReadingRule(),
):
    """``direct``, ``halo``, ``adjacent`` or ``absent`` from the magnetic models' interpreted
    cells under the target (``deposit_models`` evidence ``magnetic`` states the rule).

    Each cell is high or low against its own run's percentiles, and the target's shares of high
    ground and of halo ground are judged against the shares its runs hold in their interpretable
    core outside the target (:func:`magnetic_background`): a percentile leaves a fixed share of
    every run above it, so only a share above that of the run's other ground says the target
    stands out. Halo ground is low ground beside the run's ground at or above its
    ``halo_high_percentile``-th percentile, a cut of its own so that the high a low is measured
    beside can be compared without moving the direct level. A run of which the target holds
    more than half cannot judge it
    (:func:`_holds_most`) and is left out; where no run can, the level is not observed. The
    levels, the runs' shares and the ratios are recorded with the observation. A cell its fit
    held at a bound lies outside the inventory's interpretable mask (``body_inventory._keep``),
    so it is unknown here: neither high nor low (halo) ground, and out of the run's percentiles.

    With ``rule.ground_weighting`` every share is a share of ground: within a run each cell
    counts by its volume, and the runs are pooled by the share of the target's plan each sees;
    without it, the method of record, every cell counts once (:class:`ReadingRule`). A place two
    runs of one survey both interpret is read from the run that owns it, where a rule gives it
    one (:func:`one_per_place`), the other's reading recorded beside it
    (``Observation.representation``). Halo ground is a run's own low ground near its own high
    ground, in three dimensions (``proximity.halo``). ``cache`` keeps each run's levels and its
    high and halo cells between targets, since none of them depends on the target.
    """

    direct_q, low_q = cuts["direct_from_percentile"], cuts["halo_below_percentile"]
    cache = {} if cache is None else cache
    reads: list[tuple[Cells, np.ndarray]] = []
    backgrounds: dict[str, tuple[MagneticBackground, np.ndarray, float]] = {}
    apart: list[dict[str, Any]] = []
    for cells in models:
        keep = cells.supported & np.isfinite(cells.value)
        if not keep.any():
            continue
        key = (
            id(cells),
            cells.source,
            rule.ground_weighting,
            *(cuts[name] for name in _MAGNETIC_BACKGROUND),
        )
        if key not in cache:
            cache[key] = magnetic_background(cells, cuts, rule)
        background = cache[key]
        under = _under(cells, target, keep)
        held = background.held(under)
        if _holds_most(held):
            apart.append({"model": cells.source, "cells": int(under.sum()), "share_of_run": held})
            continue
        reads.append((cells, under))
        backgrounds[cells.source] = (background, under, held)

    def build(cells: Cells, mask: np.ndarray) -> _Part:
        background, under, held = backgrounds[cells.source]
        run_direct, run_halo = background.outside(under)
        record = {
            "model": cells.source,
            "direct_from": background.direct_from,
            "halo_high_from": background.halo_high,
            "halo_below": background.halo_below,
            "run_direct_share": run_direct,
            "run_halo_share": run_halo,
            "share_of_run": held,
        }
        flags = {"direct": background.high, "halo": background.halo}
        expected = {"direct": run_direct, "halo": run_halo}
        return _part(target, cells, mask, background.weight, flags, expected, record, cuts, rule)

    scored, unscored = _readings(reads, build)
    judging = {cells.source for cells, _ in reads}
    near_high = 0
    for cells, _ in reads:
        high = backgrounds[cells.source][0].high & cells.owned(judging)
        near_high += int(_near(cells, target, high, cuts["adjacent_within_m"]).sum())
    if not scored:
        if apart:
            return _none_judges("magnetic model", apart, "share_of_run", "models_not_judging", rule)
        return _unobserved("no magnetic model interprets the ground under it")
    count = sum(part.count for part in scored)
    support = _covered(target, [part.xy() for part in scored], cuts, count, "magnetic models")
    if support is None:
        return _unobserved("the magnetic cells under it see none of its plan")

    def stands_out(parts: Sequence[_Part], name: str) -> tuple[float, float, float]:
        share = _share(parts, name, rule.ground_weighting)
        expected = _expected(parts, name, rule.ground_weighting)
        return share, expected, _ratio(share, expected)

    def concentrated(parts: Sequence[_Part]) -> str:
        if stands_out(parts, "direct")[2] >= cuts["direct_from_ratio"]:
            return "direct"
        if stands_out(parts, "halo")[2] >= cuts["halo_from_ratio"]:
            return "halo"
        return "neither high ground nor low ground beside it concentrated"

    direct_share, expected_direct, direct_ratio = stands_out(scored, "direct")
    measure: dict[str, Any] = {
        "cells": count,
        "direct_from_percentile": direct_q,
        "halo_high_percentile": cuts["halo_high_percentile"],
        "halo_below_percentile": low_q,
        "models": [
            {**part.record, "cells": part.count, "plan_share": part.plan} for part in scored
        ],
        "models_not_judging": apart,
        "direct_share": direct_share,
        "run_direct_share": expected_direct,
        "direct_ratio": direct_ratio,
    }
    sources = tuple(part.cells.source for part in scored)
    representation = _representation(scored, unscored, concentrated)

    def judged(level: str, reason: str) -> Observation:
        return Observation(
            (level,), reason, measure, support=support, source=sources,
            representation=representation, readings=_read_from(scored),
        )  # fmt: skip

    if direct_ratio >= cuts["direct_from_ratio"]:
        return judged(
            "direct",
            f"{100 * direct_share:.0f} % of {_ground(rule)}{count} interpreted cells at or above "
            f"their run's P{direct_q:g}, {direct_ratio:.1f} times the "
            f"{100 * expected_direct:.0f} % of the same runs' ground outside it",
        )
    halo_share, expected_halo, halo_ratio = stands_out(scored, "halo")
    measure.update(halo_share=halo_share, run_halo_share=expected_halo, halo_ratio=halo_ratio)
    if halo_ratio >= cuts["halo_from_ratio"]:
        return judged(
            "halo",
            f"{100 * halo_share:.0f} % of {_its(rule)} below its run's P{low_q:g} within "
            f"{cuts['halo_within_m']:g} m of the same run's ground at or above its "
            f"P{cuts['halo_high_percentile']:g}, {halo_ratio:.1f} times the "
            f"{100 * expected_halo:.0f} % of the same runs' ground outside it",
        )
    measure["cells_reaching_direct_nearby"] = near_high
    if near_high:
        return judged(
            "adjacent",
            f"{near_high} cells at or above their run's P{direct_q:g} lie within "
            f"{cuts['adjacent_within_m']:g} m; neither high ground nor low ground beside it is "
            f"concentrated under it (ratios {direct_ratio:.1f} and {halo_ratio:.1f})",
        )
    return judged(
        "absent",
        f"the models interpret {count} cells under it and no high ground lies under it or nearby",
    )


#: The cut values a run's magnetic background depends on, which key its cache.
_MAGNETIC_BACKGROUND = (
    "direct_from_percentile",
    "halo_high_percentile",
    "halo_below_percentile",
    "halo_within_m",
)


def _ratio(share: float, expected: float) -> float:
    # A run with no such ground has nothing to compare against; any in the target then stands
    # out without bound.
    if expected > 0:
        return share / expected
    return math.inf if share > 0 else 0.0


def _holds_most(share: float) -> bool:
    """Whether a target holds more than half (``share``) of the ground a model interprets.

    Such a model cannot say whether the target stands out. A target is judged by how many times
    the model's ordinary share of high or chargeable ground it holds, and that ordinary share
    is read in the model's ground outside the target; with most of the model inside the target,
    too little is left outside to stand for ordinary ground. Reading the ordinary share over
    the whole model instead would be no remedy: a target holding the share f of a model can
    hold at most 1/f times the model's own share of anything, so above one half it could never
    reach twice it, whatever lay in it. The share is one of ground, each cell counted by its
    volume (a section's by its area), where the reading weighs cells by their size
    (:class:`ReadingRule`), else of cells."""

    return share > 0.5


def _none_judges(
    what: str, apart: Sequence[Mapping[str, Any]], share: str, key: str, rule: ReadingRule
):
    """The level is not observed: the target holds most of every model that reaches it
    (``apart``, each with the share of it the target holds under ``share``, of its ground or
    of its cells as ``rule`` counts them)."""

    # Shares are written as fractions: the deposit-hypotheses summary prints these reasons and
    # keeps every percentage out, so that none is read as a probability of a deposit.
    held = ", ".join(f"{item[share]:.2f} of {item['model']}" for item in apart)
    return _unobserved(
        f"it holds more than half of the interpreted "
        f"{'ground' if rule.ground_weighting else 'cells'} of every {what} that reaches it "
        f"({held}), which leaves too little of their ground outside it to judge it against",
        **{key: list(apart)},
    )


@dataclass(frozen=True)
class MagneticBackground:
    """One magnetic run's levels in its own quantity's unit, and which of its interpretable
    core cells (``cells`` of them) are high (``high``) and which are halo ground (``halo``: low
    and within the halo distance of a cell at or above ``halo_high``). ``weight`` is each cell's
    weight (:meth:`ReadingRule.weights`: its volume, or 1), zero outside the interpretable core,
    by which every share of the run is taken."""

    direct_from: float
    halo_high: float
    halo_below: float
    high: np.ndarray
    halo: np.ndarray
    cells: int
    weight: np.ndarray

    def held(self, under: np.ndarray) -> float:
        """The share of the run's interpretable ground that ``under`` (a target's cells) holds."""

        return float(self.weight[under].sum() / self.weight.sum())

    def outside(self, under: np.ndarray) -> tuple[float, float]:
        """The shares of the run's interpretable core outside ``under`` (a target's own cells)
        that are high and that are halo ground: the run's ordinary ground, against which the
        target's own shares are judged."""

        weight = self.weight
        rest = weight.sum() - weight[under].sum()
        high = (weight * self.high).sum() - (weight * self.high)[under].sum()
        halo = (weight * self.halo).sum() - (weight * self.halo)[under].sum()
        return float(high / rest), float(halo / rest)


def magnetic_background(
    cells: Cells, cuts: Mapping[str, float], rule: ReadingRule = ReadingRule()
) -> MagneticBackground:
    """The high and low levels of one magnetic run, the declared percentiles of its
    interpretable core, and which of those cells are high and which are halo ground
    (``proximity.halo``: low and within ``halo_within_m`` of a cell at or above the
    ``halo_high_percentile``-th percentile, in three dimensions). A cell is high, for the direct
    level or the halo, at or above its level and above the low one, so a run without contrast,
    whose percentiles coincide, has no high ground. With the two high percentiles equal, as the
    catalogue declares them, the halo is measured beside the direct level's high ground.

    With ``rule.ground_weighting`` the percentiles are taken by volume
    (``section_products.weighted_percentile``, each a cell's own value, so refining the mesh
    moves none); without it, the method of record, over the cells (``numpy.percentile``)."""

    from mining_pipeline.core.ip.section_products import weighted_percentile

    keep = cells.supported & np.isfinite(cells.value)
    weight = rule.weights(cells, keep)
    values, sizes = cells.value[keep], weight[keep]

    def level(q: float) -> float:
        if rule.ground_weighting:
            return weighted_percentile(values, sizes, q)
        return float(np.percentile(values, q))

    direct_from = level(cuts["direct_from_percentile"])
    halo_high = level(cuts["halo_high_percentile"])
    halo_below = level(cuts["halo_below_percentile"])
    high = keep & (cells.value >= direct_from) & (cells.value > halo_below)
    beside = keep & (cells.value >= halo_high) & (cells.value > halo_below)
    low = keep & (cells.value < halo_below)
    found = halo(_xyz(cells), beside, low, cuts["halo_within_m"])
    return MagneticBackground(
        direct_from, halo_high, halo_below, high, found, int(keep.sum()), weight
    )


def ip_level(
    target: Target,
    models: Sequence[Cells],
    cuts: Mapping[str, float],
    *,
    adjacency: bool = True,
    rule: ReadingRule = ReadingRule(),
):
    """The chargeability level from the IP models' cells under the target, each cell judged by
    its own fit's chargeable threshold (``deposit_models`` evidence ``ip`` states the rule).

    Each fit's threshold is the higher of its chargeability definition's floor and the 90th
    percentile by volume of its own cells inside the IP DOI, so at most about a tenth of every
    fit's ground is chargeable by construction, and a target holding that share is ordinary
    ground of its fit. As for the magnetic evidence, the target's chargeable share is
    therefore judged against the share its fits hold in their interpretable ground outside the
    target (a 2.5-D line being a fit of its own): chargeable only where it is at least
    ``chargeable_from_ratio`` times that background and at least ``chargeable_minimum_share``.
    A fit of which the target holds more than half cannot judge it (:func:`_holds_most`) and is
    left out; where no fit can, the level is not observed. The observation counts as the share
    of the target's plan the fits that judge it see (:func:`coverage`): with
    ``rule.ip_partial_coverage`` however small, a line speaking for the strip it sees and no
    more; without it, the method of record, the level is not observed where they see less than
    ``minimum_coverage`` of it. Chargeable ground is conductive or resistive by the median
    resistivity of its cells inside their model's resistivity DOI only.

    With ``rule.ground_weighting`` every share is a share of ground: within a fit each cell
    counts by its volume (a section's by its area), and the fits are pooled by the share of the
    target's plan each sees, so neither a fine mesh nor a section's many small cells outweigh a
    coarse model; the median resistivity is taken by the same weights. Without it, the method of
    record, every cell counts once (:class:`ReadingRule`). A place a joint 3-D model and a 2.5-D
    section of the same line both interpret is read once, from the representation that owns it,
    where a rule gives it one (:func:`one_per_place`), the other's reading recorded beside it
    (``Observation.representation``).

    Without ``adjacency`` (an area), a target that is not chargeable is not told apart into
    ``adjacent_chargeable`` and ``not_chargeable``: an area of hundreds of cells always holds
    some of its fits' ordinary chargeable ground within reach, its own, so chargeable ground
    near it says nothing. The observation then allows both levels, and the scorer sums them:
    one minus the model's chargeable levels, the catalogue's own rows with no new number.
    """

    from mining_pipeline.core.ip.section_products import weighted_percentile

    reads: list[tuple[Cells, np.ndarray]] = []
    fits: dict[str, tuple[np.ndarray, np.ndarray, float, float]] = {}
    apart: list[dict[str, Any]] = []
    unjudged: list[str] = []
    for cells in models:
        if cells.chargeable_mv_v is None or not math.isfinite(cells.chargeable_mv_v):
            unjudged.append(cells.source)
            continue
        keep = cells.supported & np.isfinite(cells.value)
        if not keep.any():
            continue
        weight = rule.weights(cells, keep)
        flag = keep & (cells.value >= cells.chargeable_mv_v)
        under = _under(cells, target, keep)
        total, inside = float(weight.sum()), float(weight[under].sum())
        held = inside / total
        if _holds_most(held):
            apart.append({"model": cells.source, "cells": int(under.sum()), "share_of_fit": held})
            continue
        background = float(weight[flag].sum() - weight[flag & under].sum()) / (total - inside)
        reads.append((cells, under))
        fits[cells.source] = (weight, flag, background, held)

    def build(cells: Cells, mask: np.ndarray) -> _Part:
        weight, flag, background, held = fits[cells.source]
        record = {
            "model": cells.source,
            "chargeable_mv_v": cells.chargeable_mv_v,
            "run_chargeable_share": background,
            "share_of_fit": held,
        }
        flags, expected = {"chargeable": flag}, {"chargeable": background}
        return _part(target, cells, mask, weight, flags, expected, record, cuts, rule)

    scored, unscored = _readings(reads, build)
    judging = {cells.source for cells, _ in reads}
    near = 0
    for cells, _ in reads:
        flag = fits[cells.source][1] & cells.owned(judging)
        near += int(_near(cells, target, flag, cuts["adjacent_within_m"]).sum())
    if not scored:
        if apart:
            return _none_judges("IP fit", apart, "share_of_fit", "fits_not_judging", rule)
        why = "no IP cell inside its depth of investigation lies under it"
        if unjudged:
            why += f" ({', '.join(unjudged)} record no chargeable threshold)"
        return _unobserved(why)
    count = sum(part.count for part in scored)
    support = _covered(target, [part.xy() for part in scored], cuts, count, "IP fits")

    def chargeable(parts: Sequence[_Part]) -> tuple[float, float, float, bool]:
        share = _share(parts, "chargeable", rule.ground_weighting)
        expected = _expected(parts, "chargeable", rule.ground_weighting)
        ratio = _ratio(share, expected)
        found = ratio >= cuts["chargeable_from_ratio"]
        return share, expected, ratio, found and share >= cuts["chargeable_minimum_share"]

    share, expected, ratio, is_chargeable = chargeable(scored)
    covered = support.covered_share if support is not None else 0.0
    measure: dict[str, Any] = {
        "cells": count,
        "models": [
            {**part.record, "cells": part.count, "plan_share": part.plan} for part in scored
        ],
        "fits_not_judging": apart,
        "chargeable_share": share,
        "run_chargeable_share": expected,
        "chargeable_ratio": ratio,
        "covered_share": covered,
    }
    if not rule.ip_partial_coverage and (covered is None or covered < cuts["minimum_coverage"]):
        return _unobserved(
            f"the IP fits that judge it see {100 * (covered or 0.0):.0f} % of its plan within "
            f"{cuts['coverage_within_m']:g} m of a cell they interpret, less than the "
            f"{100 * cuts['minimum_coverage']:.0f} % needed to speak for it",
            **measure,
        )
    if support is None:
        return _unobserved("the IP cells under it see none of its plan")
    sources = tuple(part.cells.source for part in scored)
    representation = _representation(
        scored,
        unscored,
        lambda parts: "chargeable" if chargeable(parts)[3] else "not chargeable",
    )

    def judged(levels: tuple[str, ...], reason: str) -> Observation:
        return Observation(
            levels, reason, measure, support=support, source=sources,
            representation=representation, readings=_read_from(scored),
        )  # fmt: skip

    against = (
        f"{100 * share:.0f} % of {_ground(rule)}{count} cells at or above their fit's chargeable "
        f"threshold, {ratio:.1f} times the {100 * expected:.0f} % of the same fits' ground "
        "outside it"
    )
    if is_chargeable:
        # Only a resistivity its own DOI admits can say whether chargeable ground is conductive
        # or resistive; outside it the inversion's resistivity is its starting model or its
        # smoothing, not the ground.
        ratios: list[np.ndarray] = []
        weights: list[np.ndarray] = []
        for part in scored:
            cells, cut = part.cells, part.cells.resistivity_split_ohm_m
            if cells.resistivity is None or cells.dc_supported is None or not cut or cut <= 0:
                continue
            rho = cells.resistivity
            usable = part.flags["chargeable"] & cells.dc_supported & np.isfinite(rho) & (rho > 0)
            ratios.append(rho[part.mask & usable] / cut)
            weights.append(_cell_weights([part], lambda own, usable=usable: own.mask & usable))
        values = np.concatenate(ratios) if ratios else np.empty(0)
        measure["split_cells"] = int(values.size)
        if not values.size:
            return judged(
                SPLIT_BY_RESISTIVITY,
                f"{against}; no chargeable cell lies inside its model's resistivity DOI, so "
                "conductive or resistive",
            )
        median = (
            weighted_percentile(values, np.concatenate(weights), 50.0)
            if rule.ground_weighting
            else float(np.median(values))
        )
        measure["resistivity_over_split"] = median
        level = "chargeable_conductive" if median < 1.0 else "chargeable_resistive"
        return judged(
            (level,),
            f"{against}; the median resistivity of the {values.size} of them inside their "
            f"model's resistivity DOI is {median:.2f} times their model's split",
        )
    measure["chargeable_cells_nearby"] = near
    if not adjacency:
        return judged(
            ("adjacent_chargeable", "not_chargeable"),
            f"not chargeable: under it {against}; an area is read as chargeable or not only, "
            "since the chargeable ground near it is its own ordinary ground",
        )
    if near:
        return judged(
            ("adjacent_chargeable",),
            f"{near} chargeable cells within {cuts['adjacent_within_m']:g} m; under it {against}, "
            "not concentrated enough to call it chargeable",
        )
    return judged(
        ("not_chargeable",),
        f"none of {count} cells under it, and none nearby, is chargeable",
    )


def resistivity_level(
    target: Target,
    models: Sequence[Cells],
    cuts: Mapping[str, float],
    *,
    rule: ReadingRule = ReadingRule(),
):
    """Conductive, resistive or neutral from the joint 3-D models' resistivity and the shells
    their runs drew (``deposit_models`` evidence ``resistivity`` states the rule).

    Each model's resistivity is a layer of its own (``deposit_sources.resistivity_cells``),
    interpreted wherever its own DC fit sees the ground (its resistivity DOI and core, and its
    sensitivity floor where the specification applies it, ``deposit_sources.resistivity_keep``),
    under every chargeability fit's lines and the resistivity-only lines alike. With
    ``rule.ground_weighting`` each cell counts by its volume within its model and the models are
    pooled by the share of the target's plan each sees; without it, the method of record, every
    cell counts once (:class:`ReadingRule`). A place two models of the same lines interpret is
    read once where a rule gives it to one (:func:`one_per_place`)."""

    from mining_pipeline.core.ip.section_products import weighted_percentile

    shelled = [cells for cells in models if cells.conductor_ms_m is not None]
    if not shelled:
        return _unobserved("no joint 3-D model with a conductor shell was read")
    reads: list[tuple[Cells, np.ndarray]] = []
    layers: dict[str, tuple[np.ndarray, dict[str, np.ndarray]]] = {}
    for cells in shelled:
        keep = cells.supported & np.isfinite(cells.value) & (cells.value > 0)
        if not keep.any():
            continue
        rho = np.where(keep, cells.value, np.inf)
        flags = {"conductive": keep & (1000.0 / rho >= float(cells.conductor_ms_m or math.inf))}
        if cells.resistor_ohm_m is not None:
            flags["resistive"] = keep & (rho >= cells.resistor_ohm_m)
        reads.append((cells, _under(cells, target, keep)))
        layers[cells.source] = (rule.weights(cells, keep), flags)

    def build(cells: Cells, mask: np.ndarray) -> _Part:
        weight, flags = layers[cells.source]
        record = {
            "model": cells.source,
            "conductor_ms_m": cells.conductor_ms_m,
            "resistor_ohm_m": cells.resistor_ohm_m,
        }
        return _part(target, cells, mask, weight, flags, {}, record, cuts, rule)

    scored, unscored = _readings(reads, build)
    if not scored:
        return _unobserved(
            "no joint 3-D model interprets its resistivity under it (inside its DC fit's depth "
            "of investigation, core and sensitivity floor)"
            if rule.resistivity_sensitivity_floor
            else "no joint 3-D model's resistivity DOI reaches the ground under it"
        )
    count = sum(part.count for part in scored)
    minimum = cuts["shell_minimum_share"]

    def shells(parts: Sequence[_Part]) -> tuple[float, float | None, tuple[str, ...]]:
        conductive = _share(parts, "conductive", rule.ground_weighting)
        if conductive >= minimum:
            return conductive, None, ("conductive",)
        if any("resistive" not in part.flags for part in parts):
            return conductive, None, ("resistive", "neutral")
        resistive = _share(parts, "resistive", rule.ground_weighting)
        return conductive, resistive, ("resistive",) if resistive >= minimum else ("neutral",)

    share, resistive, levels = shells(scored)
    values = np.concatenate([part.cells.value[part.mask] for part in scored])
    measure: dict[str, Any] = {
        "cells": count,
        "models": [
            {**part.record, "cells": part.count, "plan_share": part.plan} for part in scored
        ],
        "conductor_shell_share": share,
        "median_ohm_m": weighted_percentile(
            values, _cell_weights(scored, lambda part: part.mask), 50.0
        )
        if rule.ground_weighting
        else float(np.median(values)),
    }
    support = _covered(
        target, [part.xy() for part in scored], cuts, count, "joint 3-D models' resistivity"
    )
    if support is None:
        return _unobserved("the resistivity cells under it see none of its plan", **measure)
    representation = _representation(scored, unscored, lambda parts: " or ".join(shells(parts)[2]))
    sources = tuple(part.cells.source for part in scored)

    def judged(reason: str) -> Observation:
        return Observation(
            levels, reason, measure, support=support, source=sources,
            representation=representation, readings=_read_from(scored),
        )  # fmt: skip

    if levels == ("conductive",):
        return judged(
            f"{100 * share:.0f} % of {_ground(rule)}{count} cells "
            f"{'lies' if rule.ground_weighting else 'lie'} in their run's conductor shell"
        )
    if resistive is None:
        return judged(
            f"{100 * share:.0f} % in the conductor shell; the run drew no resistor shell, so "
            "resistive or neutral"
        )
    measure["resistor_shell_share"] = resistive
    return judged(
        f"{100 * share:.0f} % in the conductor shell and {100 * resistive:.0f} % in the "
        "resistor shell"
    )


# --------------------------------------------------------------------------- surface


def geochemistry_levels(
    footprint,
    samples,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, Observation]:
    """Each suite's strength from the judged samples inside ``footprint`` (:func:`suite_levels`).

    ``samples`` holds one row per sample and element with ``population``, ``easting``,
    ``northing``, ``element``, ``anomalous`` (true, false, or missing where the result cannot be
    judged against its fence, ``deposit_sources.judged_samples``) and ``reliability``.
    """

    inside = _inside(
        footprint, samples["easting"].to_numpy(float), samples["northing"].to_numpy(float)
    )
    here = samples[inside & samples["anomalous"].notna().to_numpy()]
    return suite_levels(here, suites, cuts, unjudged=unjudged)


def _pooled(judged, flags: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Per element of ``judged`` (one row per judged result with ``element``, ``population``,
    the boolean columns ``flags`` and an optional ``reliability``, 1 where absent): its results,
    their reliability-weighted count (``weighted``) and weighted share of each flag, pooled over
    its populations, with each population's own counts. A result of reliability zero (an
    analysis its declaration does not admit) is set aside, as any evidence without a
    reliability is."""

    reliability = (
        judged["reliability"].astype(float).fillna(1.0).to_numpy(float)
        if "reliability" in judged
        else np.ones(len(judged), dtype=float)
    )
    keep = reliability > 0
    frame = judged[keep].assign(_weight=reliability[keep])
    reliability = reliability[keep]
    for flag in flags:
        frame[f"_{flag}"] = frame[flag].astype(bool).to_numpy(float) * reliability
    found: dict[str, dict[str, Any]] = {}
    for (element, population), rows in frame.groupby(["element", "population"], sort=True):
        item = found.setdefault(
            str(element),
            {"results": 0, "weighted": 0.0, **dict.fromkeys(flags, 0.0), "populations": {}},
        )
        weighted = float(rows["_weight"].sum())
        item["results"] += len(rows)
        item["weighted"] += weighted
        own: dict[str, Any] = {"judged": len(rows)}
        for flag in flags:
            hits = float(rows[f"_{flag}"].sum())
            item[flag] += hits
            own[flag] = int(rows[flag].astype(bool).sum())
        if weighted != len(rows):
            own["reliability"] = weighted / len(rows)
        item["populations"][str(population)] = own
    for item in found.values():
        for flag in flags:
            item[f"{flag}_share"] = item[flag] / item["weighted"] if item["weighted"] > 0 else 0.0
    return found


def _credibility(counts: Sequence[float], k: float, what: str) -> Support:
    """The support of a suite whose observed elements rest on ``counts`` judged results each
    (reliability-weighted): it counts as n / (n + k) of one observation, n their median.

    Under a Beta prior of strength k the posterior mean of a binomial share is the credibility
    mean, the observed share weighted by n / (n + k) (Buhlmann and Gisler 2005, ch. 2), and the
    observation is tempered by that weight as a general Bayesian update tempers a likelihood
    (Bissiri, Holmes and Walker 2016). k is the number of results in which background ground
    expects one past the threshold, so a share resting on fewer cannot be told from background:
    a judgement, taken from the catalogue's own threshold rather than a new number."""

    n = float(np.median(np.asarray(counts, dtype=float)))
    weight = n / (n + k)
    return Support(
        count=n,
        unit="judged results per element",
        weight=weight,
        basis=(
            f"{n:.1f} judged {what} per observed element (median); it counts as n / (n + k) = "
            f"{weight:.2f} of one observation, k = {k:g} the results in which background "
            "expects one past its threshold"
        ),
    )


def _not_observed(
    elements: Sequence[str],
    pooled: Mapping[str, Mapping[str, Any]],
    observed: Sequence[str],
    cuts: Mapping[str, float],
    unjudged: Mapping[str, str] | None,
) -> dict[str, str]:
    """Why each element of a suite outside ``observed`` is not judged in the target."""

    found = {}
    for element in elements:
        if element in observed:
            continue
        results = int((pooled.get(element) or {}).get("results", 0))
        if results:
            found[element] = (
                f"{results} judged results inside, fewer than {cuts['minimum_samples']:g}"
            )
        else:
            found[element] = (unjudged or {}).get(element) or "no judged result inside"
    return found


def suite_levels(
    judged,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, Observation]:
    """Each suite's strength from ``judged``: one row per judged result with ``element``,
    ``population``, ``anomalous`` (true or false) and, where a result counts as less than a
    laboratory result, its ``reliability`` (a pXRF element's, ``deposit_sources``), all from
    the one target.

    The surface samples inside a footprint and the core readings of one drill hole are judged
    alike. Each result was judged against its own population's fence; the judgements of an
    element are pooled over its populations, each result counted at its reliability, so a
    population's anomalous results are weighed against all the results of the element there
    rather than any one population deciding alone. An element is observed where it has
    ``minimum_samples`` judged results, anomalous where ``sample_share`` of them (weighted) are
    above their fences, and the suite's level is the share of its observed elements that are
    anomalous. The suite counts as the credibility of the results it rests on
    (:func:`_credibility`, k = 1 / ``sample_share``). ``unjudged`` gives, per element, why the
    licence's populations judge none of its results, which the observation records for an
    element with none inside.
    """

    pooled = _pooled(judged, ("anomalous",))
    k = 1.0 / cuts["sample_share"]
    found: dict[str, Observation] = {}
    for key, elements in suites.items():
        table = {element: pooled[element] for element in elements if element in pooled}
        observed = [
            element
            for element in elements
            if (table.get(element) or {}).get("results", 0) >= cuts["minimum_samples"]
        ]
        needed = min(int(cuts["minimum_elements"]), len(elements))
        measure: dict[str, Any] = {
            "elements": table,
            "elements_not_observed": _not_observed(elements, pooled, observed, cuts, unjudged),
        }
        if len(observed) < needed:
            found[key] = _unobserved(
                f"elements with {cuts['minimum_samples']:g} judged results inside: "
                f"{len(observed)} of the {needed} needed",
                **measure,
            )
            continue
        anomalous = [
            element
            for element in observed
            if table[element]["anomalous_share"] >= cuts["sample_share"]
        ]
        share = len(anomalous) / len(observed)
        measure.update(anomalous_elements=anomalous, observed_elements=observed, share=share)
        if share >= cuts["strong_from"]:
            level = "strong"
        elif share >= cuts["moderate_from"]:
            level = "moderate"
        else:
            level = "weak" if anomalous else "absent"
        found[key] = Observation(
            (level,),
            f"{len(anomalous)} of {len(observed)} observed elements anomalous"
            + (f" ({', '.join(anomalous)})" if anomalous else ""),
            measure,
            support=_credibility([table[e]["weighted"] for e in observed], k, "results"),
            source=tuple(sorted({p for e in observed for p in table[e]["populations"]})),
        )
    return found


def rock_levels(
    footprint,
    rocks,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, Observation]:
    """Each suite's strength in the rock chips inside ``footprint``, at their own population's
    higher percentiles (:func:`rock_suite_levels`).

    ``rocks`` holds one row per chip and element with ``population``, ``easting``,
    ``northing``, ``element``, ``reliability`` and ``moderate`` and ``strong`` (at or above the
    population's moderate and strong percentiles; missing where the result cannot be judged,
    ``deposit_sources.judged_rocks``).
    """

    inside = _inside(footprint, rocks["easting"].to_numpy(float), rocks["northing"].to_numpy(float))
    here = rocks[inside & rocks["moderate"].notna().to_numpy() & rocks["strong"].notna().to_numpy()]
    return rock_suite_levels(here, suites, cuts, unjudged=unjudged)


def rock_suite_levels(
    judged,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, Observation]:
    """Each suite's strength from ``judged``: one row per rock chip and element with
    ``population``, ``element``, ``moderate`` and ``strong`` (true or false) and an optional
    ``reliability``, all from the one target.

    A percentile leaves a fixed share of its population above it, so an element is strong
    (moderate) only where its chips in the target, pooled over their populations and each at its
    reliability as the soils are (:func:`suite_levels`), reach the strong (moderate) percentile
    at ``rock_share_ratio`` times that share. The suite counts as the credibility of the chips it
    rests on, k = 1 / (1 - ``rock_strong_percentile`` / 100) (:func:`_credibility`)."""

    pooled = _pooled(judged, ("moderate", "strong"))
    ratio = cuts["rock_share_ratio"]
    need = {
        "strong": ratio * (1.0 - cuts["rock_strong_percentile"] / 100.0),
        "moderate": ratio * (1.0 - cuts["rock_moderate_percentile"] / 100.0),
    }
    k = 1.0 / (1.0 - cuts["rock_strong_percentile"] / 100.0)
    found: dict[str, Observation] = {}
    for key, elements in suites.items():
        table = {element: pooled[element] for element in elements if element in pooled}
        observed = [
            element
            for element in elements
            if (table.get(element) or {}).get("results", 0) >= cuts["minimum_samples"]
        ]
        needed = min(int(cuts["minimum_elements"]), len(elements))
        measure: dict[str, Any] = {
            "elements": table,
            "shares_needed": need,
            "elements_not_observed": _not_observed(elements, pooled, observed, cuts, unjudged),
        }
        if len(observed) < needed:
            found[key] = _unobserved(
                f"elements with {cuts['minimum_samples']:g} judged rock chips inside: "
                f"{len(observed)} of the {needed} needed",
                **measure,
            )
            continue

        reached = {
            level: [
                element for element in observed if table[element][f"{level}_share"] >= need[level]
            ]
            for level in ("strong", "moderate")
        }
        strong = reached["strong"]
        moderate = [e for e in observed if e in strong or e in reached["moderate"]]
        measure.update(
            strong_elements=strong, moderate_elements=moderate, observed_elements=observed
        )
        if len(strong) / len(observed) >= cuts["strong_from"]:
            level = "strong"
        elif len(moderate) / len(observed) >= cuts["moderate_from"]:
            level = "moderate"
        else:
            level = "weak" if moderate else "absent"
        found[key] = Observation(
            (level,),
            f"{len(strong)} of {len(observed)} observed elements strong and {len(moderate)} at "
            f"least moderate among the rock chips"
            + (f" ({', '.join(moderate)})" if moderate else ""),
            measure,
            support=_credibility([table[e]["weighted"] for e in observed], k, "rock chips"),
            source=tuple(sorted({p for e in observed for p in table[e]["populations"]})),
        )
    return found


def mineral_system_levels(
    footprint, systems: Mapping[str, SystemRaster], cuts: Mapping[str, float]
) -> dict[str, Observation]:
    """Each system's expression inside ``footprint`` against its run's own share.

    The levels are recorded and set aside (:data:`SATELLITE_SET_ASIDE`): no reliability has
    been fitted or declared for a system raster, so none enters a score."""

    from rasterio.features import geometry_mask

    found: dict[str, Observation] = {}
    masks: dict[tuple, np.ndarray] = {}
    for system, raster in systems.items():
        key = (tuple(raster.transform), raster.counts.shape)
        if key not in masks:
            masks[key] = geometry_mask(
                [footprint], out_shape=raster.counts.shape, transform=raster.transform, invert=True
            )
        observed = masks[key] & (raster.counts != NOT_OBSERVED)
        cells = int(observed.sum())
        if cells < cuts["minimum_cells"]:
            found[system] = _unobserved(
                f"{cells} observed cells of the mineral-systems run inside; "
                f"{cuts['minimum_cells']:g} needed"
            )
            continue
        share = float(np.mean(raster.counts[observed] >= raster.minimum_groups))
        # A run whose every cell falls short of the minimum has no share to compare against; any
        # cell reaching it in the target then stands out without bound.
        ratio = (
            share / raster.run_share if raster.run_share > 0 else (math.inf if share > 0 else 0.0)
        )
        measure = {"cells": cells, "share": share, "run_share": raster.run_share, "ratio": ratio}
        if ratio >= cuts["expressed_from_ratio"]:
            level = "expressed"
        elif ratio >= cuts["weak_from_ratio"]:
            level = "weak"
        else:
            level = "not_expressed"
        found[system] = Observation(
            (level,),
            f"{100 * share:.0f} % of {cells} cells reach {raster.minimum_groups} of its groups, "
            f"{ratio:.1f} times the run's {100 * raster.run_share:.0f} %",
            measure,
            source=(raster.source,),
            reliability=SATELLITE_SET_ASIDE,
        )
    return found


def geology_levels(
    footprint,
    geology: Geology,
    proximity: Mapping[str, float],
    host: Mapping[str, float],
) -> dict[str, Observation]:
    """``intrusion_proximity`` and ``host_rock`` of ``footprint`` from the governing map
    (``Geology.governing``: each detail area's maps where they cover, the licence maps
    elsewhere), the host classes from its classed rock and the intrusions from its intrusive
    units, so both kinds read the same polygons wherever the footprint lies.
    """

    found: dict[str, Observation] = {}
    rock = geology.host_units()
    # Only the polygons the footprint meets can share ground with it; taking them in their own
    # order keeps every share summed exactly as over the whole map.
    rock = rock.iloc[np.sort(rock.sindex.query(footprint, predicate="intersects"))]
    clipped = rock.geometry.intersection(footprint).area.to_numpy(float)
    total = float(clipped.sum())
    if total <= 0:
        found["host_rock"] = _unobserved("no mapped rock other than cover lies under it")
    else:
        shares: dict[str, float] = {}
        for name, value in zip(rock["host"], clipped, strict=True):
            shares[str(name)] = shares.get(str(name), 0.0) + float(value) / total
        allowed = tuple(
            level
            for level in LEVELS["host_rock"]
            if shares.get(level, 0.0) >= host["minimum_share"]
        ) or (max(shares, key=shares.__getitem__),)
        maps = sorted({str(name) for name in rock["map"]})
        found["host_rock"] = Observation(
            allowed,
            ", ".join(f"{name} {100 * share:.0f} %" for name, share in sorted(shares.items())),
            {"shares": shares, "maps": maps},
            source=tuple(maps),
        )
    covered = footprint.intersection(geology.coverage)
    if covered.area <= 0:
        found["intrusion_proximity"] = _unobserved("no declared map covers it")
        return found
    bands = _bands(covered, geology, proximity)
    allowed = tuple(
        level for level, share in bands.items() if share >= proximity["minimum_share"]
    ) or (max(bands, key=bands.__getitem__),)
    found["intrusion_proximity"] = Observation(
        allowed,
        ", ".join(f"{level} {100 * share:.0f} %" for level, share in bands.items() if share > 0),
        {"shares": bands},
    )
    return found


def mapped_shares(
    geology: Geology, proximity: Mapping[str, float], within=None
) -> dict[str, dict[str, float]]:
    """The share of the governing map's classed rock (cover left out) on each host class, and
    of all its drawn ground in each intrusion band, inside the licence outline ``within`` (all
    the ground the maps draw where it is ``None``), read by the rules a target is read by
    (:func:`geology_levels`): the chance that ground drawn from the licence with no deposit in
    it shows each level, which barren ground scores where the catalogue takes its rows from the
    map (``deposit_models.barren_from_shares``). An intrusion outside the outline still sets
    the bands of the ground beside it."""

    found: dict[str, dict[str, float]] = {}
    rock = geology.host_units()
    shapes = rock.geometry if within is None else rock.geometry.intersection(within)
    areas = shapes.area.to_numpy(float)
    total = float(areas.sum())
    if total > 0:
        shares: dict[str, float] = {}
        for name, value in zip(rock["host"], areas, strict=True):
            if value > 0:
                shares[str(name)] = shares.get(str(name), 0.0) + float(value) / total
        found["host_rock"] = shares
    covered = geology.coverage if within is None else geology.coverage.intersection(within)
    if covered is not None and covered.area > 0:
        found["intrusion_proximity"] = _bands(covered, geology, proximity)
    return found


def barren_from_map(
    compiled: CompiledHypotheses, geology: Geology, within=None
) -> CompiledHypotheses:
    """``compiled`` with barren ground's host-rock and intrusion-proximity rows taken from
    ``geology``'s governing map inside the licence outline ``within`` (all the ground the maps
    draw where it is ``None``; :func:`mapped_shares`), where the catalogue declares the rule."""

    from mining_pipeline.core.interpretation.deposit_models import barren_from_shares

    rock = geology.host_units().geometry
    covered = geology.coverage
    if within is not None:
        rock, covered = rock.intersection(within), covered.intersection(within)
    ground = "inside the licence outline" if within is not None else "over all the ground drawn"
    return barren_from_shares(
        compiled,
        mapped_shares(geology, compiled.kind_cuts("intrusion_proximity"), within),
        source=(
            f"the governing map {ground}, {float(rock.area.sum()) / 1e6:.1f} km² of classed "
            f"rock in {float(covered.area) / 1e6:.1f} km² mapped"
        ),
    )


def _bands(covered, geology: Geology, cuts: Mapping[str, float]) -> dict[str, float]:
    area = covered.area
    intrusive = geology.intrusive
    if intrusive is None or intrusive.is_empty:
        return {"inside": 0.0, "proximal": 0.0, "distal": 0.0, "remote": 1.0}
    near = geology.intrusions_within(cuts["proximal_within_m"])
    far = geology.intrusions_within(cuts["distal_within_m"])
    inside = covered.intersection(intrusive).area
    proximal = covered.intersection(near).area - inside
    distal = covered.intersection(far).area - inside - proximal
    remote = area - inside - proximal - distal
    return {
        level: max(0.0, float(value) / area)
        for level, value in zip(
            LEVELS["intrusion_proximity"], (inside, proximal, distal, remote), strict=True
        )
    }


def body_levels(target: Target, compiled: CompiledHypotheses) -> dict[str, Observation]:
    """Shape, plan size and depth to top of a body; an area shows none of them."""

    if target.kind != BODY:
        why = "an area is a declared outline, not a body"
        return {kind: _unobserved(why) for kind in ("shape", "size", "depth")}
    geometry = target.geometry
    shape = hypotheses.shape_level(
        str(geometry.get("shape")),
        str(geometry.get("shape_class", "")),
        geometry.get("dip_deg"),
        compiled.kind_cuts("shape"),
    )
    size = hypotheses.level_of("size", geometry.get("length_m"), compiled.kind_cuts("size"))
    depth = hypotheses.level_of("top", geometry.get("depth_to_top_m"), compiled.kind_cuts("depth"))

    def observed(level, reason, measured):
        return (
            Observation((level,), reason, measured)
            if level is not None
            else _unobserved(reason, **measured)
        )

    return {
        "shape": observed(
            shape,
            f"{geometry.get('shape')} ({geometry.get('shape_class')}), dip {geometry.get('dip_deg')}",
            {"shape": geometry.get("shape"), "dip_deg": geometry.get("dip_deg")},
        ),
        "size": observed(
            size,
            f"plan length {geometry.get('length_m')} m",
            {"length_m": geometry.get("length_m")},
        ),
        "depth": observed(
            depth,
            f"top {geometry.get('depth_to_top_m')} m below ground",
            {"depth_to_top_m": geometry.get("depth_to_top_m")},
        ),
    }


# --------------------------------------------------------------------------- assembly


def assemble(
    target: Target,
    inputs: EvidenceInputs,
    compiled: CompiledHypotheses,
    *,
    surface: tuple[Any, Any] | None = None,
) -> dict[str, Observation]:
    """Every kind of evidence the compiled hypotheses score, as ``target`` shows it.

    The soils and rock chips are those inside the target's footprint (a body's widened by
    ``body_reach_m``), unless ``surface`` gives the judged soils and rock chips the caller read
    for it (the deposit maps read each population within its own reach of a cell,
    ``deposit_maps.surface_reach``; ``None`` for a frame the inputs do not hold). Either way
    they are judged by the same readers (:func:`suite_levels`, :func:`rock_suite_levels`)."""

    found: dict[str, Observation] = dict(body_levels(target, compiled))

    def absent(kind: str, default: str) -> Observation:
        return _unobserved(inputs.missing.get(kind, default))

    body = target.kind == BODY

    def windowed(kind: str, models: Sequence[Cells], read) -> Observation:
        if not models:
            return absent(kind, f"no model was read for the {kind} evidence")
        cuts = compiled.kind_cuts(kind)
        # An area is read from the ground down to the depth its kind of evidence declares; a
        # body between its own top and base.
        window = target if body else replace(target, depth_to_m=cuts["area_depth_m"])
        return read(window, models, cuts)

    rule = inputs.rule
    found["magnetic"] = windowed(
        "magnetic",
        inputs.magnetic,
        lambda window, models, cuts: magnetic_level(window, models, cuts, inputs.cache, rule=rule),
    )
    found["ip"] = windowed(
        "ip",
        inputs.ip,
        lambda window, models, cuts: ip_level(window, models, cuts, adjacency=body, rule=rule),
    )
    found["resistivity"] = windowed(
        "resistivity",
        inputs.resistivity,
        lambda window, models, cuts: resistivity_level(window, models, cuts, rule=rule),
    )
    suites = {key: compiled.suites[key] for key in compiled.suites}
    cuts = compiled.kind_cuts("geochemistry")
    reach = cuts["body_reach_m"] if body else 0.0
    footprint = target.footprint.buffer(reach) if reach else target.footprint
    soils_why = inputs.unjudged.get("geochemistry")
    rocks_why = inputs.unjudged.get("rock_geochemistry")
    if surface is not None and surface[0] is not None:
        read = suite_levels(surface[0], suites, cuts, unjudged=soils_why)
    elif surface is None and inputs.samples is not None and len(inputs.samples):
        read = geochemistry_levels(footprint, inputs.samples, suites, cuts, unjudged=soils_why)
    else:
        read = None
    if read is not None:
        for key, item in read.items():
            found[f"geochemistry:{key}"] = item
    else:
        for key in suites:
            found[f"geochemistry:{key}"] = absent("geochemistry", "no geochemistry run was read")
    if surface is not None and surface[1] is not None:
        read = rock_suite_levels(surface[1], suites, cuts, unjudged=rocks_why)
    elif surface is None and inputs.rocks is not None and len(inputs.rocks):
        read = rock_levels(footprint, inputs.rocks, suites, cuts, unjudged=rocks_why)
    else:
        read = None
    if read is not None:
        for key, item in read.items():
            found[f"rock_geochemistry:{key}"] = item
    else:
        for key in suites:
            found[f"rock_geochemistry:{key}"] = absent(
                "rock_geochemistry", "no rock-chip population was declared"
            )
    systems = {key: inputs.systems[key] for key in compiled.systems if key in inputs.systems}
    cuts = compiled.kind_cuts("mineral_system")
    reach = cuts["body_reach_m"] if body else 0.0
    footprint = target.footprint.buffer(reach) if reach else target.footprint
    expressed = mineral_system_levels(footprint, systems, cuts) if systems else {}
    for key in compiled.systems:
        found[f"mineral_system:{key}"] = expressed.get(key) or absent(
            "mineral_system", f"the mineral-systems run read maps no {key} system"
        )
    if inputs.geology is not None:
        found.update(
            geology_levels(
                target.footprint,
                inputs.geology,
                compiled.kind_cuts("intrusion_proximity"),
                compiled.kind_cuts("host_rock"),
            )
        )
    else:
        for kind in ("intrusion_proximity", "host_rock"):
            found[kind] = absent("geology", "no geological map was declared")
    for kind, levels in target.selected.items():
        found[kind] = given_selection(found[kind], kind, levels)
    found = conditioned(found, compiled.model)
    expected = set(SINGLE) | set(compiled.model.likelihoods)
    return {name: found[name] for name in sorted(expected, key=_order) if name in found}


def conditioned(
    observations: Mapping[str, Observation], model: hypotheses.HypothesisModel
) -> dict[str, Observation]:
    """``observations`` with every kind the model scores given another (``model.conditionals``)
    left out where its levels are impossible given the conditioning kind's: the declared link
    fixes a level the observation does not allow, or forbids every level it does (an intrusive
    host read where less than the minimum share of the ground lies inside an intrusion, the two
    shares being taken over slightly different ground). The conditioning kind, read directly,
    is kept, and the other is left out with the reason rather than scored as impossible."""

    found = dict(observations)
    for name, link in model.conditionals.items():
        item, basis = found.get(name), found.get(link.given)
        if item is None or not item.observed or basis is None or not basis.observed:
            continue
        if hypotheses.contradicts(model, name, item.levels, basis.levels):
            found[name] = _unobserved(
                f"{' or '.join(item.levels or ())} ({item.reason}) cannot go with the "
                f"{link.given} {' or '.join(basis.levels or ())}: the map's link fixes one by "
                f"the other, so the {name} is left out and the {link.given} kept",
                **item.measure,
            )
    return found


def given_selection(item: Observation, kind: str, selection: tuple[str, ...]) -> Observation:
    """A body's observation of the kind of evidence it was drawn for, scored given its
    selection.

    The likelihood rows say how often a target in general shows each level. A body cut at its
    model's threshold (a magnetic body at the 90th percentile, a chargeable body at its run's
    chargeable threshold) shows its selection whatever the deposit model: every magnetic body
    is magnetic and every chargeable body chargeable, so scoring that would credit the body with
    the property that defined it, once for each body. The observation is instead scored given
    the levels its selection implies (``posterior(..., given=...)``), so only a finer level
    counts: whether a chargeable body is conductive or resistive. A magnetic body's level is its
    selection, so it scores alike under every model.

    Where the evidence, reading the body's cells by its own rule, finds a level outside the
    selection (the cut the inventory drew the body at and the threshold the evidence reads lie a
    little apart), the kind is left out rather than scored against the selection.
    """

    if not item.observed:
        return item
    assert item.levels is not None
    drawn = " or ".join(selection)
    if not set(item.levels) <= set(selection):
        return _unobserved(
            f"drawn as {drawn}, yet its cells read {' or '.join(item.levels)} ({item.reason}); "
            f"the {kind} evidence it was drawn for is left out",
            **item.measure,
        )
    if set(item.levels) == set(selection):
        reason = f"{item.reason}; drawn as {drawn}, so this says nothing more of the model"
    else:
        reason = f"{item.reason}; scored given that it was drawn as {drawn}"
    return replace(item, reason=reason, given=tuple(selection))


def _order(name: str) -> tuple[int, str]:
    kinds = (*SINGLE[:6], "geochemistry", "rock_geochemistry", "mineral_system", *SINGLE[6:])
    return kinds.index(name.split(":", 1)[0]), name
