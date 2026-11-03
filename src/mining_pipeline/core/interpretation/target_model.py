"""Target volumes from an ensemble of plausible models of the ground.

No single inversion, geological model or threshold is the ground. A *realisation* picks one
plausible option from every independent source - a weighted geological model, one accepted
member of each geophysical ensemble with one of its competing interpretations, one threshold
bracket - and combines their belief masses cell by cell (see :mod:`volume_stack`). Repeating
that over a stratified sample of realisations gives, for every cell:

* the weighted share of realisations in which its belief reaches the target threshold (its
  *persistence*);
* its mean belief, plausibility and conflict;
* each source's mean committed masses, so a target can say which evidence holds it up.

Target volumes are connected groups of persistent cells. Persistence is a frequency over the
stated set of plausible models, conditional on the priors and weights given to them; it is not
the probability that the ground is mineralised.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np

from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    combine_sources,
    target_components,
)

__all__ = [
    "RealisationSet",
    "SourceModel",
    "build_realisations",
    "draw_options",
    "grid_cell_index",
    "target_regions",
]


@dataclass
class SourceModel:
    """One independent source and its mutually exclusive plausible options.

    Each option is a belief layer or a function that builds one on demand (a geological
    model's host-rock layer, say), so large ensembles need not be held in memory at once.
    ``option_weights`` are the prior or posterior weights of the options; ``option_groups``
    names the interpretation each option belongs to, when telling interpretations apart is part
    of what a drill hole should do (for example, two competing readings of the magnetics).
    """

    name: str
    options: Sequence[BeliefLayer | Callable[[], BeliefLayer]]
    option_weights: np.ndarray
    option_labels: Sequence[str]
    option_groups: Sequence[str] | None = None
    #: Shafer discounting applied when the masses are combined: every committed mass of every
    #: option is multiplied by it. A rescaled copy (``dataclasses.replace``) shares the stored
    #: layers, so refitting a reliability per hold-out fold does not rebuild them.
    scale: float = 1.0
    _cache: dict[int, BeliefLayer] = field(default_factory=dict, repr=False)
    cache_limit: int = 64
    _compact: dict[int, tuple[np.ndarray, np.ndarray]] = field(default_factory=dict, repr=False)
    _compact_key: tuple | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        weights = np.asarray(self.option_weights, dtype=float)
        if len(weights) != len(self.options) or len(self.option_labels) != len(self.options):
            raise ValueError(f"{self.name}: one weight and one label per option")
        if (weights < 0).any() or weights.sum() <= 0:
            raise ValueError(f"{self.name}: option weights must be nonnegative and not all zero")
        self.option_weights = weights / weights.sum()
        if self.option_groups is not None and len(self.option_groups) != len(self.options):
            raise ValueError(f"{self.name}: one interpretation group per option")
        if not self.scale >= 0.0:
            raise ValueError(f"{self.name}: the discounting scale cannot be negative")

    def layer(self, index: int) -> BeliefLayer:
        option = self.options[index]
        if isinstance(option, BeliefLayer):
            return option
        with self._lock:
            if index not in self._cache:
                if len(self._cache) >= self.cache_limit:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[index] = option()
            return self._cache[index]

    def compact(self, index: int, active: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """An option's (target, against) masses on the ``active`` cells only, as float32.

        Every option is kept this way once built, so a large grid holds each layer at a fraction
        of its full size and hold-out folds sharing this source build it only once. The full
        layer is not kept. A different ``active`` set clears the store.
        """

        import hashlib

        key = (active.size, hashlib.blake2b(active.tobytes(), digest_size=16).hexdigest())
        with self._lock:
            if self._compact_key != key:
                self._compact.clear()
                self._compact_key = key
            if index not in self._compact:
                option = self.options[index]
                layer = option if isinstance(option, BeliefLayer) else option()
                self._compact[index] = (
                    np.asarray(layer.target, dtype=float).reshape(-1)[active].astype(np.float32),
                    np.asarray(layer.against, dtype=float).reshape(-1)[active].astype(np.float32),
                )
            return self._compact[index]


def draw_options(
    weights_by_source: dict[str, np.ndarray], count: int, rng
) -> dict[str, np.ndarray]:
    """A stratified joint sample: each source's options in proportion to their weights.

    Systematic resampling fixes how often each option appears (to within one draw); an
    independent shuffle per source then pairs them at random, a Latin-hypercube design over
    discrete options. Every draw carries equal weight afterwards.
    """

    if count < 1:
        raise ValueError("at least one realisation is needed")
    out = {}
    for name, weights in weights_by_source.items():
        p = np.asarray(weights, dtype=float)
        p = p / p.sum()
        positions = (rng.random() + np.arange(count)) / count
        chosen = np.minimum(np.searchsorted(np.cumsum(p), positions), len(p) - 1)
        out[name] = rng.permutation(chosen)
    return out


def grid_cell_index(grid: VoxelGrid, xyz) -> np.ndarray:
    """Flat cell index of each point in a voxel grid (east, north, up order), -1 outside."""

    points = np.asarray(xyz, dtype=float).reshape(-1, 3)
    origin = np.asarray(grid.origin, dtype=float)
    shape = np.asarray(grid.shape)
    with np.errstate(invalid="ignore"):
        ijk = np.floor((points - origin) / grid.cell)
    finite = np.isfinite(ijk).all(axis=1)
    ijk = np.where(finite[:, None], ijk, -1).astype(np.int64)
    inside = ((ijk >= 0) & (ijk < shape)).all(axis=1) & finite
    flat = np.full(len(points), -1, dtype=np.int64)
    i, j, k = ijk[inside].T
    flat[inside] = (i * shape[1] + j) * shape[2] + k
    return flat


@dataclass(frozen=True)
class RealisationSet:
    grid: VoxelGrid
    #: (R, cells): whether each realisation's combined belief reaches ``belief_threshold``.
    target: np.ndarray
    #: (R,): the geological model each realisation used; indexes ``classes``.
    geology_index: np.ndarray
    #: (G, cells): the loggable class each geological model puts in each cell, -1 where none.
    classes: np.ndarray
    class_names: tuple[str, ...]
    weights: np.ndarray
    #: (R,): which competing interpretation each realisation belongs to.
    groups: np.ndarray
    group_names: tuple[str, ...]
    belief_mean: np.ndarray
    plausibility_mean: np.ndarray
    conflict_mean: np.ndarray
    persistence: np.ndarray
    below_ground: np.ndarray
    source_target_mean: dict[str, np.ndarray]
    source_against_mean: dict[str, np.ndarray]
    belief_threshold: float
    draws: dict[str, np.ndarray]
    #: Per source, the largest target mass any realisation committed in any cell: the most
    #: belief that source can give a cell on its own, to compare with ``belief_threshold``.
    source_largest_target: dict[str, float] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return int(self.target.shape[0])

    def cell_index(self, xyz) -> np.ndarray:
        """Flat cell index of each point, -1 outside the grid."""

        return grid_cell_index(self.grid, xyz)

    def centres(self) -> np.ndarray:
        """(cells, 3) cell-centre coordinates in flat order."""

        e, n, z = self.grid.centres()
        mesh = np.meshgrid(e, n, z, indexing="ij")
        return np.column_stack([axis.ravel() for axis in mesh])


def build_realisations(
    grid: VoxelGrid,
    *,
    below_ground: np.ndarray,
    geology: SourceModel,
    classes: np.ndarray,
    class_names: Sequence[str],
    sources: Sequence[SourceModel],
    count: int,
    belief_threshold: float,
    rng,
    progress: Callable[[int, int], None] | None = None,
    dependent: Sequence[Sequence[str]] = (),
) -> RealisationSet:
    """Sample realisations, combine their sources, and summarise every cell.

    ``geology`` is a source like any other whose options are the geological models; its option
    index is also the row of ``classes`` used to predict what a hole would log. ``dependent``
    names groups of sources that are not independent evidence; each group is combined by the
    cautious rule before Dempster's rule (``volume_stack.combine_sources``).
    """

    cells = grid.count
    below = np.asarray(below_ground, bool).reshape(cells)
    if classes.shape != (len(geology.options), cells):
        raise ValueError("classes must hold one row per geological model, one value per cell")
    if not 0.0 < belief_threshold < 1.0:
        raise ValueError("the belief threshold must lie strictly between zero and one")
    every = [geology, *sources]
    names = [source.name for source in every]
    if len(set(names)) != len(names):
        raise ValueError("source names must be unique")
    unknown = sorted({name for group in dependent for name in group} - set(names))
    if unknown:
        raise ValueError(f"dependent sources name no declared source: {', '.join(unknown)}")
    draws = draw_options({s.name: s.option_weights for s in every}, count, rng)
    group_labels = []
    for r in range(count):
        parts = [
            f"{s.name}={s.option_groups[draws[s.name][r]]}"
            for s in every
            if s.option_groups is not None
        ]
        group_labels.append("; ".join(parts) or "all")
    group_names, groups = np.unique(np.asarray(group_labels), return_inverse=True)
    # Only cells below ground are combined; everything above stays uncommitted. Working on
    # them alone keeps a large grid's layers and sums in memory.
    active = np.flatnonzero(below)
    target = np.zeros((count, cells), dtype=bool)
    belief_sum = np.zeros(active.size)
    plausibility_sum = np.zeros(active.size)
    conflict_sum = np.zeros(active.size)
    target_means = {name: np.zeros(active.size) for name in names}
    against_means = {name: np.zeros(active.size) for name in names}
    largest = dict.fromkeys(names, 0.0)
    for r in range(count):
        layers = []
        for source in every:
            option = int(draws[source.name][r])
            flat_target, flat_against = source.compact(option, active)
            if source.scale != 1.0:
                flat_target = flat_target * np.float32(source.scale)
                flat_against = flat_against * np.float32(source.scale)
            layers.append(
                BeliefLayer(
                    source.option_labels[option], source.name, "volume", flat_target, flat_against
                )
            )
            target_means[source.name] += flat_target
            against_means[source.name] += flat_against
            if flat_target.size:
                largest[source.name] = max(largest[source.name], float(flat_target.max()))
        combined = combine_sources(layers, dependent=dependent)
        target[r, active] = combined.belief >= belief_threshold
        belief_sum += combined.belief
        plausibility_sum += combined.plausibility
        conflict_sum += combined.conflict
        if progress is not None:
            progress(r + 1, count)

    def full(values: np.ndarray) -> np.ndarray:
        out = np.zeros(cells)
        out[active] = values / count
        return out

    weights = np.full(count, 1.0 / count)
    return RealisationSet(
        grid=grid,
        target=target,
        geology_index=np.asarray(draws[geology.name]),
        classes=np.asarray(classes, dtype=np.int8),
        class_names=tuple(class_names),
        weights=weights,
        groups=groups,
        group_names=tuple(str(g) for g in group_names),
        belief_mean=full(belief_sum),
        plausibility_mean=full(plausibility_sum),
        conflict_mean=full(conflict_sum),
        persistence=target.mean(axis=0),
        below_ground=below,
        source_target_mean={k: full(v) for k, v in target_means.items()},
        source_against_mean={k: full(v) for k, v in against_means.items()},
        belief_threshold=belief_threshold,
        draws=draws,
        source_largest_target=largest,
    )


def target_regions(
    model: RealisationSet,
    *,
    persistence_threshold: float,
    minimum_cells: int,
    known_mass: float = 0.05,
):
    """Connected groups of persistent cells, largest first, with what supports each.

    A source *supports* a region where its mean target mass exceeds its mean mass against,
    *opposes* it where the reverse holds by more than ``known_mass``, and is *unknown* where it
    committed less than ``known_mass`` either way.
    """

    import pandas as pd

    shape = model.grid.shape
    mask = (model.persistence >= persistence_threshold).reshape(shape)
    labels, kept = target_components(mask, minimum_cells=minimum_cells)
    flat = labels.ravel()
    centres = model.centres()
    regions, rows = [], []
    for rank, label in enumerate(kept, start=1):
        cells = np.flatnonzero(flat == label)
        weight = model.persistence[cells]
        centroid = (centres[cells] * weight[:, None]).sum(axis=0) / weight.sum()
        evidence = {}
        for name in model.source_target_mean:
            t = float(model.source_target_mean[name][cells].mean())
            a = float(model.source_against_mean[name][cells].mean())
            evidence[name] = (
                "unknown"
                if t + a < known_mass
                else "supports"
                if t > a
                else "opposes"
                if a - t > known_mass
                else "neutral"
            )
        elevations = centres[cells, 2]
        region_id = f"TV{rank:02d}"
        regions.append({"region_id": region_id, "cells": cells, "centroid": centroid})
        rows.append(
            {
                "region_id": region_id,
                "cells": int(len(cells)),
                "volume_m3": float(len(cells) * model.grid.cell**3),
                "centroid_easting": float(centroid[0]),
                "centroid_northing": float(centroid[1]),
                "centroid_elevation_m": float(centroid[2]),
                "elevation_p10_m": float(np.percentile(elevations, 10)),
                "elevation_p50_m": float(np.percentile(elevations, 50)),
                "elevation_p90_m": float(np.percentile(elevations, 90)),
                "persistence_mean": float(weight.mean()),
                "persistence_max": float(weight.max()),
                "belief_mean": float(model.belief_mean[cells].mean()),
                "plausibility_mean": float(model.plausibility_mean[cells].mean()),
                "conflict_mean": float(model.conflict_mean[cells].mean()),
                "sources_supporting": sum(v == "supports" for v in evidence.values()),
                "sources_opposing": sum(v == "opposes" for v in evidence.values()),
                "sources_unknown": sum(v == "unknown" for v in evidence.values()),
                **{f"evidence_{name}": state for name, state in evidence.items()},
            }
        )
    columns = [
        "region_id",
        "cells",
        "volume_m3",
        "centroid_easting",
        "centroid_northing",
        "centroid_elevation_m",
        "elevation_p10_m",
        "elevation_p50_m",
        "elevation_p90_m",
        "persistence_mean",
        "persistence_max",
        "belief_mean",
        "plausibility_mean",
        "conflict_mean",
        "sources_supporting",
        "sources_opposing",
        "sources_unknown",
        *(f"evidence_{name}" for name in model.source_target_mean),
    ]
    return regions, pd.DataFrame(rows, columns=columns)
