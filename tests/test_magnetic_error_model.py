"""Readings fitted to their real noise: one base datum, base gaps with an uncertainty of their
own, the position error measured from the survey's repeats, and fits that say why they ended."""

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings


def _base_and_walk():
    """Two base records of one station a day apart, their medians 20 nT apart from the diurnal
    swing alone, and two readings at the same place, one each day, one in a base gap."""

    times = pd.date_range("2025-08-20 01:00", periods=121, freq="60s", tz="UTC")
    day_one = 58_640.0 + 10.0 * np.sin(np.linspace(0, np.pi, 121))
    later = times + pd.Timedelta(days=1)
    day_two = 58_660.0 + 10.0 * np.sin(np.linspace(0, np.pi, 121))
    base = pd.DataFrame(
        {
            "timestamp_utc": list(times) + list(later),
            "mag_nt": np.r_[day_one, day_two],
            "base_source": ["Base_0820.txt"] * 121 + ["Base_0821.txt"] * 121,
        }
    )
    walk = pd.DataFrame(
        {
            "timestamp_utc": [times[60], later[60], later[-1] + pd.Timedelta(hours=2)],
            "platform_corrected_nt": [58_700.0, 58_720.0, 58_700.0],
        }
    )
    return base, walk


def test_a_fixed_station_measures_every_record_against_one_datum():
    from mining_pipeline.core.magnetics.corrections import apply_optional_base_correction

    base, walk = _base_and_walk()
    moved = CampaignSettings(target_epsg=32647)
    fixed = CampaignSettings(
        target_epsg=32647,
        base_station_fixed=True,
        base_station_datum_nt=58_750.0,
        base_station_basis="one station all season",
    )
    each, each_metrics = apply_optional_base_correction(walk, base, moved)
    one, one_metrics = apply_optional_base_correction(walk, base, fixed)
    # The field outside rose 20 nT from one day to the next, at the station and at the walker
    # alike. Measured against one datum the two readings of one place agree; each record taken
    # about its own median leaves the 20 nT between the days in the walker's readings.
    each_field, one_field = each["interpretation_field_nt"], one["interpretation_field_nt"]
    assert one_field[1] - one_field[0] == pytest.approx(0.0)
    assert each_field[1] - each_field[0] == pytest.approx(20.0, abs=0.5)
    assert one["diurnal_variation_nt"][0] == pytest.approx(base["mag_nt"][60] - 58_750.0)
    assert one_metrics["base_reference_nt"] == 58_750.0
    assert one_metrics["base_station_fixed"] and not each_metrics["base_station_fixed"]
    assert "one datum" in one_metrics["base_reference_basis"]
    assert one_metrics["base_record_level_spread_nt"] > 10.0


def test_a_reading_in_a_base_gap_keeps_the_datum_level_and_carries_the_variation_it_keeps():
    from mining_pipeline.core.magnetics.corrections import (
        apply_optional_base_correction,
        observation_uncertainty,
    )

    base, walk = _base_and_walk()
    fixed = CampaignSettings(
        target_epsg=32647,
        base_station_fixed=True,
        base_station_datum_nt=58_750.0,
        base_station_basis="one station all season",
    )
    result, metrics = apply_optional_base_correction(walk, base, fixed)
    assert not result["diurnal_correction_applied"][2]
    # The declared datum lies about 100 nT above the field the station read, and the reading in
    # the gap is moved by it like every corrected reading.
    shift = float(np.median(base["mag_nt"])) - 58_750.0
    assert result["interpretation_field_nt"][2] == pytest.approx(58_700.0 - shift)
    spread = float(np.sqrt(np.mean((base["mag_nt"] - np.median(base["mag_nt"])) ** 2)))
    assert result["diurnal_gap_uncertainty_nt"].tolist() == pytest.approx([0.0, 0.0, spread])
    assert metrics["base_gap_observations"] == 1
    result["sensor_noise_nt"] = 0.5
    sigma = observation_uncertainty(result, base_nt=1.0, level_nt=0.0)
    assert sigma[2] == pytest.approx(np.sqrt(0.25 + 1.0 + 1.0 + spread**2))
    assert sigma[0] == pytest.approx(np.sqrt(0.25 + 1.0 + 1.0))


