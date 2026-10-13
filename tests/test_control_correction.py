import numpy as np
import pytest

from mining_pipeline.core.spatial.control_correction import fit_planar_correction


def test_a_pure_shift_is_recovered_with_leave_one_out_scatter_matching_the_noise():
    rng = np.random.default_rng(0)
    source = rng.uniform(0, 3000, (40, 2))
    target = source + [51.0, 68.0] + rng.normal(0, [4.0, 15.0], (40, 2))
    correction = fit_planar_correction(source, target)
    assert correction.translation_m == pytest.approx((51.0, 68.0), abs=6.0)
    assert correction.prediction_sd_m[0] == pytest.approx(4.0, rel=0.4)
    assert correction.prediction_sd_m[1] == pytest.approx(15.0, rel=0.4)
    moved = correction.apply([[100.0, 200.0]])[0]
    assert moved == pytest.approx(
        [100.0 + correction.translation_m[0], 200.0 + correction.translation_m[1]]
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
