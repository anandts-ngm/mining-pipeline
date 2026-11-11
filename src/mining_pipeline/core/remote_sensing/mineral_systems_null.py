"""How far mineral-system coverage and the zone ranking exceed what chance alignment gives.

Every area shows its relatively strongest responses, so a system's candidate cells and a zone's
best match exist whether or not the groups' anomalies belong together. The null keeps each
absorption feature's anomaly map as it is, with its size, shape and clustering, and moves it as
a whole: each feature's map is shifted by its own random offset on a torus the size of the grid
(a toroidal shift test), so the features keep their own spatial structure and lose only their
alignment with each other. A cell can hold a shifted anomaly only where its group is observed,
as in the real maps. Groups seen through one feature (chlorite and calcite at 2.33 um) move
together, because that feature is one measurement and their agreement is not chance.

The area is rarely a rectangle, so before shifting each map's cells outside the area take the
value of the nearest cell inside it; otherwise a shift would carry empty ground into the area
and make chance look rarer than it is.

On every shifted set the whole mapping is repeated: each system's coverage (the share of the
area's observed cells where it reaches its minimum), and the ranked zones with each zone's best
share. A real zone is compared with the zones chance draws, pooled over the shifted sets, not
with chance inside its own outline: the outline was drawn where the anomalies met, so chance
inside it would always look poor. Each observed value is reported with the null's median, its
95th percentile and where the observed value falls in it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.remote_sensing.mineral_features import (
    GROUP_PRESENCE_SHARE,
    GroupMap,
    feature_support,
    zone_share,
)

__all__ = ["NullTest", "coverage", "permutation_null"]


@dataclass
class NullTest:
    """The observed coverage of each system against its null, each zone's best share against
    the best shares of the zones chance draws, and the counts behind them."""

    systems: dict[str, dict[str, Any]]
    zones: list[dict[str, Any]]
    summary: dict[str, Any]


def _nearest_inside(inside: np.ndarray) -> tuple[np.ndarray, ...]:
    """For every grid cell, the indices of the nearest cell inside the area."""

    from scipy.ndimage import distance_transform_edt

    _, indices = distance_transform_edt(~inside, return_indices=True)
    return tuple(indices)


def _shifted(maps: dict[str, GroupMap], fill, rng: np.random.Generator) -> dict[str, GroupMap]:
    features = sorted({f for m in maps.values() for f in m.features})
    shape = next(iter(maps.values())).observed.shape
    offsets = {f: (int(rng.integers(shape[0])), int(rng.integers(shape[1]))) for f in features}
    out = {}
    for group, m in maps.items():
        moved = {
            f: np.roll(anomalous[fill], offsets[f], axis=(0, 1)) & m.observed
            for f, anomalous in m.features.items()
        }
        anomalous = np.zeros(shape, bool)
        for value in moved.values():
            anomalous |= value
        out[group] = GroupMap(m.observed, anomalous, moved)
    return out


def _observed(groups: list[str], maps: dict[str, GroupMap], grid: Any) -> np.ndarray:
    observed = np.zeros((grid.height, grid.width), bool)
    for group in groups:
        observed |= maps[group].observed
    return observed & grid.inside


def coverage(groups: list[str], minimum: int, maps: dict[str, GroupMap], grid: Any) -> float:
    """The share of the area's cells observing any of ``groups`` where at least ``minimum`` of
    them are anomalous, each feature counted once."""

    observed = _observed(groups, maps, grid)
    if not observed.any():
        return math.nan
    support = feature_support(groups, maps, observed.shape)
    return float((observed & (support >= minimum)).sum() / observed.sum())


def _zone_best_shares(library, ranked, maps, grid, minimum_cells, observed) -> list[float]:
    """The ranking repeated on ``maps``: each zone's best share, as ``assemblage_ranking``
    scores it (``observed`` is each ranked system's observed cells)."""

    from scipy.ndimage import label

    zone = np.zeros((grid.height, grid.width), bool)
    for name in ranked:
        system = library.systems[name]
        zone |= observed[name] & (
            feature_support(system.groups, maps, zone.shape) >= system.minimum_groups
        )
    labels, count = label(zone, structure=np.ones((3, 3)))
    if not count:
        return []
    size = np.bincount(labels.ravel(), minlength=count + 1)
    needed = GROUP_PRESENCE_SHARE * size
    every = list(dict.fromkeys(g for name in ranked for g in library.systems[name].groups))
    seen = {g: np.bincount(labels[maps[g].observed], minlength=count + 1) > 0 for g in every}
    union = {g: np.bincount(labels[maps[g].anomalous], minlength=count + 1) for g in every}
    per_feature = {
        g: {
            f: np.bincount(labels[a], minlength=count + 1)
            for f, a in sorted(maps[g].features.items())
        }
        for g in every
    }
    shares = []
    for k in range(1, count + 1):
        if size[k] < minimum_cells:
            continue
        shown = {}
        for g in every:
            if not (seen[g][k] and union[g][k] >= needed[k]):
                continue
            counts = per_feature[g]
            reaching = {f for f, n in counts.items() if n[k] >= needed[k]}
            shown[g] = reaching or {max(counts, key=lambda f: (counts[f][k], f))}
        scores = [
            zone_share(library.systems[name].groups, shown)[0]
            for name in ranked
            if any(seen[g][k] for g in library.systems[name].groups)
        ]
        if scores:
            shares.append(max(scores))
    return shares


def _position(observed: float, null: np.ndarray) -> dict[str, Any]:
    finite = null[np.isfinite(null)]
    if not np.isfinite(observed) or finite.size == 0:
        return {"null_median": None, "null_p95": None, "null_percentile": None, "p_value": None}
    return {
        "null_median": round(float(np.median(finite)), 4),
        "null_p95": round(float(np.percentile(finite, 95)), 4),
        # The share of null values the observed value beats, and the chance of a null value
        # reaching it, counting the observed one itself so that it is never zero.
        "null_percentile": round(100.0 * float(np.mean(finite < observed)), 1),
        "p_value": round((1 + int((finite >= observed).sum())) / (finite.size + 1), 4),
    }


def permutation_null(
    library: Any,
    systems: list[str],
    ranked: list[str],
    maps: dict[str, GroupMap],
    grid: Any,
    zones,
    minimum_area: float,
) -> NullTest:
    """Each system's coverage and each ranked zone's best share against
    ``library.null.shifts`` toroidal shifts of the feature maps, drawn from
    ``library.null.seed``; ``ranked`` are the systems the zones are ranked against, ``zones``
    the ranking frame and ``minimum_area`` the smallest zone in square metres, as the ranking
    drew them. ``library`` and ``grid`` are the mapping's ``Library`` and ``Grid``, taken as
    they come: the mapping calls this module, which therefore does not import it."""

    model = library.null
    rng = np.random.default_rng(model.seed)
    fill = _nearest_inside(grid.inside)
    observed = {name: _observed(library.systems[name].groups, maps, grid) for name in systems}
    minimum_cells = max(1, math.ceil(minimum_area / grid.cell_area))
    null_coverage = {name: np.empty(model.shifts) for name in systems}
    pooled: list[float] = []
    zone_counts = np.zeros(model.shifts)
    for draw in range(model.shifts):
        moved = _shifted(maps, fill, rng)
        for name in systems:
            system = library.systems[name]
            null_coverage[name][draw] = coverage(system.groups, system.minimum_groups, moved, grid)
        shares = _zone_best_shares(library, ranked, moved, grid, minimum_cells, observed)
        pooled += shares
        zone_counts[draw] = len(shares)
    out_systems = {}
    for name in systems:
        system = library.systems[name]
        observed_coverage = coverage(system.groups, system.minimum_groups, maps, grid)
        record = {"coverage": round(observed_coverage, 4)} | _position(
            observed_coverage, null_coverage[name]
        )
        median = record["null_median"]
        record["coverage_over_chance"] = round(observed_coverage / median, 2) if median else None
        out_systems[name] = record
    null_shares = np.asarray(pooled, dtype=float)
    out_zones = [
        {"zone_id": row["zone_id"]} | _position(float(row["most_like_share"]), null_shares)
        for row in (zones.to_dict("records") if len(zones) else [])
    ]
    beyond = sum(
        1
        for item, share in zip(out_zones, zones.most_like_share, strict=True)
        if item["null_p95"] is not None and float(share) > item["null_p95"]
    )
    summary = {
        "shifts": model.shifts,
        "seed": model.seed,
        "basis": model.basis,
        "zones": len(zones),
        "null_zones_median": float(np.median(zone_counts)),
        "null_zones_p95": float(np.percentile(zone_counts, 95)),
        "null_best_share_median": None if not pooled else round(float(np.median(null_shares)), 4),
        "null_best_share_p95": None
        if not pooled
        else round(float(np.percentile(null_shares, 95)), 4),
        "zones_above_null_p95": beyond,
    }
    return NullTest(out_systems, out_zones, summary)