def _repeats(position_error: float, *, seed: int = 0, count: int = 6000):
    """Readings on a field with a steep and a quiet half, each place walked on two days, each
    recorded ``position_error`` metres (per axis) from where it was taken."""

    rng = np.random.default_rng(seed)
    true_x = rng.uniform(0.0, 400.0, count)
    true_y = rng.uniform(0.0, 200.0, count)
    x = np.r_[true_x, true_x] + rng.normal(0.0, position_error, 2 * count)
    y = np.r_[true_y, true_y] + rng.normal(0.0, position_error, 2 * count)
    tx, ty = np.r_[true_x, true_x], np.r_[true_y, true_y]
    # The western half is quiet; the eastern half rises 8 nT/m eastward with gentle curvature.
    field = np.where(tx < 200.0, 0.02 * ty, 8.0 * (tx - 200.0) + 0.002 * (tx - 200.0) ** 2)
    values = field + rng.normal(0.0, 1.0, 2 * count)
    times = np.r_[np.zeros(count), np.full(count, 86_400.0)] + rng.uniform(0, 3600, 2 * count)
    return x, y, values, times


def test_the_position_error_is_measured_from_close_repeats_of_different_passes():
    from mining_pipeline.core.magnetics.repeat_pairs import plane_gradients, position_error

    x, y, values, times = _repeats(1.5)
    record = position_error(x, y, values, times, plane_gradients(x, y, values, 25.0))
    assert record["status"] == "ESTIMATED"
    assert record["position_error_m"] == pytest.approx(1.5, rel=0.25)
    # The quiet pairs differ by the readings' own noise, 1 nT each.
    assert record["quiet_reading_noise_nt"] == pytest.approx(1.0, rel=0.25)
    assert record["classes"] and record["pairs"] > 1000


def test_readings_of_one_pass_or_a_quiet_survey_estimate_nothing():
    from mining_pipeline.core.magnetics.repeat_pairs import plane_gradients, position_error

    x, y, values, times = _repeats(1.5, count=500)
    # Taken within the hour, the two visits share their GPS error and are not repeats.
    same_pass = np.r_[np.zeros(500), np.full(500, 600.0)]
    record = position_error(x, y, values, same_pass, plane_gradients(x, y, values, 25.0))
    assert record["status"] == "INSUFFICIENT" and record["pairs"] == 0


def test_readings_along_one_pass_do_not_measure_the_gradient_across_it():
    """One pass spreads under a metre across its line, less than the GPS's own error, so a
    plane fitted to it takes its cross-line slope from that jitter. Such a bin gives the slope
    along the pass, scaled to a gradient of no preferred direction; readings that do spread
    across the line give their plane's gradient."""

    from mining_pipeline.core.magnetics.repeat_pairs import bin_planes

    rng = np.random.default_rng(5)
    along = np.linspace(0.0, 24.0, 60)
    # The field rises 2 nT/m along the pass and does not change across it.
    one_pass = (along, rng.normal(0.0, 0.8, 60))
    crossing = (rng.uniform(0.0, 24.0, 60), rng.uniform(0.0, 24.0, 60))
    for (x, y), expected in ((one_pass, 2.0 * np.sqrt(2.0)), (crossing, 2.0)):
        values = 2.0 * x + rng.normal(0.0, 1.0, 60)
        spread, vector, size = bin_planes(x, y, values, {(0, 0): np.arange(60)})
        assert size[0] == pytest.approx(expected, rel=0.1)
        assert vector[0, 0] == pytest.approx(2.0, rel=0.1)
        assert spread[0] == pytest.approx(1.0, rel=0.3)
    # The jitter itself, read as a gradient, would be several times the field's.
    x, y = one_pass
    values = 2.0 * x + rng.normal(0.0, 1.0, 60)
    design = np.column_stack((np.ones(60), x - x.mean(), y - y.mean()))
    plane = np.linalg.lstsq(design, values, rcond=None)[0]
    assert abs(plane[2]) < 0.6 and np.isfinite(plane[2])


def _block_frame(gradient_nt_m: float, *, position_error=None, uncorrected=False):
    import geopandas as gpd

    rng = np.random.default_rng(3)
    x, y = rng.uniform(0, 100, 4000), rng.uniform(0, 100, 4000)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": 100.0 + gradient_nt_m * x,
            "uncertainty_nt": 1.0,
            "gps_altitude_m": 1002.0,
            "terrain_m": 1000.0,
            "line_id": (y // 25).astype(int).astype(str),
            "agl_m": 2.0,
            "igrf_total_nt": 58_700.0,
            "igrf_inclination_deg": 63.0,
            "igrf_declination_deg": 2.0,
            "diurnal_correction_applied": ~np.asarray(uncorrected & (x < 25)),
        },
        geometry=gpd.points_from_xy(x, y),
        crs=32647,
    )
    frame["source_line"] = frame["line_id"]
    if position_error is not None:
        frame.attrs["position_error"] = position_error
    return frame


