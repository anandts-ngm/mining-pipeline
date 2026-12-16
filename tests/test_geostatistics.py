import numpy as np
import pytest

from mining_pipeline.core.geostatistics import (
    Anisotropy,
    CovarianceModel,
    KrigingSystem,
    NormalScore,
    censored_indicator,
    covariance_components,
    cross_validate,
    declustering_phase_record,
    declustering_weights,
    experimental_variogram,
    fit_anisotropic_variogram,
    fit_variogram,
    krige,
)


def _field(model, points, seed):
    from scipy.spatial.distance import cdist

    covariance = model.covariance(cdist(points, points))
    lower = np.linalg.cholesky(covariance + 1e-9 * np.eye(len(points)))
    return lower @ np.random.default_rng(seed).standard_normal(len(points))


def test_variogram_is_zero_at_origin_and_reaches_the_total_sill_at_the_range():
    model = CovarianceModel("spherical", sill=2.0, range_m=100.0, nugget=0.5)
    assert model.variogram(0.0) == 0.0
    assert model.variogram(1e-6) == pytest.approx(0.5, abs=1e-4)
    assert model.variogram(100.0) == pytest.approx(2.5)
    assert model.variogram(1000.0) == pytest.approx(2.5)


def test_kriging_without_nugget_honours_the_data_with_zero_variance():
    points = np.array([[0.0, 0.0], [50.0, 0.0], [0.0, 70.0], [80.0, 90.0]])
    values = np.array([1.0, 3.0, -2.0, 0.5])
    model = CovarianceModel("exponential", sill=1.0, range_m=200.0)
    result = krige(points, values, points, model)
    assert np.allclose(result.estimate, values, atol=1e-8)
    assert np.allclose(result.variance, 0.0, atol=1e-8)


def test_filtered_nugget_does_not_force_the_estimate_through_a_noisy_reading():
    points = np.array([[0.0, 0.0], [10.0, 0.0], [0.0, 10.0]])
    values = np.array([5.0, 0.0, 0.0])
    model = CovarianceModel("spherical", sill=1.0, range_m=100.0, nugget=1.0)
    filtered = krige(points, values, points[:1], model, filter_nugget=True)
    raw = krige(points, values, points[:1], model, filter_nugget=False)
    assert raw.estimate[0] == pytest.approx(5.0)
    assert 0.0 < filtered.estimate[0] < 5.0
    assert filtered.variance[0] > 0.0


def test_far_from_every_observation_the_data_say_nothing_more_than_the_sill():
    points = np.array([[0.0, 0.0], [20.0, 0.0], [0.0, 20.0]])
    model = CovarianceModel("spherical", sill=1.0, range_m=50.0, nugget=0.2)
    values = np.array([1.0, 2.0, 3.0])
    result = krige(points, values, [[5000.0, 5000.0]], model)
    from scipy.spatial.distance import cdist

    inverse = np.linalg.inv(model.covariance(cdist(points, points)))
    generalised_mean = inverse.sum(axis=0) @ values / inverse.sum()
    assert result.estimate[0] == pytest.approx(generalised_mean)
    assert result.relative_variance[0] >= 0.99


def test_simple_kriging_returns_to_the_supplied_mean_far_away():
    points = np.array([[0.0, 0.0], [20.0, 0.0]])
    model = CovarianceModel("spherical", sill=1.0, range_m=50.0)
    result = krige(points, [4.0, 6.0], [[0.0, 0.0], [900.0, 0.0]], model, ordinary=False, mean=1.0)
    assert result.estimate[0] == pytest.approx(4.0)
    assert result.estimate[1] == pytest.approx(1.0)
    assert result.variance[1] == pytest.approx(1.0)


def test_dubrule_leave_one_out_matches_refitting_without_each_point():
    rng = np.random.default_rng(3)
    points = rng.uniform(0, 300, size=(25, 2))
    model = CovarianceModel("spherical", sill=1.0, range_m=150.0, nugget=0.3)
    values = _field(model, points, seed=4)
    fast = cross_validate(points, values, model)
    for index in range(len(values)):
        others = np.delete(np.arange(len(values)), index)
        slow = krige(
            points[others], values[others], points[index : index + 1], model, filter_nugget=False
        )
        assert fast["predicted"][index] == pytest.approx(slow.estimate[0], abs=1e-8)
        assert fast["kriging_variance"][index] == pytest.approx(slow.variance[0], abs=1e-8)


def test_co_located_readings_share_structure_but_not_noise():
    points = np.array([[0.0, 0.0], [0.0, 0.0], [100.0, 0.0], [0.0, 120.0]])
    values = np.array([1.0, 3.0, 0.0, 0.5])
    model = CovarianceModel("spherical", sill=1.0, range_m=300.0, nugget=0.5)
    result = krige(points, values, [[0.0, 0.0]], model)
    assert np.isfinite(result.estimate).all()
    table = cross_validate(points, values, model)
    assert np.isfinite(table.to_numpy()).all()
    assert (table.kriging_variance > 0).all()


