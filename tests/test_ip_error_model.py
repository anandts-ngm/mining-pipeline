"""A reading's uncertainty is at least what its own repeats show, and a licence declares one
standard for its joint 3-D models."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import inversion_3d
from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D
from mining_pipeline.core.ip.quality import (
    REPEAT_SPREAD_DC,
    REPEAT_SPREAD_IP,
    _ip_standard_deviation,
    assess_readings,
    dc_standard_deviation,
    qc_summary,
)


def _readings(line_id="L1"):
    """Five pole-pole readings on one line: three at one quadripole (two agreeing, one 30 %
    off in resistance and 6 mV/V off in chargeability), two at another, one alone."""

    rows = []
    for a, m, r, charge in (
        (0.0, 50.0, 10.0, 20.0),
        (0.0, 50.0, 10.01, 20.1),
        (0.0, 50.0, 13.0, 26.0),
        (50.0, 100.0, 8.0, 15.0),
        (50.0, 100.0, 8.0, 15.0),
        (100.0, 150.0, 5.0, 12.0),
    ):
        rows.append(
            {
                "line_id": line_id, "r_ohm": r, "m_mv_v": charge, "q": 0.1, "q_unit": "mV/V",
                "remote_b": True, "remote_n": True, "x_a": a, "x_b": 9999.0, "x_m": m,
                "x_n": 9999.0, "y_a": 0.0, "y_b": 0.0, "y_m": 0.0, "y_n": 0.0, "z_a": 0.0,
                "z_b": 0.0, "z_m": 0.0, "z_n": 0.0, "iab_ma": 100.0, "vp_mv": 1000.0 * r / 10,
            }
        )  # fmt: skip
    return pd.DataFrame(rows)


def test_a_readings_uncertainty_is_at_least_the_spread_of_its_repeats():
    settings = InversionSettings(repeat_uncertainty=True)
    frame = assess_readings(_readings(), settings)
    dc, ip = frame[REPEAT_SPREAD_DC].to_numpy(), frame[REPEAT_SPREAD_IP].to_numpy()
    # The three readings of the first quadripole share their spread; the lone reading has none.
    assert dc[:3] == pytest.approx([np.std([10.0, 10.01, 13.0], ddof=1)] * 3)
    assert ip[:3] == pytest.approx([np.std([20.0, 20.1, 26.0], ddof=1)] * 3)
    assert dc[3:5] == pytest.approx([0.0, 0.0]) and np.isnan(dc[5]) and np.isnan(ip[5])

    standard = dc_standard_deviation(assess_readings(_readings(), InversionSettings()), settings)[0]
    widened = dc_standard_deviation(frame, settings)[0]
    # Where the repeats disagree beyond the error model the reading is as uncertain as they
    # show; where they agree, or a reading stands alone, the error model stays the least.
    assert widened[:3] == pytest.approx([dc[0]] * 3)
    assert np.all(widened[:3] > standard[:3])
    assert widened[3:] == pytest.approx(standard[3:])
    eta = frame["m_mv_v"].to_numpy(float) / 1000.0
    ip_widened = _ip_standard_deviation(frame, eta, settings)
    ip_standard = _ip_standard_deviation(
        assess_readings(_readings(), InversionSettings()), eta, settings
    )
    assert ip_widened[:3] == pytest.approx([ip[0] / 1000.0] * 3)
    assert ip_widened[3:] == pytest.approx(ip_standard[3:])

    record = qc_summary(frame)["repeat_spreads"]
    assert record[REPEAT_SPREAD_DC]["readings_with_repeats"] == 5
    assert record[REPEAT_SPREAD_IP]["unit"] == "mV/V"


def test_repeats_are_matched_within_their_own_line_and_left_alone_unless_asked():
    two = pd.concat([_readings("L1"), _readings("L2").assign(r_ohm=lambda f: f.r_ohm * 2)])
    frame = assess_readings(two.reset_index(drop=True), InversionSettings(repeat_uncertainty=True))
    # The same chainages on another line are another quadripole.
    assert frame[REPEAT_SPREAD_DC].iloc[6] == pytest.approx(2 * frame[REPEAT_SPREAD_DC].iloc[0])
    # Without the setting nothing is recorded and the error model is as it was.
    plain = assess_readings(_readings(), InversionSettings())
    assert REPEAT_SPREAD_DC not in plain and "repeat_spreads" not in qc_summary(plain)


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
