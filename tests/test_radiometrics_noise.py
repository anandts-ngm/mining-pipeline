"""Reading-to-reading scatter beyond counting statistics, and the floor the data leave shared."""

import numpy as np
import pytest

from mining_pipeline.core.radiometrics import gridding, levelling, noise
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.lines import survey_lines_of
from tests.helpers.radiometrics import synthetic_survey


def _lines(count=20, readings=200, *, seed=0, shared=0.0, independent=0.0, counting=1.0):
    """Lines of readings 3 s and 12 m apart over a slowly varying ground."""

    rng = np.random.default_rng(seed)
    line_ids = np.repeat([f"L{index:02d}" for index in range(count)], readings)
    along = np.tile(np.arange(readings) * 12.0, count)
    times = np.tile(np.arange(readings) * 3000.0, count) + np.repeat(
        np.arange(count) * 1e6, readings
    )
    ground = 100 + 5 * np.sin(along / 400.0)
    values = (
        ground
        + shared * rng.standard_normal()
        + independent * rng.standard_normal(len(ground))
        + counting * rng.standard_normal(len(ground))
    )
    return line_ids, times, values, np.full(len(values), counting), along


def test_an_error_every_reading_shares_leaves_no_excess():
    line_ids, times, values, counting, along = _lines(shared=10.0, counting=2.0)
    excess = noise.consecutive_excess(line_ids, times, values, counting, x=along, y=0 * along)
    # The shared error cancels in each difference; what is left is counting noise and the
    # ground's change over 12 m.
    assert excess.report["survey"]["excess_variance"] < 0.05 * 4.0
    assert excess.report["survey"]["median_pair_distance_m"] == pytest.approx(12.0)


def test_independent_noise_beyond_counting_is_recovered():
    line_ids, times, values, counting, _along = _lines(independent=3.0, counting=2.0)
    excess = noise.consecutive_excess(line_ids, times, values, counting)
    assert excess.report["survey"]["excess_variance"] == pytest.approx(9.0, rel=0.1)
    assert excess.report["survey"]["excess_over_counting"] == pytest.approx(9.0 / 4.0, rel=0.1)
    assert np.allclose(excess.variance, excess.report["survey"]["excess_variance"])


def test_a_block_with_too_few_pairs_takes_the_survey_excess():
    line_ids, times, values, counting, _along = _lines(count=3, independent=3.0, counting=2.0)
    blocks = np.where(line_ids == "L00", "small", "large")
    # Leave the small block only a few pairs.
    keep = (line_ids != "L00") | (np.arange(len(line_ids)) % 200 < 20)
    excess = noise.consecutive_excess(
        line_ids[keep], times[keep], values[keep], counting[keep], blocks=blocks[keep]
    )
    assert excess.report["blocks"]["small"]["basis"] == "the survey's"
    assert excess.report["blocks"]["large"]["basis"] == "own pairs"
    small = blocks[keep] == "small"
    assert np.allclose(excess.variance[small], excess.report["survey"]["excess_variance"])


def test_readings_more_than_one_analysis_apart_are_not_paired():
    line_ids, times, values, counting, _along = _lines(count=1, readings=50)
    times = times * 2.0
    excess = noise.consecutive_excess(line_ids, times, values, counting)
    assert excess.report["survey"]["pairs"] == 0
    assert np.all(excess.variance == 0)


def test_the_shared_floor_is_what_the_excess_leaves():
    assert noise.shared_floor([3.0, 3.0, 3.0], [0.0, 5.0, 16.0]) == pytest.approx([3.0, 2.0, 0.0])


SETTINGS = RadiometricSettings(
    variogram_max_distance_m=400.0,
    variogram_max_records=1500,
    bootstrap_samples=20,
    grid_validation=False,
)


def _gridded(records):
    lines, line_id = survey_lines_of(records, SETTINGS, 32646)
    records["line_id"] = line_id
    report = levelling.level(levelling.crossover_values(records, lines, SETTINGS), lines, SETTINGS)
    records = levelling.apply(records, report, lines)
    return gridding.grid(records, lines, None, SETTINGS, report)


def test_a_floor_that_changes_from_reading_to_reading_is_not_carried_as_shared():
    records = synthetic_survey({}, seed=4)
    # The reported floor is 0.15 % K, and the readings carry exactly that much more scatter,
    # drawn afresh for every reading: the floor is random, not shared.
    rng = np.random.default_rng(9)
    records["k_pct"] = records.k_pct + 0.15 * rng.standard_normal(len(records))
    records["k_pct_sigma_counting"] = np.hypot(records.k_pct_sigma_counting, 0.15)
    records["k_pct_sigma_counting_floor"] = 0.15
    grids = _gridded(records)
    floor = grids.layers["k_pct"]["floor_sigma"]
    covered = np.isfinite(floor)
    assert np.median(floor[covered]) < 0.05
    entry = grids.blocks["RAD-B01"]["quantities"]["k_pct"]
    assert entry["median_reported_floor_sigma"] == pytest.approx(0.15)
    assert entry["consecutive_excess"]["excess_variance"] == pytest.approx(0.15**2, rel=0.25)