@pytest.mark.parametrize("values", [[1.0, 3.0, 0.0, 0.5], [1.0, 1.0, 0.0, 0.5]],
                         ids=["conflicting", "agreeing"])  # fmt: skip
def test_exact_readings_at_one_place_without_noise_are_refused_not_returned_as_nan(values):
    """STAT-03: two readings at one place with neither a nugget nor an error variance are one
    row of the system twice; the solve gave NaN estimates and variances with a warning."""

    points = np.array([[0.0, 0.0], [0.0, 0.0], [100.0, 0.0], [0.0, 120.0]])
    model = CovarianceModel("spherical", sill=1.0, range_m=300.0)

    with pytest.raises(ValueError, match="one place"):
        krige(points, values, [[10.0, 10.0]], model)
    with pytest.raises(ValueError, match="one place"):
        cross_validate(points, values, model)
    # Either reading's own error, or a nugget, makes the readings two observations again.
    noisy = krige(points, values, [[10.0, 10.0]], model, error_variance=[0.0, 0.1, 0.0, 0.0])
    assert np.isfinite(noisy.estimate).all() and np.isfinite(noisy.variance).all()
    nugget = CovarianceModel("spherical", sill=1.0, range_m=300.0, nugget=0.1)
    assert np.isfinite(krige(points, values, [[10.0, 10.0]], nugget).estimate).all()


def test_nearly_coincident_exact_readings_still_give_the_analytic_answer():
    points = np.array([[0.0, 0.0], [1e-6, 0.0], [100.0, 0.0]])
    model = CovarianceModel("spherical", sill=1.0, range_m=300.0)

    result = krige(points, [2.0, 2.0, 0.0], [[0.0, 0.0]], model)

    assert result.estimate == pytest.approx([2.0], abs=1e-6)
    assert result.variance == pytest.approx([0.0], abs=1e-6)


def test_a_model_with_no_structured_sill_has_no_signal_to_estimate():
    """STAT-03: under a pure nugget the noise-free signal is undefined, and its relative
    variance divided zero by zero."""

    points = np.array([[0.0, 0.0], [50.0, 0.0], [0.0, 70.0]])
    model = CovarianceModel("spherical", sill=0.0, range_m=100.0, nugget=1.0)

    with pytest.raises(ValueError, match="no structured sill"):
        krige(points, [1.0, 2.0, 3.0], [[10.0, 10.0]], model)
    unfiltered = krige(points, [1.0, 2.0, 3.0], [[10.0, 10.0]], model, filter_nugget=False)
    assert unfiltered.estimate == pytest.approx([2.0])
    assert unfiltered.relative_variance == pytest.approx([1.0 + 1.0 / 3.0])


def _clustered(seed: int = 3) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    spread = rng.uniform(0.0, 1000.0, (60, 2))
    cluster = rng.normal((300.0, 400.0), 15.0, (40, 2))
    points = np.vstack((spread, cluster))
    values = np.exp(rng.normal(0.0, 1.0, len(points))) + np.r_[np.zeros(60), np.full(40, 3.0)]
    return points, values


def _transform_of(values):
    def transform(weights):
        return NormalScore.fit(values, weights)

    return transform


def test_the_declustering_lattice_of_record_is_unchanged_and_its_phase_is_reported():
    """STAT-02: the declustering cells are anchored at coordinate zero, a phase as arbitrary as
    any, and moving the samples by part of a cell regroups them; the record now says how far
    the declustered distribution moves over prespecified quarter-cell phases."""

    points, values = _clustered()
    legacy_keys = np.floor(points / 100.0).astype(np.int64)
    _, inverse, counts = np.unique(legacy_keys, axis=0, return_inverse=True, return_counts=True)
    assert np.array_equal(declustering_weights(points, 100.0), 1.0 / counts[inverse.reshape(-1)])

    found = declustering_phase_record(points, 100.0, _transform_of(values), values)
    assert found is not None and found["phases"] == [0.0, 0.25, 0.5, 0.75]
    assert found["declustered_medians"][0] == pytest.approx(
        float(_transform_of(values)(declustering_weights(points, 100.0)).back(np.asarray(0.0)))
    )
    assert found["largest_score_shift"] > 0.0
    # A whole cell's move keeps every phase's grouping; a quarter cell's along every axis
    # moves each phase to the next, so the phases' spread is the same.
    whole = declustering_phase_record(points + 300.0, 100.0, _transform_of(values), values)
    assert whole is not None
    assert whole["declustered_medians"] == pytest.approx(found["declustered_medians"], abs=1e-12)
    quarter = declustering_phase_record(points + 25.0, 100.0, _transform_of(values), values)
    assert quarter is not None
    assert sorted(quarter["declustered_medians"]) == pytest.approx(
        sorted(found["declustered_medians"]), abs=1e-12
    )
    assert declustering_phase_record(points, None, _transform_of(values), values) is None


