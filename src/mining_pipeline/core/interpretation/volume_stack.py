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
source by averaging their masses, so a survey cannot corroborate itself. Sources that are
different surveys but not independent evidence (two geophysical methods responding to the same
rock) can be declared dependent: they are combined first with Denoeux's cautious rule, under
which agreeing sources are as strong as the stronger of them rather than stronger together, and
the result enters Dempster's rule as one source. Belief ``m(T)`` and
plausibility ``1 - m(notT)`` bracket the support for a target; the gap between them is what the
evidence leaves open. None of these numbers is a probability of mineralisation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = [
    "BeliefLayer",
    "CombinedBelief",
    "VoxelGrid",
    "belief_from_values",
    "cautious_combination",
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


def combine_sources(
    layers: list[BeliefLayer], *, dependent: Sequence[Sequence[str]] = ()
) -> CombinedBelief:
    """Dempster's rule across independent sources, after pooling products of the same source.

    For two mass functions on {T, notT}, with ``K = m1(T) m2(notT) + m1(notT) m2(T)``::

        m(T)    = [m1(T) m2(T) + m1(T) m2(Theta) + m1(Theta) m2(T)] / (1 - K)
        m(notT) = [m1(notT) m2(notT) + m1(notT) m2(Theta) + m1(Theta) m2(notT)] / (1 - K)

    Each group of source keys in ``dependent`` is first combined by the cautious rule
    (:func:`cautious_combination`) and enters as one source. Total conflict is reported per
    cell: what Dempster's rule discards between the sources it combines, and within a dependent
    group what it would discard between the group's members. Where it is complete the cell is
    left uncommitted (belief zero, plausibility one) and the conflict value of one marks it.
    """

    if not layers:
        raise ValueError("a combination needs at least one layer")
    grouped: dict[str, list[BeliefLayer]] = {}
    for layer in layers:
        grouped.setdefault(layer.source, []).append(layer)
    pooled = {name: pool_source(group) for name, group in grouped.items()}
    kept = np.ones(next(iter(pooled.values())).target.shape)
    for group in dependent:
        members = [pooled.pop(name) for name in dict.fromkeys(group) if name in pooled]
        if len(members) < 2:
            pooled.update({member.source: member for member in members})
            continue
        merged = cautious_combination(members)
        pooled[merged.source] = merged
        kept = kept * _dempster(members)[2]
    target, against, normaliser = _dempster(list(pooled.values()))
    kept = kept * normaliser
    # Complete conflict inside a dependent group leaves the group's own cell uncommitted, which
    # Dempster's rule would let a later source commit; the combination is undefined there.
    undefined = ~(kept > 0.0)
    return CombinedBelief(
        belief=np.where(undefined, 0.0, target),
        plausibility=1.0 - np.where(undefined, 0.0, against),
        conflict=1.0 - kept,
        sources=tuple(grouped),
    )


def _dempster(layers: Sequence[BeliefLayer]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Dempster's rule over ``layers``: the target and against masses and, per cell, the share
    of mass kept (one minus the conflict), zero where the conflict is complete.

    A cell whose conflict is complete at any step stays uncommitted after it: the rule is
    undefined there, and no later source can make it defined again (audit DRL-02).
    """

    target = np.zeros(layers[0].target.shape)
    against = np.zeros(layers[0].target.shape)
    kept = np.ones(target.shape)
    for layer in layers:
        if layer.target.shape != target.shape:
            raise ValueError(f"{layer.name}: shape {layer.target.shape} is not the grid's")
        theta, theta_l = 1.0 - target - against, layer.uncommitted
        conflict = target * layer.against + against * layer.target
        raw_target = target * layer.target + target * theta_l + theta * layer.target
        raw_against = against * layer.against + against * theta_l + theta * layer.against
        normaliser = 1.0 - conflict
        defined = (normaliser > 1e-12) & (kept > 0.0)
        target = np.where(defined, raw_target / np.where(defined, normaliser, 1.0), 0.0)
        against = np.where(defined, raw_against / np.where(defined, normaliser, 1.0), 0.0)
        kept = kept * np.where(defined, normaliser, 0.0)
    return target, against, kept


def cautious_combination(layers: Sequence[BeliefLayer]) -> BeliefLayer:
    """Denoeux's normalised cautious rule (Denoeux 2008) for sources that are not independent.

    On {T, notT} a mass function with some mass uncommitted is the Dempster combination of two
    simple supports, one for T with weight ``w(T) = m(Theta) / (m(T) + m(Theta))`` and one for
    notT with ``w(notT) = m(Theta) / (m(notT) + m(Theta))``; a weight of one commits nothing and
    a weight of zero commits everything. The cautious rule takes the smaller weight of each
    across the sources and recombines them, so a source combined with itself is unchanged and
    two that agree are as strong as the stronger, not stronger together. A cell a source cannot
    see has both weights one and leaves the others as they are. Where the result commits all
    mass to both T and notT the cell is left uncommitted.
    """

    if not layers:
        raise ValueError("a cautious combination needs at least one layer")
    shape = layers[0].target.shape
    weight_target = np.ones(shape)
    weight_against = np.ones(shape)
    for layer in layers:
        if layer.target.shape != shape:
            raise ValueError(f"{layer.name}: shape {layer.target.shape} is not the grid's")
        theta = np.clip(layer.uncommitted, 0.0, 1.0)
        weight_target = np.minimum(weight_target, _weight(theta, layer.target))
        weight_against = np.minimum(weight_against, _weight(theta, layer.against))
    raw_target = (1.0 - weight_target) * weight_against
    raw_against = weight_target * (1.0 - weight_against)
    normaliser = 1.0 - (1.0 - weight_target) * (1.0 - weight_against)
    defined = normaliser > 1e-12
    safe = np.where(defined, normaliser, 1.0)
    return BeliefLayer(
        "&".join(layer.name for layer in layers),
        "&".join(layer.source for layer in layers),
        "volume",
        np.where(defined, raw_target / safe, 0.0),
        np.where(defined, raw_against / safe, 0.0),
    )


def _weight(theta: np.ndarray, committed: np.ndarray) -> np.ndarray:
    """The weight of a simple support: the uncommitted share of the mass it could hold."""

    total = theta + committed
    return np.where(total > 0, theta / np.where(total > 0, total, 1.0), 1.0)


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
