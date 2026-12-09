"""The anomaly picks' threshold is three robust standard deviations of what it is applied to,
every pick above it is kept, the grid picked is the reduction to the pole only where its
assumption is accepted, and each pick's polarity is its larger residual lobe."""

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


def test_every_pick_above_the_threshold_is_kept(boundary):
    """Nudengiin Khar's walking grid held 223 picks and the list kept 60, the positions of the
    other 163 unsaved; now the table holds them all, strongest first."""

    grids = {"residual_tmi": _noise()}
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    threshold = float(picks["threshold_value"].iloc[0])
    detrended = anomalies._remove_plane(grids["residual_tmi"], TRANSFORM, None)
    rows = ((NORTH - picks["northing_m"]) // SPACING).astype(int)
    columns = ((picks["easting_m"] - WEST) // SPACING).astype(int)
    assert len(picks) > 60
    assert (np.abs(np.flipud(detrended)[rows, columns]) > threshold).all()
    assert list(picks["rank"]) == list(range(1, len(picks) + 1))
    assert list(picks.columns[: len(anomalies.PICK_COLUMNS)]) == list(anomalies.PICK_COLUMNS)


def _body(sign: float, centre=(200, 200), width=6.0):
    rows, columns = np.mgrid[0 : SHAPE[0], 0 : SHAPE[1]]
    return (
        sign
        * 2_000.0
        * np.exp(-((rows - centre[0]) ** 2 + (columns - centre[1]) ** 2) / (2 * width**2))
    )


def test_the_analytic_signal_is_picked_unless_the_reduction_to_the_pole_is_accepted(boundary):
    residual = _noise() + _body(1.0)
    grids = {
        "residual_tmi": residual,
        "reduced_to_pole": residual,
        "analytic_signal": np.abs(np.gradient(residual, SPACING)[0]) + 0.01 * np.abs(_noise()),
    }
    walked = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    accepted = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG, rtp_supported=True)
    assert set(walked["pick_basis"]) == {"analytic_signal"}
    assert set(accepted["pick_basis"]) == {"reduced_to_pole"}
    summary = anomalies.pick_summary(walked, grids)
    assert summary["anomaly_pick_basis"] == "analytic_signal"
    assert summary["anomaly_regional_removed"] == "none"


@pytest.mark.parametrize(
    ("sign", "inclination", "polarity", "remanence"),
    [
        (-1.0, 66.5, "negative", True),
        (1.0, 66.5, "positive", False),
        (-1.0, 30.0, "negative", False),
        (1.0, -60.0, "positive", True),
    ],
    ids=["low-under-steep-north", "high-under-steep-north", "low-near-equator", "high-south"],
)
def test_a_dominant_lobe_against_the_inducing_field_indicates_remanence(
    boundary, sign, inclination, polarity, remanence
):
    """Nudengiin Khar's strongest walking anomaly is a 2,015 nT low under a field inclined 66
    degrees down: induction alone gives a dominant high there."""

    residual = _noise() + _body(sign) - _body(sign, centre=(200, 215)) * 0.3
    grids = {"residual_tmi": residual, "analytic_signal": np.abs(_body(1.0)) + np.abs(_noise())}
    picks = anomalies.pick_anomalies(
        grids, TRANSFORM, boundary, epsg=EPSG, inclination_deg=inclination
    )
    top = picks.sort_values("rank").iloc[0]
    assert top.polarity == polarity
    assert bool(top.remanence_indicated) is remanence
    assert abs(top.dominant_lobe_nt) > 1_500.0
    summary = anomalies.pick_summary(picks, grids)
    assert summary["anomaly_picks_remanence_indicated"] == int(picks["remanence_indicated"].sum())
