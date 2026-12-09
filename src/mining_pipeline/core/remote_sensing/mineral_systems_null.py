"""How far mineral-system coverage, the zone ranking and the silica trends exceed chance.

Every area shows its relatively strongest responses, so a system's candidate cells and a zone's
best match exist whether or not the groups' anomalies belong together. Rock units make several
indicators high or low together (at Nudengiin Khar the ferric and silica anomalies meet five
times as often as independent maps would), so a null that moves each feature on its own counts
the rock units' co-occurrence as evidence. The null here keeps it: every indicator's values are
replaced by a surrogate that keeps the values themselves, the indicator's spatial
autocorrelation and its correlation with every other indicator at every distance, and loses only
where the values lie (multivariate amplitude-adjusted Fourier-transform surrogates: Theiler et
al. 1992, Prichard and Theiler 1994, Schreiber and Schmitz 2000).

Each date of each indicator is ranked over the cells it sees and its ranks turned into normal
scores; the scores are continued over the cells it does not see by mirroring them across the
nearest seen cell, and Fourier-transformed. A surrogate set adds one set of random phases to
every date's transform at once, which keeps every amplitude (each map's autocorrelation) and
every difference of phase between two maps (their cross-correlation at every lag), and moves the
features of all maps together in a new, random arrangement. Back on the grid, each date's
surrogate calls anomalous as many of its seen cells as the date itself does, its highest, so
each date keeps its own count of anomalies inside its own footprint. The dates are then combined
and made into groups by the rule the mapping's own are (``mineral_features.Reading``,
``GroupMap.of``). What the null cannot keep is a rock unit's sharp edge: a small unit high in two
indicators makes their joint extremes more common than a correlation of the whole area implies,
so a system above this null is not proof of alteration.

On every surrogate set the whole mapping is repeated: each system's coverage (the share of the
area's observed cells where it reaches its minimum), and the ranked zones with each zone's best
share. A real zone is compared with the zones chance draws, pooled over the surrogate sets, not
with chance inside its own outline: the outline was drawn where the anomalies met, so chance
inside it would always look poor. Each observed value is reported with the null's median, its
95th percentile, where the observed value falls in it, and a p-value beside its
Benjamini-Hochberg adjusted value, because several systems and many zones are tested at once.

The silica trends are counted against surrogates of the silica map itself whose spectrum is
averaged over directions (:func:`trend_null`): they keep how far the silica anomalies cluster,
as a function of distance, and lose any preferred direction, so a count above them says the
anomalies are more elongate than clusters of their own size would be by chance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.remote_sensing.mineral_features import (
    GroupMap,
    Limits,
    Reading,
    elongate_parts,
    feature_support,
    large_parts,
    native_weights,
    zones,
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
    streaks as long as that ground is deep, which no part of the real map looks like and which
    a Fourier transform reads as structure. A mirror image has the texture of the map itself. A
    cell whose mirror cell is unseen too is mirrored again, and takes the nearest seen cell only
    when ``UNFOLDINGS`` mirrorings have not reached seen ground.
    """

    from scipy.ndimage import distance_transform_edt

    _, nearest = distance_transform_edt(~seen, return_indices=True)
    rows, columns = np.indices(seen.shape)
    for _ in range(UNFOLDINGS):
        near_row, near_column = nearest[0][rows, columns], nearest[1][rows, columns]
        rows = _fold(2 * near_row - rows, seen.shape[0])
        columns = _fold(2 * near_column - columns, seen.shape[1])
    return nearest[0][rows, columns], nearest[1][rows, columns]


@dataclass(frozen=True)
class _Date:
    """One date of one indicator as the surrogates draw it: the cells it sees, how many it
    calls anomalous, and the transform of its normal scores continued over the grid (none where
    it calls none or every seen cell anomalous, which every surrogate repeats)."""

    seen: np.ndarray
    count: int
    spectrum: np.ndarray | None


def _date(values: np.ndarray, seen: np.ndarray, anomalous: np.ndarray) -> _Date:
    from scipy.special import ndtri
    from scipy.stats import rankdata

    count, held = int((anomalous & seen).sum()), int(seen.sum())
    if count == 0 or count >= held:
        return _Date(seen, count, None)
    # Normal scores, so that a few extreme values do not take the transform's whole amplitude
    # and every indicator's surrogate is drawn alike, whatever its distribution (the first step
    # of the amplitude-adjusted surrogate, Theiler et al. 1992).
    scores = np.zeros(seen.shape)
    scores[seen] = ndtri(rankdata(values[seen]) / (held + 1))
    return _Date(seen, count, np.fft.rfft2(scores[_mirror(seen)]))