def test_a_bin_carries_its_gradient_times_the_position_error_and_one_campaign_level(monkeypatch):
    from mining_pipeline.core.magnetics import numerical_inversion
    from mining_pipeline.core.magnetics.numerical_inversion import _position_error, _prepare

    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *a, **k: 25.0)
    settings = CampaignSettings(
        target_epsg=32647,
        inversion_observation_selection="block",
        inversion_position_error_estimate=True,
        inversion_position_error_m=3.0,
    )
    estimate = {"status": "ESTIMATED", "position_error_m": 1.5}
    frame = _block_frame(4.0, position_error=estimate, uncorrected=True)
    level = {"method": "campaign_median", "level_nt": 50.0, "readings": 10}
    prepared = _prepare(frame, settings, level=level, position=_position_error(frame, settings))
    # A planar field: the bin's own plane gives 4 nT/m, so 6 nT for 1.5 m, and no scatter.
    assert prepared["bin_gradient_nt_m"] == pytest.approx(4.0, rel=1e-6)
    assert prepared["position_uncertainty"] == pytest.approx(6.0, rel=1e-6)
    assert prepared["uncertainty"] == pytest.approx(np.hypot(1.0, 6.0), rel=1e-6)
    assert prepared["error_model"]["position_error_basis"].startswith("estimated")
    # One level for every scope of the campaign, not the scope's own median.
    assert prepared["removed_median_nt"] == 50.0
    assert prepared["data_reference"]["method"] == "campaign_median"
    assert prepared["error_model"]["bins_with_uncorrected_readings"] == 4
    # Without an estimate the declared fall-back stands, and without either, nothing is added.
    fallback = _position_error(_block_frame(4.0), settings)
    assert fallback["position_error_m"] == 3.0 and "declared" in fallback["basis"]
    none = _position_error(_block_frame(4.0), CampaignSettings(target_epsg=32647))
    assert none["position_error_m"] is None


def test_areas_are_inverted_with_their_surroundings_and_drawn_inside_themselves():
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.inversion_scopes import area_scopes, campaign_level

    x, y = np.meshgrid(np.arange(0.0, 3000.0, 10.0), np.arange(0.0, 3000.0, 100.0))
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": x.ravel() / 100.0,
            "line_id": (y.ravel() // 100).astype(int).astype(str),
        },
        geometry=gpd.points_from_xy(x.ravel(), y.ravel()),
        crs=32647,
    )
    frame.attrs["position_error"] = {"status": "ESTIMATED", "position_error_m": 1.3}
    settings = CampaignSettings(
        target_epsg=32647, inversion_area_margin_m=500.0, inversion_data_reference="campaign_median"
    )
    level = campaign_level(frame, settings, kind="ground")
    assert level is not None
    assert level["level_nt"] == pytest.approx(np.median(x) / 100.0)
    area = box(1000, 1000, 1500, 1500)
    scopes, skipped = area_scopes(
        frame,
        None,
        settings,
        (("Altan Jim", area), ("Far away", box(9000, 9000, 9100, 9100))),
        walked=True,
        level=level,
    )
    assert skipped == ["Far away (walked)"]
    (scope,) = scopes
    assert scope.name == "block_GROUND_Altan_Jim" and scope.walked
    held = scope.frame.geometry
    assert held.x.min() >= 500 and held.x.max() <= 2000 and held.y.min() >= 500
    assert scope.area["readings_in_margin"] > 3 * scope.area["readings_in_area"]
    assert scope.geometry.equals(area) and scope.level is level
    assert scope.frame.attrs["position_error"]["position_error_m"] == 1.3
    # The scope's record names the area as the ground its products are drawn within, so a view
    # that contours its models again keeps to the area rather than to the readings' margin.
    from mining_pipeline.core.magnetics.inversion_scopes import AREA_FOOTPRINT, footprint_basis

    assert footprint_basis(scope) == AREA_FOOTPRINT


def test_a_fit_settles_only_inside_its_misfit_band_and_says_why_it_stopped():
    from mining_pipeline.core.magnetics.model_quality import fit_quality

    observed = np.zeros(100)
    sigma = np.ones(100)

    def status(nrms, **diagnostics):
        predicted = np.full(100, nrms)
        return fit_quality(
            observed, predicted, sigma, diagnostics, minimum_nrms=0.9, data_loss="l2"
        )["status"]

    assert status(1.0, stop_reason="irls_converged") == "FIT_TARGET_REACHED"
    assert status(1.0, stop_reason="irls_cycle_limit") == "IRLS_CYCLE_LIMIT"
    assert status(0.75, stop_reason="irls_converged") == "MISFIT_BELOW_TARGET"
    assert status(1.5) == "MISFIT_ABOVE_TARGET"
    assert status(1.0, iteration_limit_reached=True) == "ITERATION_LIMIT"
    # Under Huber a few large residuals count linearly: ten readings 10 sigma off and the rest
    # on target make an L2 misfit of 3.2 but a Huber objective of 1.9.
    predicted = np.r_[np.full(10, 10.0), np.full(90, 0.9)]
    huber = fit_quality(observed, predicted, sigma, {}, data_loss="huber", huber_threshold=1.5)
    assert huber["normalized_rmse"] > 3.0 and huber["objective_normalized_rmse"] < 2.0


