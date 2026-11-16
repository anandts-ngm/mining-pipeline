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


def _library(groups: int = 2, minimum: int = 2, shifts: int = 99, seed: int = 0) -> ms.Library:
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
            "null": {"shifts": shifts, "seed": seed, "basis": "x"},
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


def _observation(library: ms.Library, group: str, anomalous: np.ndarray, seen: np.ndarray):
    """One scene of the group's indicator, seen in ``seen`` and anomalous in ``anomalous``."""

    values = np.where(seen, anomalous.astype(float), np.nan)
    indicator = library.groups[group].indicators[0]
    return ms.Observation(group, indicator, None, "scene", "sensor", values, anomalous & seen, 0.5)


def _clustered(rng, seen: np.ndarray, share: float, sigma: float = 1.0) -> np.ndarray:
    """A spatially clustered map anomalous over ``share`` of the cells of ``seen``."""

    values = gaussian_filter(rng.standard_normal(seen.shape), sigma)
    return seen & (values > np.quantile(values[seen], 1.0 - share))


def _null(library: ms.Library, found: list[ms.Observation], grid: ms.Grid):
    system = library.systems["together"]
    maps = ms.group_maps(system.groups, found, grid)
    rasters = {"together": ms.system_support(system, maps, grid)[0]}
    zones = ms.assemblage_ranking(library, ["together"], maps, rasters, grid, 0.0)
    return null_tests.permutation_null(library, ["together"], ["together"], maps, grid, zones, 0.0)


def test_a_group_observed_over_part_of_the_area_does_not_make_chance_look_rarer():
    """Two unrelated anomaly maps, the second observed over 60 % of the area: the cells the
    second group does not see must not be shifted in as ground without anomalies, or chance
    is diluted by one over the observed share and every coverage looks 1.7 times chance."""

    grid = _grid()
    partly = grid.inside & (np.arange(SIZE) < 0.6 * SIZE)[None, :]
    coverage, chance, significant, trials = 0.0, 0.0, 0, 40
    for trial in range(trials):
        rng = np.random.default_rng(100 + trial)
        library = _library(shifts=99, seed=trial)
        found = [
            _observation(library, "group_0", _clustered(rng, grid.inside, 0.1), grid.inside),
            _observation(library, "group_1", _clustered(rng, partly, 0.1), partly),
        ]
        record = _null(library, found, grid).systems["together"]
        coverage += record["coverage"]
        chance += record["null_median"]
        significant += record["p_value"] < 0.05
    # The summed coverage over the summed medians of the nulls: a little above 1 even where
    # both groups are observed everywhere, because a null's median lies below its mean. The
    # diluted null gave 1.9 here.
    assert 0.9 < coverage / chance < 1.2
    # About one trial in twenty falls below 0.05 by chance: two of forty, and seldom over six.
    # The diluted null called sixteen.
    assert significant <= 6


