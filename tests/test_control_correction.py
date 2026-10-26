import math

import numpy as np
import pytest

from mining_pipeline.core.spatial.control_correction import fit_planar_correction


def test_a_pure_shift_is_recovered_with_leave_one_out_scatter_matching_the_noise():
    rng = np.random.default_rng(0)
    source = rng.uniform(0, 3000, (40, 2))
    target = source + [51.0, 68.0] + rng.normal(0, [4.0, 15.0], (40, 2))
    correction = fit_planar_correction(source, target)
    assert correction.parameters == pytest.approx((51.0, 68.0), abs=6.0)
    assert correction.prediction_sd_m[0] == pytest.approx(4.0, rel=0.4)
    assert correction.prediction_sd_m[1] == pytest.approx(15.0, rel=0.4)
    moved = correction.apply([[100.0, 200.0]])[0]
    assert moved == pytest.approx(
        [100.0 + correction.parameters[0], 200.0 + correction.parameters[1]]
    )


def test_a_similarity_recovers_rotation_and_scale_and_beats_a_translation():
    rng = np.random.default_rng(1)
    source = rng.uniform(0, 2000, (12, 2))
    angle, scale = np.radians(1.5), 1.002
    rotation = scale * np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    centre = source.mean(axis=0)
    target = (source - centre) @ rotation.T + centre + [20.0, -10.0] + rng.normal(0, 1.0, (12, 2))
    similar = fit_planar_correction(source, target, model="similarity")
    shifted = fit_planar_correction(source, target, model="translation")
    assert similar.loo_rms_m < shifted.loo_rms_m
    assert similar.loo_rms_m < 3.0


def test_too_few_controls_are_refused():
    with pytest.raises(ValueError, match="at least 4"):
        fit_planar_correction(np.zeros((3, 2)), np.ones((3, 2)), model="similarity")
    with pytest.raises(ValueError, match="at least one control point"):
        fit_planar_correction(np.zeros((0, 2)), np.zeros((0, 2)))


def test_a_translation_from_too_few_controls_for_leave_one_out_rests_on_a_declared_scatter():
    source = np.array([[0.0, 0.0], [500.0, 300.0]])
    target = source + [[61.0, 60.0], [59.0, 66.0]]
    correction = fit_planar_correction(source, target, scatter_sd_m=10.0)
    assert not correction.judged and math.isnan(correction.loo_rms_m)
    assert correction.parameters == pytest.approx((60.0, 63.0))
    # East-west the two offsets scatter by sqrt(2) m, less than declared; north-south by
    # 3 sqrt(2) m, still less. Either way the offset itself is the mean of two.
    assert correction.scatter_sd_m == (10.0, 10.0)
    assert correction.prediction_sd_m == pytest.approx((10.0 * math.sqrt(1.5),) * 2)
    wide = fit_planar_correction(source, target, scatter_sd_m=3.0)
    assert wide.scatter_sd_m == pytest.approx((3.0, 3.0 * math.sqrt(2.0)))

    one = fit_planar_correction(source[:1], target[:1], scatter_sd_m=10.0)
    assert one.parameters == pytest.approx((61.0, 60.0))
    assert one.prediction_sd_m == pytest.approx((10.0 * math.sqrt(2.0),) * 2)
    undeclared = fit_planar_correction(source, target)
    assert np.isnan(undeclared.prediction_sd_m).all()


def test_a_declared_scatter_is_the_floor_of_a_leave_one_out_prediction():
    rng = np.random.default_rng(2)
    source = rng.uniform(0, 3000, (6, 2))
    target = source + [51.0, 68.0] + rng.normal(0, 5.0, (6, 2))
    measured = fit_planar_correction(source, target)
    assert measured.judged and not measured.rests_on_declaration
    assert measured.prediction_sd_m == measured.loo_sd_m and measured.scatter_sd_m is None
    floored = fit_planar_correction(source, target, scatter_sd_m=100.0)
    assert floored.rests_on_declaration and floored.loo_sd_m == measured.loo_sd_m
    assert floored.prediction_sd_m == pytest.approx((100.0 * math.sqrt(1.0 + 1.0 / 6.0),) * 2)
    # A declared scatter below what leave-one-out measures leaves the prediction as measured.
    small = fit_planar_correction(source, target, scatter_sd_m=0.1)
    assert small.prediction_sd_m == measured.prediction_sd_m
    assert not small.rests_on_declaration
