"""Where several kinds of evidence coincide in the ground, and where they only appear to.

A magnetic body, a chargeable zone, a favourable lithology and a soil anomaly over the same
ground is the case for a drill hole. The four do not describe the same kind of space:

* a magnetic inversion is a **volume** - it has a value everywhere inside its mesh;
* an IP line inverted in 2.5-D is a **section** - it has values on one vertical plane and
  says nothing about ground off the line, at any depth;
* soil geochemistry is a **surface** - it has no depth information whatsoever;
* a geological model is a volume, but only inside its own extent.

Counting how many of them land in each voxel would project a soil sample three hundred metres
down and smear an IP zone sideways across ground no electrode ever saw, so each source speaks
only about the cells it could have seen.

Graded evidence uses belief masses (Dempster-Shafer evidential belief functions). Each source
assigns every cell a mass for "target" ``m(T)``, a mass against it ``m(notT)``, and leaves the
rest ``m(Theta) = 1 - m(T) - m(notT)`` uncommitted. Ground a source cannot see gets
``m(Theta) = 1``, which is neutral under combination: unknown is never scored as absent.
Sources are combined with Dempster's rule, which assumes they are independent bodies of
evidence, so layers are grouped by their ``source`` key first. Several products of one survey
(two inversions of the same readings, several lines of one IP campaign) are pooled into one
source by averaging their masses, so a survey cannot corroborate itself. Belief ``m(T)`` and
plausibility ``1 - m(notT)`` bracket the support for a target; the gap between them is what the
evidence leaves open. None of these numbers is a probability of mineralisation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = [
    "BeliefLayer",
    "CombinedBelief",
    "VoxelGrid",
    "belief_from_values",
    "combine_sources",
    "pool_source",
    "target_components",
]

Dimensionality = Literal["volume", "section", "surface"]


@dataclass(frozen=True)
class VoxelGrid:
    """A regular block model: an origin at a cell corner, one cell size, a shape in cells."""

    origin: tuple[float, float, float]
    cell: float
    shape: tuple[int, int, int]

    @property
    def count(self) -> int:
        return int(self.shape[0] * self.shape[1] * self.shape[2])

    def centres(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Cell-centre coordinates along each axis, in metres."""

        axes = [
            self.origin[axis] + (np.arange(self.shape[axis]) + 0.5) * self.cell for axis in range(3)
        ]
        return axes[0], axes[1], axes[2]


@dataclass(frozen=True)
class BeliefLayer:
    """One product's belief masses on the grid, tagged with the independent source it is from.

    ``target`` is ``m(T)`` and ``against`` is ``m(notT)``; the remainder is uncommitted. A cell
    with both at zero is one this product cannot see.
    """

    name: str
    source: str
    dimensionality: Dimensionality
    target: np.ndarray
    against: np.ndarray

    def __post_init__(self) -> None:
        if self.target.shape != self.against.shape:
            raise ValueError(f"{self.name}: target and against masses must share a shape")
        if not self.source:
            raise ValueError(f"{self.name}: a belief layer needs its independent source key")
        if (self.target < 0).any() or (self.against < 0).any():
            raise ValueError(f"{self.name}: belief masses cannot be negative")
        if (self.target + self.against > 1.0 + 1e-6).any():
            raise ValueError(f"{self.name}: committed mass exceeds one in some cell")

    @property
    def support(self) -> np.ndarray:
        return (self.target + self.against) > 0

    @property
    def uncommitted(self) -> np.ndarray:
        return 1.0 - self.target - self.against


def belief_from_values(
    name: str,
    source: str,
    values: np.ndarray,
    supported: np.ndarray,
    *,
    threshold: float,
    width: float,
    reliability: float,
    increasing: bool = True,
    dimensionality: Dimensionality = "volume",
) -> BeliefLayer:
    """Masses from a measured or modelled quantity through a logistic step at ``threshold``.

    ``width`` is the scale of the step and should reflect that quantity's own uncertainty: a
    value one width above the threshold commits about 73% of the reliable mass to the target.
    ``reliability`` discounts the whole source (Shafer's discounting); what it withholds stays
    uncommitted. Outside ``supported`` nothing is committed.
    """

    if not 0.0 <= reliability <= 1.0:
        raise ValueError(f"{name}: reliability must lie in [0, 1]")
    if not width > 0:
        raise ValueError(f"{name}: the logistic width must be positive")
    v = np.asarray(values, dtype=float)
    ok = np.asarray(supported, bool) & np.isfinite(v)
    signed = (v - threshold) / width if increasing else (threshold - v) / width
    favour = np.where(ok, 1.0 / (1.0 + np.exp(-np.clip(signed, -60.0, 60.0))), 0.0)
    target = np.where(ok, reliability * favour, 0.0)
    against = np.where(ok, reliability * (1.0 - favour), 0.0)
    return BeliefLayer(name, source, dimensionality, target, against)