def test_averaged_declustering_weights_do_not_depend_on_where_the_coordinates_start():
    """STAT-02's averaged placement: each sample's weight is the mean over the four quarter-cell
    phases of its phase weights scaled to a mean of one (DECLUS's origin offsets), so a quarter
    cell's move along every axis, which changes the lattice of record's grouping, leaves the
    weights and the transform as they were; a whole cell's move too."""

    points, values = _clustered()
    phases = [declustering_weights(points, 100.0, phase=p) for p in (0.0, 0.25, 0.5, 0.75)]
    averaged = declustering_weights(points, 100.0, placement="averaged")
    assert np.allclose(averaged, np.mean([w / w.mean() for w in phases], axis=0), atol=1e-15)
    assert averaged.mean() == pytest.approx(1.0)
    # The counterexample of record: a quarter cell's move regroups the origin lattice.
    moved_origin = declustering_weights(points + 25.0, 100.0)
    assert not np.allclose(moved_origin / moved_origin.mean(), phases[0] / phases[0].mean())
    for shift in (25.0, 50.0, 300.0, -75.0):
        moved = declustering_weights(points + shift, 100.0, placement="averaged")
        assert np.allclose(moved, averaged, rtol=1e-12, atol=0.0)
    median = _transform_of(values)(averaged).back(np.asarray(0.0))
    assert float(
        _transform_of(values)(
            declustering_weights(points + 25.0, 100.0, placement="averaged")
        ).back(np.asarray(0.0))
    ) == pytest.approx(float(median), abs=1e-12)
    # Clustered samples still weigh less than spread ones, as a declustering must.
    assert averaged[60:].mean() < averaged[:60].mean()
    assert np.array_equal(declustering_weights(points, None, placement="averaged"), np.ones(100))
    with pytest.raises(ValueError, match="placement"):
        declustering_weights(points, 100.0, placement="anchored")  # ty: ignore[invalid-argument-type]


def test_the_phase_record_of_an_averaged_placement_measures_each_phase_from_the_average():
    points, values = _clustered()
    origin = declustering_phase_record(points, 100.0, _transform_of(values), values)
    found = declustering_phase_record(
        points, 100.0, _transform_of(values), values, placement="averaged"
    )
    assert origin is not None and found is not None
    assert "placement" not in origin and "averaged_median" not in origin
    assert found["placement"] == "averaged"
    assert found["declustered_medians"] == origin["declustered_medians"]
    averaged = _transform_of(values)(declustering_weights(points, 100.0, placement="averaged"))
    assert found["averaged_median"] == float(averaged.back(np.asarray(0.0)))
    shifts = [
        np.max(np.abs(_transform_of(values)(declustering_weights(points, 100.0, phase=p))
                      .forward(values) - averaged.forward(values)))
        for p in (0.0, 0.25, 0.5, 0.75)
    ]  # fmt: skip
    assert found["largest_score_shift"] == pytest.approx(max(shifts), abs=0.0)
    # The average lies inside the phases' spread, so it is no further from any phase than the
    # phases are from each other.
    assert found["largest_score_shift"] <= origin["largest_score_shift"] + 1e-12


def test_independent_axis_phases_and_a_data_anchor_make_the_weights_independent_of_translation():
    """STAT-02 (review of 16 December 2026): the diagonal average (``averaged``) moves its
    lattices along every axis together, so a part-cell move of the samples along one axis alone
    still regroups them. Two alternatives, off by default, at the same cell width:
    ``axis_averaged`` averages over every axis's quarter phases independently (16 lattices in
    the plane, 64 in a volume), so a quarter cell's move along any axis, and a quarter turn,
    leave its weights as they were; ``data_anchored`` puts a lattice corner at the samples'
    lowest coordinate along each axis, so any translation leaves them as they were. Neither is
    unchanged by an arbitrary rotation, which no lattice of square cells can be."""

    points, _ = _clustered()
    cell = 100.0
    diagonal = declustering_weights(points, cell, placement="averaged")
    along_x = np.array([25.0, 0.0])
    assert not np.allclose(
        declustering_weights(points + along_x, cell, placement="averaged"), diagonal
    )
    axis = declustering_weights(points, cell, placement="axis_averaged")
    anchored = declustering_weights(points, cell, placement="data_anchored")
    for shift in ([25.0, 0.0], [0.0, 50.0], [-75.0, 25.0], [300.0, -100.0]):
        moved = declustering_weights(points + shift, cell, placement="axis_averaged")
        assert np.allclose(moved, axis, rtol=1e-12, atol=0.0)
    for shift in ([12.375, 0.0], [0.0, -47.125], [650000.0, 5400000.0]):
        moved = declustering_weights(points + shift, cell, placement="data_anchored")
        assert np.allclose(moved, anchored, rtol=1e-12, atol=0.0)
    quarter_turn = points @ np.array([[0.0, 1.0], [-1.0, 0.0]])
    assert np.allclose(
        declustering_weights(quarter_turn, cell, placement="axis_averaged"), axis, rtol=1e-12
    )
    angle = np.radians(30.0)
    turned = points @ np.array([[np.cos(angle), np.sin(angle)], [-np.sin(angle), np.cos(angle)]])
    for placement in ("axis_averaged", "data_anchored"):
        before = declustering_weights(points, cell, placement=placement)
        assert not np.allclose(declustering_weights(turned, cell, placement=placement), before)
    # Clustered samples still weigh less than spread ones, and the weights average one.
    for weights in (axis, anchored):
        assert weights[60:].mean() < weights[:60].mean()
    assert axis.mean() == pytest.approx(1.0)
    # The volume: 64 lattices, unchanged by a quarter cell's move along the vertical alone.
    rng = np.random.default_rng(5)
    volume = np.vstack((rng.uniform(0, 500, (40, 3)), rng.normal(200, 10, (30, 3))))
    solid = declustering_weights(volume, cell, placement="axis_averaged")
    lifted = declustering_weights(volume + [0.0, 0.0, 25.0], cell, placement="axis_averaged")
    assert np.allclose(lifted, solid, rtol=1e-12, atol=0.0)


