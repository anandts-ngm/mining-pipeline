"""Belief layers on a common voxel grid, one builder per kind of evidence.

Each builder states where its evidence can speak and how strongly; everything else stays
uncommitted. The reliabilities, thresholds and transition widths are declared by the caller's
methodology, never chosen here, so a ranking can always be traced back to stated choices.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.interpretation.target_model import SourceModel
from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    belief_from_values,
)

__all__ = [
    "GridMember",
    "depth_below_ground",
    "downhole_source",
    "geophysical_source",
    "halo_values",
    "host_rock_source",
    "surface_source",
]


@dataclass(frozen=True)
class GridMember:
    """One complete model resampled to the grid: its values and where it may be trusted."""

    label: str
    values: np.ndarray
    supported: np.ndarray


def depth_below_ground(grid: VoxelGrid, ground: np.ndarray) -> np.ndarray:
    """(cells,) depth of each cell centre below the ground of its column; negative in air."""

    _, _, z = grid.centres()
    surface = np.asarray(ground, dtype=float).reshape(grid.shape[0], grid.shape[1])
    return (surface[:, :, None] - z[None, None, :]).ravel()


def _percentile(values, supported, q):
    chosen = np.asarray(values, float)[np.asarray(supported, bool)]
    chosen = chosen[np.isfinite(chosen)]
    if not len(chosen):
        raise ValueError("a member has no supported finite values to set a threshold from")
    return float(np.percentile(chosen, q))


def geophysical_source(
    name: str,
    members: Sequence[GridMember],
    *,
    threshold_percentiles: Sequence[float],
    reliability: float,
    width_fraction: float,
    increasing: bool = True,
    groups: Sequence[str] | None = None,
) -> SourceModel:
    """Options are every accepted member at every threshold bracket, equally weighted.

    The threshold is that member's own percentile of its supported cells, so a member that is
    smoother or rougher is judged against its own distribution. The logistic width is
    ``width_fraction`` times the spread between the lowest and highest brackets, so the step is
    as soft as the disagreement about where it should be.
    """

    if not members or not threshold_percentiles:
        raise ValueError(f"{name}: at least one member and one threshold bracket are needed")
    options, labels, option_groups = [], [], []
    low, high = min(threshold_percentiles), max(threshold_percentiles)
    for index, member in enumerate(members):
        spread = _percentile(member.values, member.supported, high) - _percentile(
            member.values, member.supported, low
        )
        width = max(abs(spread) * width_fraction, 1e-12)
        for q in threshold_percentiles:
            threshold = _percentile(member.values, member.supported, q)

            def build(member=member, threshold=threshold, width=width, q=q):
                return belief_from_values(
                    f"{name}:{member.label}:P{q:g}",
                    name,
                    member.values,
                    member.supported,
                    threshold=threshold,
                    width=width,
                    reliability=reliability,
                    increasing=increasing,
                )

            options.append(build)
            labels.append(f"{member.label}@P{q:g}")
            option_groups.append(groups[index] if groups is not None else "all")
    return SourceModel(
        name,
        options,
        np.ones(len(options)),
        labels,
        option_groups=option_groups if groups is not None else None,
    )


def halo_values(
    member: GridMember,
    grid: VoxelGrid,
    *,
    high_percentile: float,
    low_percentile: float,
    distance_m: float,
) -> GridMember:
    """A competing reading of the same model: low values lying close to high ones.

    For a magnetite-destructive alteration halo around a magnetic core, the favourable ground
    is not the high itself but the low-susceptibility shell within ``distance_m`` of it. The
    result is an indicator (1 favourable, 0 not) on the member's own support.
    """

    from scipy import ndimage

    values = np.asarray(member.values, float)
    supported = np.asarray(member.supported, bool) & np.isfinite(values)
    high = supported & (values >= _percentile(values, supported, high_percentile))
    low = supported & (values <= _percentile(values, supported, low_percentile))
    distance = ndimage.distance_transform_edt(~high.reshape(grid.shape)) * grid.cell
    indicator = (low & (distance.ravel() <= distance_m)).astype(float)
    return GridMember(f"{member.label}:halo", indicator, supported)


def host_rock_source(
    name: str,
    classes: np.ndarray,
    weights: np.ndarray,
    labels: Sequence[str],
    grid: VoxelGrid,
    *,
    host_classes: Sequence[int],
    supported: np.ndarray,
    contact_distance_m: float,
    reliability: float,
    absence_reliability: float,
    groups: Sequence[str] | None = None,
) -> SourceModel:
    """Permissive host per geological model: inside a host class or within reach of its contact."""

    from scipy import ndimage

    support = np.asarray(supported, bool)

    def make(row: int):
        def build():
            host = np.isin(classes[row], np.asarray(host_classes))
            distance = ndimage.distance_transform_edt(~host.reshape(grid.shape)) * grid.cell
            present = support & (host | (distance.ravel() <= contact_distance_m))
            target = np.where(present, reliability, 0.0)
            against = np.where(support & ~present, absence_reliability, 0.0)
            return BeliefLayer(f"{name}:{labels[row]}", name, "volume", target, against)

        return build

    return SourceModel(
        name,
        [make(row) for row in range(classes.shape[0])],
        np.asarray(weights, dtype=float),
        list(labels),
        option_groups=list(groups) if groups is not None else None,
    )


def surface_source(
    name: str,
    grid: VoxelGrid,
    *,
    depth: np.ndarray,
    probability: np.ndarray,
    supported: np.ndarray,
    reliability: float,
    decay_lengths_m: Sequence[float],
) -> SourceModel:
    """Surface evidence carried down its column with an exponential decay, one option per length.

    ``probability`` is a per-column (nx, ny) chance of exceeding the anomaly threshold (from
    indicator kriging, say) and ``supported`` where it was estimated with real support. Whether
    a surface anomaly says anything about depth is itself uncertain, so each decay length is a
    competing assumption; a length of zero keeps the evidence in the uppermost ground cell only.
    """

    p = np.asarray(probability, float).reshape(grid.shape[0], grid.shape[1])
    ok = np.asarray(supported, bool).reshape(grid.shape[0], grid.shape[1]) & np.isfinite(p)
    d = np.asarray(depth, float).reshape(grid.shape)
    below = d > 0
    top = below & ~np.concatenate((below[:, :, 1:], np.zeros_like(below[:, :, :1])), axis=2)

    def make(length: float):
        def build():
            if length <= 0:
                weight = top.astype(float)
            else:
                weight = np.where(below, np.exp(-np.maximum(d, 0.0) / length), 0.0)
            scale = reliability * weight * ok[:, :, None]
            target = (scale * np.where(ok, p, 0.0)[:, :, None]).ravel()
            against = (scale * np.where(ok, 1.0 - p, 0.0)[:, :, None]).ravel()
            return BeliefLayer(f"{name}:decay{length:g}", name, "surface", target, against)

        return build

    return SourceModel(
        name,
        [make(float(length)) for length in decay_lengths_m],
        np.ones(len(decay_lengths_m)),
        [f"decay {float(length):g} m" for length in decay_lengths_m],
    )


def downhole_source(
    name: str,
    grid: VoxelGrid,
    *,
    cell_draws: np.ndarray,
    favour: np.ndarray,
    reliability: np.ndarray,
    continuity_m: Sequence[float] = (0.0,),
) -> SourceModel:
    """Downhole samples whose positions are uncertain, as layers of averaged masses.

    ``cell_draws`` is (samples, draws) flat cell indices (-1 outside the grid) for each
    sample's position draws; ``favour`` (samples,) is how strongly each value favours the target
    (0 to 1, e.g. a logistic of the grade against a threshold) and ``reliability`` (samples,)
    its method and verification discount. A sample sits in a cell with the share of draws that
    put it there; within a cell, samples are averaged, so a hole cannot corroborate itself, and
    a cell only partly occupied commits only that share.

    How far a drilled interval speaks for the ground around it is not known, so each value of
    ``continuity_m`` is a competing option: the sample's share tapers to zero at that distance
    (a compact Wendland kernel), and zero keeps it to the cells it occupies.
    """

    from mining_pipeline.core.geostatistics import wendland

    draws = np.asarray(cell_draws)
    count = grid.count
    per_draw = 1.0 / draws.shape[1]
    occupied = [
        np.unique(draws[sample][draws[sample] >= 0], return_counts=True)
        for sample in range(draws.shape[0])
    ]
    layers = []
    for reach in continuity_m:
        steps = int(np.floor(float(reach) / grid.cell))
        span = np.arange(-steps, steps + 1)
        offsets = np.stack(np.meshgrid(span, span, span, indexing="ij"), axis=-1).reshape(-1, 3)
        if reach > 0:
            weights = wendland(np.linalg.norm(offsets, axis=1) * grid.cell, float(reach))
            offsets, weights = offsets[weights > 0], weights[weights > 0]
        else:
            offsets, weights = np.zeros((1, 3), dtype=int), np.ones(1)
        occupancy = np.zeros(count)
        target = np.zeros(count)
        against = np.zeros(count)
        for sample, (cells, hits) in enumerate(occupied):
            if not len(cells):
                continue
            ijk = np.stack(np.unravel_index(cells, grid.shape), axis=1)
            near = ijk[:, None, :] + offsets[None, :, :]
            inside = np.all((near >= 0) & (near < np.asarray(grid.shape)), axis=2)
            safe = np.where(inside[..., None], near, 0)
            flat = np.ravel_multi_index((safe[..., 0], safe[..., 1], safe[..., 2]), grid.shape)
            share = (hits * per_draw)[:, None] * weights[None, :] * inside
            np.add.at(occupancy, flat.ravel(), share.ravel())
            np.add.at(target, flat.ravel(), (share * reliability[sample] * favour[sample]).ravel())
            np.add.at(
                against, flat.ravel(), (share * reliability[sample] * (1 - favour[sample])).ravel()
            )
        # Share-weighted mean of the samples in a cell, times how fully they occupy it.
        seen = occupancy > 0
        scale = np.where(seen, np.minimum(occupancy, 1.0) / np.where(seen, occupancy, 1.0), 0.0)
        layers.append(
            BeliefLayer(
                f"{name}:samples within {float(reach):g} m",
                name,
                "volume",
                target * scale,
                against * scale,
            )
        )
    labels = [f"continuity {float(reach):g} m" for reach in continuity_m]
    return SourceModel(name, layers, np.full(len(layers), 1.0 / len(layers)), labels)
