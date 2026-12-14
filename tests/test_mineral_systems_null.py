"""The chance tests of the mineral-system mapping say what unrelated anomaly maps would give."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from scipy.ndimage import gaussian_filter
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import mineral_features
from mining_pipeline.core.remote_sensing import mineral_systems as ms
from mining_pipeline.core.remote_sensing import mineral_systems_null as null_tests

LIBRARY = Path(__file__).resolve().parents[1] / "config" / "methodology" / "mineral_systems.json"
EPSG = 32649
X0, Y1, CELL, SIZE = 600000.0, 5403000.0, 30.0, 100
ANY = mineral_features.Limits(1, 0.0)


def _library(groups: int = 2, minimum: int = 2, draws: int = 99, seed: int = 0) -> ms.Library:
    """``groups`` mineral groups, each seen through a feature of its own, and one system that
    needs ``minimum`` of them together."""

    names = [f"group_{k}" for k in range(groups)]
    return ms.Library.model_validate(
        {
            "version": "test",
            "basis": "test",
            "features": {f"feature_{k}": {"label": "x", "basis": "x"} for k in range(groups)},
            "groups": {
                name: {
                    "label": name,
                    "indicators": [
                        {
                            "source": "geology",
                            "product": f"Index_{k}",
                            "feature": f"feature_{k}",
                            "basis": "x",
                        }
                    ],
                }
                for k, name in enumerate(names)
            },  # fmt: skip
            "systems": {
                "together": {
                    "label": "Together",
                    "groups": names,
                    "minimum_groups": minimum,
                    "minimum_groups_basis": "x",
                    "basis": "x",
                }
            },  # fmt: skip
            "anomaly": {"noise_multiple": 3, "basis": "x"},
            "crosstalk": {"products": ["Index_0"], "corrected_by": ["x"], "basis": "x"},
            "null": {"draws": draws, "seed": seed, "basis": "x"},
            "dry_vegetation": {
                "product": "x",
                "featureless": 0,
                "masks": ["x"],
                "basis": "x",
                "unscreened": "x",
            },
        }  # fmt: skip
    )


def _grid() -> ms.Grid:
    area = gpd.GeoDataFrame(geometry=[box(X0, Y1 - SIZE * CELL, X0 + SIZE * CELL, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    return ms.area_grid(area, EPSG, CELL)


def _observation(library, group, anomalous, seen, values=None, scene=None):
    """One scene of the group's indicator, seen in ``seen`` and anomalous in ``anomalous``;
    each group is read from an acquisition of its own unless ``scene`` names one."""

    values = np.where(seen, anomalous.astype(float) if values is None else values, np.nan)
    indicator = library.groups[group].indicators[0]
    return ms.Observation(
        group, indicator, None, scene or group, "sensor", values, anomalous & seen, 0.5
    )


def _field(rng, sigma: float) -> np.ndarray:
    return gaussian_filter(rng.standard_normal((SIZE, SIZE)), sigma)


def _top(values: np.ndarray, seen: np.ndarray, share: float) -> np.ndarray:
    return seen & (values > np.quantile(values[seen], 1.0 - share))


def _null(library: ms.Library, found: list[ms.Observation], grid: ms.Grid, limits=ANY):
    system = library.systems["together"]
    maps = ms.group_maps(system.groups, found, grid)
    raster = ms.system_support(system, maps, grid)[0]
    _, keep = ms.candidate_polygons("together", system, raster, maps, grid, limits)
    zones = ms.assemblage_ranking(library, ["together"], maps, {"together": keep}, grid)
    return null_tests.permutation_null(
        library, ["together"], ["together"], maps, grid, zones, limits
    )


def test_unrelated_clustered_maps_are_called_no_more_often_than_chance():
    """Two clustered anomaly maps drawn apart, the second observed over 60 % of the area: the
    surrogates keep each map's clustering and its footprint, so the coverage of both together
    stands near the surrogates' median and seldom beyond their 95th percentile. A null that
    shifted in the unobserved ground as ground without anomalies made every coverage look 1.7
    times chance."""

    grid = _grid()
    partly = grid.inside & (np.arange(SIZE) < 0.6 * SIZE)[None, :]
    coverage, chance, significant, trials = 0.0, 0.0, 0, 30
    for trial in range(trials):
        rng = np.random.default_rng(100 + trial)
        library = _library(draws=49, seed=trial)
        first, second = _field(rng, 2.0), _field(rng, 2.0)
        found = [
            _observation(library, "group_0", _top(first, grid.inside, 0.1), grid.inside, first),
            _observation(library, "group_1", _top(second, partly, 0.1), partly, second),
        ]
        record = _null(library, found, grid).systems["together"]
        coverage += record["coverage"]
        chance += record["null_median"]
        significant += record["p_value"] < 0.05
    assert 0.8 < coverage / chance < 1.25
    # About one trial in twenty falls below 0.05 by chance.
    assert significant <= 5


def test_the_surrogates_keep_the_correlation_between_two_indicators():
    """A rock unit high in two indicators makes their anomalies meet: maps that share most of
    one field meet far more often than independent maps would. A null that moved each map on
    its own would call that meeting alteration; the surrogates keep it, so the system is no
    rarer than chance."""

    grid = _grid()
    rng = np.random.default_rng(7)
    rock = _field(rng, 3.0)
    first = rock + 0.3 * _field(rng, 3.0)
    second = rock + 0.3 * _field(rng, 3.0)
    library = _library(draws=99)
    found = [
        _observation(library, "group_0", _top(first, grid.inside, 0.1), grid.inside, first),
        _observation(library, "group_1", _top(second, grid.inside, 0.1), grid.inside, second),
    ]
    record = _null(library, found, grid).systems["together"]
    # Independent maps would meet over 1 % of the area; these meet over five times that.
    assert record["coverage"] > 0.05
    assert record["null_median"] > 0.6 * record["coverage"]
    assert record["p_value"] > 0.05
    # Each surrogate keeps its date's own count of anomalies.
    reading = ms.group_maps(["group_0"], found[:1], grid)["group_0"].readings[0]
    (date,) = null_tests._dates(reading)
    phases = null_tests._phases((SIZE, SIZE), np.random.default_rng(0))
    assert null_tests._surrogate(date, phases, (SIZE, SIZE)).sum() == found[0].anomalous.sum()


def test_ground_a_date_does_not_see_takes_no_anomaly_from_the_surrogates():
    """An indicator's first date sees the whole area and its second only the west half, where
    the two never agree: the west half holds no anomaly and the east half the first date's.
    Each date's surrogate calls anomalous only cells that date sees, so the west half stays
    without anomalies and never meets the second group there."""

    grid = _grid()
    library = _library(draws=49)
    west = grid.inside & (np.arange(SIZE) < SIZE // 2)[None, :]
    rng = np.random.default_rng(3)
    first = _field(rng, 1.0)
    found = [
        _observation(library, "group_0", _top(first, grid.inside, 0.2), grid.inside, first),
        _observation(library, "group_0", np.zeros_like(west), west, scene="group_0_second"),
        _observation(library, "group_1", west, west),
    ]
    maps = ms.group_maps(["group_0", "group_1"], found, grid)
    assert not maps["group_0"].anomalous[west].any()
    assert maps["group_0"].anomalous[grid.inside & ~west].mean() == pytest.approx(0.2, abs=0.05)
    record = _null(library, found, grid).systems["together"]
    assert record["coverage"] == 0.0 and record["p_value"] == 1.0


def test_a_zone_does_not_beat_chance_zones_of_the_same_share():
    """Two of three groups anomalous everywhere: every surrogate set redraws the same zone with
    the same share of two thirds, which the real zone equals and does not exceed."""

    grid = _grid()
    library = _library(groups=3, minimum=2, draws=19)
    everywhere, nowhere = grid.inside, np.zeros_like(grid.inside)
    found = [
        _observation(library, "group_0", everywhere, grid.inside),
        _observation(library, "group_1", everywhere, grid.inside),
        _observation(library, "group_2", nowhere, grid.inside),
    ]
    result = _null(library, found, grid)
    (zone,) = result.zones
    assert zone["null_median"] == pytest.approx(0.667) and zone["null_percentile"] == 0.0
    assert zone["p_value"] == 1.0 and zone["p_value_adjusted"] == 1.0
    assert result.summary["zones_above_null_p95"] == 0
    assert result.summary["zones_expected_above_null_p95"] == 0.0


def test_each_surrogate_set_counts_a_systems_groups_once(monkeypatch):
    """The count of anomalous groups per cell is the costly step: one count per system and
    surrogate set serves the coverage and the zones alike."""

    grid = _grid()
    library = _library(draws=19)
    rng = np.random.default_rng(1)
    found = []
    for name in ("group_0", "group_1"):
        values = _field(rng, 1.0)
        found.append(
            _observation(library, name, _top(values, grid.inside, 0.1), grid.inside, values)
        )
    calls = []
    counted = null_tests.feature_support

    def counting(groups, maps, shape):
        calls.append(tuple(groups))
        return counted(groups, maps, shape)

    system = library.systems["together"]
    maps = ms.group_maps(system.groups, found, grid)
    raster = ms.system_support(system, maps, grid)[0]
    _, keep = ms.candidate_polygons("together", system, raster, maps, grid, ANY)
    zones = ms.assemblage_ranking(library, ["together"], maps, {"together": keep}, grid)
    monkeypatch.setattr(null_tests, "feature_support", counting)
    null_tests.permutation_null(library, ["together"], ["together"], maps, grid, zones, ANY)
    # Once for the observed maps and once for each surrogate set.
    assert len(calls) == 1 + library.null.draws


def test_p_values_are_adjusted_for_the_tests_made_together():
    """Seven systems tested at 0.05 give a false positive three times in ten; the adjusted
    value is the false discovery rate at which a test would still be called."""

    records = [{"p_value": p} for p in (0.01, 0.04, None, 0.03, 0.5)]
    null_tests._adjust(records)
    # Benjamini-Hochberg over the four tested: 0.01 x 4/1, 0.03 x 4/2, 0.04 x 4/3, 0.5 x 4/4,
    # each no larger than the next.
    assert [r["p_value_adjusted"] for r in records] == [0.04, 0.0533, None, 0.0533, 0.5]
    library = ms.load_library(LIBRARY)
    assert library.null.draws == 999
    for author in ("Benjamini", "Theiler", "Schreiber", "Shinozuka"):
        assert any(reference.startswith(author) for reference in library.references), author
    # A small chance is never written as zero.
    assert null_tests._position(1.0, np.zeros(40000))["p_value"] == pytest.approx(2.5e-5)


def test_the_mirror_continues_a_map_with_its_own_texture():
    """A date that sees only the west half is continued over the east half by its mirror
    image, so the transform reads no edge where the seen ground ends."""

    seen = np.zeros((8, 8), bool)
    seen[:, :4] = True
    rows, columns = null_tests._mirror(seen)
    assert seen[rows, columns].all()
    assert (columns[:, :4] == np.arange(4)).all()
    # Column 4 is mirrored across column 3, the nearest seen one, onto column 2; column 5 onto
    # column 1.
    assert (columns[:, 4] == 2).all() and (columns[:, 5] == 1).all()


def test_random_clusters_draw_no_more_trends_than_their_null():
    """Clustered anomalies without a preferred direction draw elongate parts by chance: their
    count is within the null's range. Straight strips are structure, and stand above it."""

    cells = 200
    inside = np.ones((cells, cells), bool)
    # At least 2 ha of 30 m cells, 300 m long and three times as long as wide.
    limits = (mineral_features.Limits(23, 0.0), 300.0 / CELL, 3.0)

    def silica(anomalous):
        return mineral_features.GroupMap(inside, anomalous, pixel=np.full((cells, cells), CELL))

    within = 0
    for trial in range(8):
        rng = np.random.default_rng(200 + trial)
        values = gaussian_filter(rng.standard_normal((cells, cells)), 2.0)
        anomalous = values > np.quantile(values, 0.95)
        record = null_tests.trend_null(silica(anomalous), *limits, CELL * CELL, 49, trial)
        assert record["trends"] == len(mineral_features.elongate_parts(anomalous, *limits)[1])
        within += record["p_value"] > 0.05
    assert within >= 6
    strips = np.zeros((cells, cells), bool)
    for row in range(8, cells, 24):
        strips[row : row + 3, 30:170] = True
    record = null_tests.trend_null(silica(strips), *limits, CELL * CELL, 99, 0)
    assert record["trends"] == 8 > record["null_p95"] and record["p_value"] == 0.01
    # A shift moves the map as a whole and keeps its trends, so it cannot be their null.
    shifted = np.roll(strips, (37, 11), axis=(0, 1))
    assert len(mineral_features.elongate_parts(shifted, *limits)[1]) == 8
    empty = silica(np.zeros((cells, cells), bool))
    assert null_tests.trend_null(empty, *limits, CELL * CELL, 99, 0)["p_value"] is None