def test_the_review_s_five_point_control_reads_one_mean_under_a_data_anchor():
    """The review's control (``review/coordinates.py``): five values on a 10 m lattice moved east
    in eighth-cell steps. The lattice of record reads a weighted mean from 1.125 to 1.444, the
    diagonal average 1.1875 to 1.2361; the data anchor reads one mean at every step, and the
    independent axis phases one mean at every quarter-cell step."""

    points = np.array([[1.0, 2.0], [6.0, 2.0], [9.0, 2.0], [11.0, 11.0], [20.0, 5.0]])
    values = np.array([0.0, 0.0, 1.0, 2.0, 2.0])

    def means(placement):
        return [
            float(
                np.average(
                    values,
                    weights=declustering_weights(
                        points + [step * 1.25, 0.0], 10.0, placement=placement
                    ),
                )
            )
            for step in range(8)
        ]

    origin = means("origin")
    assert min(origin) == pytest.approx(1.125) and max(origin) == pytest.approx(1.4444, abs=1e-4)
    anchored = means("data_anchored")
    assert max(anchored) - min(anchored) == pytest.approx(0.0, abs=1e-12)
    axis = means("axis_averaged")
    assert max(axis[::2]) - min(axis[::2]) == pytest.approx(0.0, abs=1e-12)
    assert max(axis) - min(axis) < max(origin) - min(origin)


def test_every_placement_weighs_regular_sampling_equally_and_splits_replicates():
    """Degenerate inputs: lines 200 m apart sampled every 10 m along them (anisotropic spacing,
    finer than the 100 m cell along the lines and coarser across them) weigh every sample alike
    under every placement away from the lines' ends, where a moved lattice's end cells are only
    partly sampled; five copies of an isolated sample share its weight and leave every other
    sample's share of the total as it was."""

    x = np.arange(5.0, 1000.0, 10.0)
    lines = np.array([[east, north] for north in (55.0, 255.0, 455.0) for east in x])
    inside = (lines[:, 0] > 200.0) & (lines[:, 0] < 800.0)
    for placement in ("origin", "averaged", "axis_averaged", "data_anchored"):
        weights = declustering_weights(lines, 100.0, placement=placement)[inside]
        assert np.allclose(weights, weights[0], rtol=1e-12)
    points, _ = _clustered()
    lone = np.array([[5050.0, 5050.0]])
    single = np.vstack((points, lone))
    copied = np.vstack((points, np.repeat(lone, 5, axis=0)))
    for placement in ("origin", "averaged", "axis_averaged", "data_anchored"):
        before = declustering_weights(single, 100.0, placement=placement)
        after = declustering_weights(copied, 100.0, placement=placement)
        before, after = before / before.sum(), after / after.sum()
        assert np.allclose(after[:100], before[:100], rtol=1e-12)
        assert after[100:].sum() == pytest.approx(before[100])
        assert np.allclose(after[100:], after[100])


def test_weighted_fit_recovers_a_known_structure_and_respects_the_nugget_floor():
    rng = np.random.default_rng(11)
    points = rng.uniform(0, 1000, size=(500, 2))
    truth = CovarianceModel("spherical", sill=1.0, range_m=250.0, nugget=0.2)
    values = _field(truth, points, seed=12)
    experimental = experimental_variogram(points, values, lag_m=40.0, max_distance_m=600.0)
    fitted = fit_variogram(experimental, kind="spherical", nugget_floor=0.15)
    assert fitted.nugget >= 0.15
    assert 150.0 < fitted.range_m < 400.0
    assert 0.6 < fitted.total < 1.8


