"""Scientific contracts independent of a particular delivered survey."""

from __future__ import annotations

import json
from dataclasses import fields, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D
from mining_pipeline.core.ip.depth_of_investigation import (
    DoiGeometry,
    reference_pair,
    volume_fraction,
)
from mining_pipeline.core.ip.geometry import build_dc_survey, geometric_factor, ip_survey_from
from mining_pipeline.core.ip.misfit import HuberDataMisfit
from mining_pipeline.core.ip.quality import assess_readings, dc_standard_deviation, qc_summary
from mining_pipeline.core.ip.solvers import FitResult, fit_metrics
from tests.helpers.ip import mixed_readings


def test_mixed_array_geometry_matches_analytic_halfspace_and_data_order():
    from simpeg.electromagnetics.static import resistivity as dc

    frame = mixed_readings()
    locations = {end: np.c_[frame[f"x_{end}"], np.zeros((len(frame), 2))] for end in "abmn"}
    survey, order = build_dc_survey(frame, locations)
    assert order.tolist() == [1, 0, 2, 3]
    assert len(survey.source_list) == 2
    assert len(survey.source_list[0].receiver_list) == 2
    predicted = []
    rho = 120.0
    for source in survey.source_list:
        currents = (
            [(source.location, 1)]
            if isinstance(source, dc.sources.Pole)
            else [(source.location[0], 1), (source.location[1], -1)]
        )
        for receiver in source.receiver_list:
            electrodes = (
                [(receiver.locations, 1)]
                if isinstance(receiver, dc.receivers.Pole)
                else [(receiver.locations[0], 1), (receiver.locations[1], -1)]
            )
            value = np.zeros(receiver.nD)
            for position, polarity in currents:
                for points, sign in electrodes:
                    value += (
                        rho
                        / (2 * np.pi)
                        * polarity
                        * sign
                        / np.linalg.norm(points - position, axis=1)
                    )
            predicted.extend(value)
    assert np.asarray(predicted) == pytest.approx(
        rho / geometric_factor(frame.iloc[order]), rel=1e-12
    )
    ip_survey = ip_survey_from(survey)
    assert ip_survey.nD == survey.nD == len(frame)
    assert [type(src).__name__ for src in ip_survey.source_list] == ["Dipole", "Pole"]
    assert all(
        rx.data_type == "apparent_chargeability"
        for src in ip_survey.source_list
        for rx in src.receiver_list
    )


def test_dc_uncertainties_and_fit_use_the_identical_quadrature_model():
    from simpeg import data

    frame = mixed_readings()
    settings = InversionSettings()
    std, floor = dc_standard_deviation(frame, settings)
    locations = {end: np.c_[frame[f"x_{end}"], np.zeros(len(frame))] for end in "abmn"}
    survey, _ = build_dc_survey(frame, locations)
    conventional = data.Data(
        survey,
        dobs=frame.r_ohm.to_numpy(),
        relative_error=settings.dc_relative_error,
        noise_floor=floor,
    )
    np.testing.assert_allclose(std, conventional.standard_deviation)
    metrics = fit_metrics(
        frame.r_ohm, frame.r_ohm + std, std, iterations=4, limit=10, settings=settings
    )
    assert metrics["normalised_rms"] == pytest.approx(1)
    assert metrics["phi_d"] == pytest.approx(len(frame))
    assert metrics["status"] == "FIT_TARGET_REACHED"


def test_fixed_receiver_projections_are_reused_without_changing_the_operator(monkeypatch):
    from discretize import TreeMesh
    from simpeg.electromagnetics.static import resistivity as dc

    mesh = TreeMesh([[(10, 32)]] * 3, origin=[-100, -100, -160], diagonal_balance=True)
    mesh.refine(3)
    frame = mixed_readings()
    locations = {end: np.c_[frame[f"x_{end}"], np.zeros((len(frame), 2))] for end in "abmn"}
    survey, _ = build_dc_survey(frame, locations)
    original = TreeMesh.get_interpolation_matrix
    calls = []

    def counted(self, *args, **kwargs):
        calls.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TreeMesh, "get_interpolation_matrix", counted)
    for selected in (survey, ip_survey_from(survey)):
        for source in selected.source_list:
            for receiver in source.receiver_list:
                first = receiver.getP(mesh, "N")
                count = len(calls)
                second = receiver.getP(mesh, "N")
                assert len(calls) == count
                positions = (
                    receiver.locations
                    if isinstance(receiver, dc.receivers.Dipole)
                    else (receiver.locations,)
                )
                uncached = type(receiver)(*positions, data_type=receiver.data_type)
                independent = uncached.getP(mesh, "N")
                np.testing.assert_array_equal(first.toarray(), independent.toarray())
                np.testing.assert_array_equal(second.toarray(), independent.toarray())


