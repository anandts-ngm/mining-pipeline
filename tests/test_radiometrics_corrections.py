"""Gamma-ray records: placement, footprint clearance, height response, normalisation and conversion."""

from typing import Literal

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.radiometrics import corrections, height, normalization, records
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from tests.helpers.radiometrics import START_MS, write_recording

DECLARED_STP: dict[Literal["k40", "th232", "tc"], float] = {
    "k40": 0.0122,
    "th232": 0.0088,
    "tc": 0.0082,
}
PASS_COLUMNS = ["x", "y", "recording", "centre_time_ms"]


def _cell_fit(frame: pd.DataFrame, value: str, *, samples: int) -> dict:
    """The repeated-pass fit with the laser range taken as the footprint clearance unless given."""

    if "clearance_m" not in frame:
        frame = frame.assign(clearance_m=frame.equivalent_clearance_m)
    return height.repeated_pass_fit(
        frame,
        value,
        cell_m=40.0,
        min_records=4,
        min_passes=2,
        min_spread_m=10.0,
        samples=samples,
        seed=0,
    )


def _pass(cell: int, flight: int) -> tuple:
    """A record over one ground cell from its own flight, so each record is a separate pass."""

    return (40.0 * cell + 5, 5.0, f"flight{flight}", START_MS + 3000.0 * cell)


def _records(rows: int, **columns) -> pd.DataFrame:
    """A record table with every column the corrections read, at nominal values."""

    base = {
        "recording": "r1",
        "centre_time_ms": START_MS + 3000.0 * np.arange(rows),
        "x": 1000.0 + 12.0 * np.arange(rows),
        "y": np.full(rows, 5000.0),
        "along_track_m": 12.0 * np.arange(rows),
        "horizontal_accuracy_m": 2.5,
        "horizontal_speed_m_s": 4.0,
        "clearance_m": 30.0,
        "pressure_hpa": 815.0,
        "housing_temperature_c": 25.0,
        "realtime_s": 3.0,
        "livetime_s": 2.99,
        "total_counts": 1500.0,
        "linked_to_spectra": True,
        "analysis_valid": True,
        "stabilisation_quality": 0.51,
        "recording_k40_centroid_kev": 1462.0,
        "recording_tl208_centroid_kev": 2615.0,
        "k40_bq_kg": 480.0,
        "k40_sigma_bq_kg": 75.0,
        "u238_bq_kg": 39.0,
        "u238_sigma_bq_kg": 12.0,
        "th232_bq_kg": 43.0,
        "th232_sigma_bq_kg": 9.0,
        "tc_cps": 170.0,
        "tc_sigma_cps": 7.5,
    }
    base.update(columns)
    return pd.DataFrame(
        {
            key: np.broadcast_to(value, rows) if np.ndim(value) == 0 else value
            for key, value in base.items()
        }
    )


def test_records_sit_at_the_middle_of_their_spectra_with_their_own_clearance(tmp_path):
    laser = (20.0, 22.0, 24.0, 30.0, -1.0, 34.0, 25.0, 25.0, 25.0)
    data = normalization.normalize_recording(
        write_recording(tmp_path / "rec.json", laser=laser), cache_root=tmp_path / "cache"
    )

    table = records.analysis_records(data, target_epsg=32646)

    assert list(table.centre_time_ms) == [START_MS + 1000, START_MS + 4000, START_MS + 7000]
    # Each clearance is the mean of the valid ranges logged with the three summed spectra.
    assert table.clearance_m.tolist() == [22.0, 32.0, 25.0]
    assert table.clearance_samples.tolist() == [3, 2, 3]
    # Speed needs fixes half a window either side, so only the middle record has one here.
    assert table.x.notna().all() and table.horizontal_speed_m_s.iloc[1] == pytest.approx(0.0)
    assert (table.tc_cps > 0).all() and (table.tc_sigma_cps > 0).all()