def _dates(reading: Reading) -> list[_Date]:
    values = reading.values or [
        np.where(seen, anomalous, np.nan)
        for seen, anomalous in zip(reading.seen, reading.anomalous, strict=True)
    ]
    return [
        _date(np.asarray(v, dtype=float), seen, anomalous)
        for v, seen, anomalous in zip(values, reading.seen, reading.anomalous, strict=True)
    ]


def _phases(shape: tuple[int, int], rng: np.random.Generator) -> np.ndarray:
    """Random unit phasors laid out as a real field's transform (``rfft2``): those of white
    noise, which hold the symmetry a real field's transform needs, so the surrogates are real."""

    spectrum = np.fft.rfft2(rng.standard_normal(shape))
    magnitude = np.abs(spectrum)
    return np.where(magnitude > 0, spectrum / np.where(magnitude > 0, magnitude, 1.0), 1.0)


def _top(field: np.ndarray, seen: np.ndarray, count: int) -> np.ndarray:
    """The ``count`` cells of ``seen`` where ``field`` is highest."""

    out = np.zeros(seen.shape, bool)
    held = np.flatnonzero(seen)
    if count <= 0 or not held.size:
        return out
    if count >= held.size:
        out.flat[held] = True
        return out
    values = field.ravel()[held]
    out.flat[held[np.argpartition(values, held.size - count)[held.size - count :]]] = True
    return out


def _surrogate(date: _Date, phases: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    if date.spectrum is None:
        return date.seen.copy() if date.count else np.zeros(shape, bool)
    return _top(np.fft.irfft2(date.spectrum * phases, s=shape), date.seen, date.count)


def _drawn(
    maps: dict[str, GroupMap],
    dates: dict[str, list[list[_Date]]],
    phases: np.ndarray,
    shape: tuple[int, int],
) -> dict[str, GroupMap]:
    """The groups rebuilt from one surrogate set: every date drawn with the same phases."""

    return {
        group: GroupMap.of(
            shape,
            [
                reading.with_anomalous([_surrogate(d, phases, shape) for d in found])
                for reading, found in zip(m.readings, dates[group], strict=True)
            ],
        )
        for group, m in maps.items()
    }


def candidate_cells(
    groups: list[str],
    minimum: int,
    maps: dict[str, GroupMap],
    inside: np.ndarray,
    cell_area: float,
    limits: Limits,
    support: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, int]:
    """A system's candidate areas: connected cells observed inside the area where at least
    ``minimum`` of its ``groups`` are anomalous, each feature and acquisition counted once
    (``support``, counted here where not given), that reach ``limits`` in cells and in native
    pixels (``mineral_features.large_parts``); where they lie, the labels and their number."""

    observed = np.zeros(inside.shape, bool)
    for group in groups:
        observed |= maps[group].observed
    if support is None:
        support = feature_support(groups, maps, inside.shape)
    return large_parts(
        observed & inside & (support >= minimum), native_weights(groups, maps, cell_area), limits
    )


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
    zone_frame,
    limits: Limits,
) -> NullTest:
    """Each system's coverage and each ranked zone's best share against ``library.null.draws``
    surrogate sets drawn from ``library.null.seed``; ``ranked`` are the systems the zones are
    ranked against, ``zone_frame`` the ranking frame and ``limits`` the least candidate area, as
    the mapping drew them. ``library`` and ``grid`` are the mapping's ``Library`` and ``Grid``,
    taken as they come: the mapping calls this module, which therefore does not import it."""

    model = library.null
    rng = np.random.default_rng(model.seed)
    shape = (grid.height, grid.width)
    dates = {group: [_dates(r) for r in m.readings] for group, m in maps.items()}
    observed = {name: _observed(library.systems[name].groups, maps, grid) for name in systems}
    declared = {name: library.systems[name].groups for name in ranked}
    null_coverage = {name: np.full(model.draws, np.nan) for name in systems}
    pooled: list[float] = []
    zone_counts = np.zeros(model.draws)
    for draw in range(model.draws):
        moved = _drawn(maps, dates, _phases(shape, rng), shape)
        # One count per system serves its coverage and the zones alike.
        support = {
            name: feature_support(library.systems[name].groups, moved, shape) for name in systems
        }
        for name in systems:
            value = _coverage(observed[name], support[name], library.systems[name].minimum_groups)
            if value is not None:
                null_coverage[name][draw] = value
        candidates = {
            name: candidate_cells(
                declared[name], library.systems[name].minimum_groups, moved, grid.inside,
                grid.cell_area, limits, support[name],
            )[0]
            for name in ranked
        }  # fmt: skip
        shares = [z.best for z in zones(declared, moved, candidates)[1] if z.best is not None]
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
        for row in (zone_frame.to_dict("records") if len(zone_frame) else [])
    ]
    _adjust(out_zones)
    limit = float(np.percentile(null_shares, 95)) if pooled else None
    summary = {
        "draws": model.draws,
        "seed": model.seed,
        "basis": model.basis,
        "zones": len(zone_frame),
        "null_zones_median": float(np.median(zone_counts)),
        "null_zones_p95": float(np.percentile(zone_counts, 95)),
        "null_best_share_median": None if not pooled else round(float(np.median(null_shares)), 4),
        "null_best_share_p95": None if limit is None else round(limit, 4),
        "zones_above_null_p95": sum(
            1
            for item, share in zip(out_zones, zone_frame.most_like_share, strict=True)
            if item["null_p95"] is not None and float(share) > item["null_p95"]
        ),
        # The zones chance alone would put above that percentile: the share of the null's own
        # best shares above it (5 % or less, the shares being few distinct values).
        "zones_expected_above_null_p95": None
        if limit is None
        else round(len(zone_frame) * float(np.mean(null_shares > round(limit, 4))), 1),
    }
    return NullTest(out_systems, out_zones, summary)


