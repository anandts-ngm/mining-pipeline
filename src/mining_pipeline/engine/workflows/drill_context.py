"""What every stage of a drill calculation shares (``Context``) and how a specification takes a
sensitivity variant's overrides (``_with_overrides``), apart from the stages so the modules
that run them can import both without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.grade_cache import GradeFitCache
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