def test_a_line_flown_at_the_reference_clearance_is_accepted_and_converted(tmp_path):
    data = normalization.normalize_recording(
        write_recording(tmp_path / "rec.json", seconds=30, laser=(30.0,) * 30, north_m_s=4.0),
        cache_root=tmp_path / "cache",
    )
    # The synthetic spectra are flat noise with few counts, so the count and peak checks are
    # opened; every other check runs as configured.
    settings = RadiometricSettings(
        bootstrap_samples=0,
        declared_height_mu_stp_per_m=DECLARED_STP,
        min_total_counts=0,
        peak_tolerance_kev=1000.0,
    )

    table = records.analysis_records(data, target_epsg=32646)
    out = corrections.process(table, settings).records

    # The first record has no fix half a window before it and the last none after it.
    assert out.horizontal_speed_m_s.iloc[1:-1].to_numpy() == pytest.approx(
        np.full(8, 4.0), rel=2e-3
    )
    assert np.diff(out.along_track_m.iloc[1:].to_numpy()) == pytest.approx(
        np.full(8, 12.0), rel=2e-3
    )
    assert out.accepted.tolist() == [False] + [True] * 8 + [False]
    assert out.heading_deg.iloc[1:-1].to_numpy() == pytest.approx(np.zeros(8), abs=0.5)
    assert out.k_pct.iloc[1:-1].to_numpy() == pytest.approx(np.full(8, 500.0 / 313))
    assert out.eth_ppm.iloc[1:-1].to_numpy() == pytest.approx(np.full(8, 45.0 / 4.06))


def test_footprint_clearance_averages_out_a_gully_under_the_laser():
    clearance = np.full(41, 30.0)
    clearance[20] = 45.0  # a single gully 15 m deep under the laser
    table = _records(41, clearance_m=clearance)

    smoothed = corrections.footprint_clearance(table, 100.0, min_speed_m_s=2.0)

    assert smoothed[0] == pytest.approx(30.0)
    assert smoothed[20] == pytest.approx(30.0 + 15.0 / 9)
    assert np.nanmax(smoothed) < 32.0


def test_any_column_is_averaged_along_the_track_as_the_clearance_is():
    elevation = 1800.0 + 0.5 * np.arange(41)
    elevation[20] += 15.0
    table = _records(41, horizontal_speed_m_s=np.r_[0.0, np.full(40, 4.0)])

    averaged = corrections.along_track_mean(table, elevation, 100.0, min_speed_m_s=2.0)

    # Nine records within 50 m either side; the stopped first record has none and lends none.
    assert np.isnan(averaged[0])
    assert averaged[20] == pytest.approx(np.mean(elevation[16:25]))
    assert averaged[2] == pytest.approx(np.mean(elevation[1:7]))
    assert corrections.footprint_clearance(table, 100.0, min_speed_m_s=2.0) == pytest.approx(
        corrections.along_track_mean(table, table.clearance_m, 100.0, min_speed_m_s=2.0),
        nan_ok=True,
    )


def test_repeated_passes_and_climbs_recover_a_known_response():
    rng = np.random.default_rng(4)
    mu = 0.008
    rows = []
    for cell in range(60):
        level = rng.uniform(300, 700)
        for flight, clearance in enumerate((18.0, 24.0, 30.0, 36.0, 42.0)):
            rows.append(
                _pass(cell, flight) + (clearance, level * np.exp(-mu * clearance)),
            )
    frame = pd.DataFrame(rows, columns=[*PASS_COLUMNS, "equivalent_clearance_m", "k40_bq_kg"])

    fit = _cell_fit(frame, "k40_bq_kg", samples=50)

    assert fit["mu"] == pytest.approx(mu, rel=1e-9)
    assert fit["cells"] == 60 and fit["variance_explained"] == pytest.approx(1.0)


def test_cells_flown_within_a_narrow_band_of_laser_range_do_not_count():
    mu = 0.008
    rows = []
    for cell in range(30):
        for flight, clearance in enumerate((18.0, 26.0, 34.0, 42.0)):
            rows.append(_pass(cell, flight) + (clearance, 500.0 * np.exp(-mu * clearance)))
    # These cells' laser ranges span only 6 m, and their values do not follow the law.
    for cell in range(30, 60):
        for flight, clearance in enumerate((28.0, 30.0, 32.0, 34.0)):
            rows.append(_pass(cell, flight) + (clearance, 500.0 * (1 + 0.1 * flight)))
    frame = pd.DataFrame(rows, columns=[*PASS_COLUMNS, "equivalent_clearance_m", "tc_cps"])

    fit = _cell_fit(frame, "tc_cps", samples=0)

    assert fit["cells"] == 30 and fit["mu"] == pytest.approx(mu, rel=1e-9)


