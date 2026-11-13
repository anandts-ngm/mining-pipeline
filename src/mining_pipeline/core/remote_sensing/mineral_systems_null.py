"""How far mineral-system coverage, the zone ranking and the silica trends exceed chance.

Every area shows its relatively strongest responses, so a system's candidate cells and a zone's
best match exist whether or not the groups' anomalies belong together. The null keeps each
absorption feature's anomaly map as it is, with its size, shape and clustering, and moves it as
a whole: each feature's map is shifted by its own random offset on a torus the size of the grid
(a toroidal shift test), so the features keep their own spatial structure and lose only their
alignment with each other. An indicator moves with the feature it is built to measure: groups
seen through one feature (chlorite and calcite at 2.33 um) move together, because that feature
is one measurement and their agreement is not chance.

What is shifted is each indicator's map as the mapping combined it over its dates, and the
shifted maps are made into groups by the rule the mapping's own are
(``mineral_features.GroupMap.of``). An indicator is rarely known alike over the whole
rectangle. The area is not one; a vegetation mask, a swath edge or a date without SWIR leaves
cells unseen; and where an indicator's dates cover different ground, a cell one date sees
keeps that date's whole top share of anomalies while a cell three dates see keeps only those
two of them agree on, for every indicator of that sensor alike. So an indicator's map is
shifted separately within each part of the area that the same dates see. Before the shift the
part's map is unfolded over the rest of the grid: each cell outside the part takes the value
of the cell that mirrors it across the nearest cell of the part, so the map continues beyond
the part with the density and clustering it has inside. After the shift it is cut to the part.

Shifted as one map, the unseen cells would come in as "not anomalous" and make chance look
rarer than it is, by about one over the share of the area the indicator sees; and the parts
few dates see, dense with anomalies for several groups at once, would be spread thin, so that
the dense ground the real groups share only because of their dates would count as agreement
between them.

On every shifted set the whole mapping is repeated: each system's coverage (the share of the
area's observed cells where it reaches its minimum), and the ranked zones with each zone's best
share. A real zone is compared with the zones chance draws, pooled over the shifted sets, not
with chance inside its own outline: the outline was drawn where the anomalies met, so chance
inside it would always look poor. Each observed value is reported with the null's median, its
95th percentile, where the observed value falls in it, and a p-value beside its
Benjamini-Hochberg adjusted value, because several systems and many zones are tested at once.

A shift keeps a map's shapes, so it cannot say whether elongate silica anomalies are more than
chance; :func:`trend_null` asks that of maps whose anomalous thermal pixels are placed at
random.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.remote_sensing.mineral_features import (
    GROUP_PRESENCE_SHARE,
    SHARE_DECIMALS,
    GroupMap,
    Reading,
    elongate_parts,
    feature_support,
    zone_share,
)

__all__ = ["NullTest", "permutation_null", "trend_null"]

#: What a system's coverage record says where the test could not be made.
NOT_OBSERVED = "none of the system's groups is observed in the area"


@dataclass
class NullTest:
    """The observed coverage of each system against its null, each zone's best share against
    the best shares of the zones chance draws, and the counts behind them."""

    systems: dict[str, dict[str, Any]]
    zones: list[dict[str, Any]]
    summary: dict[str, Any]


#: How many times an unseen cell is mirrored across the nearest seen cell before it takes that
#: cell's value. One mirroring fills a margin as deep as the seen ground is wide; the further
#: ones fill deeper margins, as light folds back and forth between two mirrors. Judgement:
#: four, which fills the whole grid from a part a fifth as wide; ground farther from a
#: narrower part takes the value on the part's edge.
UNFOLDINGS = 4


def _fold(index: np.ndarray, size: int) -> np.ndarray:
    """``index`` brought into ``range(size)`` by mirroring at the grid's two edges."""

    index = np.mod(index, 2 * size)
    return np.where(index >= size, 2 * size - 1 - index, index)


