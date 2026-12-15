"""Licence-wide maps of the deposit models: at every cell of a grid, how strongly the evidence
around the cell supports each model, by the deposit catalogue's own likelihoods.

A level of the catalogue's evidence is a property of a target's ground judged against the ground
outside it (a share of high magnetic cells against the run's share elsewhere, a share of soil
results above their fences, a share of a system's cells reaching its minimum), so it cannot be
read in one cell. Each cell is therefore scored as the centre of a window: a disc of the declared
radius treated exactly as a detail area is (``deposit_evidence.assemble``), with the same rules,
the same cut values and the same likelihood rows, and no number of its own. A map is the area
ranking of a window moved across the licence. Windows of neighbouring cells overlap, so the map
is smooth at the scale of the window and neighbouring cells share their evidence.

A surface population is read over a window of its own where its stations lie farther apart than
the map's window can follow (:func:`surface_reach`). A suite is read in a population only where
the window holds the catalogue's ``minimum_samples`` of its results, and a window narrower than
the station grid holds that many only where it happens to fall between enough stations: over a
grid of 267 m a 250 m window holds three stations near the middle of each grid square and fewer
elsewhere, and the population's evidence would switch on and off in a lattice that is the
sampling's, not the ground's. Each soil population is therefore read within the smallest radius at
which a window anywhere on a square grid of its station spacing holds that many stations
(:func:`lattice_reach`, geometry: for three stations the midpoint of a grid edge, half the
square root of five spacings from its third station), and never within less than the map's
window; rock chips, taken where rock crops out rather than on a grid, keep the window. The spacing is measured to the third nearest station (the minimum's), which on a square
grid is the spacing and on a rectangular one (up to twice as long as wide) its longer side. Beyond its outer stations such a
window holds the minimum only within about half a spacing, so the population's evidence stops
where its sampling does.

Evidence a window does not show is left out (``deposit_evidence``), so a family that observes
nothing there neither raises nor lowers any model; :func:`decompose` records which families
scored each cell. Every observation is weighed as the area ranking weighs it, by the evidence
contract's one rule (``evidence_contract.weights``): its dependency group's share, its support
and its reliability. An observation without a reliability (the satellite systems') is set aside
in a map as in the area ranking. A map reads exactly the evidence the area ranking reads, from
the same readers, and nothing else: cells no inverted magnetic model interprets are not
observed by the magnetic family, since no 2-D grid of a licence is qualified to score.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import deposit_evidence as evidence
from mining_pipeline.core.interpretation import evidence_contract
from mining_pipeline.core.interpretation.deposit_hypotheses import (
    context_of,
    observation_likelihood,
)
from mining_pipeline.core.interpretation.deposit_models import CompiledHypotheses
from mining_pipeline.core.interpretation.evidence_inputs import AREA, EvidenceInputs, Target

__all__ = [
    "FAMILIES",
    "DepositRanking",
    "MapGrid",
    "MapValues",
    "Scores",
    "SurfaceReach",
    "decompose",
    "evaluate",
    "family_of",
    "lattice_neighbour",
    "lattice_reach",
    "surface_reach",
    "window",
]

#: The families of evidence a map reads, each with the kinds of the catalogue it holds, in the
#: order the coverage records them. A body's shape, size and depth are never shown by a window.
FAMILIES: dict[str, tuple[str, ...]] = {
    "magnetics": ("magnetic",),
    "chargeability": ("ip",),
    "resistivity": ("resistivity",),
    "soils": ("geochemistry",),
    "rock_chips": ("rock_geochemistry",),
    "geology": ("host_rock", "intrusion_proximity"),
    "satellite": ("mineral_system",),
}
_FAMILY_OF_KIND = {kind: family for family, kinds in FAMILIES.items() for kind in kinds}
#: How finely a window's circle is drawn: segments per quarter circle.
_QUARTER_SEGMENTS = 16


def lattice_reach(count: int) -> float:
    """The smallest radius, in station spacings, at which a disc centred anywhere on an endless
    square grid of stations holds at least ``count`` of them: the largest distance from any point
    to its ``count``-th nearest station. Found on the grid's fundamental triangle (one eighth of
    a square, which its symmetry repeats), sampled every 1/128 of a spacing with its corners and
    edge midpoints among the points: for 1 station the largest lies at the square's centre
    (0.71), for 2 at a station (1.0), for 3 at the midpoint of a grid edge (half the square root
    of five, 1.12)."""

    if count < 1:
        raise ValueError("a window must hold at least one station")
    steps = 64
    u = np.linspace(0.0, 0.5, steps + 1)
    x, y = np.meshgrid(u, u)
    keep = y <= x + 1e-12
    points = np.column_stack((x[keep], y[keep]))
    lattice = _unit_grid(count)
    distance = np.sqrt(((points[:, None, :] - lattice[None, :, :]) ** 2).sum(axis=2))
    return float(np.sort(distance, axis=1)[:, count - 1].max())


def lattice_neighbour(count: int) -> float:
    """The distance, in station spacings, from a station of an endless square grid to its
    ``count``-th nearest other station: one for the first four, the square root of two for the
    next four."""

    lattice = _unit_grid(count)
    return float(np.sort(np.hypot(lattice[:, 0], lattice[:, 1]))[count])


def _unit_grid(count: int) -> np.ndarray:
    span = int(math.ceil(math.sqrt(count))) + 2
    offsets = np.arange(-span, span + 1, dtype=float)
    return np.array([(a, b) for a in offsets for b in offsets])


@dataclass(frozen=True)
class SurfaceReach:
    """How far about each cell one surface population is read: its distinct station positions,
    its spacing (the median distance from a station to its ``held``-th nearest other station;
    ``None`` with too few stations), and the radius, the larger of the map's window and the
    spacing times ``spacings`` (:func:`lattice_reach` over :func:`lattice_neighbour` of the
    catalogue's ``minimum_samples``)."""

    population: str
    role: str
    stations: int
    spacing_m: float | None
    radius_m: float
    set_by: str
    held: int = 3
    spacings: float = 0.0

    def record(self) -> dict[str, Any]:
        return {
            "population": self.population,
            "role": self.role,
            "stations": self.stations,
            "minimum_held": self.held,
            "neighbour_spacing_m": self.spacing_m,
            "reach_in_spacings": self.spacings,
            "radius_m": self.radius_m,
            "set_by": self.set_by,
        }


def surface_reach(frame, role: str, radius_m: float, minimum: float) -> dict[str, SurfaceReach]:
    """Each population of ``frame`` (judged soils or rock chips, one row per result with
    ``population``, ``easting`` and ``northing``) with the radius it is read within: a soil
    population's grid sets it where the grid is wider than the window; rock chips keep the
    window.

    The spacing is measured to the ``minimum``-th nearest station rather than the nearest, so a
    grid closer along one side than the other is read at its longer side: a window anywhere on
    a rectangular grid whose longer side is under twice its shorter holds three stations within
    half the square root of five of its longer side, as on a square grid of that side. Lines
    farther apart than that are read at twice their station interval and keep gaps between
    them."""

    from scipy.spatial import KDTree

    found: dict[str, SurfaceReach] = {}
    if frame is None or not len(frame):
        return found
    held = max(1, math.ceil(minimum))
    factor = lattice_reach(held) / lattice_neighbour(held)
    for population, rows in frame.groupby("population", sort=True):
        xy = np.unique(rows[["easting", "northing"]].to_numpy(float), axis=0)
        xy = xy[np.isfinite(xy).all(axis=1)]
        spacing = None
        if len(xy) > held:
            distance, _ = KDTree(xy).query(xy, k=held + 1)
            spacing = float(np.median(distance[:, held]))
        # Rock chips are taken where rock crops out, not on a grid, so the grid's geometry gives
        # them no radius: chips hundreds of metres apart are not a population to be read
        # between them, and they keep the map's window.
        reach = factor * spacing if spacing is not None and role == "soil" else 0.0
        found[str(population)] = SurfaceReach(
            population=str(population),
            role=role,
            stations=int(len(xy)),
            spacing_m=spacing,
            radius_m=float(max(radius_m, reach)),
            set_by="station spacing" if reach > radius_m else "map window",
            held=held,
            spacings=factor,
        )
    return found


class _Stations:
    """The results of one surface frame by population, found by distance from a cell centre:
    each population's within its own radius."""

    def __init__(self, frame, reach: Mapping[str, SurfaceReach]):
        from scipy.spatial import KDTree

        self.frame = frame.reset_index(drop=True)
        self.parts = []
        for population, rows in self.frame.groupby("population", sort=True):
            xy = rows[["easting", "northing"]].to_numpy(float)
            finite = np.isfinite(xy).all(axis=1)
            if finite.any():
                index = rows.index.to_numpy()[finite]
                tree = KDTree(xy[finite])
                # A station exactly at the radius (a regular grid's edge midpoint) is held, not
                # lost to the last bit of rounding in its distance.
                radius = reach[str(population)].radius_m * (1.0 + 1e-9)
                self.parts.append((tree, index, radius))

    def near(self, x: float, y: float):
        chosen = [
            index[np.asarray(tree.query_ball_point((x, y), radius), dtype=np.int64)]
            for tree, index, radius in self.parts
        ]
        rows = np.sort(np.concatenate(chosen)) if chosen else np.empty(0, dtype=np.int64)
        return self.frame.iloc[rows]


def _stations(frame, reach: Mapping[str, SurfaceReach]) -> _Stations | None:
    return _Stations(frame, reach) if frame is not None and len(frame) else None


def family_of(name: str) -> str | None:
    """The family an observation (``magnetic``, ``geochemistry:<model>``, ...) belongs to."""

    return _FAMILY_OF_KIND.get(name.split(":", 1)[0])


@dataclass(frozen=True)
class MapGrid:
    """A north-up grid of ``cell_m`` cells whose corner lies on a multiple of the cell, so that
    maps of one licence at one cell size share their cells. ``inside`` marks the cells whose
    centres lie inside the licence; only they are scored. Row 0 is the northern edge."""

    epsg: int
    west: float
    north: float
    cell_m: float
    inside: np.ndarray

    @property
    def shape(self) -> tuple[int, int]:
        rows, columns = self.inside.shape
        return int(rows), int(columns)

    @property
    def transform(self):
        from affine import Affine

        return Affine(self.cell_m, 0.0, self.west, 0.0, -self.cell_m, self.north)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        rows, columns = self.shape
        return (
            self.west,
            self.north - rows * self.cell_m,
            self.west + columns * self.cell_m,
            self.north,
        )

    @classmethod
    def over(cls, boundary, cell_m: float, epsg: int) -> MapGrid:
        import shapely

        if not math.isfinite(cell_m) or cell_m <= 0:
            raise ValueError("the map's cell must be a positive length")
        west, south, east, north = boundary.bounds
        west = math.floor(west / cell_m) * cell_m
        south = math.floor(south / cell_m) * cell_m
        east = math.ceil(east / cell_m) * cell_m
        north = math.ceil(north / cell_m) * cell_m
        columns, rows = round((east - west) / cell_m), round((north - south) / cell_m)
        x = west + (np.arange(columns) + 0.5) * cell_m
        y = north - (np.arange(rows) + 0.5) * cell_m
        xx, yy = np.meshgrid(x, y)
        inside = shapely.contains_xy(boundary, xx, yy)
        if not inside.any():
            raise ValueError("no cell centre of the map lies inside the licence")
        return cls(int(epsg), float(west), float(north), float(cell_m), inside)

    def centres(self) -> tuple[np.ndarray, np.ndarray]:
        """The centres of the scored cells, row by row from the north."""

        rows, columns = np.nonzero(self.inside)
        return (
            self.west + (columns + 0.5) * self.cell_m,
            self.north - (rows + 0.5) * self.cell_m,
        )

    def positions(self) -> np.ndarray:
        """Each grid cell's place among the scored cells (row-major), -1 where not scored."""

        found = np.full(self.inside.size, -1, dtype=np.int64)
        found[self.inside.ravel()] = np.arange(int(self.inside.sum()))
        return found.reshape(self.shape)

    def cell_of(self, x, y) -> tuple[np.ndarray, np.ndarray]:
        """The row and column holding each point, -1 for both where it lies off the grid."""

        x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        rows, columns = self.shape
        row = np.floor((self.north - y) / self.cell_m).astype(np.int64)
        column = np.floor((x - self.west) / self.cell_m).astype(np.int64)
        off = (row < 0) | (row >= rows) | (column < 0) | (column >= columns)
        return np.where(off, -1, row), np.where(off, -1, column)

    def spread(self, values: np.ndarray, fill: float = math.nan) -> np.ndarray:
        """``values`` of the scored cells laid on the grid, ``fill`` elsewhere."""

        found = np.full(self.inside.shape, fill, dtype=np.result_type(values, np.float32))
        found[self.inside] = values
        return found


def window(x: float, y: float, radius_m: float):
    """The disc a cell's evidence is read over."""

    import shapely

    return shapely.Point(x, y).buffer(radius_m, quad_segs=_QUARTER_SEGMENTS)


def _area_at(x: float, y: float, areas: Sequence[tuple[str, Any]]) -> str | None:
    import shapely

    return next((name for name, shape in areas if shapely.contains_xy(shape, x, y)), None)


def evaluate(
    grid: MapGrid,
    inputs: EvidenceInputs,
    compiled: CompiledHypotheses,
    *,
    radius_m: float,
    depth_from_m: float = 0.0,
    areas: Sequence[tuple[str, Any]] = (),
    reach: Mapping[str, SurfaceReach] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, evidence_contract.Observation]]:
    """Every scored cell's observations, in the order of :meth:`MapGrid.centres`.

    Each cell's window is a target of the area kind (``evidence_inputs.AREA``) from
    ``depth_from_m`` down, belonging to the detail area its centre lies in (whose own maps
    then give its host rock), and is read by ``deposit_evidence.assemble``, the soils and rock
    chips being each population's results within its own radius of the cell (``reach``, from
    :func:`surface_reach` where not given).
    """

    if not math.isfinite(radius_m) or radius_m <= 0:
        raise ValueError("the window radius must be a positive length")
    xs, ys = grid.centres()
    if reach is None:
        minimum = compiled.cut("geochemistry", "minimum_samples")
        reach = {
            **surface_reach(inputs.samples, "soil", radius_m, minimum),
            **surface_reach(inputs.rocks, "rock chip", radius_m, minimum),
        }
    soils = _stations(inputs.samples, reach)
    rocks = _stations(inputs.rocks, reach)
    found = []
    for index, (x, y) in enumerate(zip(xs, ys, strict=True)):
        name = _area_at(float(x), float(y), areas)
        target = Target(
            f"cell:{index}", AREA, f"cell {index}", name,
            window(float(x), float(y), radius_m), float(depth_from_m), math.inf,
        )  # fmt: skip
        here_soils = here_rocks = None
        if soils is not None:
            here_soils = soils.near(float(x), float(y))
            here_soils = here_soils[here_soils["anomalous"].notna().to_numpy()]
        if rocks is not None:
            here_rocks = evidence.judged_chips(rocks.near(float(x), float(y)), inputs.rule)
        observations = evidence.assemble(target, inputs, compiled, surface=(here_soils, here_rocks))
        found.append(observations)
        if progress is not None:
            progress(index + 1, len(xs))
    return found