def test_normalisation_recovers_a_value_and_its_spread_from_the_forward_law():
    at_reference, mu, delta_mu, flown, laser_sigma = 500.0, 0.007, 0.0025, 40.0, 0.5
    observed = at_reference * np.exp(-mu * (flown - 30.0))

    result = height.normalise(
        np.array([observed]),
        np.array([60.0]),
        np.array([flown]),
        mu=mu,
        delta_mu=delta_mu,
        reference_m=30.0,
        clearance_sigma_m=laser_sigma,
    )

    assert result["value"][0] == pytest.approx(at_reference)
    assert result["sigma_counting"][0] == pytest.approx(60.0 * at_reference / observed)
    # The height sigma is the spread of the normalised value when the coefficient and the
    # clearance are drawn from their own uncertainties.
    rng = np.random.default_rng(0)
    draws = observed * np.exp(
        rng.normal(mu, delta_mu, 200_000) * (rng.normal(flown, laser_sigma, 200_000) - 30.0)
    )
    assert result["sigma_height"][0] == pytest.approx(draws.std(), rel=0.03)
    assert result["sigma"][0] == pytest.approx(
        np.hypot(result["sigma_counting"][0], result["sigma_height"][0])
    )


def test_processing_flags_converts_and_prepares_log_levelling():
    rows = 40
    speed = np.full(rows, 4.0)
    speed[0] = 0.2
    clearance = np.full(rows, 30.0)
    clearance[-12:] = 60.0
    k40 = np.full(rows, 480.0)
    k40[14] = -20.0
    table = _records(rows, horizontal_speed_m_s=speed, clearance_m=clearance, k40_bq_kg=k40)
    settings = RadiometricSettings(bootstrap_samples=0, declared_height_mu_stp_per_m=DECLARED_STP)

    processed = corrections.process(table, settings)
    out = processed.records

    assert not out.accepted.iloc[0] and "speed" in out.qc_failed.iloc[0]
    assert not out.accepted.iloc[-1] and "height_window" in out.qc_failed.iloc[-1]
    assert np.isnan(out.k_pct.iloc[-1])
    middle = out.iloc[10]
    assert middle.accepted
    # At the reference clearance the factor is one and only the unit conversion remains.
    assert middle.k_pct == pytest.approx(480 / 313)
    assert middle.eth_ppm == pytest.approx(43 / 4.06)
    assert middle.eu_ppm == pytest.approx(39 / 12.35)
    assert middle.k_pct_sigma_counting == pytest.approx(75 / 313)
    assert middle.k_pct_ln == pytest.approx(np.log(480 / 313))
    assert middle.k_pct_ln_sigma == pytest.approx(middle.k_pct_sigma_counting / middle.k_pct)
    # An accepted value at or below zero has no logarithm and is flagged, not silently dropped.
    negative = out.iloc[14]
    assert negative.accepted and np.isnan(negative.k_pct_ln) and negative.k_pct_not_positive
    assert processed.summary["accepted_not_positive"]["k_pct"] == 1
    states = {item["step"]: item["state"] for item in processed.ledger}
    assert states["timing and lag"] == "not yet determined (+-0.5 s)"
    assert states["radon background"] == "not possible"
    assert states["stripping"] == "not applicable"
    assert states["height"] == "applied"
    assert states["levelling"] == "not yet assessed"
    # Declared STP coefficients are scaled to the survey's air density, here 815 hPa and 25 degC.
    to_run = height.air_density(815.0, 25.0) / height.STP_DENSITY
    k, th = processed.responses["k40"], processed.responses["th232"]
    assert k.mu_per_m == pytest.approx(DECLARED_STP["k40"] * to_run)
    assert k.mu_stp_per_m == pytest.approx(DECLARED_STP["k40"])
    weight = corrections.U_FROM_K_WEIGHT
    assert processed.responses["u238"].mu_per_m == pytest.approx(
        weight * k.mu_per_m + (1 - weight) * th.mu_per_m
    )
    assert k.basis.startswith("declared at STP")
    # RAD-05: a declared coefficient is not called fitted, and U-238's names what it borrows.
    assert k.source == "declared" and th.source == "declared"
    u = processed.responses["u238"]
    assert u.source == "interpolated"
    assert [(part["quantity"], part["source"]) for part in u.derived_from] == [
        ("k40", "declared"),
        ("th232", "declared"),
    ]
    basis = next(item["basis"] for item in processed.ledger if item["step"] == "height")
    assert "fitted on repeated passes" not in basis
    assert "k40 declared in the campaign settings" in basis
    assert "u238 interpolated" in basis