def test_a_range_fitted_under_a_known_total_reaches_no_further_than_the_lags_used():
    """The scores' structure reaches 900 m and the lags stop at 300 m, where the variogram is
    still far below its sill of one: the fit may not say the sill is reached at a distance no
    pair was measured at, so the range stops at the longest lag used."""

    rng = np.random.default_rng(21)
    points = rng.uniform(0, 1000, size=(500, 2))
    truth = CovarianceModel("spherical", sill=0.9, range_m=900.0, nugget=0.1)
    values = _field(truth, points, seed=22)
    experimental = experimental_variogram(points, values, lag_m=50.0, max_distance_m=300.0)
    longest = float(experimental.lag_m.max())
    fitted = fit_variogram(experimental, kind="spherical", total=1.0)
    assert fitted.range_m <= longest * (1 + 1e-9)
    assert fitted.total == pytest.approx(1.0)
    # Only lags with enough pairs are used, so they are the ones that bound the range.
    few = experimental.assign(pairs=np.where(experimental.lag_m > 200.0, 5, experimental.pairs))
    assert fit_variogram(few, total=1.0, minimum_pairs=30).range_m <= 200.0


def test_censored_readings_are_zero_only_when_their_limit_rules_out_exceeding():
    values = np.array([500.0, 20.0, np.nan, np.nan, np.nan])
    censored = np.array([False, False, True, True, False])
    limits = np.array([np.nan, np.nan, 30.0, 300.0, np.nan])
    indicator = censored_indicator(values, 100.0, detection_limits=limits, censored=censored)
    assert indicator[0] == 1.0
    assert indicator[1] == 0.0
    assert indicator[2] == 0.0
    assert np.isnan(indicator[3])
    assert np.isnan(indicator[4])


def test_the_ellipsoid_axes_follow_the_declared_plane_and_pitch():
    # A plane dipping 60 degrees east: strike north, normal leaning east and up.
    down_dip = Anisotropy(dip_azimuth_deg=90.0, dip_deg=60.0, pitch_deg=90.0)
    major, _, minor = down_dip.axes()
    assert major == pytest.approx([0.5, 0.0, -np.sqrt(3) / 2], abs=1e-12)
    assert minor == pytest.approx([np.sqrt(3) / 2, 0.0, 0.5], abs=1e-12)
    assert down_dip.major_trend_plunge() == pytest.approx((90.0, 60.0))
    along_strike = Anisotropy(dip_azimuth_deg=90.0, dip_deg=60.0, pitch_deg=0.0)
    assert along_strike.major_trend_plunge() == pytest.approx((0.0, 0.0), abs=1e-9)
    assert np.allclose(along_strike.axes() @ along_strike.axes().T, np.eye(3), atol=1e-12)


def test_an_anisotropic_covariance_reaches_along_the_plane_but_not_across_it():
    anisotropy = Anisotropy(90.0, 60.0, 90.0, semi_major_ratio=0.5, minor_ratio=0.1)
    model = CovarianceModel("spherical", 1.0, 200.0, anisotropy=anisotropy)
    assert model.ranges_m == pytest.approx((200.0, 100.0, 20.0))
    origin = np.zeros((1, 3))
    major, semi_major, minor = anisotropy.axes()
    distances = model.lags(origin, np.stack([150 * major, 150 * semi_major, 150 * minor]))[0]
    covariance = model.covariance(distances)
    assert covariance[0] > 0.0
    assert covariance[1] == 0.0
    assert covariance[2] == 0.0
    assert model.lags(origin, [10 * minor])[0, 0] == pytest.approx(100.0)


def test_the_same_kriging_serves_the_plane_and_the_volume():
    rng = np.random.default_rng(8)
    plane = rng.uniform(0, 500, size=(40, 2))
    values = rng.normal(size=40)
    targets = rng.uniform(0, 500, size=(25, 2))
    model = CovarianceModel("exponential", 1.0, 200.0, nugget=0.2)
    flat = krige(plane, values, targets, model)
    lifted_points = np.column_stack((plane, np.zeros(40)))
    lifted_targets = np.column_stack((targets, np.zeros(25)))
    volume = krige(lifted_points, values, lifted_targets, model)
    assert np.allclose(flat.estimate, volume.estimate)
    assert np.allclose(flat.variance, volume.variance)
    # An ellipsoid with every range equal is the isotropic model in any orientation.
    sphere = CovarianceModel(
        "exponential", 1.0, 200.0, nugget=0.2, anisotropy=Anisotropy(37.0, 52.0, 18.0)
    )
    turned = krige(lifted_points, values, lifted_targets, sphere)
    assert np.allclose(turned.estimate, flat.estimate)
    assert np.allclose(turned.variance, flat.variance)


