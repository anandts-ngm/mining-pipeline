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
    "Cells",
    "EvidenceInputs",
    "Geology",
    "Observation",
    "SystemRaster",
    "Target",
    "assemble",
    "barren_from_map",
    "bayes_factors",
    "body_levels",
    "conditioned",
    "family_weights",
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
class Observation:
    """The levels a target shows of one kind of evidence, or ``None`` with why it shows none.

    ``given`` holds the levels the target was selected for, where it was drawn for this kind of
    evidence: the observation is then scored only on what it shows beyond them.
    """

    levels: tuple[str, ...] | None
    reason: str
    measure: Mapping[str, Any] = field(default_factory=dict)
    given: tuple[str, ...] | None = None

    @property
    def observed(self) -> bool:
        return self.levels is not None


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
    if direct_ratio >= cuts["direct_from_ratio"]:
        return Observation(
            ("direct",),
            f"{100 * direct_share:.0f} % of {high_flag.size} interpreted cells at or above their "
            f"run's P{direct_q:g}, {direct_ratio:.1f} times the {100 * expected_direct:.0f} % of "
            "the same runs' ground outside it",
            measure,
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
        return Observation(
            ("halo",),
            f"{100 * halo_share:.0f} % of its cells lie below their run's P{low_q:g} within "
            f"{cuts['halo_within_m']:g} m of a high cell, {halo_ratio:.1f} times the "
            f"{100 * expected_halo:.0f} % of the same runs' ground outside it",
            measure,
        )
    measure["cells_reaching_direct_nearby"] = near_high
    if near_high:
        return Observation(
            ("adjacent",),
            f"{near_high} cells at or above their run's P{direct_q:g} lie within "
            f"{cuts['adjacent_within_m']:g} m; neither high nor halo ground is concentrated "
            f"under it (ratios {direct_ratio:.1f} and {halo_ratio:.1f})",
            measure,
        )
    return Observation(
        ("absent",),
        f"the models interpret {high_flag.size} cells under it and no high ground lies under "
        "it or nearby",
        measure,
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
    left out; where no fit can, the level is not observed.

    Without ``adjacency`` (an area), a target that is not chargeable is not told apart into
    ``adjacent_chargeable`` and ``not_chargeable``: an area of hundreds of cells always holds
    some of its fits' ordinary chargeable ground within reach, its own, so chargeable ground
    near it says nothing. The observation then allows both levels, and the scorer sums them:
    one minus the model's chargeable levels, the catalogue's own rows with no new number.
    """

    charged, ratios, near, cells_seen, record, unjudged, apart = [], [], 0, 0, [], [], []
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
        split = cells.resistivity_split_ohm_m
        if cells.resistivity is not None and split is not None and split > 0:
            rho = cells.resistivity[under & flag]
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
    against = (
        f"{100 * share:.0f} % of {cells_seen} cells at or above their fit's chargeable threshold, "
        f"{ratio:.1f} times the {100 * expected:.0f} % of the same fits' ground outside it"
    )
    if ratio >= cuts["chargeable_from_ratio"] and share >= cuts["chargeable_minimum_share"]:
        values = np.concatenate(ratios) if ratios else np.empty(0)
        if not values.size:
            return Observation(
                ("chargeable_conductive", "chargeable_resistive"),
                f"{against}; no resistivity held, so conductive or resistive",
                measure,
            )
        median = float(np.median(values))
        measure["resistivity_over_split"] = median
        level = "chargeable_conductive" if median < 1.0 else "chargeable_resistive"
        return Observation(
            (level,),
            f"{against}; their median resistivity is {median:.2f} times their model's split",
            measure,
        )
    measure["chargeable_cells_nearby"] = near
    if not adjacency:
        return Observation(
            ("adjacent_chargeable", "not_chargeable"),
            f"not chargeable: under it {against}; an area is read as chargeable or not only, "
            "since the chargeable ground near it is its own ordinary ground",
            measure,
        )
    if near:
        return Observation(
            ("adjacent_chargeable",),
            f"{near} chargeable cells within {cuts['adjacent_within_m']:g} m; under it {against}, "
            "not concentrated enough to call it chargeable",
            measure,
        )
    return Observation(
        ("not_chargeable",),
        f"none of {cells_seen} cells under it, and none nearby, is chargeable",
        measure,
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
    for cells in shelled:
        assert cells.resistivity is not None and cells.dc_supported is not None
        keep = cells.dc_supported & np.isfinite(cells.resistivity) & (cells.resistivity > 0)
        under = _under(cells, target, keep)
        if not under.any():
            continue
        sources.append(cells.source)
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
    minimum = cuts["shell_minimum_share"]
    if share >= minimum:
        return Observation(
            ("conductive",),
            f"{100 * share:.0f} % of {conductive.size} cells lie in their run's conductor shell",
            measure,
        )
    if any(flag is None for flag in resistors):
        return Observation(
            ("resistive", "neutral"),
            f"{100 * share:.0f} % in the conductor shell; the run drew no resistor shell, so "
            "resistive or neutral",
            measure,
        )
    resistive = float(np.concatenate([flag for flag in resistors if flag is not None]).mean())
    measure["resistor_shell_share"] = resistive
    level = "resistive" if resistive >= minimum else "neutral"
    return Observation(
        (level,),
        f"{100 * share:.0f} % in the conductor shell and {100 * resistive:.0f} % in the "
        "resistor shell",
        measure,
    )


# --------------------------------------------------------------------------- surface


def geochemistry_levels(
    footprint,
    samples,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
) -> dict[str, Observation]:
    """Each suite's strength from the judged samples inside ``footprint``.

    ``samples`` holds one row per sample and element with ``population``, ``easting``,
    ``northing``, ``element`` and ``anomalous`` (true, false, or missing where the result cannot
    be judged against its fence, ``deposit_sources.judged_samples``).

    Each population is one medium and one method with a fence of its own, so its share above
    the fence is read on its own and never pooled with another's: a few rock chips of a vein
    are not diluted by the hundreds of soil stations around them. An element is observed in the
    target where some population has ``minimum_samples`` judged results there, and anomalous
    where some such population has ``sample_share`` of them above its fence.
    """

    inside = _inside(
        footprint, samples["easting"].to_numpy(float), samples["northing"].to_numpy(float)
    )
    here = samples[inside & samples["anomalous"].notna().to_numpy()]
    return suite_levels(here, suites, cuts)


def suite_levels(
    judged, suites: Mapping[str, Sequence[str]], cuts: Mapping[str, float]
) -> dict[str, Observation]:
    """Each suite's strength from ``judged``: one row per judged result with ``element``,
    ``population`` and ``anomalous`` (true or false), all from the one target.

    The surface samples inside a footprint and the core readings of one drill hole are judged
    alike: an element is observed where one population has ``minimum_samples`` judged results,
    anomalous where ``sample_share`` of one such population's are, and the suite's level is the
    share of its observed elements that are anomalous.
    """

    counts = judged.groupby(["element", "population"])["anomalous"].agg(["size", "sum"])
    found: dict[str, Observation] = {}
    for key, elements in suites.items():
        table: dict[str, dict[str, dict[str, int]]] = {element: {} for element in elements}
        for (element, population), row in counts.iterrows():
            if element in table:
                table[str(element)][str(population)] = {
                    "judged": int(row["size"]),
                    "anomalous": int(row["sum"]),
                }
        enough = {
            element: {
                name: count
                for name, count in table[element].items()
                if count["judged"] >= cuts["minimum_samples"]
            }
            for element in elements
        }
        observed = [element for element in elements if enough[element]]
        needed = min(int(cuts["minimum_elements"]), len(elements))
        measure: dict[str, Any] = {"elements": table}
        if len(observed) < needed:
            found[key] = _unobserved(
                f"elements with {cuts['minimum_samples']:g} judged results of one population "
                f"inside: {len(observed)} of the {needed} needed",
                **measure,
            )
            continue
        anomalous = [
            element
            for element in observed
            if any(
                count["anomalous"] / count["judged"] >= cuts["sample_share"]
                for count in enough[element].values()
            )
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
        )
    return found


def rock_levels(
    footprint,
    rocks,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
) -> dict[str, Observation]:
    """Each suite's strength in the rock chips inside ``footprint``, at their own population's
    higher percentiles.

    ``rocks`` holds one row per chip and element with ``population``, ``easting``,
    ``northing``, ``element`` and ``moderate`` and ``strong`` (at or above the population's
    moderate and strong percentiles; missing where the result cannot be judged,
    ``deposit_sources.judged_rocks``). A percentile leaves a fixed share of its population above
    it, so an element is strong (moderate) only where one population's chips in the target reach
    the strong (moderate) percentile at ``rock_share_ratio`` times that share.
    """

    inside = _inside(footprint, rocks["easting"].to_numpy(float), rocks["northing"].to_numpy(float))
    here = rocks[inside & rocks["moderate"].notna().to_numpy() & rocks["strong"].notna().to_numpy()]
    return rock_suite_levels(here, suites, cuts)


def rock_suite_levels(
    judged, suites: Mapping[str, Sequence[str]], cuts: Mapping[str, float]
) -> dict[str, Observation]:
    """Each suite's strength from ``judged``: one row per rock chip and element with
    ``population``, ``element``, ``moderate`` and ``strong`` (true or false), all from the one
    target (:func:`rock_levels` states the rule)."""

    here = judged
    counts = here.groupby(["element", "population"])[["moderate", "strong"]].agg(["size", "sum"])
    ratio = cuts["rock_share_ratio"]
    need = {
        "strong": ratio * (1.0 - cuts["rock_strong_percentile"] / 100.0),
        "moderate": ratio * (1.0 - cuts["rock_moderate_percentile"] / 100.0),
    }
    found: dict[str, Observation] = {}
    for key, elements in suites.items():
        table: dict[str, dict[str, dict[str, Any]]] = {element: {} for element in elements}
        for (element, population), row in counts.iterrows():
            judged = int(row[("strong", "size")])
            if element in table and judged >= cuts["minimum_samples"]:
                table[str(element)][str(population)] = {
                    "judged": judged,
                    "moderate_share": int(row[("moderate", "sum")]) / judged,
                    "strong_share": int(row[("strong", "sum")]) / judged,
                }
        observed = [element for element in elements if table[element]]
        needed = min(int(cuts["minimum_elements"]), len(elements))
        measure: dict[str, Any] = {"elements": table, "shares_needed": need}
        if len(observed) < needed:
            found[key] = _unobserved(
                f"elements with {cuts['minimum_samples']:g} judged rock chips of one population "
                f"inside: {len(observed)} of the {needed} needed",
                **measure,
            )
            continue

        reached = {
            level: [
                element
                for element in observed
                if any(item[f"{level}_share"] >= need[level] for item in table[element].values())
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
        )
    return found


def mineral_system_levels(
    footprint, systems: Mapping[str, SystemRaster], cuts: Mapping[str, float]
) -> dict[str, Observation]:
    """Each system's expression inside ``footprint`` against its run's own share."""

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
        found["host_rock"] = Observation(
            allowed,
            ", ".join(f"{name} {100 * share:.0f} %" for name, share in sorted(shares.items())),
            {"shares": shares, "maps": sorted({str(name) for name in rock["map"]})},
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
    target: Target, inputs: EvidenceInputs, compiled: CompiledHypotheses
) -> dict[str, Observation]:
    """Every kind of evidence the compiled hypotheses score, as ``target`` shows it."""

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
    if inputs.samples is not None and len(inputs.samples):
        cuts = compiled.kind_cuts("geochemistry")
        reach = cuts["body_reach_m"] if body else 0.0
        footprint = target.footprint.buffer(reach) if reach else target.footprint
        for key, item in geochemistry_levels(footprint, inputs.samples, suites, cuts).items():
            found[f"geochemistry:{key}"] = item
    else:
        for key in suites:
            found[f"geochemistry:{key}"] = absent("geochemistry", "no geochemistry run was read")
    if inputs.rocks is not None and len(inputs.rocks):
        cuts = compiled.kind_cuts("geochemistry")
        reach = cuts["body_reach_m"] if body else 0.0
        footprint = target.footprint.buffer(reach) if reach else target.footprint
        for key, item in rock_levels(footprint, inputs.rocks, suites, cuts).items():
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
    read = mineral_system_levels(footprint, systems, cuts) if systems else {}
    for key in compiled.systems:
        found[f"mineral_system:{key}"] = read.get(key) or absent(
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
#: The family the IP and the resistivity form where both read one model's resistivity.
ELECTRICAL = "electrical"


def family_weights(
    observations: Mapping[str, Observation], totals: Mapping[str, float] | None = None
) -> dict[str, float]:
    """Each observed family member's share of its family's total weight (1 unless ``totals``
    declares another), split evenly over the family's observed members.

    The suites of the plausible models overlap in their elements and are read from the same
    samples, and the systems in their groups from the same pixels: an area with nothing above
    its fences shows every suite absent at once. Scored one by one, n such members would weigh
    as n independent observations and multiply one fact n times over.

    The IP and the resistivity form one family (``electrical``) where the target is chargeable
    and its IP level reads the split: chargeable ground is conductive or resistive by the
    median resistivity of the same model's chargeable cells, which the resistivity evidence
    reads again from that model's shells (and a chargeable body, scored given its selection,
    shows nothing else of its IP). Where the IP allows both chargeable levels it read no
    resistivity, and where it is not chargeable it says nothing of the split, so the two count
    apart.
    """

    observed: dict[str, list[str]] = {}
    for name, item in observations.items():
        if item.observed and ":" in name:
            observed.setdefault(name.split(":", 1)[0], []).append(name)
    if _split_by_resistivity(observations):
        observed[ELECTRICAL] = ["ip", "resistivity"]
    return {
        name: float((totals or {}).get(family, 1.0)) / len(names)
        for family, names in observed.items()
        for name in names
    }


def _split_by_resistivity(observations: Mapping[str, Observation]) -> bool:
    ip, resistivity = observations.get("ip"), observations.get("resistivity")
    if ip is None or resistivity is None or not ip.observed or not resistivity.observed:
        return False
    levels = set(ip.levels or ())
    return len(levels) == 1 and levels <= set(SPLIT_BY_RESISTIVITY)


def score(compiled: CompiledHypotheses, observations: Mapping[str, Observation]) -> dict[str, Any]:
    """The posterior over the licence's models given what was observed, with every
    observation's contribution, each model's Bayes factor against barren ground, and for each
    kind of evidence the level each model expects.

    The observed members of a family (every suite, read from the same samples; every system,
    read from the same groups; the IP and the resistivity of a chargeable target whose IP reads
    the same model's resistivity) count together as one kind of evidence: each takes the weight
    one over their number, so each model scores their geometric mean (``family_weights``). The
    rock-chip suites count together as the declared ``rock_family_weight`` of one, so that
    selective sampling of mineralised outcrop supports the soils rather than dominating them.
    The intrusion proximity is scored given the host rock (the catalogue's ``given``), so the
    two count once as their joint probability.
    An observation of what a body was drawn for is scored given its selection
    (:func:`given_selection`).

    The Bayes factor of a model is how many times likelier the target's evidence is under it
    than under the barren model, by the drafted likelihoods alone; unlike the posterior it does
    not depend on the priors.
    """

    model = compiled.model
    totals = {"rock_geochemistry": compiled.cut("geochemistry", "rock_family_weight")}
    scored = hypotheses.posterior(
        model,
        {name: item.levels for name, item in observations.items()},
        weights=family_weights(observations, totals),
        given={name: item.given for name, item in observations.items() if item.given},
    )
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