def test_ground_that_more_dates_see_keeps_its_own_share_of_anomalies_when_shifted():
    """An indicator's first date sees the whole area and its second only the west half, where
    the two never agree: the west half holds no anomaly and the east half the first date's.
    Shifted as one map, the east half's anomalies would land in the west half, where the real
    map can hold none, and meet the second group there."""

    grid = _grid()
    library = _library(shifts=49)
    west = grid.inside & (np.arange(SIZE) < SIZE // 2)[None, :]
    rng = np.random.default_rng(3)
    found = [
        _observation(library, "group_0", _clustered(rng, grid.inside, 0.2), grid.inside),
        _observation(library, "group_0", np.zeros_like(west), west),
        _observation(library, "group_1", west, west),
    ]
    maps = ms.group_maps(["group_0", "group_1"], found, grid)
    assert not maps["group_0"].anomalous[west].any()
    assert maps["group_0"].anomalous[grid.inside & ~west].mean() == pytest.approx(0.2, abs=0.05)
    record = _null(library, found, grid).systems["together"]
    assert (record["coverage"], record["null_median"], record["null_p95"]) == (0.0, 0.0, 0.0)
    assert record["p_value"] == 1.0


def test_a_zone_does_not_beat_chance_zones_of_the_same_share():
    """Two of three groups anomalous everywhere: every shift redraws the same zone with the
    same share of two thirds, which the real zone equals and does not exceed."""

    grid = _grid()
    library = _library(groups=3, minimum=2, shifts=19)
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


def test_each_shift_counts_a_systems_groups_once(monkeypatch):
    """The count of anomalous groups per cell is the costly step: one count per system and
    shift serves the coverage and the zones alike."""

    grid = _grid()
    library = _library(shifts=19)
    rng = np.random.default_rng(1)
    found = [
        _observation(library, name, _clustered(rng, grid.inside, 0.1), grid.inside)
        for name in ("group_0", "group_1")
    ]
    calls = []
    counted = null_tests.feature_support

    def counting(groups, maps, shape):
        calls.append(tuple(groups))
        return counted(groups, maps, shape)

    system = library.systems["together"]
    maps = ms.group_maps(system.groups, found, grid)
    rasters = {"together": ms.system_support(system, maps, grid)[0]}
    zones = ms.assemblage_ranking(library, ["together"], maps, rasters, grid, 0.0)
    monkeypatch.setattr(null_tests, "feature_support", counting)
    null_tests.permutation_null(library, ["together"], ["together"], maps, grid, zones, 0.0)
    # Once for the observed maps and once for each shifted set.
    assert len(calls) == 1 + library.null.shifts


def test_p_values_are_adjusted_for_the_tests_made_together():
    """Seven systems tested at 0.05 give a false positive three times in ten; the adjusted
    value is the false discovery rate at which a test would still be called."""

    records = [{"p_value": p} for p in (0.01, 0.04, None, 0.03, 0.5)]
    null_tests._adjust(records)
    # Benjamini-Hochberg over the four tested: 0.01 x 4/1, 0.03 x 4/2, 0.04 x 4/3, 0.5 x 4/4,
    # each no larger than the next.
    assert [r["p_value_adjusted"] for r in records] == [0.04, 0.0533, None, 0.0533, 0.5]
    library = ms.load_library(LIBRARY)
    assert library.null.shifts == 999
    assert any("Benjamini" in reference for reference in library.references)
    # A small chance is never written as zero.
    assert null_tests._position(1.0, np.zeros(40000))["p_value"] == pytest.approx(2.5e-5)


def test_random_thermal_anomalies_draw_no_more_trends_than_their_null():
    """Four 90 m thermal pixels in a row or on a diagonal pass the trend limits, so randomly
    placed anomalies draw elongate trends: their count is chance, and the null says so."""

    cells, block = 300, 3
    inside = np.ones((cells, cells), bool)
    # At least 2 ha of 30 m cells, 300 m long and three times as long as wide.
    limits = (23, 300.0 / CELL, 3.0)
    counts, within = [], 0
    for trial in range(12):
        rng = np.random.default_rng(200 + trial)
        pixels = rng.random((cells // block, cells // block)) < 0.05
        anomalous = np.repeat(np.repeat(pixels, block, axis=0), block, axis=1)
        record = null_tests.trend_null(
            mineral_features.GroupMap(inside, anomalous), limits, block, 99, trial
        )
        assert record["trends"] == len(mineral_features.elongate_parts(anomalous, *limits)[1])
        counts.append(record["trends"])
        within += record["trends"] <= record["null_p95"] and record["p_value"] > 0.05
    # Random pixels do draw trends, and about one count in twenty lies beyond its null.
    assert sum(counts) >= 6 and within >= 10
    # Thirteen straight strips are structure, and stand above what random pixels draw.
    strips = np.zeros((cells, cells), bool)
    for row in range(8, cells, 24):
        strips[row : row + 3, 30:210] = True
    record = null_tests.trend_null(mineral_features.GroupMap(inside, strips), limits, block, 99, 0)
    assert record["trends"] == 13 > record["null_p95"] and record["p_value"] == 0.01
    # A shift moves the map as a whole and keeps its trends, so it cannot be their null.
    shifted = np.roll(strips, (37, 11), axis=(0, 1))
    assert len(mineral_features.elongate_parts(shifted, *limits)[1]) == 13
    empty = mineral_features.GroupMap(inside, np.zeros((cells, cells), bool))
    assert null_tests.trend_null(empty, limits, block, 99, 0)["p_value"] is None