def test_a_trend_of_too_few_native_pixels_is_not_counted():
    """A 90 m thermal map's strip three pixels wide and twelve long passes the cell limits on a
    30 m grid, but at 300 m pixels it rests on less than four of them."""

    anomalous = np.zeros((60, 60), bool)
    anomalous[20:23, 10:46] = True
    limits = (mineral_features.Limits(23, 4.0), 300.0 / CELL, 3.0)
    for pixel, found in ((90.0, 1), (300.0, 0)):
        weights = mineral_features.pixel_weights(np.full((60, 60), pixel), CELL * CELL, (60, 60))
        parts = mineral_features.elongate_parts(anomalous, *limits, weights)[1]
        assert len(parts) == found, pixel


def test_the_chance_test_says_what_its_surrogates_keep_and_what_they_do_not():
    """SAT-08: the description promised the indicators' values and their correlations at
    every lag, which the masked, thresholded and recombined anomaly maps do not keep."""

    from mining_pipeline.core.remote_sensing import mineral_systems_null
    from mining_pipeline.products import mineral_systems_sheets

    doc = mineral_systems_null.__doc__ or ""
    assert "keeps the values themselves" not in doc
    assert "relative to this surrogate model" in doc
    text = mineral_systems_sheets._null_statement(
        {"null": {"draws": 999, "seed": 0, "null_best_share_p95": None, "zones": 0}}
    )
    assert "keeps the values" not in text and "overlaps are not kept" in text
    # The library's own basis, which runs record and packages quote, says the same.
    from mining_pipeline.core.methodology import methodology_resource_path

    basis = ms.load_library(methodology_resource_path("mineral_systems.json")).null.basis
    assert "keeps the values themselves" not in basis
    assert "does not keep the indicators' own values or their anomaly maps" in basis
    assert "relative to this surrogate model alone" in basis
    assert "not independent of each other" in basis
