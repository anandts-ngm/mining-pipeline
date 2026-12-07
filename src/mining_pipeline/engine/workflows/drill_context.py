"""What every stage of a drill calculation shares (``Context``), how a specification takes a
sensitivity variant's overrides (``_with_overrides``), where its collars and trenches may stand
(``declared_sites``) and how the tiers search a ground for holes and keep clear of the holes
proposed before (``search_ground``, ``kept_apart``), apart from the stages so the modules that run
them can import these without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.grade_cache import GradeFitCache
from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid


@dataclass
class Context:
    spec: dict[str, Any]
    spec_dir: Path
    output: Path
    rng: np.random.Generator
    terrain: Any = None
    grid: VoxelGrid | None = None
    ground: np.ndarray | None = None
    #: The analysis extent and, per cell, whether its column lies inside it.
    extent: Any = None
    active: np.ndarray | None = None
    notes: list[str] = field(default_factory=list)
    #: Deposit-type links resolved so far, by their block (``deposit_type_link``); shared with
    #: the contexts of the sensitivity variants, which may declare another.
    links: dict[str, Any] = field(default_factory=dict)
    #: The calculation's grade-model fits, which its folds and sensitivity variants share.
    grade_fits: GradeFitCache = field(default_factory=GradeFitCache)
    #: The calculation's geophysical body tests, which its sensitivity variants share.
    body_tests: BodyTestCache = field(default_factory=BodyTestCache)
    #: What the drilled holes say of the target model against the null
    #: (``drill_falsification``), which every decision output of the designs repeats; ``None``
    #: until the hold-out has tested it.
    target_test: dict[str, Any] | None = None

    def path(self, value) -> Path:
        return beside(value, self.spec_dir)

    def stage(self, name: str) -> Path:
        folder = self.output / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @property
    def seed(self) -> int:
        return int(self.spec.get("seed", 20261012))

    @property
    def information_seed(self) -> tuple[int, int]:
        """The seed of the one stream every information gain of the run is estimated on.

        Searched designs, declared holes and the programme's joint gains are compared with each
        other, so they share their random numbers (``information.expected_information_gain``);
        a sensitivity variant keeps the run's seed and so shares them too.
        """

        return (self.seed, 71)


def _with_overrides(spec: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    import copy

    out = copy.deepcopy(spec)
    for dotted, value in overrides.items():
        node = out
        *parents, leaf = dotted.split(".")
        for key in parents:
            node = node[key]
        if leaf not in node:
            raise KeyError(f"sensitivity override names an undeclared setting: {dotted}")
        node[leaf] = value
    return out


def declared_sites(ctx: Context):
    """Where this run's collars and trenches may stand (``collar_sites.Sites``): on the extent's
    terrain, or the specification's finer site terrain laid over it, under its declared access
    and where a vehicle can reach. Read afresh for every designs stage, so a back-test's or a
    variant's count of what each rule removed is its own."""

    from mining_pipeline.core.drilling.collar_sites import declared_sites as read

    return read(ctx.spec, resolve=ctx.path, base=ctx.terrain, extent=ctx.extent, grid=ctx.grid)


def search_ground(ctx: Context, model, ground: dict[str, Any], designs: dict[str, Any], existing,
                  screen=None, *, tier: str, eligible=None):  # fmt: skip
    """Every feasible design aimed at ``ground`` by the hole search every hole is designed with
    (``planning.search_region``), with the designs stage's search, rigs, boundary, sites, cells in
    reach and logging channel (``designs``), keeping clear of ``existing``; ``screen`` ranks the
    paths where persistence cannot. ``eligible`` (flat) holds the cells whose target metres a
    design counts, the designs stage's cells at or below the minimum target depth unless given.
    What each collar rule removed is counted under ``tier``."""

    from mining_pipeline.core.drilling.planning import search_region

    sites = designs["sites"]
    found = search_region(
        model,
        ground,
        eligible=designs["eligible"] if eligible is None else eligible,
        terrain=sites.terrain,
        boundary=designs["boundary"],
        rigs=designs["rigs"],
        search=designs["search"],
        existing=existing,
        seed=ctx.information_seed,
        channel=designs["channel"],
        screen=screen,
        access=sites.access,
        reach=sites.reach,
    )
    sites.count(tier, ground)
    return found


def kept_apart(existing, chosen, search):
    """``existing`` (sampled points of the paths a design keeps clear of) with the planned paths
    of ``chosen`` added, so the next ground's search keeps clear of the holes already proposed."""

    from mining_pipeline.core.drilling.planning import design_path

    paths = [design_path(row, search) for row in chosen.to_dict("records")]
    if not paths:
        return existing
    return np.concatenate([*([existing] if existing is not None else []), *paths])