def test_qc_retains_negative_measurements_and_preserves_dc_when_ip_invalid():
    frame = mixed_readings()
    frame["m_mv_v"] = [-2.0, np.nan, 7.0, 8.0]
    frame["overload"] = [False, False, True, False]
    frame["window_m_mv_v"] = [[1, -0.2, -0.4], [8, 5, 3], [1, 2, 3], [4, 3, 2]]
    result = assess_readings(frame, InversionSettings())
    assert result.use_dc.tolist() == [True, True, False, True]
    assert result.use_ip.tolist() == [True, False, False, True]
    assert result.loc[0, "ip_error_factor"] == 3
    assert result.loc[0, "m_mv_v"] == -2
    assert result.loc[1, "qc_reason"] == "invalid_chargeability"
    assert result.loc[2, "qc_reason"] == "receiver_overload"


def test_chargeability_at_either_receiver_limit_is_excluded_as_an_overload(tmp_path):
    """ST-L1 readings 17 and 14 at Nergui Undur: 999.99 and -299.99 mV/V, q = 0, flag clear."""

    from mining_pipeline.core.ip.quality import qc_summary
    from mining_pipeline.core.ip.readers import read_elrec_bin
    from tests.helpers.ip import REMOTE, _write_bin

    common = {"x_b": REMOTE, "x_n": REMOTE, "z_a": 1000.0, "z_m": 1000.0, "iab_ma": 1000.0}
    _write_bin(
        tmp_path / "ST-T1.bin",
        [
            {**common, "x_a": 0.0, "x_m": 50.0, "vp_mv": 120.0, "rho": 200.0, "m": 7.0},
            {**common, "x_a": 0.0, "x_m": 100.0, "vp_mv": 0.08, "rho": 0.2, "m": 999.99, "q": 0.0},
            {**common, "x_a": 0.0, "x_m": 150.0, "vp_mv": 0.24, "rho": 0.3, "m": -299.99, "q": 0.0},
            {
                **common,
                "x_a": 0.0,
                "x_m": 200.0,
                "vp_mv": 0.74,
                "rho": 2.3,
                "m": -255.95,
                "q": 31.4,
            },
            {
                **common,
                "x_a": 50.0,
                "x_m": 100.0,
                "vp_mv": 90.0,
                "rho": 190.0,
                "m": 8.0,
                "flags": 8,
            },
        ],
    )
    _instrument, readings = read_elrec_bin(tmp_path / "ST-T1.bin")
    # The receiver flags an overload in bit 3 of its status byte; the full-scale readings are clear.
    assert readings["overload"].tolist() == [False, False, False, False, True]
    assert readings.loc[1, "m_mv_v"] == pytest.approx(999.99, abs=1e-3)
    assert readings.loc[2, "m_mv_v"] == pytest.approx(-299.99, abs=1e-3)

    result = assess_readings(readings, InversionSettings())

    assert result.use_dc.tolist() == [True, False, False, True, False]
    assert result.use_ip.tolist() == [True, False, False, True, False]
    # A large negative value inside the range is kept, with its decay-shape warning.
    assert result.qc_reason.tolist() == [
        "",
        "chargeability_full_scale",
        "chargeability_full_scale",
        "decay_shape_warning_downweighted",
        "receiver_overload",
    ]
    summary = qc_summary(result)
    assert summary["readings_by_reason"] == {
        "chargeability_full_scale": 2,
        "decay_shape_warning_downweighted": 1,
        "receiver_overload": 1,
    }
    assert summary["dc_used"] == 2 and "-299.99 to 999.99 mV/V" in summary["policy"]


