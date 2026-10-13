"""Where several kinds of evidence coincide in the ground, and where they only appear to.

A magnetic body, a chargeable zone, a favourable lithology and a soil anomaly over the same
ground is the case for a drill hole. Counting how many of them land in each voxel is the
obvious way to find that, and it is wrong, because the four do not describe the same kind of
space:

* a magnetic inversion is a **volume** - it has a value everywhere inside its mesh;
* an IP line inverted in 2.5-D is a **section** - it has values on one vertical plane and
  says nothing about ground off the line, at any depth;
* soil geochemistry is a **surface** - it has no depth information whatsoever;
* a geological model is a volume, but only inside its own extent.

Stack those naively and a soil sample is projected three hundred metres down, an IP zone is
smeared sideways across ground no electrode ever saw, and a cell reports four agreeing
datasets where only two could have spoken. A coincidence count reads as corroboration, so
that overstatement is worse than a missing product.

So every cell carries two numbers. ``present`` is how many kinds of evidence assert something
there; ``support`` is how many *could*, given where each kind is entitled to speak. Two of two
is strong and two of four is weak, and a bare "2" hides which one you have. The invariant that
makes this hold - a surface layer supports one cell per column at the terrain, a section layer
only cells near its own line - is enforced when a layer is built, not left to the caller.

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
    "EvidenceVolume",
    "VoxelGrid",
    "belief_from_presence",
    "belief_from_values",
    "coincidence_summary",
    "combine_sources",
    "persistence",
    "pool_source",
    "stack_evidence",
    "surface_layer",
    "target_components",
    "topmost_ground",
    "volume_layer",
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

    def empty(self) -> np.ndarray:
        return np.zeros(self.shape, dtype=bool)

    def top_layer(self) -> np.ndarray:
        """The grid's own top slice, which is the ground only if the grid was built to it.

        A grid cut from an inversion mesh reaches well above the terrain - the octree is
        padded upwards - so its top slice is air. Use :func:`topmost_ground` whenever a
        terrain mask is available; this is the right answer only for a grid whose last
        layer is the surface by construction.
        """

        mask = self.empty()
        mask[:, :, -1] = True
        return mask


@dataclass(frozen=True)
class EvidenceVolume:
    """One kind of evidence: where it asserts something, and where it may assert anything.

    ``support`` is the larger claim and the more important one. A layer whose support is
    everywhere is asserting that it could have spoken about every cell in the model, which
    for a surface sample or a single section is false.
    """

    name: str
    dimensionality: Dimensionality
    present: np.ndarray
    support: np.ndarray

    def __post_init__(self) -> None:
        if self.present.shape != self.support.shape:
            raise ValueError(f"{self.name}: present and support must share a shape")
        outside = self.present & ~self.support
        if outside.any():
            raise ValueError(
                f"{self.name}: {int(outside.sum())} cell(s) assert evidence outside the ground "
                "this layer supports, which would report a coincidence nothing could have seen"
            )


def volume_layer(name: str, present: np.ndarray, support: np.ndarray) -> EvidenceVolume:
    """Evidence with a value everywhere inside its own extent - an inversion, a model."""

    return EvidenceVolume(
        name=name,
        dimensionality="volume",
        present=np.asarray(present, bool),
        support=np.asarray(support, bool),
    )


def topmost_ground(mask: np.ndarray) -> np.ndarray:
    """The highest cell of each column that ``mask`` calls ground; nothing where it has none.

    The ground is where a surface sample was taken, and on a grid cut from an inversion mesh
    it is nowhere near the top of the grid. A terrain mask is the only thing that knows the
    difference, so a surface layer given one puts its evidence at the terrain instead.
    """

    ground = np.asarray(mask, bool)
    if ground.ndim != 3:
        raise ValueError("a ground mask is a 3-D array of cells")
    top = np.zeros(ground.shape, dtype=bool)
    # argmax over the reversed depth axis is the highest True cell in each column.
    highest = ground.shape[2] - 1 - np.argmax(ground[:, :, ::-1], axis=2)
    rows, columns = np.nonzero(ground.any(axis=2))
    top[rows, columns, highest[rows, columns]] = True
    return top


def surface_layer(
    name: str,
    present_columns: np.ndarray,
    *,
    grid: VoxelGrid,
    below_ground: np.ndarray | None = None,
    sampled_columns: np.ndarray | None = None,
) -> EvidenceVolume:
    """Evidence sampled at the ground and nowhere else.

    ``present_columns`` is a 2-D map of columns that carry an anomaly. It is lifted into one
    cell per column: a soil sample is a statement about the surface, and carrying it down a
    column would manufacture depth the sampling never had.

    ``below_ground`` is the terrain mask that says which cell that is. Without it the grid's
    own top slice is taken as the ground, which is true only of a grid built to the terrain;
    an anomaly placed in the air above the ground coincides with nothing and reads as a
    dataset that found nothing.

    ``sampled_columns`` is where the survey actually took a sample. Omitting it claims the
    survey covered every column in the grid, and where two samples clip the corner of a
    block that turns 2 of 2 agreeing into 2 of 3 over the whole block - a soil survey
    reported as having looked at ground it never visited and found nothing there.
    """

    columns = np.asarray(present_columns, bool)
    if columns.shape != grid.shape[:2]:
        raise ValueError(f"{name}: a surface map must match the grid's plan shape")
    if below_ground is None:
        support = grid.top_layer()
    else:
        ground = np.asarray(below_ground, bool)
        if ground.shape != grid.shape:
            raise ValueError(f"{name}: a ground mask must match the grid's shape")
        support = topmost_ground(ground)
    if sampled_columns is not None:
        sampled = np.asarray(sampled_columns, bool)
        if sampled.shape != grid.shape[:2]:
            raise ValueError(f"{name}: a sampled map must match the grid's plan shape")
        unsampled = int(np.count_nonzero(columns & ~sampled))
        if unsampled:
            raise ValueError(
                f"{name}: {unsampled} column(s) carry an anomaly where the survey took no "
                "sample, so the anomaly and the coverage disagree about the same ground"
            )
        support = support & sampled[:, :, None]
    # A column the grid holds no ground for cannot carry its sample anywhere, and dropping
    # one quietly would lose evidence in the one direction this module exists to prevent.
    homeless = int(np.count_nonzero(columns & ~support.any(axis=2)))
    if homeless:
        raise ValueError(
            f"{name}: {homeless} anomalous column(s) sit over ground this grid does not "
            "reach, so their samples have nowhere to go; clip the map or extend the grid"
        )
    present = support & columns[:, :, None]
    return EvidenceVolume(name=name, dimensionality="surface", present=present, support=support)


def stack_evidence(grid: VoxelGrid, layers: list[EvidenceVolume]):
    """One row per cell that any layer supports, with what asserts evidence there.

    Cells no layer can speak about are dropped rather than reported as zero coincidence: a
    row saying "nothing agrees here" over ground nobody surveyed is not a finding.
    """

    import pandas as pd

    if not layers:
        raise ValueError("a stack needs at least one evidence layer")
    for layer in layers:
        if layer.present.shape != grid.shape:
            raise ValueError(f"{layer.name}: shape {layer.present.shape} is not the grid's")
    support_count = np.sum([layer.support for layer in layers], axis=0)
    present_count = np.sum([layer.present for layer in layers], axis=0)
    keep = support_count > 0
    eastings, northings, elevations = grid.centres()
    mesh_e, mesh_n, mesh_z = np.meshgrid(eastings, northings, elevations, indexing="ij")
    table = {
        "easting_m": mesh_e[keep],
        "northing_m": mesh_n[keep],
        "elevation_m": mesh_z[keep],
        "present": present_count[keep].astype(int),
        "support": support_count[keep].astype(int),
    }
    for layer in layers:
        table[f"{layer.name}_present"] = layer.present[keep]
        table[f"{layer.name}_support"] = layer.support[keep]
    frame = pd.DataFrame(table)
    # The honest headline. A cell where every kind of evidence that could speak does is
    # corroborated; one where two of four do is a partial look, and the ratio says which.
    frame["agreement"] = frame["present"] / frame["support"]
    return frame


def coincidence_summary(table, layers: list[EvidenceVolume]) -> dict[str, object]:
    """What the stack found, stated so a partial look cannot read as a full one."""

    if table is None or not len(table):
        return {
            "cells": 0,
            "layers": [f"{layer.name} ({layer.dimensionality})" for layer in layers],
            "cells_by_present_and_support": [],
            "fully_agreeing_cells": 0,
            "max_support_anywhere": 0,
            "layer_count": len(layers),
            "cells_where_every_layer_could_speak": 0,
        }
    present = np.asarray(table["present"], dtype=int)
    support = np.asarray(table["support"], dtype=int)
    combinations, counts = np.unique(np.stack((present, support)), axis=1, return_counts=True)
    return {
        "cells": int(present.size),
        "layers": [f"{layer.name} ({layer.dimensionality})" for layer in layers],
        "cells_by_present_and_support": [
            {
                "present": int(combinations[0, index]),
                "support": int(combinations[1, index]),
                "cells": int(counts[index]),
            }
            for index in range(combinations.shape[1])
        ],
        "fully_agreeing_cells": int(np.count_nonzero((support > 1) & (present == support))),
        "max_support_anywhere": int(support.max()),
        "layer_count": len(layers),
        "cells_where_every_layer_could_speak": int(np.count_nonzero(support == len(layers))),
    }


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


def belief_from_presence(
    layer: EvidenceVolume,
    source: str,
    *,
    reliability: float,
    absence_reliability: float,
) -> BeliefLayer:
    """A present/support layer as masses: present commits ``reliability`` to the target,
    supported-but-absent commits ``absence_reliability`` against it.

    The two are separate because a mapped favourable unit says more than an unmapped one says
    against: not seeing a host rock at the surface is weak evidence about depth.
    """

    for value in (reliability, absence_reliability):
        if not 0.0 <= value <= 1.0:
            raise ValueError(f"{layer.name}: reliabilities must lie in [0, 1]")
    target = np.where(layer.present, reliability, 0.0)
    against = np.where(layer.support & ~layer.present, absence_reliability, 0.0)
    return BeliefLayer(layer.name, source, layer.dimensionality, target, against)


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


def persistence(beliefs, weights, *, threshold: float) -> np.ndarray:
    """Weighted share of realisations in which a cell's belief reaches ``threshold``.

    ``beliefs`` may be any iterable of same-shaped arrays, so realisations can be generated one
    at a time. It is a frequency over the stated set of plausible models, conditional on the
    priors that weighted them; it is not a probability that the ground is mineralised.
    """

    total = None
    weight_sum = 0.0
    for belief, weight in zip(beliefs, weights, strict=True):
        if weight < 0:
            raise ValueError("realisation weights must be nonnegative")
        hit = (np.asarray(belief) >= threshold).astype(float) * float(weight)
        total = hit if total is None else total + hit
        weight_sum += float(weight)
    if total is None or weight_sum <= 0:
        raise ValueError("persistence needs at least one realisation with positive weight")
    return total / weight_sum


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