def test_mdos_unit_factors_are_a_declared_alternative():
    table = _records(30)
    settings = RadiometricSettings(
        bootstrap_samples=0,
        unit_factors="mdos",
        declared_height_mu_stp_per_m=DECLARED_STP,
    )
    processed = corrections.process(table, settings)

    assert processed.records.k_pct.iloc[10] == pytest.approx(480 / 316)
    assert processed.records.eth_ppm.iloc[10] == pytest.approx(43 / 4.07)


def test_settings_refuse_reversed_windows():
    with pytest.raises(ValidationError, match="normalisation_window_m"):
        RadiometricSettings(normalisation_window_m=(45.0, 15.0))


def test_height_is_recorded_as_not_possible_without_passes_climbs_or_declaration():
    processed = corrections.process(_records(30), RadiometricSettings(bootstrap_samples=0))

    states = {item["step"]: item["state"] for item in processed.ledger}
    assert states["height"].startswith("not possible for k40")
    assert processed.records.k_pct.isna().all()


def test_footprint_clearance_leaves_out_the_pad_and_a_vertical_climb():
    # Three records on the pad and six climbing straight up from it share one distance along
    # the track; the flight then runs at 30 m.
    clearance = np.r_[[0.3] * 3, [5.0, 10.0, 15.0, 20.0, 25.0, 30.0], [30.0] * 30]
    speed = np.r_[[0.0] * 9, [4.0] * 30]
    along = np.r_[[0.0] * 9, 12.0 * np.arange(1, 31)]
    table = _records(39, clearance_m=clearance, horizontal_speed_m_s=speed, along_track_m=along)

    smoothed = corrections.footprint_clearance(table, 100.0, min_speed_m_s=2.0)

    assert np.isnan(smoothed[:9]).all()
    assert smoothed[9:] == pytest.approx(np.full(30, 30.0))


def test_a_gnss_gap_adds_the_distance_flown_across_it():
    times = START_MS + 3000.0 * np.arange(30)
    x = 1000.0 + 12.0 * np.arange(30)
    y = np.full(30, 5000.0)
    x[5:15] = np.nan
    y[5:15] = np.nan

    along = records.along_track(times, x, y)

    assert np.isnan(along[5:15]).all()
    assert along[15] == pytest.approx(180.0)
    # Before the gap the drone flew at 20 m, after it at 30 m. The gap spans 132 m of ground,
    # so the first record after it averages only over records flown after it.
    clearance = np.r_[[20.0] * 5, [np.nan] * 10, [30.0] * 15]
    speed = np.r_[[4.0] * 5, [np.nan] * 10, [4.0] * 15]
    table = _records(30, clearance_m=clearance, horizontal_speed_m_s=speed, along_track_m=along)

    smoothed = corrections.footprint_clearance(table, 100.0, min_speed_m_s=2.0)

    assert smoothed[15] == pytest.approx(30.0)
    assert smoothed[4] == pytest.approx(20.0)


def test_interpolation_refuses_to_bridge_a_long_gap():
    source = np.array([0.0, 1000.0, 5000.0, 6000.0])
    values = np.array([0.0, 10.0, 50.0, 60.0])
    times = np.array([-100.0, 500.0, 3000.0, 5500.0, 7000.0])

    out = records._interpolate(times, source, values, 2000.0)

    assert np.isnan(out[[0, 2, 4]]).all()
    assert out[[1, 3]] == pytest.approx([5.0, 55.0])