def test_a_readings_total_is_set_against_the_mean_of_its_windows_and_kept(tmp_path):
    """IP-10: an IRIS receiver stores a total chargeability M and twenty windows whose
    duration-weighted mean M should be. BT-1A-01 reading 310 stores -9.875 mV/V against a window
    mean of -1,505.475, past the receiver's range, which clips each stack's M and not the
    windows. The reader records the mean and what the difference says beside the stored total,
    which stays the reading's chargeability."""

    from mining_pipeline.core.ip.iris_binary import WINDOW_CLOSURE_TOLERANCE_MV_V
    from mining_pipeline.core.ip.quality import qc_summary
    from mining_pipeline.core.ip.readers import read_elrec_bin
    from tests.helpers.ip import REMOTE, _write_bin

    common = {"x_b": REMOTE, "x_n": REMOTE, "z_a": 1000.0, "z_m": 1000.0, "iab_ma": 1000.0}
    rounding = [7.0 + 2e-4 * (-1) ** i for i in range(20)]
    clipped = [999.99] * 5 + [40.0] * 15
    _write_bin(
        tmp_path / "BT.bin",
        [
            {**common, "x_a": 0.0, "x_m": 50.0, "vp_mv": 120.0, "rho": 200.0, "m": 7.0,
             "windows": rounding},
            {**common, "x_a": 0.0, "x_m": 100.0, "vp_mv": 90.0, "rho": 150.0, "m": 60.0,
             "windows": clipped},
            {**common, "x_a": 0.0, "x_m": 150.0, "vp_mv": 80.0, "rho": 120.0, "m": -9.875,
             "windows": [-1505.475] * 20},
            {**common, "x_a": 0.0, "x_m": 200.0, "vp_mv": 70.0, "rho": 110.0, "m": 5.0,
             "windows": [0.0] * 20},
        ],
    )  # fmt: skip
    _instrument, readings = read_elrec_bin(tmp_path / "BT.bin")
    np.testing.assert_allclose(readings["m_mv_v"], [7.0, 60.0, -9.875, 5.0], atol=1e-5)
    np.testing.assert_allclose(
        readings["m_window_mean_mv_v"],
        [np.mean(rounding), np.mean(clipped), -1505.475, 0.0],
        atol=1e-3,
    )
    np.testing.assert_allclose(
        readings["m_window_closure_mv_v"],
        readings["m_mv_v"] - readings["m_window_mean_mv_v"],
    )
    assert readings["m_window_closure"].tolist() == [
        "closes",
        "window at or past range limit",
        "window at or past range limit",
        "differs",
    ]
    assert abs(readings.loc[0, "m_window_closure_mv_v"]) <= WINDOW_CLOSURE_TOLERANCE_MV_V
    # Nothing is set aside or weighted for it: QC reads the same without the diagnostic.
    columns = ["m_window_mean_mv_v", "m_window_closure_mv_v", "m_window_closure"]
    assessed = assess_readings(readings, InversionSettings())
    without = assess_readings(readings.drop(columns=columns), InversionSettings())
    for column in ("use_dc", "use_ip", "qc_reason", "ip_error_factor"):
        assert assessed[column].tolist() == without[column].tolist()
    closure = qc_summary(assessed)["chargeability_window_closure"]
    assert closure["tolerance_mv_v"] == WINDOW_CLOSURE_TOLERANCE_MV_V
    assert closure["readings"] == {
        "closes": 1,
        "differs": 1,
        "window at or past range limit": 2,
    }
    assert [item["reading"] for item in closure["not_closing"]] == [2, 3, 4]


def test_a_primary_voltage_below_the_minimum_removes_the_resistance_and_the_chargeability():
    from mining_pipeline.core.ip.contracts import FULL_SCALE_FIELD
    from mining_pipeline.core.ip.iris_binary import at_full_scale

    frame = mixed_readings()
    frame["vp_mv"] = [120.0, 0.9, 1.0, np.nan]
    frame["m_mv_v"] = [5.0, 6.0, 999.99, 8.0]
    # An IRIS line's readings, as its reader marks them.
    frame[FULL_SCALE_FIELD] = at_full_scale(frame["m_mv_v"])

    result = assess_readings(frame, InversionSettings(minimum_primary_voltage_mv=1.0))

    assert result.use_dc.tolist() == [True, False, False, False]
    assert result.use_ip.tolist() == [True, False, False, False]
    # The more specific reason wins: the receiver limit says more than the low voltage.
    assert result.qc_reason.tolist() == [
        "",
        "primary_voltage_below_minimum",
        "chargeability_full_scale",
        "invalid_dc_or_geometry",
    ]
    standard = assess_readings(frame, InversionSettings())
    assert standard.use_dc.tolist() == [True, True, False, False]


def test_only_a_receiver_whose_range_is_known_sets_a_reading_aside_at_its_limits(tmp_path):
    """-299.99 and 999.99 mV/V are the limits of an IRIS receiver's range. A GDP-32 line's
    readings carry no mark of them, so one at those values is kept, alone and beside an IRIS
    line whose reading at its limit is set aside, as the lines of a joint model are assessed."""

    from mining_pipeline.core.ip.contracts import FULL_SCALE_FIELD
    from mining_pipeline.core.ip.readers import read_elrec_bin
    from tests.helpers.ip import REMOTE, _write_bin

    common = {"x_b": REMOTE, "x_n": REMOTE, "z_a": 1000.0, "z_m": 1000.0, "iab_ma": 1000.0}
    _write_bin(
        tmp_path / "IRIS.bin",
        [
            {**common, "x_a": 0.0, "x_m": 50.0, "vp_mv": 120.0, "rho": 200.0, "m": 7.0},
            {**common, "x_a": 0.0, "x_m": 100.0, "vp_mv": 80.0, "rho": 150.0, "m": 999.99},
        ],
    )
    _instrument, iris = read_elrec_bin(tmp_path / "IRIS.bin")
    assert iris[FULL_SCALE_FIELD].tolist() == [False, True]
    # The same readings as another receiver's reader gives them: no mark, whatever the values.
    other = iris.drop(columns=FULL_SCALE_FIELD).assign(m_mv_v=[-299.99, 999.99])

    alone = assess_readings(other, InversionSettings())
    assert alone.use_ip.tolist() == [True, True]
    assert "chargeability_full_scale" not in alone.qc_reason.tolist()

    together = pd.concat([iris.assign(line_id="IRIS"), other.assign(line_id="GDP")])
    result = assess_readings(together.reset_index(drop=True), InversionSettings())
    assert result.use_ip.tolist() == [True, False, True, True]
    assert result.qc_reason.eq("chargeability_full_scale").tolist() == [False, True, False, False]


