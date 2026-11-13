"""A reading's uncertainty follows what its line's own repeats show, and a licence declares one
standard for its joint 3-D models."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import inversion_3d
from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D
from mining_pipeline.core.ip.quality import (
    IP_NOISE_FLOOR,
    REPEAT_SPREAD_DC,
    REPEAT_SPREAD_IP,
    ROBUST_SIGMA,
    _ip_standard_deviation,
    assess_readings,
    dc_standard_deviation,
    qc_summary,
)

REPEATS = InversionSettings(repeat_uncertainty=True)


def _pole_pole(rows, line_id="L1", **columns):
    """Pole-pole readings of one line, each row its A and M chainages, resistance in ohm and
    chargeability in mV/V; ``columns`` replace or add columns."""

    frame = pd.DataFrame(
        [
            {
                "line_id": line_id, "r_ohm": r, "m_mv_v": charge, "q": 0.1, "q_unit": "mV/V",
                "remote_b": True, "remote_n": True, "x_a": a, "x_b": 9999.0, "x_m": m,
                "x_n": 9999.0, "y_a": 0.0, "y_b": 0.0, "y_m": 0.0, "y_n": 0.0, "z_a": 0.0,
                "z_b": 0.0, "z_m": 0.0, "z_n": 0.0, "iab_ma": 100.0, "vp_mv": 1000.0 * r / 10,
            }
            for a, m, r, charge in rows
        ]
    )  # fmt: skip
    return frame.assign(**columns)


def _readings(line_id="L1"):
    """Six pole-pole readings on one line: three at one quadripole (two agreeing, one 30 %
    off in resistance and 6 mV/V off in chargeability), two at another, one alone."""

    return _pole_pole(
        [
            (0.0, 50.0, 10.0, 20.0),
            (0.0, 50.0, 10.01, 20.1),
            (0.0, 50.0, 13.0, 26.0),
            (50.0, 100.0, 8.0, 15.0),
            (50.0, 100.0, 8.0, 15.0),
            (100.0, 150.0, 5.0, 12.0),
        ],
        line_id,
    )


def test_one_bad_repeat_is_set_aside_and_the_repeats_that_agree_keep_the_error_model():
    frame = assess_readings(_readings(), REPEATS)
    kept = [True, True, False, True, True, True]
    assert frame["use_dc"].tolist() == kept and frame["use_ip"].tolist() == kept
    assert frame["qc_reason"].tolist() == ["", "", "resistance_repeat_outlier", "", "", ""]
    dc, ip = frame[REPEAT_SPREAD_DC].to_numpy(), frame[REPEAT_SPREAD_IP].to_numpy()
    # The two that agree take the robust spread of the three, not the standard deviation the
    # third inflated (1.73 ohm); their chargeabilities are a pair once the third has left.
    assert dc[:2] == pytest.approx([ROBUST_SIGMA * 0.01] * 2)
    assert ip[:2] == pytest.approx([np.std([20.0, 20.1], ddof=1)] * 2)
    assert dc[3:5] == pytest.approx([0.0, 0.0])
    # A reading set aside or measured once has no spread.
    assert np.isnan(dc[[2, 5]]).all() and np.isnan(ip[[2, 5]]).all()

    # Repeats that agree within the error model leave it the least uncertainty.
    fitted = frame[frame["use_dc"]]
    plain = assess_readings(_readings(), InversionSettings())[kept]
    assert dc_standard_deviation(fitted, REPEATS)[0] == pytest.approx(
        dc_standard_deviation(plain, REPEATS)[0]
    )
    eta = fitted["m_mv_v"].to_numpy(float) / 1000.0
    assert _ip_standard_deviation(fitted, eta, REPEATS) == pytest.approx(
        _ip_standard_deviation(plain, eta, REPEATS)
    )

    record = qc_summary(frame)
    assert record["readings_by_reason"] == {"resistance_repeat_outlier": 1}
    assert record["repeat_spreads"][REPEAT_SPREAD_DC]["readings_with_repeats"] == 4
    assert record["repeat_spreads"][REPEAT_SPREAD_IP]["unit"] == "mV/V"
    assert "repeats" in record["policy"]


def test_repeats_that_scatter_without_one_standing_out_share_their_robust_spread():
    rows = [(0.0, 50.0, r, 20.0) for r in (10.0, 12.0, 14.0, 16.0)]
    rows += [(50.0, 100.0, 10.0, 20.0), (50.0, 100.0, 10.3, 20.0)]
    frame = assess_readings(_pole_pole(rows), REPEATS)
    assert frame["use_dc"].all() and (frame["qc_reason"] == "").all()
    # Median 13 ohm and deviations of 3, 1, 1 and 3 ohm: a median absolute deviation of 2 ohm.
    spread = ROBUST_SIGMA * 2.0
    assert frame[REPEAT_SPREAD_DC].iloc[:4].tolist() == pytest.approx([spread] * 4)
    # With two repeats neither is the majority, so the pair keeps its standard deviation.
    pair = np.std([10.0, 10.3], ddof=1)
    assert frame[REPEAT_SPREAD_DC].iloc[4:].tolist() == pytest.approx([pair] * 2)
    uncertainty = dc_standard_deviation(frame, REPEATS)[0]
    assert uncertainty[:4] == pytest.approx([spread] * 4)
    assert np.all(uncertainty[4:] > pair)


def test_a_reversed_polarity_among_a_quadripoles_repeats_is_set_aside_by_name():
    """Nudengiin Khar Line-12, A 600 m and M 350 m: two records at -24 mV among four at +24 mV
    gave all six readings a 103 % uncertainty."""

    agreeing = (23.978, 24.020, 24.001, 23.990)
    rows = [(600.0, 350.0, r, 9.0) for r in (-23.996, -23.928, *agreeing)]
    rows += [(500.0, 250.0, 5.0, 9.0), (500.0, 250.0, -5.0, 9.0)]
    frame = assess_readings(_pole_pole(rows), REPEATS)
    assert frame["qc_reason"].tolist() == ["repeat_polarity_reversed"] * 2 + [""] * 6
    assert frame["use_dc"].tolist() == [False] * 2 + [True] * 6
    # The chargeability of a reading goes with its resistance.
    assert frame["use_ip"].tolist() == frame["use_dc"].tolist()

    uncertainty = dc_standard_deviation(frame[frame["use_dc"]], REPEATS)[0]
    # The four that agree are back on the error model: 5 % of each with the line's floor, 2 % of
    # the median magnitude of the six readings left (23.984 ohm).
    assert uncertainty[:4] == pytest.approx(np.hypot(0.05 * np.array(agreeing), 0.02 * 23.984))
    # A pair is not judged, so both stay and stay as uncertain as they differ.
    assert uncertainty[4:] == pytest.approx([np.std([5.0, -5.0], ddof=1)] * 2)


def test_the_reversed_readings_are_those_of_negative_apparent_resistivity_however_many():
    """Nudengiin Khar Line-5, A 500 m and M 600 m: four of six records hold the channel against
    its record's other channels, and the two taken after the leads were turned agree with them.
    A count of the repeats would keep the four and set the two sound readings aside."""

    rows = [(500.0, 600.0, r, 6.0) for r in (-29.2, -33.5, -37.5, -39.2, 34.296, 34.301)]
    frame = assess_readings(_pole_pole(rows), REPEATS)
    assert frame["qc_reason"].tolist() == ["repeat_polarity_reversed"] * 4 + [""] * 2
    assert frame["use_dc"].tolist() == [False] * 4 + [True] * 2

    # Where the electrodes give a negative geometric factor (N between A and M of a
    # pole-dipole), a sound resistance is negative and the positive one is the reversed.
    reverse = _pole_pole([(0.0, 100.0, r, 6.0) for r in (-5.0, -5.01, -4.99, 5.0)])
    frame = assess_readings(reverse.assign(remote_n=False, x_n=50.0), REPEATS)
    assert frame["qc_reason"].tolist() == [""] * 3 + ["repeat_polarity_reversed"]


def test_a_chargeability_that_departs_from_its_repeats_leaves_the_ip_fit_only():
    rows = [(0.0, 50.0, 10.0, 20.0), (0.0, 50.0, 10.0, 20.1), (0.0, 50.0, 10.01, 35.0)]
    # Values stored to a coarse step often repeat exactly, which makes their robust spread zero.
    # The reading one step away is still within the error model, so it is no outlier.
    rows += [(50.0, 100.0, 10.0, 5.385), (50.0, 100.0, 10.0, 5.385), (50.0, 100.0, 10.05, 5.538)]
    frame = assess_readings(_pole_pole(rows), REPEATS)
    assert frame["use_dc"].all()
    assert frame["use_ip"].tolist() == [True, True, False, True, True, True]
    assert frame["qc_reason"].tolist() == ["", "", "chargeability_repeat_outlier", "", "", ""]


def test_repeats_are_matched_within_their_own_line_and_left_alone_unless_asked():
    two = pd.concat([_readings("L1"), _readings("L2").assign(r_ohm=lambda f: f.r_ohm * 2)])
    frame = assess_readings(two.reset_index(drop=True), REPEATS)
    # The same chainages on another line are another quadripole.
    assert frame[REPEAT_SPREAD_DC].iloc[6] == pytest.approx(2 * frame[REPEAT_SPREAD_DC].iloc[0])
    # Without the setting nothing is recorded, no reading is set aside for its repeats and the
    # error model is as it was.
    plain = assess_readings(_readings(), InversionSettings())
    assert plain["use_dc"].all() and (plain["qc_reason"] == "").all()
    assert REPEAT_SPREAD_DC not in plain and IP_NOISE_FLOOR not in plain
    summary = qc_summary(plain)
    assert "repeat_spreads" not in summary and "chargeability_noise_floor" not in summary


def test_an_iris_q_is_the_spread_between_stacks_and_is_weighted_as_a_standard_error():
    settings = InversionSettings()
    eta = np.full(4, 0.005)
    relative = settings.ip_relative_error * 0.005
    frame = pd.DataFrame(
        {"q": [1.6, 1.6, 1.6, 0.3], "q_unit": "mV/V", "stacks": [4.0, 16.0, np.nan, 4.0]}
    )
    # 1.6 mV/V between 4 stacks is 0.8 mV/V on their mean and between 16 stacks 0.4 mV/V; a
    # reading without a stack count keeps its q; 0.3 mV/V between 4 stacks is under the floor.
    assert _ip_standard_deviation(frame, eta, settings) == pytest.approx(
        relative + np.array([0.0008, 0.0004, 0.0016, 0.0002])
    )
    # A GDP-32 reading has no stack count: its q is already the standard error of the mean.
    gdp32 = frame.drop(columns="stacks")
    assert _ip_standard_deviation(gdp32, eta, settings)[0] == pytest.approx(relative + 0.0016)


def _read_twice(quadripoles, difference, line_id):
    """A line of ``quadripoles`` positions, each read twice ``difference`` mV/V apart."""

    rows = []
    for position in range(1, quadripoles + 1):
        rows.append((0.0, 50.0 * position, 10.0, 3.6))
        rows.append((0.0, 50.0 * position, 10.0, 3.6 + difference))
    return _pole_pole(rows, line_id, q=0.01)


def test_a_lines_chargeability_floor_is_what_its_own_repeat_pairs_show():
    """A 0.2 mV/V floor is several times the repeatability of a quiet line: readings of
    3.6 mV/V that repeat to a few hundredths were given 0.31 mV/V."""

    lines = [
        _read_twice(12, 0.04, "quiet"),
        _read_twice(9, 0.04, "few"),
        _read_twice(12, 1.0, "noisy"),
        _read_twice(12, 0.0, "same"),
    ]
    frame = assess_readings(pd.concat(lines, ignore_index=True), REPEATS)
    # A pair's difference has the variance of two readings, so one reading's robust standard
    # deviation is 1.4826 times the median absolute difference over the square root of two.
    robust = ROBUST_SIGMA * 0.04 / np.sqrt(2.0)
    floors = {record["line"]: record for record in qc_summary(frame)["chargeability_noise_floor"]}
    assert floors["quiet"] == {
        "line": "quiet",
        "floor_mv_v": pytest.approx(robust),
        "basis": "repeat_pairs",
        "repeat_pairs": 12,
    }
    # Fewer than ten pairs, pairs noisier than the standard's floor and pairs that are all
    # identical (their spread hidden by the stored resolution) leave the standard's floor.
    standard = REPEATS.ip_noise_floor_mv_v
    for line, basis, pairs in (
        ("few", "standard", 9),
        ("noisy", "standard_cap", 12),
        ("same", "standard_identical_pairs", 12),
    ):
        assert floors[line] == {
            "line": line,
            "floor_mv_v": standard,
            "basis": basis,
            "repeat_pairs": pairs,
        }

    uncertainty = 1000.0 * _ip_standard_deviation(
        frame, frame["m_mv_v"].to_numpy(float) / 1000.0, REPEATS
    )
    first = {line: frame.index[frame["line_id"] == line][0] for line in floors}
    relative = REPEATS.ip_relative_error * 3.6
    assert uncertainty[first["quiet"]] == pytest.approx(relative + robust)
    assert uncertainty[first["few"]] == pytest.approx(relative + standard)
    assert uncertainty[first["same"]] == pytest.approx(relative + standard)
    # The noisy line's pairs differ by more than the error model allows, so each reading is as
    # uncertain as its pair shows.
    assert uncertainty[first["noisy"]] == pytest.approx(np.std([3.6, 4.6], ddof=1))


def test_table_1_states_the_chargeability_floor_a_line_took():
    from mining_pipeline.products import table1

    meta = {
        "settings": {"ip_relative_error": 0.03, "ip_noise_floor_mv_v": 0.2},
        "ip": {"uncertainty_mv_v_median": 0.14},
    }
    standard = (
        "IP uncertainty: 3% of the chargeability plus the larger of the receiver's "
        "repeatability and 0.2 mV/V, median 0.14 mV/V."
    )
    assert table1._error_model(meta) == [standard]
    floor = {"line": None, "floor_mv_v": 0.0238, "basis": "repeat_pairs", "repeat_pairs": 278}
    meta["qc"] = {"chargeability_noise_floor": [floor]}
    assert table1._error_model(meta) == [
        "IP uncertainty: 3% of the chargeability plus the larger of the receiver's "
        "repeatability and 0.024 mV/V from the line's own repeats, median 0.14 mV/V."
    ]
    # A line whose repeats gave no floor of its own is on the standard's.
    floor.update(floor_mv_v=0.2, basis="standard_cap")
    assert table1._error_model(meta) == [standard]


def test_a_joint_frame_takes_each_lines_own_dc_noise_floor():
    """A floor from the pooled median reading is several per cent of a weak line's readings and
    a fraction of a per cent of a strong line's, so it weights the two arrays unequally."""

    settings = InversionSettings()
    strong = _pole_pole([(0.0, 50.0 * k, 10.0 * k, 9.0) for k in range(1, 6)], "strong")
    weak = _pole_pole([(0.0, 50.0 * k, 0.1 * k, 9.0) for k in range(1, 6)], "weak")
    joint = pd.concat([strong, weak], ignore_index=True)

    uncertainty, floor = dc_standard_deviation(joint, settings)

    fraction = settings.dc_noise_floor_fraction
    assert floor == pytest.approx({"strong": fraction * 30.0, "weak": fraction * 0.3})
    own = np.where(joint["line_id"] == "strong", fraction * 30.0, fraction * 0.3)
    expected = np.hypot(settings.dc_relative_error * joint["r_ohm"].to_numpy(float), own)
    assert uncertainty == pytest.approx(expected)
    # Each line is weighted as it is when it is inverted alone, where the floor is one number.
    alone, alone_floor = dc_standard_deviation(weak, settings)
    assert alone_floor == pytest.approx(fraction * 0.3)
    assert uncertainty[5:] == pytest.approx(alone)