@dataclass
class Scores:
    """Every scored cell's evidence as log-likelihoods, by family.

    ``families`` holds, per family, each model's weighted log-likelihood of what the family
    scored at each cell (models by cells; zero where it scored nothing), ``observed`` marks the
    cells each family scored, ``family_weight`` the weight its observations carried together
    there (``evidence_contract.weights``), ``set_aside`` the cells where it observed something
    it holds no reliability for (``evidence_contract.SET_ASIDE``), and ``levels`` the levels each
    scored observation showed, per cell.
    """

    models: tuple[str, ...]
    barren: str
    priors: np.ndarray
    families: dict[str, np.ndarray]
    observed: dict[str, np.ndarray]
    family_weight: dict[str, np.ndarray] = field(default_factory=dict)
    set_aside: dict[str, np.ndarray] = field(default_factory=dict)
    levels: list[dict[str, tuple[str, ...]]] = field(default_factory=list)

    @property
    def cells(self) -> int:
        return int(next(iter(self.observed.values())).size)

    def log_likelihood(self, cells: np.ndarray | slice = slice(None)) -> np.ndarray:
        """Each model's log-likelihood of the evidence at ``cells`` (models by cells): an index
        array, a mask or a slice, the shape that of the cells it selects. Without a family the
        evidence is neutral, zero in every selected cell."""

        total = sum((values[:, cells] for values in self.families.values()), start=np.zeros(1))
        shape = (len(self.models), np.arange(self.cells)[cells].size)
        return np.broadcast_to(total, shape).copy()

    def against_barren(self, log_likelihood: np.ndarray) -> np.ndarray:
        """log10 of each model's weighted support ratio against barren ground."""

        barren = log_likelihood[self.models.index(self.barren)]
        with np.errstate(invalid="ignore"):
            return (log_likelihood - barren) / math.log(10.0)

    def against_others(self, log_likelihood: np.ndarray) -> np.ndarray:
        """log10 of each model's support ratio against all the other models together, each
        weighted by its prior: how many times likelier the evidence is under the model than
        under the licence's other explanations, barren ground among them."""

        from scipy.special import logsumexp

        with np.errstate(divide="ignore"):
            weighted = np.log(self.priors)[:, None] + log_likelihood
        found = np.empty_like(log_likelihood)
        for index in range(len(self.models)):
            others = np.delete(weighted, index, axis=0)
            prior = np.delete(self.priors, index).sum()
            with np.errstate(invalid="ignore", divide="ignore"):
                found[index] = log_likelihood[index] - (logsumexp(others, axis=0) - np.log(prior))
        return found / math.log(10.0)

    def deposits_against_barren(self, log_likelihood: np.ndarray) -> np.ndarray:
        """log10 of the support ratio of the licence's deposit models together against barren
        ground: the evidence's likelihood under the deposit models, each weighted by its share of
        their priors, over its likelihood under barren ground. It is barren ground's factor
        against the others (:meth:`against_others`) turned over, so it reads on the scale of
        every model's map, and it leaves out the prior odds of barren ground; the posterior odds
        of the deposit models together are it times those prior odds."""

        return -self.against_others(log_likelihood)[self.models.index(self.barren)]

    def deposit_ranking(self, log_likelihood: np.ndarray) -> DepositRanking:
        """The deposit models ranked first and second at each cell with barren ground left out,
        as :meth:`weights` ranks the models (by prior times likelihood; a tie goes to the
        earlier model, as ``numpy.argmax`` gives it), and log10 of the first's relative weight
        over the second's. It is read from the logarithms of prior times likelihood, never from
        the weights themselves, so two models far below barren ground are still told apart. A
        deposit model the evidence or its prior rules out (a weight of exactly zero) is ranked
        nowhere: the first is -1 where every deposit model is ruled out, the second -1 where at
        most one is not. The ratio is NaN without a first or without a second: a single model
        left has nothing to stand above, so no separation is measured there (audit MAP-03), as in
        a licence of one deposit model."""

        deposits = np.array(
            [index for index, model in enumerate(self.models) if model != self.barren],
            dtype=np.int64,
        )
        cells = log_likelihood.shape[1]
        first = np.full(cells, -1, dtype=np.int64)
        second = np.full(cells, -1, dtype=np.int64)
        ratio = np.full(cells, np.nan)
        if not deposits.size:
            return DepositRanking(first, second, ratio)
        with np.errstate(divide="ignore"):
            score = np.log(self.priors[deposits])[:, None] + log_likelihood[deposits]
        # A stable sort of the negated scores keeps equal scores in the licence's order.
        order = np.argsort(-score, axis=0, kind="stable")
        top = np.take_along_axis(score, order[:1], axis=0)[0]
        first = np.where(np.isfinite(top), deposits[order[0]], -1)
        if deposits.size > 1:
            runner = np.take_along_axis(score, order[1:2], axis=0)[0]
            second = np.where(np.isfinite(runner), deposits[order[1]], -1)
            with np.errstate(invalid="ignore"):
                ratio = np.where(np.isfinite(runner), (top - runner) / math.log(10.0), np.nan)
        return DepositRanking(first, second, ratio)

    def maps(self) -> MapValues:
        """Every map of the scored cells. A cell no family scores holds no evidence: its scores
        are left empty (NaN) rather than drawn as a support ratio of one, and no model leads
        there."""

        total = self.log_likelihood()
        observed = {name: flags.copy() for name, flags in self.observed.items()}
        seen = np.logical_or.reduce(list(observed.values()))
        barren = self.models.index(self.barren)
        contributions = {
            name: (values - values[barren]) / math.log(10.0)
            for name, values in self.families.items()
        }
        weights = self.weights(total)
        empty = np.where(seen, 1.0, np.nan)
        ranking = self.deposit_ranking(total)
        return MapValues(
            models=self.models,
            against_others=self.against_others(total) * empty,
            against_barren=self.against_barren(total) * empty,
            weights=weights * empty,
            leading=np.where(seen, np.argmax(weights, axis=0), -1),
            observed=observed,
            family_weight=dict(self.family_weight),
            contributions=contributions,
            deposits_against_barren=self.deposits_against_barren(total) * empty,
            leading_deposit=np.where(seen, ranking.first, -1),
            second_deposit=np.where(seen, ranking.second, -1),
            leading_over_second=ranking.ratio * empty,
        )

    def weights(self, log_likelihood: np.ndarray) -> np.ndarray:
        """Each model's relative weight: the posterior under the licence's priors and the
        drafted likelihoods, conditional on both, and not a probability of a deposit."""

        from scipy.special import softmax

        with np.errstate(divide="ignore"):
            return softmax(np.log(self.priors)[:, None] + log_likelihood, axis=0)