def test_a_record_without_air_pressure_or_temperature_is_not_accepted():
    pressure = np.full(30, 815.0)
    pressure[10] = np.nan
    temperature = np.full(30, 25.0)
    temperature[12] = np.nan
    table = _records(30, pressure_hpa=pressure, housing_temperature_c=temperature)
    settings = RadiometricSettings(bootstrap_samples=0, declared_height_mu_stp_per_m=DECLARED_STP)

    out = corrections.process(table, settings).records

    assert not out.accepted.iloc[10] and out.qc_failed.iloc[10] == "air"
    assert not out.accepted.iloc[12] and out.qc_failed.iloc[12] == "air"
    assert np.isfinite(out.loc[out.accepted, ["k_pct", "eu_ppm", "eth_ppm"]]).all().all()


def test_clearance_is_scaled_by_air_density():
    assert abs(height.STP_DENSITY - 1.2923) < 1e-4
    pressure = np.full(40, 815.0)
    pressure[::4] = 815.0 * 1.1
    table = _records(40, pressure_hpa=pressure)
    settings = RadiometricSettings(bootstrap_samples=0, declared_height_mu_stp_per_m=DECLARED_STP)

    processed = corrections.process(table, settings)
    out = processed.records

    # Most records fly in the median air, so it is the reference. Denser air at the same
    # clearance holds more attenuating mass, as a higher clearance in the reference air would.
    assert processed.reference_density == pytest.approx(height.air_density(815.0, 25.0))
    assert out.equivalent_clearance_m.iloc[10] == pytest.approx(30.0)
    assert out.equivalent_clearance_m.iloc[12] == pytest.approx(33.0)


def test_climbs_from_a_shared_pad_are_split_in_time_and_recover_the_response():
    mu = 0.007
    heights = np.array([10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0])
    frames = []
    for number, (takeoff_ground, landing_ground) in enumerate(((500.0, 520.0), (450.0, 470.0))):
        # Ground, climb, a leg away and back, descent and ground again, all on one pad.
        clearance = np.r_[[0.3] * 4, heights, [30.0] * 6, heights[::-1], [0.3] * 4]
        x = np.r_[[0.0] * 11, 100.0 + 12.0 * np.arange(6), [0.0] * 11]
        ground = np.r_[[takeoff_ground] * 11, [480.0] * 6, [landing_ground] * 11]
        k40 = np.where(clearance < 1.0, ground, 0.6 * ground * np.exp(-mu * clearance))
        frames.append(
            _records(
                len(clearance),
                recording=f"r{number}",
                x=x,
                clearance_m=clearance,
                k40_bq_kg=k40,
                equivalent_clearance_m=clearance,
            )
        )

    climb_records = height.climbs(pd.concat(frames, ignore_index=True), radius_m=6.0)

    assert climb_records.groupby("climb").size().to_dict() == {
        "r0:landing:1": 7,
        "r0:takeoff:0": 7,
        "r1:landing:1": 7,
        "r1:takeoff:0": 7,
    }
    takeoff = climb_records[climb_records.climb == "r0:takeoff:0"]
    landing = climb_records[climb_records.climb == "r0:landing:1"]
    assert takeoff.clearance_m.tolist() == heights.tolist()
    assert (takeoff.k40_bq_kg_ground == 500.0).all()
    assert (landing.k40_bq_kg_ground == 520.0).all()
    fit = height.climb_fit(climb_records, "k40_bq_kg", window_m=(8.0, 45.0), samples=0, seed=0)
    assert fit["mu"] == pytest.approx(mu, rel=1e-9) and fit["climbs"] == 4


def test_a_single_pass_over_relief_is_not_a_repeat():
    rows = [
        (5.0 + 3.0 * step, 5.0, "flight0", START_MS + 3000.0 * step, clearance, 500.0)
        for step, clearance in enumerate((18.0, 24.0, 30.0, 36.0, 42.0))
    ]
    frame = pd.DataFrame(rows, columns=[*PASS_COLUMNS, "equivalent_clearance_m", "k40_bq_kg"])

    fit = _cell_fit(frame, "k40_bq_kg", samples=0)

    assert fit["cells"] == 0 and np.isnan(fit["mu"])