def test_a_declared_core_cell_replaces_the_fraction_and_must_resolve_the_shortest_dipoles():
    lines = [{"line_id": f"L{i}", "electrode_spacing_m": 100.0} for i in range(3)]
    standard = Settings3D(core_cell_m=25.0)
    assert inversion_3d._core_cell(lines, standard) == 25.0
    assert inversion_3d._core_cell(lines, Settings3D()) == 50.0
    basis = inversion_3d._core_cell_basis(lines, standard)
    assert basis["core_cell_m"] == 25.0 and basis["rule"].startswith("the declared core cell")
    narrow = [*lines, {"line_id": "IRIS", "electrode_spacing_m": 40.0}]
    with pytest.raises(ValueError, match="wider than half the shortest electrode spacing"):
        inversion_3d._core_cell(narrow, standard)
    with pytest.raises(ValueError, match="core_cell_m"):
        Settings3D(core_cell_m=0.0)


def test_a_licence_declares_its_3d_standard_once():
    from mining_pipeline.config import IpSurveyConfig

    survey = IpSurveyConfig(
        inversion_settings={"max_iterations": 100, "repeat_uncertainty": True},
        volume_settings={"core_cell_m": 25.0, "padding_m": 1000.0},
    )
    assert survey.volume_settings["core_cell_m"] == 25.0
    with pytest.raises(ValueError, match="invalid IP volume settings"):
        IpSurveyConfig(volume_settings={"core_cell": 25.0})
    # A 3-D setting does not belong among the controls the 2.5-D sections share.
    with pytest.raises(ValueError):
        IpSurveyConfig(inversion_settings={"core_cell_m": 25.0})