@dataclass(frozen=True)
class DepositRanking:
    """Per cell, the deposit models ranked first and second with barren ground left out
    (indices of the models, -1 for none) and log10 of the first's relative weight over the
    second's (:meth:`Scores.deposit_ranking`)."""

    first: np.ndarray
    second: np.ndarray
    ratio: np.ndarray


@dataclass(frozen=True)
class MapValues:
    """The maps of the scored cells, models by cells: log10 of each model's support ratio
    against the other models together and against barren ground, its relative weight, the
    model ranked first (``leading``, an index of ``models``, -1 where nothing is observed),
    the cells each family scored, the weight each family carried there and its log10 factor
    against barren ground per model (``contributions``), whose sum over the families is the
    map against barren ground.

    Beside them, per cell, the three maps that read the deposit models apart from barren
    ground, from the same log-likelihoods and priors: log10 of the support ratio of the deposit
    models together against barren ground (``deposits_against_barren``,
    :meth:`Scores.deposits_against_barren`), the deposit models ranked first and second with
    barren ground left out (``leading_deposit``, ``second_deposit``, -1 for none or where
    nothing is observed) and log10 of the first's relative weight over the second's
    (``leading_over_second``, :meth:`Scores.deposit_ranking`). None of them says a cell is
    mineralised."""

    models: tuple[str, ...]
    against_others: np.ndarray
    against_barren: np.ndarray
    weights: np.ndarray
    leading: np.ndarray
    observed: dict[str, np.ndarray]
    family_weight: dict[str, np.ndarray]
    contributions: dict[str, np.ndarray]
    deposits_against_barren: np.ndarray
    leading_deposit: np.ndarray
    second_deposit: np.ndarray
    leading_over_second: np.ndarray

    @property
    def families_observed(self) -> np.ndarray:
        return np.sum(list(self.observed.values()), axis=0).astype(np.int64)


