"""A block-averaged reading's uncertainty carries what the field does across its bin."""

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.repeat_pairs import bin_planes


def _groups(count: int, per_bin: int) -> dict[tuple[int, int], np.ndarray]:
    return {(k, 0): np.arange(k * per_bin, (k + 1) * per_bin) for k in range(count)}


def test_a_field_that_changes_linearly_across_a_bin_adds_no_uncertainty():
    rng = np.random.default_rng(0)
    x, y = rng.uniform(0, 25, 40), rng.uniform(0, 25, 40)
    # The bin mean of a planar field is its value at the bin's mean position, however steep.
    planar = 300.0 + 40.0 * x - 25.0 * y
    assert bin_planes(x, y, planar, _groups(2, 20))[0] == pytest.approx([0.0, 0.0], abs=1e-9)


def test_curvature_across_a_bin_becomes_its_uncertainty_and_too_few_readings_show_none():
    rng = np.random.default_rng(1)
    x, y = rng.uniform(-12.5, 12.5, 23), rng.uniform(-12.5, 12.5, 23)
    curved = 2.0 * (x**2 + y**2)
    spread = bin_planes(x, y, curved, {(0, 0): np.arange(20), (1, 0): np.arange(20, 23)})[0]
    # The curvature, which the model cannot reproduce at the bin's centre, is of the size of the
    # readings' scatter about their plane; three readings fit a plane exactly.
    design = np.column_stack((np.ones(20), x[:20], y[:20]))
    residual = curved[:20] - design @ np.linalg.lstsq(design, curved[:20], rcond=None)[0]
    assert spread[0] == pytest.approx(np.sqrt(np.sum(residual**2) / 17))
    assert spread[0] > 50.0 and spread[1] == 0.0


def test_a_block_averaged_survey_combines_reading_and_bin_uncertainty(tmp_path):
    import geopandas as gpd

    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.numerical_inversion import _prepare_block_averaged

    rng = np.random.default_rng(2)
    x, y = rng.uniform(0, 400, 20_000), rng.uniform(0, 400, 20_000)
    table = pd.DataFrame(
        {
            "levelled_nt": 1e4 * np.exp(-((x - 200) ** 2 + (y - 200) ** 2) / 2e3),
            "uncertainty_nt": 2.0,
            "gps_altitude_m": 1002.0,
            "terrain_m": 1000.0,
            "line_id": (y // 20).astype(int).astype(str),
            "agl_m": 2.0,
            "igrf_total_nt": 59_000.0,
            "igrf_inclination_deg": 69.0,
            "igrf_declination_deg": -8.8,
        }
    )
    frame = gpd.GeoDataFrame(table, geometry=gpd.points_from_xy(x, y), crs=32649)  # ty: ignore[no-matching-overload]
    frame["source_line"] = frame["line_id"]
    settings = CampaignSettings(target_epsg=32649, inversion_noise_floor_nt=2.0)
    prepared = _prepare_block_averaged(frame, settings)
    reading, spread = prepared["reading_uncertainty"], prepared["representation_uncertainty"]
    assert np.allclose(prepared["uncertainty"], np.hypot(reading, spread))
    assert np.all(reading == 2.0)
    # Over the steep source the bins are far less certain than the sensor; in the flat
    # surroundings the sensor's error stands.
    assert spread.max() > 10 * reading.max() and np.median(prepared["uncertainty"]) < 5.0
    # Both parts are kept with the run: in the residual table and summarised in the metadata.
    from mining_pipeline.core.magnetics.numerical_inversion import _uncertainty_summary
    from mining_pipeline.core.magnetics.observation_tables import write_residuals

    summary = _uncertainty_summary(prepared)
    assert summary["reading_median"] == 2.0
    assert summary["representation_p95"] == pytest.approx(np.percentile(spread, 95))
    observed = prepared["observed"]
    path = write_residuals(
        frame, prepared["indices"], observed, observed, tmp_path / "r.parquet", prepared=prepared
    )
    written = pd.read_parquet(path)
    assert np.allclose(written.representation_uncertainty_nt, spread)
    assert np.allclose(written.reading_uncertainty_nt, reading)
    # Bins of under four readings borrow an error and the record counts them.
    assert prepared["error_model"]["bins_with_borrowed_representation"] >= 0


def test_a_bin_of_under_four_readings_borrows_its_representation_error():
    from mining_pipeline.core.magnetics.numerical_inversion import _bin_spreads

    # Four bins of six readings in a row beside one bin of three disagreeing readings (the
    # Nogoon Tolgoi bin of 13 November 2026, two readings at -25 nT and one at +3,885 nT), and
    # a bin of one reading far from any bin with a plane.
    groups = {(k, 0): np.arange(6 * k, 6 * k + 6) for k in range(4)}
    groups[(4, 0)] = np.arange(24, 27)
    groups[(9, 9)] = np.arange(27, 28)
    values = np.zeros(28)
    values[24:27] = [-25.0, -25.0, 3885.0]
    spread = np.array([4.0, 6.0, 8.0, 10.0, 0.0, 0.0])
    filled, borrowed = _bin_spreads(spread, values, groups)
    # Bins with a plane keep their own scatter.
    assert filled[:4] == pytest.approx(spread[:4])
    assert borrowed.tolist() == [False] * 4 + [True, True]
    # Three readings 3,900 nT apart carry their own standard deviation, far above the 10 nT of
    # the one neighbour with a plane: the bin is no longer fitted as if its mean were exact.
    assert filled[4] == pytest.approx(np.std(values[24:27], ddof=1))
    # A lone reading with no neighbour takes the median of every bin with a plane.
    assert filled[5] == pytest.approx(np.median(spread[:4]))


def test_a_quiet_bin_of_two_readings_takes_its_neighbours_error():
    from mining_pipeline.core.magnetics.numerical_inversion import _bin_spreads

    groups = {(0, 0): np.arange(0, 5), (1, 0): np.arange(5, 10), (0, 1): np.arange(10, 12)}
    filled, borrowed = _bin_spreads(np.array([3.0, 7.0, 0.0]), np.full(12, 100.0), groups)
    assert filled[2] == pytest.approx(5.0) and borrowed.tolist() == [False, False, True]