def test_a_reading_with_more_error_weighs_less():
    points = np.array([[0.0, 0.0, 0.0], [20.0, 0.0, 0.0]])
    model = CovarianceModel("spherical", 1.0, 100.0)
    target = [[10.0, 0.0, 0.0]]
    even = krige(points, [2.0, 0.0], target, model, ordinary=False, mean=0.0)
    uneven = krige(
        points, [2.0, 0.0], target, model, ordinary=False, mean=0.0, error_variance=[1.0, 0.0]
    )
    assert uneven.estimate[0] < even.estimate[0]
    assert uneven.variance[0] > even.variance[0]


def test_a_directional_variogram_counts_only_pairs_along_its_direction():
    # Two vertical strings 300 m apart: every vertical pair lies within one string.
    z = np.arange(0.0, 100.0, 5.0)
    points = np.vstack([np.column_stack((np.full(20, x), np.zeros(20), z)) for x in (0.0, 300.0)])
    values = np.concatenate([np.sin(z / 30.0), np.sin(z / 30.0) + 5.0])
    vertical = experimental_variogram(
        points, values, lag_m=10.0, max_distance_m=100.0, direction=[0.0, 0.0, 1.0]
    )
    across = experimental_variogram(
        points, values, lag_m=50.0, max_distance_m=400.0, direction=[1.0, 0.0, 0.0]
    )
    # Pairs within each string up to 100 m apart; the 95 m pairs fall in the last lag.
    assert vertical.pairs.sum() == 2 * sum(20 - k for k in range(1, 20))
    assert vertical.gamma.max() < 1.0
    assert across.lag_m.min() > 250.0
    assert across.gamma.min() > 10.0


def test_an_anisotropic_fit_recovers_ranges_with_pairs_and_keeps_the_rest_declared():
    rng = np.random.default_rng(21)
    anisotropy = Anisotropy(90.0, 90.0, 90.0)
    truth = CovarianceModel("spherical", 0.7, 120.0, 0.3)
    holes = rng.uniform(0, 2000, size=(12, 2))
    depth = np.arange(0.0, 300.0, 6.0)
    points = np.vstack(
        [
            np.column_stack((np.full(len(depth), x), np.full(len(depth), y), -depth))
            for x, y in holes
        ]
    )
    values = _field(truth, points, seed=22)
    tables = [
        experimental_variogram(points, values, lag_m=12.0, max_distance_m=240.0, direction=axis)
        for axis in anisotropy.axes()
    ]
    tables[1] = None
    fit = fit_anisotropic_variogram(
        tables, anisotropy, (100.0, 400.0, 25.0), kind="spherical", total=1.0
    )
    assert fit is not None
    fitted, status = fit
    # The major axis is vertical and runs down the holes; the others see no pairs.
    assert status == ("fitted", "declared", "declared")
    assert fitted.nugget + fitted.sill == pytest.approx(1.0)
    assert 80.0 < fitted.range_m < 180.0
    assert fitted.ranges_m[1:] == pytest.approx((400.0, 25.0))
    assert fit_anisotropic_variogram([None, None, None], anisotropy, (1.0, 1.0, 1.0)) is None


def test_normal_scores_round_trip_and_tied_values_share_one_score():
    values = np.array([0.5, 0.5, 0.5, 1.0, 2.0, 4.0, 8.0, 30.0])
    transform = NormalScore.fit(values)
    scores = transform.forward(values)
    assert scores[0] == scores[1] == scores[2]
    assert np.all(np.diff(transform.scores) > 0)
    assert transform.back(transform.forward(values)) == pytest.approx(values)
    # Beyond the data the tails continue in the logarithm: positive, finite and monotone.
    assert 0.0 < transform.back(-6.0) < 0.5
    assert transform.back(6.0) > 30.0
    assert transform.forward(1000.0) > transform.forward(100.0) > transform.forward(30.0)


def test_a_censored_reading_is_uncertain_about_a_cutoff_below_its_limit():
    rng = np.random.default_rng(4)
    transform = NormalScore.fit(np.exp(rng.normal(size=400)))
    # Below a limit of 0.2 a reading is known to be low; below a limit of 5 it may still lie
    # above a cutoff of 1, so it is far less certain.
    low_mean, low_variance = transform.interval([0.0], [0.2])
    _, wide_variance = transform.interval([0.0], [5.0])
    assert low_mean[0] < transform.forward(0.2)
    assert low_variance[0] < wide_variance[0] < 1.0
    point_mean, point_variance = transform.interval([2.0], [2.0])
    assert point_mean[0] == pytest.approx(transform.forward(2.0))
    assert point_variance[0] == 0.0
    open_mean, open_variance = transform.interval([0.0], [np.nan])
    assert open_mean[0] == pytest.approx(0.0, abs=1e-9)
    assert open_variance[0] == pytest.approx(1.0)


