"""What every stage of a drill calculation shares (``Context``), how a specification takes a
sensitivity variant's overrides (``_with_overrides``), how far its hold-out keeps a withheld hole
out of what the run learned (``holdout_isolation``), where its collars and trenches may stand
(``declared_sites``), how the tiers search a ground for holes and keep clear of the holes
proposed before (``search_ground``, ``kept_apart``) and how each adds what it did to the designs
stage's summary (``record_in_summary``), apart from the stages so the modules that run them can
import these without importing each other.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.collar_sites import SITE_FLAG, limit_flags, site_flag
from mining_pipeline.core.drilling.grade_cache import GradeFitCache
from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

#: How far a hold-out keeps a withheld hole out of what the run learned from the drilling
#: (``holdout.isolation``). ``shared``: every fold refits what is built from drilled analyses
#: and logged structure without its hole, and shares the run's geology, whose scenario weights
#: and the choice to apply them were made with every hole's logs. ``complete``: each fold also
#: weighs the scenarios, and chooses whether to, without its hole
#: (``scenario_weighting.weights_without``), and a hole whose logs shaped the geological models
#: themselves (logged contacts, the cover it pins) is not scored, since only a model built again
#: without it could hold it out. The blind tests are isolated the same way.
ISOLATIONS = ("shared", "complete")
DEFAULT_ISOLATION = "shared"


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


def holdout_isolation(holdout: dict[str, Any]) -> str:
    """The isolation the ``holdout`` block declares (:data:`ISOLATIONS`), the default where it
    declares none."""

    isolation = holdout.get("isolation", DEFAULT_ISOLATION)
    if isolation not in ISOLATIONS:
        raise ValueError(f"holdout.isolation must be one of {ISOLATIONS}, not {isolation!r}")
    return str(isolation)


def record_in_summary(ctx: Context, entries: dict[str, Any]) -> None:
    """Add ``entries`` to the designs stage's summary (``Designs_Summary.json``), each in the
    place it already holds there, else after what the summary holds."""

    from mining_pipeline.strict_json import write_json

    path = ctx.output / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    summary.update(entries)
    write_json(path, summary)


def declared_sites(ctx: Context):
    """Where this run's collars and trenches may stand (``collar_sites.Sites``): on the extent's
    terrain, or the specification's finer site terrain laid over it, under its declared access
    and where a vehicle can reach. Read afresh for every designs stage, so a back-test's or a
    variant's count of what each rule removed is its own."""

    from mining_pipeline.core.drilling.collar_sites import declared_sites as read

    return read(ctx.spec, resolve=ctx.path, base=ctx.terrain, extent=ctx.extent, grid=ctx.grid)


def search_ground(ctx: Context, model, ground: dict[str, Any], designs: dict[str, Any], existing,
                  screen=None, *, tier: str, eligible=None, usable=None, every_limit=False,
                  named=(), ends=()):  # fmt: skip
    """Every feasible design aimed at ``ground`` by the hole search every hole is designed with
    (``planning.search_region``), with the designs stage's search, rigs, boundary, sites, cells in
    reach and logging channel (``designs``), keeping clear of ``existing``; ``screen`` ranks the
    paths where persistence cannot. ``eligible`` (flat) holds the cells whose target metres a
    design counts, the designs stage's cells at or below the minimum target depth unless given.
    What each collar rule removed is counted under ``tier``. ``ends`` (``planning.HoleEnd``) stop
    each path where its tier's holes stop, in place of the region's bounding sphere.

    Where the search gives no design the tier can use (``usable``, the designs it would take of
    a table, every design unless given) and the slope limit or the vehicle reach refused a site,
    the ground is searched again with those two rules set aside and every other rule held (the
    owner's decision of 8 December 2026: "keep the drillhole regardless"). Where that search gives
    a usable design its designs are returned, each with what its collar breaks in
    ``collar_sites.SITE_FLAG``; otherwise the first search's, whose flag is empty. ``Collar_Sites.csv``
    keeps the first search's counts with ``fallback`` and the second's design count beside them.

    A tier that keeps a hole whatever limit it breaks (``every_limit``: the deposit-body tier,
    the owner's decision of 8 December 2026) searches a ground that neither search gave a usable
    design once more, with every limit but the licence boundary set aside: the hole's maximum
    length, the rigs and the separation from ``existing`` too. Its designs, where one is usable,
    carry in the flag each limit they break (``collar_sites.limit_flags``; a hole within the
    separation of one of ``named``, the holes proposed before, is named). ``Collar_Sites.csv``
    gives ``limits_fallback`` and that search's design count; where it gives none usable, the
    ground keeps that search's counts and designs as ``limits_search`` for the reason its tier
    records."""

    from mining_pipeline.core.drilling.planning import search_region

    sites = designs["sites"]

    def search(relaxed: bool, limits: bool = False):
        found, scored = search_region(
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
            relax_sites=relaxed,
            relax_limits=limits,
            ends=tuple(ends),
        )
        if len(found):
            found[SITE_FLAG] = (
                _site_flags(found, designs, limits=limits, existing=existing, named=named)
                if relaxed or limits
                else None
            )
        return found, scored

    def taken(table) -> bool:
        return bool(len(table)) and (usable is None or bool(len(usable(table))))

    found, scored = search(False)
    counts = ground["collar_sites"]
    if not taken(found) and counts.get("too_steep", 0) + counts.get("unreachable", 0):
        relaxed, relaxed_scored = search(True)
        counts = {**counts, "fallback": True, "fallback_designs": len(relaxed)}
        if taken(relaxed):
            found, scored = relaxed, relaxed_scored
    if every_limit and not taken(found):
        beyond, beyond_scored = search(True, limits=True)
        ground["limits_search"] = {**ground["collar_sites"], "designs": len(beyond)}
        counts = {**counts, "limits_fallback": True, "limits_fallback_designs": len(beyond)}
        if taken(beyond):
            found, scored = beyond, beyond_scored
    ground["collar_sites"] = counts
    sites.count(tier, ground)
    return found, scored


def _site_flags(found, designs, *, limits=False, existing=None, named=()) -> list[str | None]:
    """What each design breaks: of the slope limit and the vehicle reach, what its collar breaks
    (``collar_sites.site_flag``), and where the hole's limits were set aside too (``limits``),
    each of them the hole breaks (``collar_sites.limit_flags``, against ``existing`` and
    ``named``); None where it breaks none."""

    search = designs["search"]
    reachable = found["reachable"] if "reachable" in found else [None] * len(found)
    flags = []
    for row, ok in zip(found.to_dict("records"), reachable, strict=True):
        broken = [site_flag(float(row["terrain_slope_deg"]), ok, search.maximum_terrain_slope_deg)]
        if limits:
            broken += limit_flags(row, search, designs["rigs"], existing, named)
        flags.append("; ".join(word for word in broken if word) or None)
    return flags


def kept_apart(existing, chosen, search):
    """``existing`` (sampled points of the paths a design keeps clear of) with the planned paths
    of ``chosen`` added, so the next ground's search keeps clear of the holes already proposed."""

    from mining_pipeline.core.drilling.planning import design_path

    paths = [design_path(row, search) for row in chosen.to_dict("records")]
    if not paths:
        return existing
    return np.concatenate([*([existing] if existing is not None else []), *paths])