def test_a_cap_spent_or_reached_unsettled_counts_against_decision_use():
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    for status in ("IRLS_CYCLE_LIMIT", "MISFIT_BELOW_TARGET"):
        support = magnetic_model_support(
            {
                "model_quality": {"scalar": {"status": status}},
                "depth_of_investigation": {"status": "ESTIMATED", "basis": "sensitivity"},
                "campaign_status": "PRODUCTION",
            },
            "scalar",
        )
        assert not support.eligible and status in support.decision_basis


def test_the_stop_reason_names_the_budget_before_the_directive():
    from types import SimpleNamespace

    from mining_pipeline.core.inversion_directives import (
        ObjectiveSettled,
        TargetMisfitIRLS,
        stop_reason,
    )

    irls = TargetMisfitIRLS(max_irls_iterations=25)
    irls.stop_reason = "irls_cycle_limit"
    spent = SimpleNamespace(iter=80, maxIter=80)
    early = SimpleNamespace(iter=31, maxIter=80)
    assert stop_reason(spent, [irls])["stop_reason"] == "iteration_limit"
    record = stop_reason(early, [irls])
    assert record["stop_reason"] == "irls_cycle_limit" and record["maximum_irls_cycles"] == 25
    settled = ObjectiveSettled()
    settled.stop_reason = "objective_settled"
    assert stop_reason(early, [settled])["stop_reason"] == "objective_settled"
    cooled = SimpleNamespace(stop_reason=None)
    assert stop_reason(early, [cooled])["stop_reason"] == "optimizer_tolerance"


@pytest.mark.parametrize(
    ("basis", "judged", "pair_kept"),
    [("usable_pair", "reference_pair", False), ("sensitivity", "sensitivity", True)],
)
def test_one_declared_basis_judges_every_model(basis, judged, pair_kept):
    from mining_pipeline.core.magnetics.depth_of_investigation import judged_doi

    settings = CampaignSettings(target_epsg=32647, doi_basis=basis)
    pair = {"doi_index": np.array([0.1, 0.9])}, {"status": "ESTIMATED"}
    sensitivity = np.array([0.15, 0.7]), {"status": "ESTIMATED"}
    fields, record = judged_doi(
        pair, sensitivity, settings=settings, volumes=np.ones(2), core=np.ones(2, bool)
    )
    assert record["basis"] == judged and record["declared_basis"] == basis
    assert ("reference_pair_doi_index" in fields) is pair_kept
    expected = pair[0]["doi_index"] if judged == "reference_pair" else sensitivity[0]
    assert fields["doi_index"] == pytest.approx(expected)


def test_a_model_without_the_declared_pair_has_no_judged_doi():
    from mining_pipeline.core.magnetics.depth_of_investigation import judged_doi
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    settings = CampaignSettings(target_epsg=32647, doi_basis="reference_pair")
    fields, record = judged_doi(
        ({}, {"status": "FAILED", "reason": "fits 0.2 apart"}),
        (np.array([0.1]), {"status": "ESTIMATED"}),
        settings=settings,
        volumes=np.ones(1),
        core=np.ones(1, bool),
    )
    assert "doi_index" not in fields and "fits 0.2 apart" in record["reason"]
    support = magnetic_model_support(
        {
            "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
            "depth_of_investigation": record,
            "campaign_status": "PRODUCTION",
        },
        "scalar",
    )
    assert support.doi_state == "failed" and not support.eligible