def test_exceedance_quantiles_and_expected_value_agree_with_the_transform():
    rng = np.random.default_rng(9)
    sample = np.exp(rng.normal(size=2000))
    transform = NormalScore.fit(sample)
    assert transform.exceedance(1.0, 0.0, 1.0) == pytest.approx(np.mean(sample > 1.0), abs=0.02)
    assert transform.quantile(0.9, 0.0, 1.0) == pytest.approx(np.quantile(sample, 0.9), rel=0.05)
    assert transform.expected(0.0, 1.0) == pytest.approx(sample.mean(), rel=0.05)
    # With no spread left the exceedance is certain on one side of the cutoff.
    level = float(transform.forward(1.0))
    assert transform.exceedance(1.0, level + 0.1, 0.0) == 1.0
    assert transform.exceedance(1.0, level - 0.1, 0.0) == 0.0


def test_kriging_carries_independent_and_shared_errors_through_its_weights():
    rng = np.random.default_rng(3)
    xy = rng.uniform(0, 500, (60, 2))
    values = rng.normal(10.0, 1.0, 60)
    targets = rng.uniform(50, 450, (25, 2))
    model = CovarianceModel("spherical", sill=1.0, range_m=200.0, nugget=0.1)
    sigma = np.full(60, 0.3)
    groups = np.where(xy[:, 0] < 250, "A", "B")

    plain = krige(xy, values, targets, model, error_variance=sigma**2, batch=7)
    carried = krige(
        xy,
        values,
        targets,
        model,
        error_variance=sigma**2,
        batch=7,
        propagate={
            "independent": (sigma, None),
            "shared": (sigma, np.full(60, "all")),
            "two": (sigma, groups),
        },
    )

    assert np.array_equal(plain.estimate, carried.estimate)
    assert np.array_equal(plain.variance, carried.variance)
    assert plain.propagated == {}
    # Ordinary kriging weights sum to one, so an error every reading shares passes whole.
    assert carried.propagated["shared"] == pytest.approx(np.full(25, 0.3))
    # Against the ordinary-kriging weights solved directly: independent errors add in
    # quadrature over the readings, shared ones within each group first.
    from scipy.spatial.distance import cdist

    system = np.ones((61, 61))
    system[:60, :60] = model.covariance(cdist(xy, xy)) + np.diag(sigma**2)
    system[60, 60] = 0.0
    # No target sits on a reading, so the targets' covariance carries no nugget.
    right = np.vstack((model.covariance(cdist(xy, targets)), np.ones((1, 25))))
    weights = np.linalg.solve(system, right)[:60]
    assert carried.propagated["independent"] == pytest.approx(
        0.3 * np.sqrt(np.sum(weights**2, axis=0))
    )
    by_group = [weights[groups == name].sum(axis=0) for name in ("A", "B")]
    assert carried.propagated["two"] == pytest.approx(
        0.3 * np.sqrt(sum(part**2 for part in by_group))
    )


def test_leaving_a_group_out_matches_refitting_without_it():
    rng = np.random.default_rng(8)
    xy = rng.uniform(0, 400, (40, 2))
    values = rng.normal(5.0, 1.0, 40)
    model = CovarianceModel("spherical", sill=1.0, range_m=150.0, nugget=0.2)
    errors = rng.uniform(0.01, 0.1, 40)
    groups = np.arange(40) // 5

    table = cross_validate(xy, values, model, groups=groups, error_variance=errors)

    # Each group's predictions equal kriging it from the other groups alone (the readings,
    # nugget and measurement error included, are what is predicted).
    for label in (0, 3, 7):
        out = groups == label
        direct = krige(
            xy[~out],
            values[~out],
            xy[out],
            model,
            filter_nugget=False,
            error_variance=errors[~out],
        )
        assert table.predicted[out].to_numpy() == pytest.approx(direct.estimate)
        # The direct variance includes the nugget; the held-out readings' own error adds.
        assert table.kriging_variance[out].to_numpy() == pytest.approx(
            direct.variance + errors[out]
        )
    # Single readings as groups give the plain leave-one-out result.
    single = cross_validate(xy, values, model, groups=np.arange(40))
    assert single.error.to_numpy() == pytest.approx(
        cross_validate(xy, values, model).error.to_numpy()
    )