def test_the_bootstrap_sigma_matches_the_analytic_standard_error():
    rng = np.random.default_rng(3)
    mu, noise = 0.008, 0.05
    clearances = np.array([18.0, 26.0, 34.0, 42.0])
    rows = []
    for cell in range(150):
        level = rng.uniform(300, 700)
        for flight, clearance in enumerate(clearances):
            value = level * np.exp(-mu * clearance + rng.normal(0, noise))
            rows.append(_pass(cell, flight) + (clearance, value))
    frame = pd.DataFrame(rows, columns=[*PASS_COLUMNS, "equivalent_clearance_m", "k40_bq_kg"])

    fit = _cell_fit(frame, "k40_bq_kg", samples=400)

    # Every cell is flown at the same four clearances, so the least-squares standard error of
    # the within-cell slope is the noise over the root of 150 cells' summed (h - 30) squared.
    analytic = noise / np.sqrt(150 * np.sum((clearances - 30.0) ** 2))
    low, high = fit["interval"]
    assert low < mu < high
    assert (high - low) / (2 * 1.6448536) == pytest.approx(analytic, rel=0.2)


@pytest.mark.parametrize(
    ("interval", "climb_mu", "floor", "expected"),
    [
        # Half the 5-95 % width is 1.645 sigma.
        ((0.006, 0.010), 0.008, 0.0005, 0.002 / 1.6448536),
        # The disagreement with the climbs wins when it is larger.
        ((0.006, 0.010), 0.011, 0.0005, 0.003),
        # The floor wins over both.
        ((0.006, 0.010), 0.008, 0.0025, 0.0025),
    ],
)
def test_the_carried_coefficient_uncertainty_is_one_sigma(interval, climb_mu, floor, expected):
    fit = {"mu": 0.008, "interval": interval}
    climb = {"mu": climb_mu, "interval": (float("nan"), float("nan")), "climbs": 5}

    result = height.response("k40", fit, climb, floor_per_m=floor, reference_density=0.95)

    assert result.delta_mu_per_m == pytest.approx(expected)


def test_a_height_coefficient_records_whether_it_was_declared_fitted_or_missing():
    """RAD-05: one source per coefficient, from the branch that gave it."""

    nan = float("nan")
    passes = {"mu": 0.008, "interval": (0.007, 0.009)}
    climb = {"mu": 0.006, "interval": (0.005, 0.007), "climbs": 5}
    unfitted = {"mu": nan, "interval": (nan, nan), "climbs": 0}

    def source(fit, climb, declared=None) -> str:
        return height.response(
            "k40", fit, climb, floor_per_m=0.0, reference_density=0.95, declared_stp=declared
        ).source

    assert source(passes, climb, 0.007) == "declared"
    assert source(passes, climb) == "repeated_passes"
    assert source(unfitted, climb) == "climbs"
    assert source(unfitted, unfitted) == "none"


def _peaks_spectrum(shift_kev: float) -> np.ndarray:
    energy = (np.arange(300) + 0.5) * 10
    gain = 1 + shift_kev / 1460.8
    values = 400 * np.exp(-energy / 900)
    for line, area, width in ((1460.8, 3000.0, 35.0), (2614.5, 1200.0, 45.0)):
        values += (
            area
            * 10
            / (width * np.sqrt(2 * np.pi))
            * np.exp(-0.5 * ((energy - line * gain) / width) ** 2)
        )
    values[:2] = (3.0, 0.585)
    return values


@pytest.mark.parametrize("shift_kev", [0.0, 20.0])
def test_stabilisation_peaks_find_the_k40_and_tl208_lines(shift_kev):
    analysis = pd.DataFrame(
        {
            "analysis_valid": [True] * 4 + [False],
            # The invalid record's spectrum is far off and must not count.
            "stabilised_spectrum": [_peaks_spectrum(shift_kev)] * 4 + [_peaks_spectrum(200.0)],
        }
    )

    centroids = records.stabilisation_peaks(analysis)

    if shift_kev == 0:
        assert centroids["k40"] == pytest.approx(1460.8, abs=3)
        assert centroids["tl208"] == pytest.approx(2614.5, abs=3)
    else:
        assert centroids["k40"] - 1460.8 > 10 and centroids["tl208"] - 2614.5 > 10


def test_a_measured_lag_is_recorded_as_applied():
    settings = RadiometricSettings(
        bootstrap_samples=0, declared_height_mu_stp_per_m=DECLARED_STP, lag_ms=250.0
    )

    processed = corrections.process(_records(30), settings)

    step = next(item for item in processed.ledger if item["step"] == "timing and lag")
    assert step["state"] == "applied as declared" and step["parameters"] == {"lag_ms": 250.0}
