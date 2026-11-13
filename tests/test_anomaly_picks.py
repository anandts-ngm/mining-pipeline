"""The anomaly picks' threshold is three robust standard deviations of what it is applied to,
and a pick list cut at its cap says how many picks the cap dropped."""

from __future__ import annotations

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.core.magnetics import anomalies

EPSG = 32647
SPACING = 10.0
SHAPE = (400, 400)
WEST, NORTH = 559_800.0, 4_950_000.0
# South-first grids with a north-up transform, as the interpretation module returns them.
TRANSFORM = Affine(SPACING, 0.0, WEST, 0.0, -SPACING, NORTH)
NOISE_NT = 7.0


@pytest.fixture
def boundary():
    import geopandas as gpd
    from shapely.geometry import box

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(WEST, NORTH - SHAPE[0] * SPACING, WEST + SHAPE[1] * SPACING, NORTH)],
        crs=f"EPSG:{EPSG}",
    )


def _noise() -> np.ndarray:
    return np.random.default_rng(11).normal(0.0, NOISE_NT, SHAPE)


def test_the_threshold_is_three_robust_standard_deviations_of_the_residual(boundary):
    """On a residual of Gaussian noise alone, three standard deviations leave 0.27 % of the
    cells above the threshold. Taken from the lower four fifths of the magnitudes, as it was,
    the threshold sat at 1.8 standard deviations and passed 7 % of them."""

    grids = {"residual_tmi": _noise()}
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    threshold = float(anomalies.pick_summary(picks, grids)["anomaly_threshold"])
    assert threshold == pytest.approx(3.0 * NOISE_NT, rel=0.02)
    detrended = anomalies._remove_plane(grids["residual_tmi"], TRANSFORM, None)
    assert (np.abs(detrended) > threshold).mean() == pytest.approx(0.0027, abs=0.0005)
    # A pick is strong at twice the threshold, which no cell of this noise reaches.
    assert set(picks["strength"]) == {"moderate"}


def test_an_anomaly_does_not_raise_the_threshold_it_is_picked_against(boundary):
    """A body over a tenth of the grid is 40 times the noise: the median absolute deviation
    looks past it, where a standard deviation would be several times the noise."""

    residual = _noise()
    residual[150:250, 100:260] += 40.0 * NOISE_NT
    grids = {"residual_tmi": residual}
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    threshold = float(anomalies.pick_summary(picks, grids)["anomaly_threshold"])
    assert threshold < 4.5 * NOISE_NT < 3.0 * float(np.std(residual))
    assert picks.sort_values("rank").iloc[0].strength == "high"


def test_an_analytic_signal_is_picked_three_robust_deviations_above_its_median(boundary):
    """The analytic signal is never negative, so its threshold stands on its median."""

    signal = np.abs(_noise())
    grids = {"analytic_signal": signal}
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    middle = float(np.median(signal))
    spread = 1.4826 * float(np.median(np.abs(signal - middle)))
    assert float(picks["threshold_value"].iloc[0]) == pytest.approx(middle + 3.0 * spread)


def test_a_capped_pick_list_says_how_many_picks_the_cap_dropped(boundary):
    grids = {"residual_tmi": _noise()}
    every = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG, max_picks=100_000)
    capped = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG, max_picks=5)
    assert len(every) > 5 and len(capped) == 5
    # The strongest are kept, in their order.
    assert list(capped["easting_m"]) == list(every["easting_m"].head(5))
    assert set(capped["picks_dropped_by_cap"]) == {len(every) - 5}
    assert set(every["picks_dropped_by_cap"]) == {0}
    assert anomalies.pick_summary(capped, grids)["anomaly_picks_dropped_by_cap"] == len(every) - 5
    assert anomalies.pick_summary(every, grids)["anomaly_picks_dropped_by_cap"] == 0
    assert list(capped.columns[: len(anomalies.PICK_COLUMNS)]) == list(anomalies.PICK_COLUMNS)


def test_a_merged_pick_list_counts_what_each_systems_cap_dropped(boundary):
    """The flown and the walked grid are each picked under the cap; the summary adds the two."""

    import geopandas as gpd
    from shapely.geometry import box

    flown = {"residual_tmi": _noise()}
    walked = {"residual_tmi": np.random.default_rng(12).normal(0.0, NOISE_NT, SHAPE)}
    middle = WEST + SHAPE[1] * SPACING / 2
    south = NORTH - SHAPE[0] * SPACING

    def coverage(west: float, east: float, block: str):
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"block_id": [block]}, geometry=[box(west, south, east, NORTH)], crs=f"EPSG:{EPSG}"
        )

    def dropped(grids, cover) -> int:
        every = anomalies.pick_anomalies(
            grids, TRANSFORM, boundary, epsg=EPSG, coverage=cover, max_picks=100_000
        )
        return len(every) - 5

    flown_cover = coverage(WEST, middle, "MAG-B01")
    walked_cover = coverage(middle, WEST + SHAPE[1] * SPACING, "GROUND-B01")
    merged = anomalies.pick_with_ground_survey(
        flown,
        TRANSFORM,
        boundary,
        epsg=EPSG,
        coverage=flown_cover,
        ground_grids=walked,
        ground_transform=TRANSFORM,
        ground_coverage=walked_cover,
        max_picks=5,
    )
    assert (merged["block_id"] == anomalies.GROUND_BLOCK_ID).any()
    assert anomalies.pick_summary(merged, flown)["anomaly_picks_dropped_by_cap"] == dropped(
        flown, flown_cover
    ) + dropped(walked, walked_cover)