def test_correlated_group_errors_are_carried_through_their_covariance():
    import pandas as pd
    from scipy.spatial.distance import cdist

    rng = np.random.default_rng(4)
    xy = rng.uniform(0, 500, (50, 2))
    values = rng.normal(10.0, 1.0, 50)
    targets = rng.uniform(50, 450, (20, 2))
    model = CovarianceModel("spherical", sill=1.0, range_m=200.0, nugget=0.1)
    groups = np.array(["F1", "F2", "F3", "F4", "F5"])[np.arange(50) % 5]
    coefficient = rng.uniform(0.5, 1.5, 50)
    spread = rng.uniform(0.01, 0.03, 5)
    correlation = 0.9 ** np.abs(np.subtract.outer(np.arange(5), np.arange(5)))
    covariance = pd.DataFrame(
        np.outer(spread, spread) * correlation,
        index=["F1", "F2", "F3", "F4", "F5"],
        columns=["F1", "F2", "F3", "F4", "F5"],
    )

    result = krige(
        xy, values, targets, model, propagate={"level": (coefficient, groups, covariance)}
    )

    system = np.ones((51, 51))
    system[:50, :50] = model.covariance(cdist(xy, xy))
    system[50, 50] = 0.0
    right = np.vstack((model.covariance(cdist(xy, targets)), np.ones((1, 20))))
    weights = np.linalg.solve(system, right)[:50]
    summed = np.vstack(
        [(weights * coefficient[:, None])[groups == g].sum(axis=0) for g in covariance.index]
    )
    expected = np.sqrt(np.einsum("gt,gh,ht->t", summed, covariance.to_numpy(), summed))
    assert result.propagated["level"] == pytest.approx(expected)
    # A group the covariance does not name is refused rather than taken as uncorrelated.
    with pytest.raises(ValueError, match="lacks a group"):
        krige(
            xy,
            values,
            targets,
            model,
            propagate={"level": (coefficient, groups, covariance.iloc[:4, :4])},
        )


def _clusters():
    """Readings in two groups 2 km apart, each a short vertical line, and a third far group."""

    rng = np.random.default_rng(4)
    groups = [np.array([0.0, 0.0, 0.0]), np.array([2000.0, 0.0, 0.0]), np.array([0.0, 3000.0, 0.0])]
    points = np.vstack(
        [
            centre
            + np.column_stack([rng.normal(0, 20, 12), rng.normal(0, 20, 12), -8.0 * np.arange(12)])
            for centre in groups
        ]
    )
    return points, rng.normal(size=len(points)), rng.uniform(0.05, 0.3, len(points))


@pytest.mark.parametrize("kind", ["spherical", "exponential"])
def test_a_factored_system_kriges_as_krige_does(kind):
    points, values, errors = _clusters()
    model = CovarianceModel(kind, 0.8, 150.0, 0.0, Anisotropy(70.0, 60.0, 30.0, 0.6, 0.3))
    targets = np.vstack([points[:5] + 7.0, [[1000.0, 1000.0, -40.0]], [[2010.0, 5.0, -30.0]]])
    system = KrigingSystem.build(points, model, errors)
    columns = np.column_stack([values, 2.0 * values - 1.0])
    estimate, variance = system.predict(targets, system.solve(columns), batch=3)
    for column in range(2):
        reference = krige(
            points,
            columns[:, column],
            targets,
            model,
            ordinary=False,
            mean=0.0,
            error_variance=errors,
        )
        assert np.allclose(estimate[:, column], reference.estimate, atol=1e-8)
        assert np.allclose(variance, reference.variance, atol=1e-8)
    if kind == "spherical":
        # Beyond the range of every reading the estimate is the mean and the variance the sill.
        assert estimate[5, 0] == 0.0 and variance[5] == pytest.approx(0.8)


def test_a_factored_system_gives_the_gaussian_likelihood_and_drops_readings():
    from scipy.stats import multivariate_normal

    points, values, errors = _clusters()
    model = CovarianceModel("spherical", 0.7, 120.0, 0.1, Anisotropy(0.0, 45.0, 0.0, 0.5, 0.5))
    system = KrigingSystem.build(points, model, errors)
    assert len(system.blocks) == 3
    covariance = model.covariance(model.lags(points, points)) + np.diag(errors)
    expected = multivariate_normal(np.zeros(len(points)), covariance).logpdf(values)
    assert system.log_likelihood(values) == pytest.approx(expected, abs=1e-6)
    drop = np.zeros(len(points), dtype=bool)
    drop[[0, 3, 14]] = True
    smaller, rebuilt = (
        system.without(drop),
        KrigingSystem.build(points[~drop], model, errors[~drop]),
    )
    targets = points[:20] + 5.0
    assert np.allclose(
        smaller.predict(targets, smaller.solve(values[~drop]))[0],
        rebuilt.predict(targets, rebuilt.solve(values[~drop]))[0],
        atol=1e-10,
    )
    # The group 3 km away lost nothing, so its factor is the same one.
    untouched = [b for b, block in enumerate(system.blocks) if not drop[block].any()]
    assert any(system.factors[b] is f for b in untouched for f in smaller.factors)


def test_components_split_only_under_a_compactly_supported_covariance():
    points, _, _ = _clusters()
    spherical = CovarianceModel("spherical", 1.0, 150.0)
    assert len(np.unique(covariance_components(points, spherical))) == 3
    exponential = CovarianceModel("exponential", 1.0, 150.0)
    assert (covariance_components(points, exponential) == 0).all()
