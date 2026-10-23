"""Gamma-ray records: placement, footprint clearance, height response, normalisation and conversion."""

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.radiometrics import corrections, height, normalization, records
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from tests.helpers.radiometrics import START_MS, write_recording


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


def test_footprint_clearance_averages_out_a_gully_under_the_laser():
    clearance = np.full(41, 30.0)
    clearance[20] = 45.0  # a single gully 15 m deep under the laser
    table = _records(41, clearance_m=clearance)

    smoothed = corrections.footprint_clearance(table, 100.0)

    assert smoothed[0] == pytest.approx(30.0)
    assert smoothed[20] == pytest.approx(30.0 + 15.0 / 9)
    assert np.nanmax(smoothed) < 32.0


def test_repeated_passes_and_climbs_recover_a_known_response():
    rng = np.random.default_rng(4)
    mu = 0.008
    rows = []
    for cell in range(60):
        level = rng.uniform(300, 700)
        for clearance in (18.0, 24.0, 30.0, 36.0, 42.0):
            rows.append((40.0 * cell + 5, 5.0, clearance, level * np.exp(-mu * clearance)))
    frame = pd.DataFrame(rows, columns=["x", "y", "equivalent_clearance_m", "k40_bq_kg"])

    fit = height.repeated_pass_fit(
        frame, "k40_bq_kg", cell_m=40.0, min_records=4, min_spread_m=10.0, samples=50, seed=0
    )

    assert fit["mu"] == pytest.approx(mu, rel=1e-9)
    assert fit["cells"] == 60 and fit["variance_explained"] == pytest.approx(1.0)


def test_the_joint_fit_separates_footprint_height_from_local_relief():
    rng = np.random.default_rng(7)
    footprint_mu, local_mu = 0.008, 0.004
    rows = []
    for cell in range(80):
        level = rng.uniform(300, 700)
        for clearance in (18.0, 26.0, 34.0, 42.0):
            relief = rng.uniform(-6, 6)
            value = level * np.exp(-footprint_mu * clearance - local_mu * relief)
            rows.append((40.0 * cell + 5, 5.0, clearance, relief, value))
    frame = pd.DataFrame(
        rows, columns=["x", "y", "equivalent_clearance_m", "local_relief_m", "tc_cps"]
    )

    fit = height.repeated_pass_fit(
        frame, "tc_cps", cell_m=40.0, min_records=4, min_spread_m=10.0, samples=0, seed=0
    )

    assert fit["mu"] == pytest.approx(footprint_mu, rel=1e-9)
    assert fit["mu_local"] == pytest.approx(local_mu, rel=1e-9)
    result = height.normalise(
        np.array([400.0]),
        np.array([20.0]),
        np.array([30.0]),
        mu=footprint_mu,
        delta_mu=0.0,
        reference_m=30.0,
        clearance_sigma_m=0.0,
        local_relief_m=np.array([5.0]),
        mu_local=local_mu,
        delta_mu_local=0.001,
    )
    # At the reference clearance only the local relief is removed.
    assert result["value"][0] == pytest.approx(400 * np.exp(local_mu * 5))
    assert result["sigma_height"][0] == pytest.approx(result["value"][0] * 0.001 * 5)


def test_normalisation_carries_counting_and_height_uncertainty():
    result = height.normalise(
        np.array([400.0]),
        np.array([60.0]),
        np.array([40.0]),
        mu=0.007,
        delta_mu=0.0025,
        reference_m=30.0,
        clearance_sigma_m=0.5,
    )

    factor = np.exp(0.007 * 10)
    assert result["value"][0] == pytest.approx(400 * factor)
    assert result["sigma_counting"][0] == pytest.approx(60 * factor)
    assert result["sigma_height"][0] == pytest.approx(400 * factor * np.hypot(0.025, 0.0035))
    assert result["sigma"][0] == pytest.approx(
        np.hypot(60 * factor, 400 * factor * np.hypot(0.025, 0.0035))
    )


def test_processing_flags_converts_and_prepares_log_levelling():
    rows = 40
    speed = np.full(rows, 4.0)
    speed[0] = 0.2
    clearance = np.full(rows, 30.0)
    clearance[-12:] = 60.0
    table = _records(rows, horizontal_speed_m_s=speed, clearance_m=clearance)
    settings = RadiometricSettings(
        bootstrap_samples=0, declared_height_mu_per_m={"k40": 0.009, "th232": 0.0065, "tc": 0.006}
    )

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
    assert middle.k_pct_ln_sigma == pytest.approx(middle.k_pct_sigma / middle.k_pct)
    states = {item["step"]: item["state"] for item in processed.ledger}
    assert states["radon background"] == "not possible"
    assert states["stripping"] == "not applicable"
    assert states["height"] == "applied"
    assert states["levelling"] == "prepared, not applied"
    weight = corrections.U_FROM_K_WEIGHT
    assert processed.responses["u238"].mu_per_m == pytest.approx(
        weight * 0.009 + (1 - weight) * 0.0065
    )
    assert processed.responses["k40"].basis.startswith("declared")


def test_mdos_unit_factors_are_a_declared_alternative():
    table = _records(30)
    settings = RadiometricSettings(
        bootstrap_samples=0,
        unit_factors="mdos",
        declared_height_mu_per_m={"k40": 0.009, "th232": 0.0065, "tc": 0.006},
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