def pool_source(layers: list[BeliefLayer]) -> BeliefLayer:
    """One source from several products of it: the mean of the masses of the products that see
    each cell. Averaging keeps one survey from confirming itself; a cell only one product sees
    keeps that product's masses."""

    if not layers:
        raise ValueError("pooling needs at least one layer")
    sources = {layer.source for layer in layers}
    if len(sources) != 1:
        raise ValueError(f"pooled layers must share one source, not {sorted(sources)}")
    seeing = np.sum([layer.support for layer in layers], axis=0)
    divisor = np.maximum(seeing, 1)
    target = np.sum([layer.target for layer in layers], axis=0) / divisor
    against = np.sum([layer.against for layer in layers], axis=0) / divisor
    dimensionality = layers[0].dimensionality if len(layers) == 1 else "volume"
    return BeliefLayer(
        "+".join(layer.name for layer in layers),
        layers[0].source,
        dimensionality,
        target,
        against,
    )


@dataclass(frozen=True)
class CombinedBelief:
    belief: np.ndarray
    plausibility: np.ndarray
    #: Mass Dempster's rule had to discard as contradictory before normalising; one means the
    #: sources flatly contradict each other and the combination is undefined there.
    conflict: np.ndarray
    sources: tuple[str, ...]

    @property
    def uncommitted(self) -> np.ndarray:
        return self.plausibility - self.belief


def combine_sources(layers: list[BeliefLayer]) -> CombinedBelief:
    """Dempster's rule across independent sources, after pooling products of the same source.

    For two mass functions on {T, notT}, with ``K = m1(T) m2(notT) + m1(notT) m2(T)``::

        m(T)    = [m1(T) m2(T) + m1(T) m2(Theta) + m1(Theta) m2(T)] / (1 - K)
        m(notT) = [m1(notT) m2(notT) + m1(notT) m2(Theta) + m1(Theta) m2(notT)] / (1 - K)

    Total conflict is reported per cell. Where it is complete the cell is left uncommitted
    (belief zero, plausibility one) and the conflict value of one marks it.
    """

    if not layers:
        raise ValueError("a combination needs at least one layer")
    grouped: dict[str, list[BeliefLayer]] = {}
    for layer in layers:
        grouped.setdefault(layer.source, []).append(layer)
    pooled = [pool_source(group) for group in grouped.values()]
    target = np.zeros(pooled[0].target.shape)
    against = np.zeros(pooled[0].target.shape)
    kept = np.ones(target.shape)
    for layer in pooled:
        if layer.target.shape != target.shape:
            raise ValueError(f"{layer.name}: shape {layer.target.shape} is not the grid's")
        theta, theta_l = 1.0 - target - against, layer.uncommitted
        conflict = target * layer.against + against * layer.target
        raw_target = target * layer.target + target * theta_l + theta * layer.target
        raw_against = against * layer.against + against * theta_l + theta * layer.against
        normaliser = 1.0 - conflict
        defined = normaliser > 1e-12
        target = np.where(defined, raw_target / np.where(defined, normaliser, 1.0), 0.0)
        against = np.where(defined, raw_against / np.where(defined, normaliser, 1.0), 0.0)
        kept = kept * np.where(defined, normaliser, 0.0)
    return CombinedBelief(
        belief=target,
        plausibility=1.0 - against,
        conflict=1.0 - kept,
        sources=tuple(grouped),
    )


def target_components(mask: np.ndarray, *, minimum_cells: int = 1):
    """Label 26-connected groups of cells; groups below ``minimum_cells`` are discarded.

    Returns the label array (zero outside every kept group) and the kept labels, largest first.
    """

    from scipy import ndimage

    labels, count = ndimage.label(np.asarray(mask, bool), structure=np.ones((3, 3, 3), bool))
    sizes = np.bincount(labels.ravel(), minlength=count + 1)
    keep = [label for label in range(1, count + 1) if sizes[label] >= minimum_cells]
    kept = np.isin(labels, keep)
    labels = np.where(kept, labels, 0)
    return labels, sorted(keep, key=lambda label: (-int(sizes[label]), label))