def test_a_declared_injection_loses_its_resistances_and_chargeabilities_with_its_reason():
    from mining_pipeline.core.ip.checkpoints import fingerprint
    from mining_pipeline.core.ip.contracts import section_settings

    declared = {
        "excluded_injections": [
            {"line": "HRG-1", "current_electrodes_m": [20], "reason": "current mistyped"}
        ]
    }
    settings = section_settings(declared)
    assert settings.excluded_injections[0].current_electrodes_m == (20.0,)
    assert fingerprint(settings, {}) != fingerprint(InversionSettings(), {})

    result = assess_readings(mixed_readings(), settings, line_id="HRG-1")
    assert result.use_dc.tolist() == [True, True, True, False]
    assert result.use_ip.tolist() == [True, True, True, False]
    assert result.qc_reason.tolist()[-1] == "declared_exclusion"
    assert result.declared_exclusion_reason.tolist() == ["", "", "", "current mistyped"]
    summary = qc_summary(result)
    assert summary["readings_by_reason"] == {"declared_exclusion": 1}
    assert summary["declared_exclusions"] == [
        {"lines": [], "current_electrodes_m": [20.0], "readings": 1, "reason": "current mistyped"}
    ]

    # Another line's readings are untouched, and in a frame of several lines each reading's own
    # line decides.
    other = assess_readings(mixed_readings(), settings, line_id="HRG-2")
    assert other.use_dc.all() and not other.declared_exclusion_reason.any()
    lines = pd.concat([mixed_readings().assign(line_id=name) for name in ("HRG-1", "HRG-2")])
    joint = assess_readings(lines, settings)
    assert joint.use_dc.tolist() == [True, True, True, False] + [True] * 4
    assert qc_summary(joint)["declared_exclusions"][0]["lines"] == ["HRG-1"]


def test_a_declared_injection_the_line_does_not_have_is_an_error():
    from mining_pipeline.core.ip.contracts import ExcludedInjection

    settings = InversionSettings(
        excluded_injections=(ExcludedInjection("HRG-1", (35.0,), "current mistyped"),)
    )
    with pytest.raises(ValueError, match="no reading has its current electrode at 35 m"):
        assess_readings(mixed_readings(), settings, line_id="HRG-1")
    with pytest.raises(ValueError, match="states its reason"):
        ExcludedInjection("HRG-1", (0.0,), "")


