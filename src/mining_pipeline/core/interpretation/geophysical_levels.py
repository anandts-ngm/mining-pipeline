"""The geophysical evidence of a target, as the catalogue's levels: its magnetic level
(:func:`magnetic_level`, judged against each run's background, :func:`magnetic_background`), its
chargeability (:func:`ip_level`) and its resistivity (:func:`resistivity_level`), each read from
the model cells under and near the target and pooled over the models that see it.

Each is one reader of ``deposit_evidence``, which assembles them with the surface evidence into a
target's observations; their inputs are in the common form of ``evidence_inputs``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.evidence_contract import (
    SPLIT_BY_RESISTIVITY,
    Observation,
    Support,
    unobserved,
)
from mining_pipeline.core.interpretation.evidence_inputs import (
    REPRESENTATION,
    Cells,
    ReadingRule,
    Target,
    cell_xyz,
    inside_footprint,
)
from mining_pipeline.core.interpretation.proximity import (
    halo,
    high_ground,
    low_ground,
    within_cubes,
)

__all__ = [
    "MagneticBackground",
    "PlanShare",
    "coverage",
    "coverage_bounds",
    "ip_level",
    "magnetic_background",
    "magnetic_level",
    "resistivity_level",
]


# --------------------------------------------------------------------------- shared geometry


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
    selected[selected] = inside_footprint(target.footprint, cells.x[selected], cells.y[selected])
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
    """The cells of ``mask`` within ``distance`` of the target. For a body, a model cell's centre
    counts where it lies within ``distance`` of one of the body's own cubes, in three dimensions,
    the distance measured to the cube itself (``proximity.within_cubes``), so a centre off a
    cube's edge or corner counts as one off its face does. Until the owner's decision of
    15 December 2026 a sphere of ``distance`` plus half a cell about each cube's centre stood for
    it, which falls short of the cube off its edges and corners by up to 0.37 of a cell (audit
    finding GEO-06). An area's cells are those within ``distance`` of its footprint in plan and
    of its depths below ground, since an area is itself a slab that follows the ground."""

    if target.points is not None and cells.z is not None:
        half = target.cell_m / 2.0
        selected = mask.copy()
        # A centre within the distance of a cube lies within the distance plus the cube's
        # half-diagonal of its centre in plan, so this cheap plan test drops none of them.
        selected[selected] = _within(
            target.footprint, cells.x[selected], cells.y[selected], distance + half * math.sqrt(3)
        )
        selected[selected] = within_cubes(
            cell_xyz(cells, selected), np.asarray(target.points, float), half, distance
        )
        return selected
    in_depth = (cells.depth >= target.depth_from_m - distance) & (
        cells.depth <= target.depth_to_m + distance
    )
    selected = mask & in_depth
    selected[selected] = _within(target.footprint, cells.x[selected], cells.y[selected], distance)
    return selected


def coverage(footprint, xy: np.ndarray, within: float, *, exact: bool = False) -> float:
    """The share of ``footprint``'s plan within ``within`` of a cell of ``xy`` (plan positions
    of the cells a reader judged under it): the share of the target the source sees.

    The footprint is sampled on a square lattice of half ``within``, so that every point of it
    lies within a third of ``within`` of a sample; a footprint too thin to hold a lattice point
    is sampled at its representative point, so a thin footprint's share is 0 or 1 and turns
    with its bearing (audit HYP-11). ``exact`` (an alternative off by default) measures the
    area instead (:func:`exact_coverage`). Cells at the same plan position are one position:
    the share is the same and the geometry is not repeated."""

    import shapely
    from scipy.spatial import KDTree

    if not len(xy) or footprint is None or footprint.is_empty:
        return 0.0
    xy = np.unique(np.asarray(xy, dtype=float).reshape(-1, 2), axis=0)
    if exact:
        return exact_coverage(footprint, xy, within)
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


#: The sides of the polygons :func:`coverage_bounds` stands for each disc, first and at most.
#: The polygons inscribed in and circumscribed about a disc of 256 sides differ in area by
#: 0.015 % of the disc, but clipped by a footprint they can differ by all of it (two islands
#: lying 3 mm inside a 100 m disc between two vertices read 75 % for 100 %; the review of
#: 16 December 2026), so the sides are quadrupled until the bounds agree.
DISC_SIDES = 256
DISC_SIDES_MOST = 16384
#: How far apart, as shares of the plan, the bounds may stay for the share to be resolved
#: (judgement: a tenth of a percent of the plan, a hundredth of the weight any observation
#: below full support already loses; the share is a power on the observation's likelihood).
COVERAGE_RESOLVED = 1e-3


@dataclass(frozen=True)
class PlanShare:
    """The share of a footprint's plan within reach of a set of points, bounded: ``lower``
    under the discs' inscribed polygons of ``sides`` sides and ``upper`` under their
    circumscribed ones, between which the true share lies."""

    lower: float
    upper: float
    sides: int

    @property
    def share(self) -> float:
        return (self.lower + self.upper) / 2.0

    @property
    def resolved(self) -> bool:
        return self.upper - self.lower <= COVERAGE_RESOLVED

    def record(self) -> dict[str, Any]:
        return {
            "lower": self.lower,
            "upper": self.upper,
            "disc_sides": self.sides,
            "resolved": self.resolved,
        }


def coverage_bounds(footprint, xy: np.ndarray, within: float) -> PlanShare:
    """The share of ``footprint``'s area within ``within`` of a point of ``xy``, bounded below
    and above by each disc's inscribed and circumscribed polygon, from :data:`DISC_SIDES` sides
    quadrupled until the bounds lie within :data:`COVERAGE_RESOLVED` of each other, or at
    :data:`DISC_SIDES_MOST` sides left unresolved. Points farther than ``within`` from the
    footprint cannot reach it and are left out; points at one position count once. This is a
    numerical approximation of an area, its error bounded by the two polygons."""

    import shapely

    points = np.unique(np.asarray(xy, dtype=float).reshape(-1, 2), axis=0)
    area = float(footprint.area)
    near = points[shapely.dwithin(footprint, shapely.points(points), within)]
    if not len(near) or area <= 0:
        return PlanShare(0.0, 0.0, 0)
    sides = DISC_SIDES
    while True:
        shares = [
            min(
                1.0,
                float(
                    shapely.intersection(
                        footprint,
                        shapely.union_all(
                            shapely.buffer(shapely.points(near), radius, quad_segs=sides // 4)
                        ),
                    ).area
                )
                / area,
            )
            for radius in (within, within / math.cos(math.pi / sides))
        ]
        found = PlanShare(shares[0], shares[1], sides)
        if found.resolved or sides >= DISC_SIDES_MOST:
            return found
        sides *= 4


def exact_coverage(footprint, xy: np.ndarray, within: float) -> float:
    """The share of ``footprint``'s area within ``within`` of a point of ``xy``: the middle of
    its bounds (:func:`coverage_bounds`), which an observation records beside it
    (:func:`_covered`)."""

    return coverage_bounds(footprint, xy, within).share


def _covered(
    target: Target,
    xy: Sequence[np.ndarray],
    cuts: Mapping[str, float],
    cells: int,
    what: str,
    exact: bool = False,
) -> Support | None:
    """The support of a level read from ``cells`` model cells at the plan positions ``xy``: the
    share of the target's plan they see, which the observation counts as (a power prior whose
    weight is that share; Ibrahim and Chen 2000), however small. ``None`` where they see none
    of it."""

    seen = np.concatenate(xy) if xy else np.empty((0, 2))
    bounds = None
    if exact and len(seen) and target.footprint is not None and not target.footprint.is_empty:
        bounds = coverage_bounds(target.footprint, seen, cuts["coverage_within_m"])
        share = bounds.share
    else:
        share = coverage(target.footprint, seen, cuts["coverage_within_m"])
    if share <= 0:
        return None
    measured = (
        ""
        if bounds is None
        else f" (measured as an area between {100 * bounds.lower:.2f} % and "
        f"{100 * bounds.upper:.2f} % on polygons of {bounds.sides} sides"
        + ("" if bounds.resolved else ", unresolved at the most sides tried")
        + ")"
    )
    return Support(
        count=float(cells),
        unit="cells",
        weight=share,
        covered_share=share,
        basis=(
            f"the {what} see {100 * share:.0f} % of its plan within "
            f"{cuts['coverage_within_m']:g} m of a cell they interpret{measured}, and it "
            "counts as that share of one observation"
        ),
    )


# --------------------------------------------------------------------------- one representation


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
    plan = coverage(target.footprint, xy, cuts["coverage_within_m"], exact=rule.exact_coverage)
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


def _nearby(
    reads, target: Target, flag: Callable[[Cells], np.ndarray], judging, cuts
) -> list[dict[str, Any]]:
    """Each model with cells ``flag`` marks within ``adjacent_within_m`` of the target, with how
    many and the readings it was fitted to: the models that supply an ``adjacent`` level,
    whether or not any of their cells lies under the target (audit HYP-09)."""

    found = []
    for cells, _ in reads:
        count = int(
            _near(
                cells, target, flag(cells) & cells.owned(judging), cuts["adjacent_within_m"]
            ).sum()
        )
        if count:
            found.append({"model": cells.source, "cells": count, "readings": list(cells.readings)})
    return found


def _with_nearby(
    named: tuple[str, ...], nearby: Sequence[dict[str, Any]], key: str = "readings"
) -> tuple[str, ...]:
    """``named`` (the scored models, or their readings) with those of the models that supplied
    an adjacent level (:func:`_nearby`): a model counted beside the target is one of the
    sources of what it supplied, so its readings group it with every other reading of them."""

    extra = [
        value for item in nearby for value in (item[key] if key == "readings" else [item[key]])
    ]
    found = tuple(dict.fromkeys([*named, *extra]))
    return tuple(sorted(found)) if key == "readings" else found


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
    rule: ReadingRule | None = None,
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
    held at a bound lies outside the inventory's interpretable mask (``inventory_volumes.kept_cells``),
    so it is unknown here: neither high nor low (halo) ground, and out of the run's percentiles.

    With ``rule.ground_weighting`` every share is a share of ground: within a run each cell
    counts by its volume, and the runs are pooled by the share of the target's plan each sees;
    without it, the method of record, every cell counts once (:class:`ReadingRule`). A place two
    runs of one survey both interpret is read from the run that owns it, where a rule gives it
    one (``evidence_ownership.one_per_place``), the other's reading recorded beside it
    (``Observation.representation``). Halo ground is a run's own low ground near its own high
    ground, in three dimensions (``proximity.halo``). ``cache`` keeps each run's levels and its
    high and halo cells between targets, since none of them depends on the target.
    """

    rule = rule or ReadingRule()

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
    nearby = _nearby(reads, target, lambda cells: backgrounds[cells.source][0].high, judging, cuts)
    near_high = sum(item["cells"] for item in nearby)
    if not scored:
        if apart:
            return _none_judges("magnetic model", apart, "share_of_run", "models_not_judging", rule)
        return unobserved("no magnetic model interprets the ground under it")
    count = sum(part.count for part in scored)
    support = _covered(
        target, [part.xy() for part in scored], cuts, count, "magnetic models",
        rule.exact_coverage,
    )  # fmt: skip
    if support is None:
        return unobserved("the magnetic cells under it see none of its plan")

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

    def judged(level: str, reason: str, beside: Sequence[dict[str, Any]] = ()) -> Observation:
        return Observation(
            (level,), reason, measure, support=support,
            source=_with_nearby(sources, beside, "model"),
            representation=representation, readings=_with_nearby(_read_from(scored), beside),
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
    measure["nearby_models"] = nearby
    if near_high:
        return judged(
            "adjacent",
            f"{near_high} cells at or above their run's P{direct_q:g} lie within "
            f"{cuts['adjacent_within_m']:g} m; neither high ground nor low ground beside it is "
            f"concentrated under it (ratios {direct_ratio:.1f} and {halo_ratio:.1f})",
            nearby,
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
    return unobserved(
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
    cells: Cells, cuts: Mapping[str, float], rule: ReadingRule | None = None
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

    rule = rule or ReadingRule()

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
    high = high_ground(cells.value, keep, direct_from, halo_below)
    beside = high_ground(cells.value, keep, halo_high, halo_below)
    low = low_ground(cells.value, keep, halo_below)
    found = halo(cell_xyz(cells), beside, low, cuts["halo_within_m"])
    return MagneticBackground(
        direct_from, halo_high, halo_below, high, found, int(keep.sum()), weight
    )


def ip_level(
    target: Target,
    models: Sequence[Cells],
    cuts: Mapping[str, float],
    *,
    adjacency: bool = True,
    rule: ReadingRule | None = None,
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
    where a rule gives it one (``evidence_ownership.one_per_place``), the other's reading
    recorded beside it (``Observation.representation``).

    Without ``adjacency`` (an area), a target that is not chargeable is not told apart into
    ``adjacent_chargeable`` and ``not_chargeable``: an area of hundreds of cells always holds
    some of its fits' ordinary chargeable ground within reach, its own, so chargeable ground
    near it says nothing. The observation then allows both levels, and the scorer sums them:
    one minus the model's chargeable levels, the catalogue's own rows with no new number.
    """

    rule = rule or ReadingRule()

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
    nearby = _nearby(reads, target, lambda cells: fits[cells.source][1], judging, cuts)
    near = sum(item["cells"] for item in nearby)
    if not scored:
        if apart:
            return _none_judges("IP fit", apart, "share_of_fit", "fits_not_judging", rule)
        why = "no IP cell inside its depth of investigation lies under it"
        if unjudged:
            why += f" ({', '.join(unjudged)} record no chargeable threshold)"
        return unobserved(why)
    count = sum(part.count for part in scored)
    support = _covered(
        target, [part.xy() for part in scored], cuts, count, "IP fits", rule.exact_coverage
    )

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
        return unobserved(
            f"the IP fits that judge it see {100 * (covered or 0.0):.0f} % of its plan within "
            f"{cuts['coverage_within_m']:g} m of a cell they interpret, less than the "
            f"{100 * cuts['minimum_coverage']:.0f} % needed to speak for it",
            **measure,
        )
    if support is None:
        return unobserved("the IP cells under it see none of its plan")
    sources = tuple(part.cells.source for part in scored)
    representation = _representation(
        scored,
        unscored,
        lambda parts: "chargeable" if chargeable(parts)[3] else "not chargeable",
    )

    def judged(
        levels: tuple[str, ...], reason: str, beside: Sequence[dict[str, Any]] = ()
    ) -> Observation:
        return Observation(
            levels, reason, measure, support=support, source=_with_nearby(sources, beside, "model"),
            representation=representation, readings=_with_nearby(_read_from(scored), beside),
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
    measure["nearby_fits"] = nearby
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
            nearby,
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
    rule: ReadingRule | None = None,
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
    read once where a rule gives it to one (``evidence_ownership.one_per_place``)."""

    rule = rule or ReadingRule()

    from mining_pipeline.core.ip.section_products import weighted_percentile

    shelled = [cells for cells in models if cells.conductor_ms_m is not None]
    if not shelled:
        return unobserved("no joint 3-D model with a conductor shell was read")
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
        return unobserved(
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
        target, [part.xy() for part in scored], cuts, count, "joint 3-D models' resistivity",
        rule.exact_coverage,
    )  # fmt: skip
    if support is None:
        return unobserved("the resistivity cells under it see none of its plan", **measure)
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