def decompose(
    compiled: CompiledHypotheses, cells: Sequence[Mapping[str, evidence_contract.Observation]]
) -> Scores:
    """The evidence of every cell (:func:`evaluate`) as each model's log-likelihood, by family.

    Each observation is scored by ``deposit_hypotheses.observation_likelihood`` and raised to
    its weight by the evidence contract (``evidence_contract.weights``), as the area ranking's
    scorer (``evidence_contract.score``) scores it, so a cell's total is exactly the area
    ranking's log-likelihood of its window. An observation set aside scores in no family.
    """

    model = compiled.model
    keys = tuple(model.keys)
    count = len(cells)
    families = {name: np.zeros((len(keys), count)) for name in FAMILIES}
    observed = {name: np.zeros(count, dtype=bool) for name in FAMILIES}
    family_weight = {name: np.zeros(count) for name in FAMILIES}
    set_aside = {name: np.zeros(count, dtype=bool) for name in FAMILIES}
    known: dict[tuple, np.ndarray] = {}
    levels: list[dict[str, tuple[str, ...]]] = []
    for index, observations in enumerate(cells):
        weights = evidence_contract.weights(compiled, observations)
        seen = {name: item.levels for name, item in observations.items() if item.scored}
        shown: dict[str, tuple[str, ...]] = {}
        for name, item in observations.items():
            family = family_of(name)
            if family is not None and item.observed and not item.scored:
                set_aside[family][index] = True
        for name, weight in weights.items():
            item = observations[name]
            family = family_of(name)
            if family is None:
                continue
            assert item.levels is not None
            shown[name] = item.levels
            context = context_of(model, name, seen)
            key = (name, item.levels, item.given, context)
            if key not in known:
                likelihood = observation_likelihood(model, name, item.levels, item.given, context)
                with np.errstate(divide="ignore"):
                    known[key] = np.log(np.array([likelihood[k] for k in keys], dtype=float))
            observed[family][index] = True
            families[family][:, index] += weight * known[key]
            family_weight[family][index] += weight
        levels.append(shown)
    return Scores(
        models=keys,
        barren=compiled.barren,
        priors=np.array([model.priors[k] for k in keys], dtype=float),
        families=families,
        observed=observed,
        family_weight=family_weight,
        set_aside=set_aside,
        levels=levels,
    )