def _isotropic(amplitude: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """A real field's transform amplitudes (``rfft2`` layout) replaced by their root mean square
    over each ring of equal spatial frequency: the field keeps its autocorrelation as a function
    of distance and loses its preferred directions (the spectral representation of an isotropic
    random field, Shinozuka and Deodatis 1996)."""

    rows, columns = shape
    radius = np.hypot(np.fft.fftfreq(rows)[:, None], np.fft.rfftfreq(columns)[None, :])
    ring = np.rint(radius * max(rows, columns)).astype(int)
    power = np.bincount(ring.ravel(), weights=(amplitude**2).ravel())
    cells = np.bincount(ring.ravel())
    return np.sqrt(power / np.maximum(cells, 1))[ring]


def trend_null(
    silica: GroupMap,
    limits: Limits,
    minimum_length: float,
    minimum_elongation: float,
    cell_area: float,
    draws: int,
    seed: int,
) -> dict[str, Any]:
    """The number of elongate silica trends against the numbers drawn by surrogates of the
    silica map that keep how its anomalies cluster and lose their direction.

    ``limits``, ``minimum_length`` (cells) and ``minimum_elongation`` are the trend limits
    (:func:`mineral_features.elongate_parts`), read in native pixels from the silica map's own
    pixels (``cell_area`` the grid cell's). The map of anomalous cells, continued over the
    unobserved cells by mirroring, keeps its spectrum's amplitude averaged over directions
    (:func:`_isotropic`) under random phases; each surrogate calls anomalous as many observed
    cells as the map holds, its highest, and its trends are counted as the mapping counts them.
    Clustered anomalies draw connected and sometimes elongate parts by chance: a count within the
    null's range is not evidence of structure, and a count above it says only that the anomalies
    are more elongate than clusters of their size without a preferred direction.
    """

    pixel = silica.pixel if silica.pixel is not None else np.full(silica.observed.shape, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        weights = cell_area / pixel**2
    weights = np.where(np.isfinite(weights), weights, 1.0)
    count = len(
        elongate_parts(silica.anomalous, limits, minimum_length, minimum_elongation, weights)[1]
    )
    record: dict[str, Any] = {
        "trends": count,
        "draws": draws,
        "seed": seed,
        "null_median": None,
        "null_p95": None,
        "p_value": None,
    }
    anomalous = int((silica.anomalous & silica.observed).sum())
    if not anomalous or anomalous >= int(silica.observed.sum()):
        return record
    shape = silica.observed.shape
    field = silica.anomalous.astype(float)[_mirror(silica.observed)]
    amplitude = _isotropic(np.abs(np.fft.rfft2(field - field.mean())), shape)
    rng = np.random.default_rng(seed)
    null = np.empty(draws)
    for draw in range(draws):
        cells = _top(
            np.fft.irfft2(amplitude * _phases(shape, rng), s=shape), silica.observed, anomalous
        )
        null[draw] = len(
            elongate_parts(cells, limits, minimum_length, minimum_elongation, weights)[1]
        )
    return record | {
        "null_median": float(np.median(null)),
        "null_p95": float(np.percentile(null, 95)),
        "p_value": _rounded((1 + int((null >= count).sum())) / (draws + 1)),
    }