def _two_injections() -> pd.DataFrame:
    """A pole-dipole line's injections at A = 1500 and 1550 m, each read at ten potential
    dipoles from 50 m beyond A on, as Zuun ZN-L3's injection at A = 1550 m was."""

    frames = []
    for current in (1500.0, 1550.0):
        receivers = current + 50.0 * np.arange(1, 11)
        frames.append(
            pd.DataFrame(
                {
                    "x_a": current,
                    "x_b": 99999.0,
                    "x_m": receivers,
                    "x_n": receivers + 50.0,
                    "remote_b": True,
                    "remote_n": False,
                    "r_ohm": 1.0 / np.arange(1, 11),
                    "m_mv_v": 5.0,
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


def test_a_declaration_naming_potential_electrodes_sets_aside_only_those_readings():
    """ZN-L3's injection at A = 1550 m reads 97, 61 and 39 ohm m with M at 1650, 1700 and
    1750 m, between neighbours of about 200 and 400 ohm m, and misfits there alone; its other
    seven readings fit and are kept."""

    from mining_pipeline.core.ip.contracts import ExcludedInjection, section_settings

    reason = "Three readings far below their neighbours"
    settings = section_settings(
        {
            "excluded_injections": [
                {
                    "line": "ZN-L3",
                    "current_electrodes_m": [1550],
                    "potential_electrodes_m": [1650, 1700, 1750],
                    "reason": reason,
                }
            ]
        }
    )
    frame = _two_injections()

    result = assess_readings(frame, settings, line_id="ZN-L3")

    aside = (result.qc_reason == "declared_exclusion").to_numpy()
    assert result.loc[aside, ["x_a", "x_m"]].to_numpy().tolist() == [
        [1550.0, 1650.0],
        [1550.0, 1700.0],
        [1550.0, 1750.0],
    ]
    assert not result.use_dc[aside].any() and not result.use_ip[aside].any()
    assert (result.declared_exclusion_reason[aside] == reason).all()
    # The injection's seven other readings stay, as does the neighbouring injection's reading at
    # the same potential electrodes.
    assert result.use_dc[~aside].all() and result.use_ip[~aside].all()
    assert not result.declared_exclusion_reason[~aside].any()
    assert qc_summary(result)["declared_exclusions"] == [
        {
            "lines": [],
            "current_electrodes_m": [1550.0],
            "readings": 3,
            "reason": reason,
            "potential_electrodes_m": [1650.0, 1700.0, 1750.0],
        }
    ]

    # M at 1550 m is read by the injection at 1500 m only, so it does not describe A = 1550 m.
    stray = ExcludedInjection("ZN-L3", (1550.0,), reason, (1650.0, 1550.0))
    with pytest.raises(
        ValueError,
        match="no reading of the injection at A = 1550 m has its potential electrode at 1550 m",
    ):
        assess_readings(frame, InversionSettings(excluded_injections=(stray,)), line_id="ZN-L3")
    with pytest.raises(ValueError, match="finite M chainages"):
        ExcludedInjection("ZN-L3", (1550.0,), reason, ())


def test_a_whole_injection_is_recorded_and_checkpointed_as_before_potential_electrodes():
    """Runs record their settings and bind their checkpointed fits to them; a declaration of
    whole injections must give both as it did before a declaration could name M, so existing
    runs and checkpoints stay valid."""

    from mining_pipeline.core.ip.checkpoints import fingerprint
    from mining_pipeline.core.ip.contracts import ExcludedInjection

    whole = InversionSettings(
        excluded_injections=(ExcludedInjection("ZN-L3", (1550.0,), "current mistyped"),)
    )
    record = whole.record()
    assert record["excluded_injections"] == (
        {"line": "ZN-L3", "current_electrodes_m": (1550.0,), "reason": "current mistyped"},
    )
    assert list(record) == [item.name for item in fields(InversionSettings)]

    single = InversionSettings(
        excluded_injections=(ExcludedInjection("ZN-L3", (1550.0,), "current mistyped", (1650.0,)),)
    )
    assert single.record()["excluded_injections"][0]["potential_electrodes_m"] == (1650.0,)
    assert fingerprint(single, {}) != fingerprint(whole, {})
    # A recorded run's settings read back as the settings it ran with.
    for settings in (whole, single):
        assert InversionSettings(**settings.record()) == settings
    volume = Settings3D(excluded_injections=single.excluded_injections)
    assert Settings3D(**volume.record()) == volume


def test_unknown_q_units_do_not_change_chargeability_errors():
    from mining_pipeline.core.ip.quality import _ip_standard_deviation

    frame = pd.DataFrame({"q": [30.0, 30.0], "q_unit": ["unknown", "mV/V"]})
    std = _ip_standard_deviation(frame, np.full(2, 0.005), InversionSettings())
    assert std[0] == pytest.approx(0.00035)
    assert std[1] == pytest.approx(0.03015)
    unspecified = _ip_standard_deviation(
        frame.drop(columns="q_unit"), np.full(2, 0.005), InversionSettings()
    )
    np.testing.assert_allclose(unspecified, 0.00035)


def test_reference_comparison_is_unavailable_if_either_fit_fails():
    good = FitResult(
        np.array([1.0, 2.0]),
        np.zeros(2),
        np.ones(2),
        {"status": "FIT_TARGET_REACHED", "phi_d": 2.0, "target_phi_d": 2},
    )
    bad = replace(good, metadata={**good.metadata, "status": "ITERATION_LIMIT"})
    # Two cells stacked under the line; the lower one is the bottom of the mesh.
    column = {
        "geometry": DoiGeometry(
            core=np.ones(2, bool), depths=np.array([5.0, 15.0]), survey_columns=np.ones(2, bool)
        ),
        "centres": np.array([[0.0, -5.0], [0.0, -15.0]]),
        "widths": np.full((2, 2), 10.0),
        "threshold": 0.4,
    }
    values, meta = reference_pair(good, bad, 0, 2, quantity="chargeability", **column)
    assert np.isnan(values).all() and not meta["usable"]
    values, meta = reference_pair(
        good, replace(good, model=np.array([1.2, 3.0])), 0, 2, quantity="chargeability", **column
    )
    # Raw ratios 0.1 and 0.5, scaled so the bottom of the mesh reads 1.
    np.testing.assert_allclose(values, [0.2, 1.0])
    assert meta["bottom_ratio"] == pytest.approx(0.5)
    assert meta["pair_misfit"]["comparable"]
    assert volume_fraction(values, np.ones(2, bool), [1, 9], 0.4) == pytest.approx(0.1)
    # Two fits that end at materially different misfits, or a trade-off search that never
    # reached the target, make no pair; both misfits are recorded either way.
    worse = replace(
        good,
        model=np.array([1.2, 3.0]),
        metadata={**good.metadata, "phi_d": 2.0 * 1.15**2, "objective_normalised_rms": 1.15},
    )
    values, meta = reference_pair(good, worse, 0, 2, quantity="chargeability", **column)
    assert np.isnan(values).all() and not meta["usable"] and "1.00 and 1.15" in meta["reason"]
    assert meta["pair_misfit"]["second_normalised_rms"] == 1.15
    values, meta = reference_pair(
        good,
        replace(good, model=np.array([1.2, 3.0])),
        0,
        2,
        quantity="chargeability",
        trade_off={"reached": False},
        **column,
    )
    assert not meta["usable"] and "target misfit" in meta["reason"]


def test_huber_gradient_and_outlier_influence():
    from scipy.optimize._numdiff import approx_derivative
    from simpeg import data, maps, simulation, survey

    operator = np.array([[1.0, 2.0], [2.0, -1.0], [1.0, 1.0]])
    sim = simulation.LinearSimulation(G=operator, model_map=maps.IdentityMap(nP=2))
    observations = data.Data(survey.BaseSurvey([]), dobs=np.zeros(0))
    observations = data.Data(
        sim.survey, dobs=np.array([0.0, 0.0, 100.0]), standard_deviation=np.ones(3)
    )
    misfit = HuberDataMisfit(data=observations, simulation=sim)
    model = np.array([0.1, 0.2])
    numerical = approx_derivative(lambda m: np.array([misfit(m)]), model).ravel()
    np.testing.assert_allclose(misfit.deriv(model), numerical, atol=1e-6)
    assert np.linalg.norm(misfit.deriv(model)) < 20
    direction = np.array([0.7, -0.2])
    assert direction @ misfit.deriv2(model, direction) > 0


@pytest.mark.parametrize("settings", [InversionSettings, Settings3D])
def test_invalid_settings_are_rejected(settings):
    for kwargs in (
        {"eta_upper": 2},
        {"data_loss": "arbitrary"},
        {"doi_reference_factor": 1},
        {"conductivity_min": 20},
    ):
        with pytest.raises(ValueError):
            settings(**kwargs)


def test_raw_only_line_and_mismatched_receiver_name_are_consumed(tmp_path):
    from mining_pipeline.core.ip.survey import (
        build_ip_line_support,
        discover_ip_lines,
        load_ip_support,
    )
    from tests.helpers.ip import _write_line

    folder = _write_line(tmp_path / "raw", "ZN-L4")
    (folder / "ZN-L4_data.xlsx").unlink()
    (folder / "ZN-L4.bin").rename(folder / "L4.bin")
    found = discover_ip_lines(folder)
    assert len(found) == 1 and found[0].readings is None
    assert found[0].raw_binary is not None and found[0].raw_binary.name == "L4.bin"
    support = build_ip_line_support(
        folder, tmp_path / "out", data_prefix="Test", target_epsg=32649, station_source_crs=32649
    )
    assert support is not None and support.line_count == 1 and support.block_count == 0
    loaded = load_ip_support(tmp_path / "out", "Test")
    assert loaded is not None and loaded.line_count == 1


def test_different_acquisitions_sharing_line_id_are_not_silently_dropped(tmp_path):
    from mining_pipeline.core.ip.survey import discover_ip_lines
    from tests.helpers.ip import _write_line

    _write_line(tmp_path / "one", "T1")
    second = _write_line(tmp_path / "two", "T1")
    with (second / "T1.bin").open("ab") as stream:
        stream.write(b"different acquisition")
    with pytest.raises(ValueError, match="Different acquisitions"):
        discover_ip_lines(tmp_path)


def test_reciprocal_error_preserves_polarity_and_missing_pairs():
    from mining_pipeline.core.ip.reciprocity import reciprocal_diagnostics

    frame = pd.DataFrame(
        {
            "x_a": [0.0, 30.0, 30.0, 0.0],
            "x_b": [100.0, 60.0, 60.0, 100.0],
            "x_m": [30.0, 0.0, 100.0, 40.0],
            "x_n": [60.0, 100.0, 0.0, 70.0],
            "remote_b": False,
            "remote_n": False,
            "r_ohm": [2.0, 2.2, -2.2, 3.0],
        }
    )
    rows, summary = reciprocal_diagnostics(frame)
    assert rows.has_dc_reciprocal.tolist() == [True, True, True, False]
    np.testing.assert_allclose(rows.dc_reciprocal_relative_error.iloc[:3], 0.2 / 2.1)
    assert summary["paired_observations"] == 3
    assert np.isnan(rows.dc_reciprocal_relative_error.iloc[-1])


@pytest.mark.parametrize("dimension", [2, 3])
def test_numerical_forward_response_matches_homogeneous_halfspace(dimension):
    from discretize import TreeMesh
    from simpeg import maps
    from simpeg.electromagnetics.static import resistivity as dc

    frame = mixed_readings()
    mesh = TreeMesh(
        [[(5.0, 256)]] * dimension,
        origin=[-500.0, -1280.0] if dimension == 2 else [-500.0, -600.0, -1280.0],
        diagonal_balance=True,
    )
    locations = {
        end: np.c_[frame[f"x_{end}"], np.zeros((len(frame), dimension - 1))] for end in "abmn"
    }
    survey, order = build_dc_survey(frame, locations)
    finite_electrodes = np.vstack(
        [locations["a"], locations["m"], locations["b"][:3], locations["n"][[0, 2]]]
    )
    mesh.refine_points(
        finite_electrodes, level=-1, padding_cells_by_level=[4, 4, 3], finalize=False
    )
    mesh.finalize()
    simulation_class = dc.Simulation2DNodal if dimension == 2 else dc.Simulation3DNodal
    if dimension == 3:
        from mining_pipeline.core.ip.simulations import simulation_classes

        simulation_class = simulation_classes(3)[0]
    sim = simulation_class(
        mesh,
        survey=survey,
        sigmaMap=maps.IdentityMap(nP=mesh.nC),
        storeJ=dimension == 3,
    )
    predicted = sim.dpred(np.full(mesh.nC, 1 / 120.0))
    analytical = 120.0 / geometric_factor(frame.iloc[order])
    np.testing.assert_allclose(predicted, analytical, rtol=0.08)
    model = np.full(mesh.nC, 1 / 120.0)
    direction = np.random.default_rng(18).normal(0, 0.001, mesh.nC)
    jacobian_vector = sim.Jvec(model, direction)
    epsilon = 1e-3
    finite_difference = (
        sim.dpred(model + epsilon * direction) - sim.dpred(model - epsilon * direction)
    ) / (2 * epsilon)
    np.testing.assert_allclose(jacobian_vector, finite_difference, rtol=2e-5, atol=1e-9)
    from simpeg.electromagnetics.static import induced_polarization as ip

    ip_class = ip.Simulation2DNodal if dimension == 2 else ip.Simulation3DNodal
    if dimension == 3:
        ip_class = simulation_classes(3)[1]
    ip_sim = ip_class(
        mesh,
        survey=ip_survey_from(survey),
        sigma=np.full(mesh.nC, 1 / 120.0),
        etaMap=maps.IdentityMap(nP=mesh.nC),
        storeJ=dimension == 3,
    )
    np.testing.assert_allclose(ip_sim.dpred(np.full(mesh.nC, 0.015)), 0.015, rtol=0.02)


def test_mkl_solver_matches_scipy_for_multiple_rhs_and_transpose():
    pytest.importorskip("pypardiso")
    from scipy.sparse import diags
    from scipy.sparse.linalg import spsolve

    from mining_pipeline.core.ip.linear_solver import MKLRealSolver

    matrix = diags([-np.ones(99), np.full(100, 4.0), np.ones(99)], [-1, 0, 1], format="csr")
    rhs = np.random.default_rng(42).normal(size=(100, 5))
    solver = MKLRealSolver(matrix)
    np.testing.assert_allclose(solver * rhs, spsolve(matrix, rhs), rtol=1e-10, atol=1e-12)
    np.testing.assert_allclose(
        solver.T * rhs[:, 0], spsolve(matrix.T, rhs[:, 0]), rtol=1e-10, atol=1e-12
    )
    solver.clean()


def test_repeated_mkl_systems_do_not_search_the_environment_again(monkeypatch):
    pytest.importorskip("pypardiso")
    from pypardiso import pardiso_wrapper
    from scipy.sparse import eye

    from mining_pipeline.core.ip.linear_solver import MKLRealSolver

    monkeypatch.delenv("PYPARDISO_MKL_RT", raising=False)
    first = MKLRealSolver(eye(5, format="csr"))
    first.clean()

    def unexpected_search(*args, **kwargs):
        raise AssertionError("repeated recursive MKL discovery")

    monkeypatch.setattr(pardiso_wrapper, "find_library", lambda *args: None)
    monkeypatch.setattr(pardiso_wrapper.glob, "glob", unexpected_search)
    second = MKLRealSolver(2 * eye(5, format="csr"))
    try:
        np.testing.assert_allclose(second * np.ones(5), 0.5)
    finally:
        second.clean()


def test_completed_stages_resume_but_changed_measurements_invalidate(tmp_path):
    from mining_pipeline.core.ip.checkpoints import cached_fit, fingerprint
    from mining_pipeline.core.ip.solvers import FitResult

    frame = pd.DataFrame({"r_ohm": [1.0, 2.0]})
    key = fingerprint(InversionSettings(), [np.arange(3.0)], (frame,))
    fits = []

    def compute():
        fits.append(1)
        return FitResult(
            np.arange(3.0), np.array([1.1, 1.9]), np.ones(3), {"status": "FIT_TARGET_REACHED"}
        )

    first = cached_fit(tmp_path, key, "dc", compute)
    second = cached_fit(tmp_path, key, "dc", compute)
    assert len(fits) == 1
    np.testing.assert_array_equal(first.model, second.model)
    assert first.metadata == second.metadata
    frame.loc[0, "r_ohm"] = 1.5
    changed = fingerprint(InversionSettings(), [np.arange(3.0)], (frame,))
    assert changed != key
    cached_fit(tmp_path, changed, "dc", compute)
    assert len(fits) == 2


def test_missing_ip_preserves_the_dc_model_and_rendered_delivery(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.core.ip.contracts import IpInversionSupport
    from mining_pipeline.core.ip.inversion_2d import invert_line
    from mining_pipeline.core.ip.survey import IpLineSupport
    from mining_pipeline.products.ip import write_delivery

    frame = mixed_readings()
    frame["reading"] = np.arange(1, len(frame) + 1)
    frame["m_mv_v"] = np.nan
    result = invert_line(
        frame,
        np.array([[-200.0, 0.0], [300.0, 0.0]]),
        line_id="DC_ONLY",
        station_spacing_m=20,
        settings=InversionSettings(
            doi=False, padding_m=100, min_depth_m=50, max_iterations=3, linear_solver="scipy"
        ),
    )
    assert np.isfinite(result.cells.resistivity_ohm_m).all()
    assert result.cells.chargeability_mv_v.isna().all()
    assert result.metadata["ip"]["status"] == "INPUT_ABSENT"
    assert result.zones.empty
    support = IpLineSupport(
        gpd.GeoDataFrame(
            {"line_id": ["DC_ONLY"]},
            geometry=[LineString([(600000, 5000000), (600100, 5000000)])],
            crs="EPSG:32649",
        ),  # ty: ignore[no-matching-overload]
        gpd.GeoDataFrame(),
        gpd.GeoDataFrame(),
    )
    outputs = write_delivery(
        tmp_path,
        prefix="Test",
        project_name="DC-only acquisition",
        epsg=32649,
        support=support,
        sections=IpInversionSupport((result,)),
    )
    assert all(path.is_file() for path in outputs)
    assert not any(path.suffix.lower() in {".pdf", ".docx"} for path in outputs)
    facts = next(path for path in outputs if path.name.endswith("_IP_Interpretation_Facts.json"))
    recorded = json.loads(facts.read_text(encoding="utf-8"))
    assert "IP: no usable observations; model unavailable" in json.dumps(recorded)


def _shapefile_delivery(folder, line_id: str, chainage_step: float):
    """A delivery whose stations arrive as a shapefile, chainage carried in the attributes."""

    import geopandas as gpd
    from shapely.geometry import Point

    from tests.helpers.ip import _write_line

    _write_line(folder, line_id, with_image=False)
    (folder / f"{line_id}_point.xlsx").unlink()
    x = 600_000.0 + np.arange(-100.0, 401.0, 50.0)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Station": np.arange(len(x)) * chainage_step - 100.0, "Z": 1000.0},
        geometry=[Point(value, 5_000_000.0) for value in x],
        crs=32649,
    ).to_file(folder / f"{line_id}_point.shp")
    return folder


def test_a_station_shapefile_differing_only_in_its_sidecars_is_a_different_acquisition(tmp_path):
    """Same geometry bytes, different chainage in the .dbf: that is not a duplicate delivery."""

    import shutil

    from mining_pipeline.core.ip.survey import discover_ip_lines

    one = _shapefile_delivery(tmp_path / "one", "T1", 50.0)
    two = tmp_path / "two"
    shutil.copytree(one, two)
    _shapefile_delivery(tmp_path / "rewrite", "T1", 100.0)
    for suffix in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
        source = tmp_path / "rewrite" / f"T1_point{suffix}"
        if source.is_file():
            shutil.copyfile(source, two / source.name)
    shutil.rmtree(tmp_path / "rewrite")
    assert (one / "T1_point.shp").read_bytes() == (two / "T1_point.shp").read_bytes()
    assert (one / "T1_point.dbf").read_bytes() != (two / "T1_point.dbf").read_bytes()

    with pytest.raises(ValueError, match="Different acquisitions"):
        discover_ip_lines(tmp_path)


def test_an_exact_copy_of_a_shapefile_delivery_is_still_one_acquisition(tmp_path):
    import shutil

    from mining_pipeline.core.ip.survey import discover_ip_lines

    one = _shapefile_delivery(tmp_path / "one", "T1", 50.0)
    shutil.copytree(one, tmp_path / "two")
    assert [delivery.line_id for delivery in discover_ip_lines(tmp_path)] == ["T1"]


def test_station_shapefile_sidecars_are_recorded_as_station_coordinates(tmp_path):
    import json

    from mining_pipeline.core.ip.survey import build_ip_line_support

    folder = _shapefile_delivery(tmp_path / "raw", "T1", 50.0)
    support = build_ip_line_support(
        folder, tmp_path / "out", data_prefix="Test", target_epsg=32649, station_source_crs=32649
    )
    assert support is not None and support.manifest is not None
    sources = json.loads(support.manifest.read_text(encoding="utf-8"))["sources"]
    roles = {
        Path(item["file"]).suffix.casefold(): item["role"]
        for item in sources
        if "_point" in item["file"]
    }
    assert {".shp", ".dbf", ".prj"} <= set(roles)
    assert set(roles.values()) == {"station coordinates"}