def _mirror(seen: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For every cell, the row and column of the ``seen`` cell whose value continues the map
    there: the cell itself where it is seen, else the seen cell that mirrors it across the
    nearest seen cell.

    The nearest seen cell's own value would smear the map's edge across the unseen ground in
    streaks as long as that ground is deep, which no part of the real map looks like; shifted
    in, the streaks widen or narrow the null by the chance of what lay on the edge. A mirror
    image has the density and clustering of the map itself. A cell whose mirror cell is unseen
    too is mirrored again, and takes the nearest seen cell only when ``UNFOLDINGS`` mirrorings
    have not reached seen ground.
    """

    from scipy.ndimage import distance_transform_edt

    _, nearest = distance_transform_edt(~seen, return_indices=True)
    rows, columns = np.indices(seen.shape)
    for _ in range(UNFOLDINGS):
        near_row, near_column = nearest[0][rows, columns], nearest[1][rows, columns]
        rows = _fold(2 * near_row - rows, seen.shape[0])
        columns = _fold(2 * near_column - columns, seen.shape[1])
    return nearest[0][rows, columns], nearest[1][rows, columns]


def _unfolded(reading: Reading) -> list[tuple[np.ndarray, np.ndarray]]:
    """The indicator's combined map, unfolded from each part of the grid that the same dates
    see: the part's cells, and the map continued from them over the whole grid. A cell no date
    sees belongs to no part."""

    if len(reading.seen) > 64:
        raise ValueError("an indicator is read on more dates than a cell codes")
    dates = np.zeros(reading.observed.shape, np.uint64)
    for bit, seen in enumerate(reading.seen):
        dates |= seen.astype(np.uint64) << np.uint64(bit)
    agreed = reading.agreed()
    parts = []
    for seen_by in np.unique(dates[reading.observed]):
        cells = dates == seen_by
        parts.append((cells, agreed[_mirror(cells)]))
    return parts


def _shifted(
    maps: dict[str, GroupMap],
    unfolded: dict[str, list[list[tuple[np.ndarray, np.ndarray]]]],
    rng: np.random.Generator,
) -> dict[str, GroupMap]:
    """The groups rebuilt from their indicators' maps, each moved by its feature's offset
    within each of its parts."""

    features = sorted({r.response[0] for m in maps.values() for r in m.readings})
    shape = next(iter(maps.values())).observed.shape
    offsets = {f: (int(rng.integers(shape[0])), int(rng.integers(shape[1]))) for f in features}
    out = {}
    for group, m in maps.items():
        combined = []
        for reading, parts in zip(m.readings, unfolded[group], strict=True):
            moved = np.zeros(shape, bool)
            for cells, values in parts:
                moved |= np.roll(values, offsets[reading.response[0]], axis=(0, 1)) & cells
            combined.append(moved)
        out[group] = GroupMap.of(shape, m.readings, combined)
    return out


def _observed(groups: list[str], maps: dict[str, GroupMap], grid: Any) -> np.ndarray:
    observed = np.zeros((grid.height, grid.width), bool)
    for group in groups:
        observed |= maps[group].observed
    return observed & grid.inside


def _coverage(observed: np.ndarray, support: np.ndarray, minimum: int) -> float | None:
    """The share of a system's ``observed`` cells where at least ``minimum`` of its groups are
    anomalous (``support``, each feature counted once); none where it observes no cell."""

    if not observed.any():
        return None
    return float((observed & (support >= minimum)).sum() / observed.sum())


def _zone_best_shares(library, ranked, maps, grid, minimum_cells, observed, support) -> list[float]:
    """The ranking repeated on ``maps``: each zone's best share, as ``assemblage_ranking``
    scores it (``observed`` is each system's observed cells and ``support`` its count of
    anomalous groups on ``maps``)."""

    from scipy.ndimage import label

    zone = np.zeros((grid.height, grid.width), bool)
    for name in ranked:
        zone |= observed[name] & (support[name] >= library.systems[name].minimum_groups)
    labels, count = label(zone, structure=np.ones((3, 3)))
    if not count:
        return []
    size = np.bincount(labels.ravel(), minlength=count + 1)
    needed = GROUP_PRESENCE_SHARE * size
    every = list(dict.fromkeys(g for name in ranked for g in library.systems[name].groups))
    seen = {g: np.bincount(labels[maps[g].observed], minlength=count + 1) > 0 for g in every}
    union = {g: np.bincount(labels[maps[g].anomalous], minlength=count + 1) for g in every}
    per_response = {
        g: {
            r: np.bincount(labels[a], minlength=count + 1)
            for r, a in sorted(maps[g].responses.items())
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
            counts = per_response[g]
            reaching = {r for r, n in counts.items() if n[k] >= needed[k]}
            shown[g] = reaching or {max(counts, key=lambda r: (counts[r][k], r))}
        scores = [
            zone_share(library.systems[name].groups, shown)[0]
            for name in ranked
            if any(seen[g][k] for g in library.systems[name].groups)
        ]
        if scores:
            shares.append(round(max(scores), SHARE_DECIMALS))
    return shares


def _rounded(p: float) -> float:
    """A p-value to three significant figures, so a small one is never written as zero."""

    return float(f"{p:.3g}")


def _position(observed: float | None, null: np.ndarray) -> dict[str, Any]:
    finite = null[np.isfinite(null)]
    if observed is None or finite.size == 0:
        return {"null_median": None, "null_p95": None, "null_percentile": None, "p_value": None}
    return {
        "null_median": round(float(np.median(finite)), 4),
        "null_p95": round(float(np.percentile(finite, 95)), 4),
        # The share of null values the observed value beats, and the chance of a null value
        # reaching it, counting the observed one itself so that it is never zero.
        "null_percentile": round(100.0 * float(np.mean(finite < observed)), 1),
        "p_value": _rounded((1 + int((finite >= observed).sum())) / (finite.size + 1)),
    }


def _adjust(records: list[dict[str, Any]]) -> None:
    """Add to each record its p-value adjusted for the number of records tested together
    (Benjamini and Hochberg 1995): the smallest false discovery rate at which the record would
    still be called. A record without a p-value was not tested and is not counted."""

    from scipy.stats import false_discovery_control

    tested = [r for r in records if r["p_value"] is not None]
    adjusted = false_discovery_control([r["p_value"] for r in tested]) if tested else []
    for record in records:
        record["p_value_adjusted"] = None
    for record, value in zip(tested, adjusted, strict=True):
        record["p_value_adjusted"] = _rounded(float(value))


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
    shape = (grid.height, grid.width)
    unfolded = {group: [_unfolded(r) for r in m.readings] for group, m in maps.items()}
    observed = {name: _observed(library.systems[name].groups, maps, grid) for name in systems}
    minimum_cells = max(1, math.ceil(minimum_area / grid.cell_area))
    null_coverage = {name: np.full(model.shifts, np.nan) for name in systems}
    pooled: list[float] = []
    zone_counts = np.zeros(model.shifts)
    for draw in range(model.shifts):
        moved = _shifted(maps, unfolded, rng)
        # One count per system serves its coverage and the zones alike.
        support = {
            name: feature_support(library.systems[name].groups, moved, shape) for name in systems
        }
        for name in systems:
            value = _coverage(observed[name], support[name], library.systems[name].minimum_groups)
            if value is not None:
                null_coverage[name][draw] = value
        shares = _zone_best_shares(library, ranked, moved, grid, minimum_cells, observed, support)
        pooled += shares
        zone_counts[draw] = len(shares)
    out_systems = {}
    for name in systems:
        system = library.systems[name]
        value = _coverage(
            observed[name], feature_support(system.groups, maps, shape), system.minimum_groups
        )
        record: dict[str, Any] = {
            "coverage": None if value is None else round(value, 4),
            "not_tested": NOT_OBSERVED if value is None else None,
        } | _position(value, null_coverage[name])
        median = record["null_median"]
        record["coverage_over_chance"] = (
            round(value / median, 2) if value is not None and median else None
        )
        out_systems[name] = record
    _adjust(list(out_systems.values()))
    null_shares = np.asarray(pooled, dtype=float)
    out_zones = [
        {"zone_id": row["zone_id"]} | _position(float(row["most_like_share"]), null_shares)
        for row in (zones.to_dict("records") if len(zones) else [])
    ]
    _adjust(out_zones)
    limit = float(np.percentile(null_shares, 95)) if pooled else None
    summary = {
        "shifts": model.shifts,
        "seed": model.seed,
        "basis": model.basis,
        "zones": len(zones),
        "null_zones_median": float(np.median(zone_counts)),
        "null_zones_p95": float(np.percentile(zone_counts, 95)),
        "null_best_share_median": None if not pooled else round(float(np.median(null_shares)), 4),
        "null_best_share_p95": None if limit is None else round(limit, 4),
        "zones_above_null_p95": sum(
            1
            for item, share in zip(out_zones, zones.most_like_share, strict=True)
            if item["null_p95"] is not None and float(share) > item["null_p95"]
        ),
        # The zones chance alone would put above that percentile: the share of the null's own
        # best shares above it (5 % or less, the shares being few distinct values).
        "zones_expected_above_null_p95": None
        if limit is None
        else round(len(zones) * float(np.mean(null_shares > round(limit, 4))), 1),
    }
    return NullTest(out_systems, out_zones, summary)


def trend_null(
    silica: GroupMap,
    limits: tuple[int, float, float],
    block: int,
    draws: int,
    seed: int,
) -> dict[str, Any]:
    """The number of elongate silica trends against the numbers that as many anomalous thermal
    pixels draw when placed at random.

    ``limits`` are the smallest trend in cells, its least length in cells and its least
    elongation (:func:`mineral_features.elongate_parts`), and ``block`` the number of grid
    cells across one thermal pixel. A random map holds whole blocks of that size, as many as
    give the group's anomalous area, placed at random among the blocks the group observes and
    cut to the cells it observes, and its trends are counted as the mapping counts them. Four
    thermal pixels in a row or on a diagonal already pass the limits, so random anomalies draw
    trends too: a count within the null's range is not evidence of structure, and a count above
    it says only that the anomalies are more connected and elongate than random pixels.
    """

    count = len(elongate_parts(silica.anomalous, *limits)[1])
    record: dict[str, Any] = {
        "trends": count,
        "draws": draws,
        "seed": seed,
        "block_cells": block,
        "null_median": None,
        "null_p95": None,
        "p_value": None,
    }
    rows, columns = silica.observed.shape
    tall, wide = -(-rows // block), -(-columns // block)
    observed = np.zeros((tall * block, wide * block), bool)
    observed[:rows, :columns] = silica.observed
    held = observed.reshape(tall, block, wide, block).sum(axis=(1, 3)).ravel()
    usable = np.flatnonzero(held)
    if not usable.size or not silica.anomalous.any():
        return record
    blocks = min(usable.size, max(1, round(float(silica.anomalous.sum() / held[usable].mean()))))
    rng = np.random.default_rng(seed)
    null = np.empty(draws)
    for draw in range(draws):
        placed = np.zeros(tall * wide, bool)
        placed[rng.choice(usable, blocks, replace=False)] = True
        cells = np.repeat(np.repeat(placed.reshape(tall, wide), block, axis=0), block, axis=1)
        null[draw] = len(elongate_parts(cells[:rows, :columns] & silica.observed, *limits)[1])
    return record | {
        "null_median": float(np.median(null)),
        "null_p95": float(np.percentile(null, 95)),
        "p_value": _rounded((1 + int((null >= count).sum())) / (draws + 1)),
    }
