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
their likelihoods. The posterior is the existing scorer's
(:func:`~mining_pipeline.core.interpretation.deposit_hypotheses.posterior`).

This module is the evidence contract every operation that scores an observation reads through:
the deposit hypotheses (areas and bodies) and the deposit maps (each cell a window), the deposit
check, the update after drilling, the stability of the ranking and the value of information.
Each kind of evidence is read by one reader here, and each observation carries, beside its
levels, the support it rests on (:class:`Support`), the runs it was read from and its
reliability (:class:`Reliability`). It is scored with one exponent (:func:`weights`): its
dependency group's share (:func:`dependency_group`) times its support's weight times its
reliability. One without a reliability is set aside: recorded with its levels, never scored.
:func:`score` is the one scorer.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.deposit_models import LEVELS, SINGLE, CompiledHypotheses

__all__ = [
    "AREA",
    "BODY",
    "DECLARED",
    "NOT_OBSERVED_STATUS",
    "OBSERVED",
    "SATELLITE_SET_ASIDE",
    "SET_ASIDE",
    "Cells",
    "EvidenceInputs",
    "Geology",
    "Observation",
    "Reliability",
    "Support",
    "SystemRaster",
    "Target",
    "assemble",
    "barren_from_map",
    "bayes_factors",
    "body_levels",
    "conditioned",
    "coverage",
    "dependency_group",
    "geochemistry_levels",
    "geology_levels",
    "given_selection",
    "ip_level",
    "magnetic_level",
    "MagneticBackground",
    "magnetic_background",
    "mapped_shares",
    "rock_levels",
    "rock_suite_levels",
    "mineral_system_levels",
    "resistivity_level",
    "score",
    "suite_levels",
    "weights",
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


@dataclass(frozen=True)
class Support:
    """What an observation's level rests on, and how much of one observation it counts as.

    ``count`` is in ``unit``: judged results (a pXRF result counted at its reliability) or
    interpreted cells. ``covered_share`` is the share of the target's plan the source sees, for
    the kinds read from model cells (``None`` for samples). ``weight``, in (0, 1], is the power
    the observation's likelihood is raised to (:func:`weights`), for the reason ``basis``."""

    count: float
    unit: str
    weight: float
    basis: str
    covered_share: float | None = None

    def __post_init__(self):
        if not math.isfinite(self.weight) or not 0.0 < self.weight <= 1.0:
            raise ValueError(f"a support weight must lie in (0, 1], not {self.weight}")

    def record(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "unit": self.unit,
            "covered_share": self.covered_share,
            "weight": self.weight,
            "basis": self.basis,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Support:
        share = record.get("covered_share")
        return cls(
            count=float(record["count"]),
            unit=str(record["unit"]),
            weight=float(record["weight"]),
            basis=str(record.get("basis") or ""),
            covered_share=None if share is None else float(share),
        )


@dataclass(frozen=True)
class Reliability:
    """How far an observation's source is trusted: ``value`` in (0, 1], or ``None`` where no
    reliability has been fitted or declared for it, and the observation is then set aside
    (recorded, never scored); ``basis`` says why."""

    value: float | None
    basis: str

    def __post_init__(self):
        if self.value is not None and (
            not math.isfinite(self.value) or not 0.0 < self.value <= 1.0
        ):
            raise ValueError(f"a reliability must lie in (0, 1] or be none, not {self.value}")

    def record(self) -> dict[str, Any]:
        return {"value": self.value, "basis": self.basis}

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Reliability:
        value = record.get("value")
        return cls(None if value is None else float(value), str(record.get("basis") or ""))


#: The reliability of evidence read from a model, map, sample or log its own run admits for
#: decisions: a model its run judges diagnostic only is withheld before it is read, and a pXRF
#: element its laboratory gate fails is held out of its population.
DECLARED = Reliability(
    1.0, "declared: read from a model, map, sample or log its own run admits for decisions"
)
#: The satellite systems carry no reliability. The owner's decision of 9 December 2026 keeps the
#: satellite out of both integrators; under the contract that is the general rule for evidence
#: without a reliability, not a case of its own.
SATELLITE_SET_ASIDE = Reliability(
    None,
    "set aside: no reliability has been fitted on drilled ground or declared for the satellite "
    "systems (the owner's decision of 9 December 2026); the mineral-systems mapping is "
    "descriptive",
)
#: An observation's status as the outputs write it.
OBSERVED, SET_ASIDE, NOT_OBSERVED_STATUS = "observed", "set aside", "not observed"


@dataclass(frozen=True)
class Observation:
    """The levels a target shows of one kind of evidence, or ``None`` with why it shows none.

    ``given`` holds the levels the target was selected for, where it was drawn for this kind of
    evidence: the observation is then scored only on what it shows beyond them. ``support``
    says what the level rests on and how much of one observation it counts as (``None``: one
    whole observation), ``source`` the runs or models it was read from, and ``reliability`` how
    far its source is trusted: an observation whose reliability is none is set aside, recorded
    with its levels and never scored.
    """

    levels: tuple[str, ...] | None
    reason: str
    measure: Mapping[str, Any] = field(default_factory=dict)
    given: tuple[str, ...] | None = None
    support: Support | None = None
    source: tuple[str, ...] = ()
    reliability: Reliability = DECLARED

    @property
    def observed(self) -> bool:
        return self.levels is not None

    @property
    def scored(self) -> bool:
        """Whether the observation enters the scores: observed, with a reliability."""

        return self.observed and self.reliability.value is not None

    @property
    def status(self) -> str:
        if not self.observed:
            return NOT_OBSERVED_STATUS
        return OBSERVED if self.scored else SET_ASIDE

    @property
    def weight(self) -> float:
        """The power its likelihood is raised to before its dependency group's share: its
        support's weight times its reliability (zero where it is set aside)."""

        support = self.support.weight if self.support is not None else 1.0
        return support * float(self.reliability.value or 0.0)

    def record(self) -> dict[str, Any]:
        """What a run keeps of the observation, its measure apart, so that it can be scored
        again exactly (:meth:`from_record`)."""

        return {
            "levels": None if self.levels is None else list(self.levels),
            "drawn_as": None if self.given is None else list(self.given),
            "reason": self.reason,
            "support": None if self.support is None else self.support.record(),
            "source": list(self.source),
            "reliability": self.reliability.record(),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Observation:
        def levels(value) -> tuple[str, ...] | None:
            return None if value is None else tuple(str(level) for level in value)

        support = record.get("support")
        reliability = record.get("reliability")
        return cls(
            levels(record.get("levels")),
            str(record.get("reason") or ""),
            given=levels(record.get("drawn_as")),
            support=None if support is None else Support.from_record(support),
            source=tuple(str(item) for item in record.get("source") or ()),
            reliability=DECLARED if reliability is None else Reliability.from_record(reliability),
        )


def _unobserved(reason: str, **measure) -> Observation:
    return Observation(None, reason, measure)


@dataclass(frozen=True)
class Cells:
    """One model's cells in a common form.

    ``value`` is the model's own quantity: susceptibility in SI for a magnetic model,
    chargeability in mV/V for an IP one; ``supported`` marks the cells its depth of investigation
    and support admit for it. An IP model also carries its ``resistivity`` (ohm m) with the cells
    its resistivity DOI admits (``dc_supported``), its run's chargeable threshold, the resistivity
    dividing conductive from resistive chargeable cells, and the levels of the conductor and
    resistor shells its run drew (``None`` where it drew none). ``z`` is each cell centre's
    elevation, by which a body's own cells are found.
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


@dataclass
class EvidenceInputs:
    """Every input the evidence is read from; ``missing`` says why an absent one is absent."""

    magnetic: Sequence[Cells] = ()
    ip: Sequence[Cells] = ()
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
    in_depth = (cells.depth >= target.depth_from_m - distance) & (
        cells.depth <= target.depth_to_m + distance
    )
    selected = mask & in_depth
    selected[selected] = _within(target.footprint, cells.x[selected], cells.y[selected], distance)
    return selected


def _xyz(cells: Cells, mask: np.ndarray) -> np.ndarray:
    return np.column_stack((cells.x[mask], cells.y[mask], -cells.depth[mask]))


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
    weight is that share; Ibrahim and Chen 2000). ``None`` where they see none of it."""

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


# --------------------------------------------------------------------------- geophysics


def magnetic_level(
    target: Target,
    models: Sequence[Cells],
    cuts: Mapping[str, float],
    cache: dict | None = None,
):
    """``direct``, ``halo``, ``adjacent`` or ``absent`` from the magnetic models' interpreted
    cells under the target (``deposit_models`` evidence ``magnetic`` states the rule).

    Each cell is high or low against its own run's percentiles, and the target's shares of high
    ground and of halo ground are judged against the shares its runs hold in their interpretable
    core outside the target (:func:`magnetic_background`): a percentile leaves a fixed share of
    every run above it, so only a share above that of the run's other ground says the target
    stands out. A run of which the target holds more than half cannot judge it
    (:func:`_holds_most`) and is left out; where no run can, the level is not observed. The
    levels, the runs' shares and the ratios are recorded with the observation. A cell its fit
    held at a bound lies outside the inventory's interpretable mask (``body_inventory._keep``),
    so it is unknown here: neither high nor low (halo) ground, and out of the run's percentiles.
    ``cache`` keeps each run's levels, its high and halo cells and the search tree over the
    runs' high cells between targets, since none of them depends on the target.
    """

    from scipy.spatial import KDTree

    direct_q, low_q = cuts["direct_from_percentile"], cuts["halo_below_percentile"]
    highs_under, lows_under, points, highs, near_high = [], [], [], [], 0
    expected_direct = expected_halo = 0.0
    record: list[dict[str, Any]] = []
    apart: list[dict[str, Any]] = []
    cache = {} if cache is None else cache
    run_keys = []
    for cells in models:
        keep = cells.supported & np.isfinite(cells.value)
        if not keep.any():
            continue
        key = (id(cells), cells.source, *(cuts[name] for name in _MAGNETIC_BACKGROUND))
        if key not in cache:
            found = magnetic_background(cells, cuts)
            cache[key] = (found, _xyz(cells, found.high))
        background, high_xyz = cache[key]
        under = _under(cells, target, keep)
        count = int(under.sum())
        held = count / background.cells
        if _holds_most(count, background.cells):
            apart.append({"model": cells.source, "cells": count, "share_of_run": held})
            continue
        run_keys.append(key)
        highs.append(high_xyz)
        near_high += int(_near(cells, target, background.high, cuts["adjacent_within_m"]).sum())
        if count:
            run_direct, run_halo = background.outside(under)
            highs_under.append(background.high[under])
            lows_under.append(cells.value[under] < background.halo_below)
            points.append(_xyz(cells, under))
            expected_direct += count * run_direct
            expected_halo += count * run_halo
            record.append(
                {
                    "model": cells.source,
                    "direct_from": background.direct_from,
                    "halo_below": background.halo_below,
                    "run_direct_share": run_direct,
                    "run_halo_share": run_halo,
                    "cells": count,
                    "share_of_run": held,
                }
            )
    if not points:
        if apart:
            return _none_judges("magnetic model", apart, "share_of_run", "models_not_judging")
        return _unobserved("no magnetic model interprets the ground under it")
    high_flag, low_flag = np.concatenate(highs_under), np.concatenate(lows_under)
    point = np.concatenate(points)
    support = _covered(target, [point[:, :2]], cuts, high_flag.size, "magnetic models")
    if support is None:
        return _unobserved("the magnetic cells under it see none of its plan")
    direct_share = float(high_flag.mean())
    expected_direct /= high_flag.size
    direct_ratio = _ratio(direct_share, expected_direct)
    measure: dict[str, Any] = {
        "cells": int(high_flag.size),
        "direct_from_percentile": direct_q,
        "halo_below_percentile": low_q,
        "models": record,
        "models_not_judging": apart,
        "direct_share": direct_share,
        "run_direct_share": expected_direct,
        "direct_ratio": direct_ratio,
    }
    sources = tuple(item["model"] for item in record)

    def judged(level: str, reason: str) -> Observation:
        return Observation((level,), reason, measure, support=support, source=sources)

    if direct_ratio >= cuts["direct_from_ratio"]:
        return judged(
            "direct",
            f"{100 * direct_share:.0f} % of {high_flag.size} interpreted cells at or above their "
            f"run's P{direct_q:g}, {direct_ratio:.1f} times the {100 * expected_direct:.0f} % of "
            "the same runs' ground outside it",
        )
    halo = 0
    if sum(len(found) for found in highs) and low_flag.any():
        tree_key = ("high cells", *run_keys)
        if tree_key not in cache:
            cache[tree_key] = KDTree(np.concatenate(highs))
        distance, _ = cache[tree_key].query(
            point[low_flag], k=1, distance_upper_bound=cuts["halo_within_m"]
        )
        halo = int(np.isfinite(distance).sum())
    halo_share = halo / high_flag.size
    expected_halo /= high_flag.size
    halo_ratio = _ratio(halo_share, expected_halo)
    measure.update(halo_share=halo_share, run_halo_share=expected_halo, halo_ratio=halo_ratio)
    if halo_ratio >= cuts["halo_from_ratio"]:
        return judged(
            "halo",
            f"{100 * halo_share:.0f} % of its cells lie below their run's P{low_q:g} within "
            f"{cuts['halo_within_m']:g} m of a high cell, {halo_ratio:.1f} times the "
            f"{100 * expected_halo:.0f} % of the same runs' ground outside it",
        )
    measure["cells_reaching_direct_nearby"] = near_high
    if near_high:
        return judged(
            "adjacent",
            f"{near_high} cells at or above their run's P{direct_q:g} lie within "
            f"{cuts['adjacent_within_m']:g} m; neither high nor halo ground is concentrated "
            f"under it (ratios {direct_ratio:.1f} and {halo_ratio:.1f})",
        )
    return judged(
        "absent",
        f"the models interpret {high_flag.size} cells under it and no high ground lies under "
        "it or nearby",
    )


#: The cut values a run's magnetic background depends on, which key its cache.
_MAGNETIC_BACKGROUND = ("direct_from_percentile", "halo_below_percentile", "halo_within_m")


def _ratio(share: float, expected: float) -> float:
    # A run with no such ground has nothing to compare against; any in the target then stands
    # out without bound.
    if expected > 0:
        return share / expected
    return math.inf if share > 0 else 0.0


def _holds_most(count: int, total: int) -> bool:
    """Whether a target's ``count`` cells are more than half of the ``total`` a model interprets.

    Such a model cannot say whether the target stands out. A target is judged by how many times
    the model's ordinary share of high or chargeable ground it holds, and that ordinary share
    is read in the model's ground outside the target; with most of the model inside the target,
    too little is left outside to stand for ordinary ground. Reading the ordinary share over
    the whole model instead would be no remedy: a target holding the share f of a model can
    hold at most 1/f times the model's own share of anything, so above one half it could never
    reach twice it, whatever lay in it."""

    return 2 * count > total


def _none_judges(what: str, apart: Sequence[Mapping[str, Any]], share: str, key: str):
    """The level is not observed: the target holds most of every model that reaches it
    (``apart``, each with the share of it the target holds under ``share``)."""

    # Shares are written as fractions: the deposit-hypotheses summary prints these reasons and
    # keeps every percentage out, so that none is read as a probability of a deposit.
    held = ", ".join(f"{item[share]:.2f} of {item['model']}" for item in apart)
    return _unobserved(
        f"it holds more than half of the interpreted cells of every {what} that reaches it "
        f"({held}), which leaves too little of their ground outside it to judge it against",
        **{key: list(apart)},
    )


@dataclass(frozen=True)
class MagneticBackground:
    """One magnetic run's levels in its own quantity's unit, and which of its interpretable
    core cells (``cells`` of them) are high (``high``) and which are halo ground (``halo``: low
    and within the halo distance of a high cell)."""

    direct_from: float
    halo_below: float
    high: np.ndarray
    halo: np.ndarray
    cells: int

    def outside(self, under: np.ndarray) -> tuple[float, float]:
        """The shares of the run's interpretable core outside ``under`` (a target's own cells)
        that are high and that are halo ground: the run's ordinary ground, against which the
        target's own shares are judged."""

        rest = self.cells - int(under.sum())
        high = int(self.high.sum()) - int(self.high[under].sum())
        halo = int(self.halo.sum()) - int(self.halo[under].sum())
        return high / rest, halo / rest


def magnetic_background(cells: Cells, cuts: Mapping[str, float]) -> MagneticBackground:
    """The high and low levels of one magnetic run, the declared percentiles of its
    interpretable core cells, and which of those cells are high and which are halo ground. A
    cell is high at or above the high level and above the low one, so a run without contrast,
    whose percentiles coincide, has no high ground."""

    from scipy.spatial import KDTree

    keep = cells.supported & np.isfinite(cells.value)
    values = cells.value[keep]
    direct_from = float(np.percentile(values, cuts["direct_from_percentile"]))
    halo_below = float(np.percentile(values, cuts["halo_below_percentile"]))
    high = keep & (cells.value >= direct_from) & (cells.value > halo_below)
    low = keep & (cells.value < halo_below)
    halo = np.zeros(keep.size, dtype=bool)
    if high.any() and low.any():
        distance, _ = KDTree(_xyz(cells, high)).query(
            _xyz(cells, low), k=1, distance_upper_bound=cuts["halo_within_m"]
        )
        halo[np.flatnonzero(low)[np.isfinite(distance)]] = True
    return MagneticBackground(direct_from, halo_below, high, halo, int(values.size))


def ip_level(
    target: Target,
    models: Sequence[Cells],
    cuts: Mapping[str, float],
    *,
    adjacency: bool = True,
):
    """The chargeability level from the IP models' cells under the target, each cell judged by
    its own fit's chargeable threshold (``deposit_models`` evidence ``ip`` states the rule).

    Each fit's threshold is the 90th percentile of its own constrained cells, so about a tenth
    of every fit's ground is chargeable by construction, and a target holding that share is
    ordinary ground of its fit. As for the magnetic evidence, the target's chargeable share is
    therefore judged against the share its fits hold in their interpretable ground outside the
    target (a 2.5-D line being a fit of its own): chargeable only where it is at least
    ``chargeable_from_ratio`` times that background and at least ``chargeable_minimum_share``.
    A fit of which the target holds more than half cannot judge it (:func:`_holds_most`) and is
    left out; where no fit can, the level is not observed. Nor is it where the fits that judge
    the target see less than ``minimum_coverage`` of its plan (:func:`coverage`); above that the
    observation counts as the share they see. Chargeable ground is conductive or resistive by
    the median resistivity of its cells inside their model's resistivity DOI only.

    Without ``adjacency`` (an area), a target that is not chargeable is not told apart into
    ``adjacent_chargeable`` and ``not_chargeable``: an area of hundreds of cells always holds
    some of its fits' ordinary chargeable ground within reach, its own, so chargeable ground
    near it says nothing. The observation then allows both levels, and the scorer sums them:
    one minus the model's chargeable levels, the catalogue's own rows with no new number.
    """

    charged, ratios, near, cells_seen, record, unjudged, apart = [], [], 0, 0, [], [], []
    seen: list[np.ndarray] = []
    expected = 0.0
    for cells in models:
        if cells.chargeable_mv_v is None or not math.isfinite(cells.chargeable_mv_v):
            unjudged.append(cells.source)
            continue
        keep = cells.supported & np.isfinite(cells.value)
        flag = keep & (cells.value >= cells.chargeable_mv_v)
        under = _under(cells, target, keep)
        count, total = int(under.sum()), int(keep.sum())
        if _holds_most(count, total):
            apart.append({"model": cells.source, "cells": count, "share_of_fit": count / total})
            continue
        near += int(_near(cells, target, flag, cuts["adjacent_within_m"]).sum())
        if not count:
            continue
        background = float(flag.sum() - flag[under].sum()) / (total - count)
        cells_seen += count
        expected += count * background
        record.append(
            {
                "model": cells.source,
                "chargeable_mv_v": cells.chargeable_mv_v,
                "run_chargeable_share": background,
                "cells": count,
                "share_of_fit": count / total,
            }
        )
        charged.append(flag[under])
        seen.append(np.column_stack((cells.x[under], cells.y[under])))
        split = cells.resistivity_split_ohm_m
        if (
            cells.resistivity is not None
            and cells.dc_supported is not None
            and split is not None
            and split > 0
        ):
            # Only a resistivity its own DOI admits can say whether chargeable ground is
            # conductive or resistive; outside it the inversion's resistivity is its starting
            # model or its smoothing, not the ground.
            rho = cells.resistivity[under & flag & cells.dc_supported]
            rho = rho[np.isfinite(rho) & (rho > 0)]
            ratios.append(rho / split)
    if not charged:
        if apart:
            return _none_judges("IP fit", apart, "share_of_fit", "fits_not_judging")
        why = "no IP cell inside its depth of investigation lies under it"
        if unjudged:
            why += f" ({', '.join(unjudged)} record no chargeable threshold)"
        return _unobserved(why)
    share = float(np.concatenate(charged).mean())
    expected /= cells_seen
    ratio = _ratio(share, expected)
    measure: dict[str, Any] = {
        "cells": cells_seen,
        "models": record,
        "fits_not_judging": apart,
        "chargeable_share": share,
        "run_chargeable_share": expected,
        "chargeable_ratio": ratio,
    }
    support = _covered(target, seen, cuts, cells_seen, "IP fits")
    covered = support.covered_share if support is not None else 0.0
    measure["covered_share"] = covered
    if support is None or covered is None or covered < cuts["minimum_coverage"]:
        return _unobserved(
            f"the IP fits that judge it see {100 * (covered or 0.0):.0f} % of its plan within "
            f"{cuts['coverage_within_m']:g} m of a cell they interpret, less than the "
            f"{100 * cuts['minimum_coverage']:.0f} % needed to speak for it",
            **measure,
        )
    sources = tuple(item["model"] for item in record)

    def judged(levels: tuple[str, ...], reason: str) -> Observation:
        return Observation(levels, reason, measure, support=support, source=sources)

    against = (
        f"{100 * share:.0f} % of {cells_seen} cells at or above their fit's chargeable threshold, "
        f"{ratio:.1f} times the {100 * expected:.0f} % of the same fits' ground outside it"
    )
    if ratio >= cuts["chargeable_from_ratio"] and share >= cuts["chargeable_minimum_share"]:
        values = np.concatenate(ratios) if ratios else np.empty(0)
        measure["split_cells"] = int(values.size)
        if not values.size:
            return judged(
                SPLIT_BY_RESISTIVITY,
                f"{against}; no chargeable cell lies inside its model's resistivity DOI, so "
                "conductive or resistive",
            )
        median = float(np.median(values))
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
        f"none of {cells_seen} cells under it, and none nearby, is chargeable",
    )


def resistivity_level(target: Target, models: Sequence[Cells], cuts: Mapping[str, float]):
    """Conductive, resistive or neutral from the joint 3-D models' shells (``deposit_models``
    evidence ``resistivity`` states the rule)."""

    shelled = [
        cells
        for cells in models
        if cells.conductor_ms_m is not None
        and cells.resistivity is not None
        and cells.dc_supported is not None
    ]
    if not shelled:
        return _unobserved("no joint 3-D IP model with a conductor shell was read")
    rho, resistors, sources = [], [], []
    seen: list[np.ndarray] = []
    for cells in shelled:
        assert cells.resistivity is not None and cells.dc_supported is not None
        keep = cells.dc_supported & np.isfinite(cells.resistivity) & (cells.resistivity > 0)
        under = _under(cells, target, keep)
        if not under.any():
            continue
        sources.append(cells.source)
        seen.append(np.column_stack((cells.x[under], cells.y[under])))
        values = cells.resistivity[under]
        rho.append((values, 1000.0 / values >= float(cells.conductor_ms_m or math.inf)))
        if cells.resistor_ohm_m is not None:
            resistors.append(values >= cells.resistor_ohm_m)
        else:
            resistors.append(None)
    if not rho:
        return _unobserved("no joint 3-D model's resistivity DOI reaches the ground under it")
    conductive = np.concatenate([flag for _, flag in rho])
    share = float(conductive.mean())
    measure: dict[str, Any] = {
        "cells": int(conductive.size),
        "models": sources,
        "conductor_shell_share": share,
        "median_ohm_m": float(np.median(np.concatenate([values for values, _ in rho]))),
    }
    support = _covered(target, seen, cuts, int(conductive.size), "joint 3-D models' resistivity")
    if support is None:
        return _unobserved("the resistivity cells under it see none of its plan", **measure)

    def judged(levels: tuple[str, ...], reason: str) -> Observation:
        return Observation(levels, reason, measure, support=support, source=tuple(sources))

    minimum = cuts["shell_minimum_share"]
    if share >= minimum:
        return judged(
            ("conductive",),
            f"{100 * share:.0f} % of {conductive.size} cells lie in their run's conductor shell",
        )
    if any(flag is None for flag in resistors):
        return judged(
            ("resistive", "neutral"),
            f"{100 * share:.0f} % in the conductor shell; the run drew no resistor shell, so "
            "resistive or neutral",
        )
    resistive = float(np.concatenate([flag for flag in resistors if flag is not None]).mean())
    measure["resistor_shell_share"] = resistive
    level = "resistive" if resistive >= minimum else "neutral"
    return judged(
        (level,),
        f"{100 * share:.0f} % in the conductor shell and {100 * resistive:.0f} % in the "
        "resistor shell",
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

    found["magnetic"] = windowed(
        "magnetic",
        inputs.magnetic,
        lambda window, models, cuts: magnetic_level(window, models, cuts, inputs.cache),
    )
    found["ip"] = windowed(
        "ip",
        inputs.ip,
        lambda window, models, cuts: ip_level(window, models, cuts, adjacency=body),
    )
    found["resistivity"] = windowed("resistivity", inputs.ip, resistivity_level)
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

    The likelihood rows say how often a target in general shows each level. A body drawn at its
    model's 90th percentile shows its selection whatever the deposit model: every magnetic body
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


#: The IP levels that split chargeable ground by the resistivity of the same model.
SPLIT_BY_RESISTIVITY = ("chargeable_conductive", "chargeable_resistive")
#: The dependency group the IP and the resistivity form where both read one model's resistivity.
ELECTRICAL = "electrical"


def dependency_group(name: str, observations: Mapping[str, Observation]) -> str:
    """The dependency group of the observation ``name`` among ``observations``: the observations
    of one group are read from the same samples or the same model cells, so together they count
    as one observation, sharing its weight (:func:`weights`).

    - Every suite read in the soils is one group (``geochemistry``), every suite read in the rock
      chips another (``rock_geochemistry``) and every satellite system a third
      (``mineral_system``): the plausible models' suites overlap in their elements and are read
      from the same samples, and the systems from the same pixels, so an area with nothing above
      its fences shows every suite absent at once, and n members scored apart would multiply one
      fact n times over. A laboratory and a pXRF result of the same sample are one result before
      any suite is read (``deposit_sources.prefer_laboratory``).
    - The IP and the resistivity are one group (``electrical``) where the target is chargeable
      and its IP level reads the split: chargeable ground is conductive or resistive by the
      median resistivity of the same model's chargeable cells, which the resistivity evidence
      reads again from that model's shells. Where the IP allows both chargeable levels it read no
      resistivity, and where it is not chargeable it says nothing of the split, so the two count
      apart.
    - Every other kind is a group of its own. The host rock and the intrusion proximity, read
      from the same polygons, are joined by the chain rule (the catalogue's ``given``) rather than
      by a shared weight. Different methods on different samples or cells are taken as
      independent given the deposit model, the naive-Bayes assumption of weights of evidence
      (Bonham-Carter 1994, ch. 9), which Agterberg and Cheng's (2002) test can check.
    """

    if ":" in name:
        return name.split(":", 1)[0]
    if name in ("ip", "resistivity") and _split_by_resistivity(observations):
        return ELECTRICAL
    return name


def _split_by_resistivity(observations: Mapping[str, Observation]) -> bool:
    ip, resistivity = observations.get("ip"), observations.get("resistivity")
    if ip is None or resistivity is None or not ip.scored or not resistivity.scored:
        return False
    levels = set(ip.levels or ())
    return len(levels) == 1 and levels <= set(SPLIT_BY_RESISTIVITY)


def weights(
    compiled: CompiledHypotheses, observations: Mapping[str, Observation]
) -> dict[str, float]:
    """The power each scored observation's likelihood is raised to: its dependency group's
    total weight (1, the rock chips the declared ``rock_family_weight``, so that selective
    sampling of mineralised outcrop supports the soils rather than dominating them) split evenly
    over the group's scored members (:func:`dependency_group`), times the observation's own
    weight, its support's weight times its reliability (:attr:`Observation.weight`). An
    observation not observed, or set aside, is no member of any group and has no weight."""

    totals = {"rock_geochemistry": compiled.cut("geochemistry", "rock_family_weight")}
    members: dict[str, list[str]] = {}
    for name, item in observations.items():
        if item.scored and name in compiled.model.likelihoods:
            members.setdefault(dependency_group(name, observations), []).append(name)
    return {
        name: float(totals.get(group, 1.0)) / len(names) * observations[name].weight
        for group, names in members.items()
        for name in names
    }


def score(
    compiled: CompiledHypotheses,
    observations: Mapping[str, Observation],
    *,
    priors: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """The posterior over the licence's models given what was observed, with every scored
    observation's contribution and dependency group (``groups``), each model's Bayes factor
    against barren ground, and for each kind of evidence the level each model expects.

    Each observation's likelihood is raised to its weight (:func:`weights`); one set aside is
    not scored. The intrusion proximity is scored given the host rock (the catalogue's
    ``given``), so the two count once as their joint probability, and an observation of what a
    body was drawn for is scored given its selection (:func:`given_selection`). ``priors``
    replaces the licence's priors (a deposit-hypotheses run's weights, as the deposit check
    sets a hole against them).

    The Bayes factor of a model is how many times likelier the target's evidence is under it
    than under the barren model, by the drafted likelihoods alone; unlike the posterior it does
    not depend on the priors.
    """

    model = compiled.model if priors is None else replace(compiled.model, priors=dict(priors))
    exponents = weights(compiled, observations)
    scored = hypotheses.posterior(
        model,
        {name: item.levels if item.scored else None for name, item in observations.items()},
        weights=exponents,
        given={name: item.given for name, item in observations.items() if item.given},
    )
    scored["groups"] = {name: dependency_group(name, observations) for name in exponents}
    scored["bayes_factors"] = bayes_factors(scored["log_likelihood"], compiled.barren)
    scored["expected_levels"] = {
        name: {
            key: max(row, key=row.__getitem__)
            for key in model.keys
            for row in (hypotheses.marginal_row(model, name, key),)
        }
        for name in observations
        if name in model.likelihoods
    }
    return scored


def bayes_factors(log_likelihood: Mapping[str, float], barren: str) -> dict[str, float]:
    """Each model's likelihood of the evidence over the barren model's (1 for barren ground)."""

    reference = log_likelihood[barren]
    found = {}
    for key, value in log_likelihood.items():
        difference = value - reference
        if key == barren:
            found[key] = 1.0
        elif math.isnan(difference):
            # Evidence both models rule out compares nothing.
            found[key] = math.nan
        else:
            found[key] = math.exp(difference) if difference < 700.0 else math.inf
    return found