def test_a_huber_fit_runs_through_the_magnetic_solver_and_records_how_it_ended():
    from mining_pipeline.core.magnetics.numerical_inversion import _mesh
    from mining_pipeline.core.magnetics.response_validation import off_node_planes
    from mining_pipeline.core.magnetics.solvers import _scalar_inversion

    x, y = np.meshgrid(np.linspace(-60, 60, 7), np.linspace(-60, 60, 7))
    locations = np.column_stack((x.ravel(), y.ravel(), np.full(x.size, 2.0)))
    topography = np.column_stack((x.ravel(), y.ravel(), np.zeros(x.size)))
    mesh, active = _mesh(locations, topography, 20.0, 60.0, 100.0)
    locations = off_node_planes(locations, mesh, 20.0)
    rng = np.random.default_rng(4)
    observed = 50.0 * np.exp(-(x.ravel() ** 2 + y.ravel() ** 2) / 800.0) + rng.normal(0, 1, x.size)
    observed[0] += 80.0
    prepared = {
        "locations": locations,
        "observed": observed,
        "uncertainty": np.ones(x.size),
        "amplitude": 58_700.0,
        "inclination": 63.0,
        "declination": 2.0,
    }
    settings = CampaignSettings(
        target_epsg=32647,
        inversion_data_loss="huber",
        inversion_max_iterations=12,
        inversion_irls_iterations=3,
        inversion_sensitivity_storage="ram",
    )
    diagnostics: dict = {}
    model, predicted, _ = _scalar_inversion(
        mesh, active, prepared, diagnostics=diagnostics, settings=settings
    )
    assert np.isfinite(model).all() and predicted.shape == observed.shape
    assert diagnostics["data_loss"] == "huber"
    assert diagnostics["stop_reason"] in {
        "irls_converged",
        "irls_cycle_limit",
        "iteration_limit",
        "optimizer_tolerance",
    }
    assert diagnostics["bounds_si"] == [0.0, 1.0] and diagnostics["maximum_irls_cycles"] == 3


def _record_with_gaps():
    """A 4 h base record at 5 s with a smooth diurnal swing and a 120 s gap in it, a second record
    an hour after it ends, and walking readings in the gap, between the records, and in a gap
    wider than the record holds 30 cuts of."""

    rng = np.random.default_rng(3)
    start = pd.Timestamp("2025-08-20 01:00", tz="UTC")
    seconds = np.arange(0.0, 4 * 3600.0, 5.0)
    seconds = seconds[~((seconds > 3000.0) & (seconds < 3120.0))]
    seconds = seconds[~((seconds > 9000.0) & (seconds < 13_000.0))]
    field = 58_650.0 + 12.0 * np.sin(seconds / 2400.0) + rng.normal(0.0, 0.05, len(seconds))
    later = np.arange(0.0, 3600.0, 5.0)
    base = pd.DataFrame(
        {
            "timestamp_utc": list(start + pd.to_timedelta(seconds, unit="s"))
            + list(start + pd.to_timedelta(5 * 3600.0 + later, unit="s")),
            "mag_nt": np.r_[field, 58_655.0 + 0.05 * rng.normal(size=len(later))],
            "base_source": ["Base_0820.txt"] * len(seconds) + ["Base_0820b.txt"] * len(later),
        }
    )
    walk = pd.DataFrame(
        {
            "timestamp_utc": [
                start + pd.Timedelta(seconds=3060.0),
                start + pd.Timedelta(seconds=4.5 * 3600.0),
                start + pd.Timedelta(seconds=11_000.0),
            ],
            "platform_corrected_nt": [58_700.0, 58_700.0, 58_700.0],
        }
    )
    return base, walk, start


def test_a_gap_within_one_base_record_is_bridged_with_the_error_measured_on_the_record():
    """Nudengiin Khar's 1,270 uncovered walking readings all fall in gaps of 35-415 s within one
    base record, across which linear interpolation reproduces the record's own field to
    0.10-0.24 nT RMS; outside a record they kept the 10.8 nT spread of the field."""

    from mining_pipeline.core.magnetics.corrections import apply_optional_base_correction

    base, walk, start = _record_with_gaps()
    result, metrics = apply_optional_base_correction(
        walk, base, CampaignSettings(target_epsg=32647)
    )
    bridged, between, too_wide = result.to_dict("records")
    assert bridged["diurnal_correction_applied"]
    truth = 58_650.0 + 12.0 * np.sin(3060.0 / 2400.0)
    assert bridged["base_mag_nt"] == pytest.approx(truth, abs=0.5)
    assert 0.0 < bridged["diurnal_gap_uncertainty_nt"] < 0.5
    assert not between["diurnal_correction_applied"]
    assert not too_wide["diurnal_correction_applied"]
    assert between["diurnal_gap_uncertainty_nt"] == metrics["base_gap_uncertainty_nt"] > 1.0
    assert metrics["base_bridged_observations"] == 1
    assert metrics["base_bridged_max_gap_s"] == pytest.approx(120.0)
    assert metrics["base_gap_observations"] == 2
    assert metrics["base_coverage_fraction"] == pytest.approx(1 / 3)
