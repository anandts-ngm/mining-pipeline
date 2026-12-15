"""How far mineral-system coverage, the zone ranking and the silica trends exceed chance.

Every area shows its relatively strongest responses, so a system's candidate cells and a zone's
best match exist whether or not the groups' anomalies belong together. Rock units make several
indicators high or low together (at Nudengiin Khar the ferric and silica anomalies meet five
times as often as independent maps would), so a null that moves each feature on its own counts
the rock units' co-occurrence as evidence. The null here keeps more of it: every indicator's
normal scores, continued over its unseen cells, are replaced by a surrogate that keeps their
spectrum and their cross-spectrum with every other indicator's, and loses where the values lie
(multivariate Fourier-transform surrogates of rank-normalised fields: Theiler et al. 1992,
Prichard and Theiler 1994, Schreiber and Schmitz 2000).

Each date of each indicator is ranked over the cells it sees and its ranks turned into normal
scores; the scores are continued over the cells it does not see by mirroring them across the
nearest seen cell, and Fourier-transformed. A surrogate set adds one set of random phases to
every date's transform at once, which keeps every amplitude (the continued scores'
autocorrelation) and every difference of phase between two of them (their cross-correlation at
every lag, exactly, on the continued scores), and moves the features of all maps together in a
new, random arrangement. What is preserved is that transformed quantity, not the indicators'
own values or their anomaly maps: back on the grid each date's surrogate is masked to its own
footprint and calls anomalous as many of its seen cells as the date itself does, its highest,
so each date keeps its count of anomalies inside its footprint, but the masking, the threshold,
the combination of dates and the groups' choice of indicator (``mineral_features.Reading``,
``GroupMap.of``, the rule the mapping's own groups follow) need not keep the binary maps'
correlations: on paired synthetic fields an overlap of 108 anomalous cells became 5 to 103 in
the surrogates (audit SAT-08). A p-value here is relative to this surrogate model alone. What
the null cannot keep either is a rock unit's sharp edge: a small unit high in two indicators
makes their joint extremes more common than a correlation of the whole area implies, so a
system above this null is not proof of alteration, and none of it is proof of a deposit.

On every surrogate set the whole mapping is repeated: each system's coverage (the share of the
area's observed cells where it reaches its minimum), and the ranked zones with each zone's best
share. A real zone is compared with the zones chance draws, pooled over the surrogate sets, not
with chance inside its own outline: the outline was drawn where the anomalies met, so chance
inside it would always look poor. Pooling weighs a surrogate set by the number of zones it
draws, and the zones of one set are not independent of each other. Each observed value is reported with the null's median, its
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
    candidate_cells,
    elongate_parts,
    feature_support,
    pixel_weights,
    zones,
)

__all__ = ["NullTest", "permutation_null", "trend_null"]

#: What a system's coverage record says where the test could not be made.
NOT_OBSERVED = "none of the system's groups is observed in the area"
#: What it says where the coverage is counted over testable cells and none is.
NOT_TESTABLE = "no cell of the area can show the system's minimum of groups"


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
    """The groups rebuilt from one surrogate set: every date drawn with the same phases, and
    combined by the rule that combined the mapping's own (``GroupMap.combination``)."""

    return {
        group: GroupMap.of(
            shape,
            [
                reading.with_anomalous([_surrogate(d, phases, shape) for d in found])
                for reading, found in zip(m.readings, dates[group], strict=True)
            ],
            m.combination,
        )
        for group, m in maps.items()
    }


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
    coverage: dict[str, np.ndarray] | None = None,
) -> NullTest:
    """Each system's coverage and each ranked zone's best share against ``library.null.draws``
    surrogate sets drawn from ``library.null.seed``; ``ranked`` are the systems the zones are
    ranked against, ``zone_frame`` the ranking frame and ``limits`` the least candidate area, as
    the mapping drew them. ``library`` and ``grid`` are the mapping's ``Library`` and ``Grid``,
    taken as they come: the mapping calls this module, which therefore does not import it.

    ``coverage`` gives the cells each system's coverage is counted over, as the mapping counts
    them (``mineral_systems.covered_cells``); without it, every cell where any of the system's
    groups is observed, the method of record. The surrogates keep every reading's footprint, so
    the cells are the same on every surrogate set, and a coverage and its null share one
    denominator."""

    model = library.null
    rng = np.random.default_rng(model.seed)
    shape = (grid.height, grid.width)
    dates = {group: [_dates(r) for r in m.readings] for group, m in maps.items()}
    observed = {
        name: _observed(library.systems[name].groups, maps, grid)
        if coverage is None
        else coverage[name] & grid.inside
        for name in systems
    }
    reason = NOT_OBSERVED if coverage is None else NOT_TESTABLE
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
            "not_tested": reason if value is None else None,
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
    *,
    moments: str = "cell_centres",
) -> dict[str, Any]:
    """The number of elongate silica trends against the numbers drawn by surrogates of the
    silica map that keep how its anomalies cluster and lose their direction; ``moments`` is how
    the mapping measures a trend, so real and surrogate parts are measured alike.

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

    weights = pixel_weights(silica.pixel, cell_area, silica.observed.shape)
    count = len(
        elongate_parts(
            silica.anomalous, limits, minimum_length, minimum_elongation, weights, moments=moments
        )[1]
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
            elongate_parts(
                cells, limits, minimum_length, minimum_elongation, weights, moments=moments
            )[1]
        )
    return record | {
        "null_median": float(np.median(null)),
        "null_p95": float(np.percentile(null, 95)),
        "p_value": _rounded((1 + int((null >= count).sum())) / (draws + 1)),
    }
