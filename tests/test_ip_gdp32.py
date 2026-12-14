"""Zonge GDP-32 TDIP dumps reach the canonical IP readings, placed, merged and declared."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core.ip import inversion_3d
from mining_pipeline.core.ip.contracts import ChargeabilityDefinition, Settings3D
from mining_pipeline.core.ip.declared_lines import LineSpec, declared_deliveries, source_paths
from mining_pipeline.core.ip.geometry import chainage_mapper, geometric_factor
from mining_pipeline.core.ip.readers import (
    GDP32,
    IRIS,
    read_line,
    read_receivers,
    receiver_format,
)
from mining_pipeline.core.ip.survey import IpLineDelivery, build_ip_line_support, read_stations
from mining_pipeline.core.ip.zonge_gdp32 import read_gdp32_tdip, scaled
from tests.helpers.ip import _write_bin, pole_pole_readings

MX = ChargeabilityDefinition(
    receiver="Zonge GDP-32 Mx", window_ms=(450.0, 1100.0), unit="mV/V", basis="test"
)
LABELS = f"{1:>5}" + "".join(f"{k:>8}" for k in range(2, 17))


def _setup(number, mode, time, line, *, a_spacing=100, direction="NW"):
    return [
        str(number),
        f"{mode}0870 2025-08-18 {time} 12.6v D-D  23.3%  32.8 DegC ",
        f"OPER    Toogii TX ID    10 A-SP    {a_spacing:g}  M",
        f"JOB    NG LINE {line:>8} {direction} SPREAD  1 MAV Enabled ",
        "1  DiffAmp Notch 50,3-5,9  S/N 2015 Passed 1.00000",
        "2  DiffAmp Notch 50,3-5,9  S/N 2016 Passed 1.00000",
        "Front Panel S/N  280, Cal S/N  273, Temp  32.8, Humidity  23.3, EPROM BD387 321",
    ]


def _sync(number, time):
    return [
        str(number),
        f"SYNC0870 2025-08-18 {time} 12.6v D-D  24.7%  18.3 DegC ",
        "Tx     -200 Rx        0 N 50, 5 ESys      1",
        "   1 Hz      8 Cyc Tx Curr   2.6",
        "1  ON     1   1.2737      0.0   1886   000O   0.02    0.14     0 ",
        "2  ON     2   3.2050           18.98K  000O   0.01    1.10     0 ",
    ]


def _reading(number, time, tx, rx, channels, *, current=1.4, array="D-D", windows=None):
    """A TDIP record; ``channels`` are (channel, n, Vp, Mx, stored rho) as the receiver prints."""

    lines = [
        str(number),
        f"TDIP0870 2025-08-18 {time} 12.7v {array}  22.6%  32.8 DegC ",
        f"Tx {tx:>8g} Rx {rx:>8g} N 50, 5",
        f".125 Hz      8 Cyc Tx Curr {current:5.1f}",
    ]
    for channel, n, vp, m, rho in channels:
        lines.append(
            f"{channel}  ON {n:>5}  {vp:>8}  {m:>7}  {rho:>6}   000O   0.07    8.51  4.33K"
        )
    columns = windows or {c[0]: [261, 58, 43] for c in channels}
    lines += ["Windows", LABELS]
    for depth in range(len(next(iter(columns.values())))):
        cells = [
            f"{columns[k][depth]:>{7 if k == 1 else 8}}"
            if k in columns
            else " " * (7 if k == 1 else 8)
            for k in range(1, max(columns) + 1)
        ]
        lines.append("".join(cells).rstrip())
    return lines


def _dump(path, *records):
    # Bytes, as the receiver wrote them: CRLF lines and a blank line between records.
    text = "\r\n\r\n".join("\r\n".join(r) for r in records) + "\r\n"
    path.write_bytes(text.encode("ascii"))
    return path


def _line_one(path):
    """Line 1 as the 2025 receiver wrote it: power-on setup still naming LINE 2."""

    return _dump(
        path,
        _setup(1880, "SYNC", " 9:54:43", 2),
        _sync(1881, " 9:56:31"),
        _setup(1884, "TDIP", "10:45:20", 1),
        _reading(1885, "10:53:16", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")]),
        _reading(
            1888,
            "11:05:16",
            800,
            1000,
            [(1, 1, "-0.3070", "2.7", "445.2"), (2, 2, "-58.800m", "2.8", "341.0")],
            current=1.3,
        ),
    )


def test_the_line_comes_from_the_tdip_header_in_force(tmp_path):
    metadata, frame = read_gdp32_tdip(_line_one(tmp_path / "Line-1.raw"))

    assert set(frame["line_label"]) == {"1"}
    assert metadata["sync_records"] == 1
    assert [(s["mode"], s["line"]) for s in metadata["setups_naming_another_line"]] == [
        ("SYNC", "2")
    ]
    assert list(frame["record"]) == [1885, 1888, 1888]
    assert frame["acquired"].iloc[0] == "2025-08-18T10:53:16"
    assert metadata["instrument"] == "Zonge GDP-32"


def test_a_reading_under_no_tdip_setup_is_refused(tmp_path):
    path = _dump(
        tmp_path / "x.raw",
        _setup(1, "SYNC", " 9:54:43", 2),
        _reading(2, "10:53:16", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")]),
    )
    with pytest.raises(ValueError, match="must follow a TDIP setup"):
        read_gdp32_tdip(path)


def test_unit_suffixes_scale_voltages_resistivities_and_contacts(tmp_path):
    assert scaled("-58.800m") == pytest.approx(-0.0588)
    assert scaled("18.98K") == pytest.approx(18980.0)
    assert scaled("3.5u") == pytest.approx(3.5e-6)
    assert scaled(".125") == pytest.approx(0.125)
    with pytest.raises(ValueError):
        scaled("12x")
    _metadata, frame = read_gdp32_tdip(_line_one(tmp_path / "Line-1.raw"))

    assert frame["vp_mv"].tolist() == pytest.approx([462.0, -307.0, -58.8])
    assert frame["iab_ma"].tolist() == pytest.approx([1400.0, 1300.0, 1300.0])
    assert frame["contact_resistance_ohm"].iloc[0] == pytest.approx(4330.0)


def test_dipole_dipole_apparent_resistivity_is_recomputed_from_the_placed_electrodes(tmp_path):
    _metadata, frame = read_gdp32_tdip(_line_one(tmp_path / "Line-1.raw"))
    # Tx 900 spans 900-1000; channel n lies n dipoles beyond it, on the Rx side.
    first = frame.iloc[0]
    assert [first[f"x_{e}"] for e in "abmn"] == [1000.0, 900.0, 1100.0, 1200.0]
    second = frame.iloc[2]
    assert [second[f"x_{e}"] for e in "abmn"] == [900.0, 800.0, 1100.0, 1200.0]
    k = geometric_factor(frame)
    a = 100.0
    assert k.tolist() == pytest.approx(
        [math.pi * a * n * (n + 1) * (n + 2) for n in frame["n"]], rel=1e-9
    )
    # The receiver's sign follows the transmitter connection: each record's majority is positive.
    assert (frame["r_ohm"] > 0).all()
    assert (k * frame["r_ohm"]).tolist() == pytest.approx(
        frame["rho_a_instrument_ohm_m"].tolist(), rel=2e-3
    )


def test_the_receiver_a_spacing_never_sets_the_geometry(tmp_path):
    """Ulaan Del: 50 m electrodes, A-SP left at 100 m, receivers below the transmitter."""

    path = _dump(
        tmp_path / "Line-11.raw",
        _setup(2275, "TDIP", "11:48:06", 11, direction="SW"),
        _reading(
            2276,
            "12:06:23",
            150,
            50,
            [(1, 1, "1.0712", "2.5", "2524"), (2, 2, "0.3588", "2.3", "3382")],
            current=0.8,
        ),
    )
    metadata, frame = read_gdp32_tdip(path)

    assert metadata["dipole_length_m"] == 50.0
    assert [frame.iloc[0][f"x_{e}"] for e in "abmn"] == [150.0, 200.0, 100.0, 50.0]
    assert [frame.iloc[1][f"x_{e}"] for e in "abmn"] == [150.0, 200.0, 50.0, 0.0]
    line = read_receivers([path], chargeability=MX)
    readings = line.readings
    assert readings["rho_a_ohm_m"].tolist() == pytest.approx(
        [math.pi * 50 * 6 * 1071.2 / 800, math.pi * 50 * 24 * 358.8 / 800]
    )
    assert readings["stored_to_recomputed_rho"].tolist() == pytest.approx([2.0, 2.0], rel=1e-3)


def test_pole_dipole_factors_follow_from_the_same_electrodes():
    import pandas as pd

    a, n = 50.0, 3
    frame = pd.DataFrame(
        {
            "x_a": [0.0],
            "x_b": [1.0e5],
            "x_m": [n * a],
            "x_n": [(n + 1) * a],
            "remote_b": [True],
            "remote_n": [False],
        }
    )
    assert geometric_factor(frame)[0] == pytest.approx(2 * math.pi * a * n * (n + 1))


def test_an_array_without_an_established_station_convention_is_refused(tmp_path):
    path = _dump(
        tmp_path / "pd.raw",
        _setup(1, "TDIP", "10:00:00", 1),
        _reading(2, "10:05:00", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")], array="P-D"),
    )
    with pytest.raises(ValueError, match="no established station convention"):
        read_gdp32_tdip(path)


def test_channels_are_placed_from_tx_and_n_when_rx_disagrees(tmp_path):
    """The transmitter moved on while the receivers stayed; only the typed Rx followed it."""

    path = _dump(
        tmp_path / "Line-11.raw",
        _setup(1, "TDIP", "12:00:00", 11, direction="SW"),
        _reading(2, "12:38:23", 450, 350, [(1, 1, "0.9761", "1.9", "1082")], current=1.7),
        _reading(3, "12:40:00", 400, 300, [(1, 1, "0.9000", "1.9", "1000")], current=1.7),
        _reading(4, "12:43:11", 500, 400, [(1, 2, "-0.2401", "3.1", "1645")], current=1.1),
    )
    metadata, frame = read_gdp32_tdip(path)

    assert metadata["dipole_length_m"] == 50.0
    assert metadata["rx_inconsistent_records"] == [4]
    moved = frame[frame["record"] == 4].iloc[0]
    assert [moved[f"x_{e}"] for e in "abmn"] == [500.0, 550.0, 400.0, 350.0]
    assert not moved["rx_agrees"]


def test_window_values_belong_to_the_channel_label_they_sit_under(tmp_path):
    path = _dump(
        tmp_path / "Line-4.raw",
        _setup(1, "TDIP", "10:00:00", 4),
        _reading(
            2,
            "11:56:01",
            100,
            400,
            [(2, 2, "13.874m", "3.0", "80.47"), (3, 3, "4.8364m", "2.8", "70.13")],
            windows={2: [279, 72, 51], 3: [238, 46, 37], 4: [208, 2, -21]},
        ),
    )
    metadata, frame = read_gdp32_tdip(path)

    assert frame["window_values"].tolist() == [[279.0, 72.0, 51.0], [238.0, 46.0, 37.0]]
    assert metadata["window_columns_without_channel_row"] == [{"record": 2, "channels": [4]}]


def test_partial_dumps_of_one_acquisition_merge_each_reading_once(tmp_path):
    first = _dump(
        tmp_path / "Line-4.raw",
        _setup(1, "TDIP", "10:00:00", 4),
        _reading(10, "10:12:17", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")]),
        _reading(11, "10:13:37", 800, 1000, [(1, 1, "0.3070", "2.7", "445.2")]),
    )
    second = _dump(
        tmp_path / "Line-4-2.raw",
        _setup(1, "TDIP", "10:00:00", 4),
        _reading(
            11,
            "10:13:37",
            800,
            1000,
            [(1, 1, "0.3070", "2.7", "445.2"), (2, 2, "58.800m", "2.8", "341.0")],
        ),
        _reading(12, "10:15:00", 700, 900, [(1, 1, "0.2000", "2.0", "300.0")]),
    )
    line = read_receivers([first, second], chargeability=MX, receiver_line="4")

    assert len(line.readings) == 4
    assert line.readings["record"].tolist() == [10, 11, 11, 12]
    assert line.readings["source_file"].tolist() == [
        "Line-4.raw",
        "Line-4.raw, Line-4-2.raw",
        "Line-4-2.raw",
        "Line-4-2.raw",
    ]
    assert line.merge["records"] == 3
    assert line.merge["records_in_every_file"] == 1
    assert [
        (f["file"], f["records_only_here"], f["channel_readings_only_here"])
        for f in line.merge["files"]
    ] == [
        ("Line-4.raw", 1, 1),
        ("Line-4-2.raw", 1, 2),
    ]
    with pytest.raises(ValueError, match="declared LINE 5"):
        read_receivers([first, second], chargeability=MX, receiver_line="5")


def test_dumps_that_disagree_on_one_reading_are_not_merged(tmp_path):
    first = _dump(
        tmp_path / "a.raw",
        _setup(1, "TDIP", "10:00:00", 4),
        _reading(10, "10:12:17", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")]),
    )
    second = _dump(
        tmp_path / "b.raw",
        _setup(1, "TDIP", "10:00:00", 4),
        _reading(10, "10:12:17", 900, 1100, [(1, 1, "0.4630", "3.6", "622.0")]),
    )
    with pytest.raises(ValueError, match="disagree on reading"):
        read_receivers([first, second], chargeability=MX)


def test_the_reader_is_chosen_by_content_not_by_name(tmp_path):
    text_named_bin = _line_one(tmp_path / "acquisition.bin")
    binary_named_raw = tmp_path / "acquisition.raw"
    _write_bin(binary_named_raw, pole_pole_readings())
    other = tmp_path / "notes.raw"
    other.write_text("Line 1 notes\n", encoding="ascii")

    assert receiver_format(text_named_bin) == GDP32
    assert receiver_format(binary_named_raw) == IRIS
    with pytest.raises(ValueError, match="neither an IRIS receiver file nor a GDP-32 dump"):
        receiver_format(other)
    assert read_receivers([text_named_bin], chargeability=MX).instrument["instrument"] == (
        "Zonge GDP-32"
    )
    iris = read_receivers([binary_named_raw])
    assert iris.chargeability_label.startswith("IRIS M chargeability over ")
    with pytest.raises(ValueError, match="must declare them"):
        read_receivers([text_named_bin])


def test_the_chargeability_keeps_its_declared_definition(tmp_path):
    path = _line_one(tmp_path / "Line-1.raw")
    as_mv_v = read_receivers([path], chargeability=MX)
    integral = ChargeabilityDefinition(
        receiver="Zonge GDP-32 Mx", window_ms=(450.0, 1100.0), unit="ms", basis="test"
    )
    as_ms = read_receivers([path], chargeability=integral)

    assert as_mv_v.readings["m_mv_v"].tolist() == pytest.approx([3.6, 2.7, 2.8])
    # An integral in ms over 0.65 s is the mean in mV/V times 0.65.
    assert as_ms.readings["m_mv_v"].tolist() == pytest.approx([3.6 / 0.65, 2.7 / 0.65, 2.8 / 0.65])
    assert as_mv_v.chargeability_label == (
        "Zonge GDP-32 Mx chargeability over 450-1100 ms after turn-off"
    )
    # The row's SEM is in Mx's own unit, so it converts with the same definition.
    assert as_mv_v.readings["q_receiver"].tolist() == pytest.approx([0.07] * 3)
    assert as_mv_v.readings["q"].tolist() == pytest.approx([0.07] * 3)
    assert as_ms.readings["q"].tolist() == pytest.approx([0.07 / 0.65] * 3)
    assert (as_ms.readings["q_unit"] == "mV/V").all()
    with pytest.raises(ValueError):
        ChargeabilityDefinition(receiver="x", window_ms=(1100.0, 450.0), unit="mV/V")


def test_the_row_columns_carry_zonge_s_names_and_the_sem_sets_the_chargeability_error(tmp_path):
    """Zonge's TDAVGW documentation: gain and attenuator, SEM of Mx in ms, self-potential in mV."""

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.quality import _ip_standard_deviation

    integral = ChargeabilityDefinition(
        receiver="Zonge GDP-32 Mx", window_ms=(450.0, 1100.0), unit="ms", basis="test"
    )
    readings = read_receivers([_line_one(tmp_path / "Line-1.raw")], chargeability=integral).readings
    row = readings.iloc[0]
    assert (row.gain_setting, row.q_receiver, row.sp_mv) == ("000O", 0.07, 8.51)
    assert "receiver_flags" not in readings and "receiver_column_9" not in readings

    noisy = readings.assign(q_receiver=2.6, q=2.6 / 0.65)
    settings = InversionSettings()
    eta = noisy.m_mv_v.to_numpy(float) / 1000.0
    relative = settings.ip_relative_error * np.abs(eta)
    # A SEM above the noise floor replaces it; one below it leaves the floor in force.
    np.testing.assert_allclose(_ip_standard_deviation(noisy, eta, settings), relative + 0.004)
    floor = settings.ip_noise_floor_mv_v / 1000.0
    np.testing.assert_allclose(
        _ip_standard_deviation(readings, eta, settings), relative + max(0.07 / 0.65 / 1000, floor)
    )


def test_a_gdp32_decay_is_judged_by_its_shape_as_an_iris_decay_is(tmp_path):
    """The dump states neither the unit nor the times of its window values, and the decay test
    needs neither: it reads whether the values fall, rise or go negative."""

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.quality import (
        _ip_standard_deviation,
        assess_readings,
        decay_diagnostics,
        qc_summary,
    )

    path = _dump(
        tmp_path / "Line-1.raw",
        _setup(1884, "TDIP", "10:45:20", 1),
        _reading(
            1885,
            "10:53:16",
            900,
            1100,
            [
                (1, 1, "0.4620", "3.6", "622.0"),
                (2, 2, "0.1210", "3.6", "600.0"),
                (3, 3, "58.800m", "3.6", "590.0"),
            ],
            windows={1: [261, 58, 43], 2: [43, 58, 261], 3: [261, 58, -4]},
        ),
    )
    readings = read_receivers([path], chargeability=MX).readings
    settings = InversionSettings()

    qc = assess_readings(readings, settings, line_id="Line-1")

    assert qc["decay_assessed"].tolist() == [True, True, True]
    # The second channel's values rise and the third's go negative.
    assert qc["decay_warning"].tolist() == [False, True, True]
    assert qc["qc_reason"].tolist() == ["", *["decay_shape_warning_downweighted"] * 2]
    summary = qc_summary(qc)
    assert (summary["decays_assessed"], summary["decay_warnings"]) == (3, 2)
    # A flagged reading takes the uncertainty factor a flagged IRIS reading takes.
    uncertainty = _ip_standard_deviation(qc, qc["m_mv_v"].to_numpy(float) / 1000.0, settings)
    assert uncertainty[1:] == pytest.approx(
        [settings.decay_warning_error_factor * uncertainty[0]] * 2
    )
    shape = decay_diagnostics(readings)
    assert shape["source"].tolist() == ["window_values"] * 3
    assert shape["rises"].tolist() == [False, True, False]
    assert shape["has_negative_window"].tolist() == [False, False, True]


def test_a_joint_frame_judges_each_receivers_decay_by_its_own_windows():
    """A joint 3-D model's frame holds both receivers' readings, each blank in the other's
    window column; an IRIS reading also states its windows' lengths, a GDP-32 reading none."""

    import pandas as pd

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.quality import assess_readings

    falling, rising = [9.0, 6.0, 4.0, 3.0], [3.0, 4.0, 6.0, 9.0]
    frame = pd.DataFrame(
        {
            "line_id": ["IRIS", "IRIS", "IRIS", "GDP", "GDP"],
            "window_m_mv_v": [json.dumps(falling), json.dumps(rising), json.dumps(falling)]
            + [None, None],
            "windows_ms": [json.dumps([80.0] * 4), json.dumps([80.0] * 4), json.dumps([0.0] * 4)]
            + [None, None],
            "window_values": [None, None, None, json.dumps(falling), json.dumps(rising)],
            "x_a": 0.0,
            "x_b": 99999.0,
            "x_m": [50.0, 100.0, 150.0, 50.0, 100.0],
            "x_n": 99999.0,
            "remote_b": True,
            "remote_n": True,
            "r_ohm": 1.0,
            "m_mv_v": 5.0,
        }
    )

    qc = assess_readings(frame, InversionSettings())

    # The third IRIS reading has no window of any length, so there is no decay to judge.
    assert qc["decay_assessed"].tolist() == [True, True, False, True, True]
    assert qc["decay_warning"].tolist() == [False, True, False, False, True]


def test_lines_under_different_chargeability_definitions_are_fitted_apart():
    """Two decay windows are two quantities: each window's lines are a chargeability fit of
    their own, the fit of most lines first, and each line's record names its fit."""

    from mining_pipeline.core.ip.chargeability_groups import chargeability_groups

    iris = "IRIS M chargeability over 240-1840 ms after turn-off"
    facts = (
        {"line_id": "A", "chargeability": MX.label},
        {"line_id": "B", "chargeability": iris},
        {"line_id": "C", "chargeability": iris},
    )
    groups = chargeability_groups(facts, frozenset())
    assert [(group.scope, group.definition, group.lines) for group in groups] == [
        ("IP_3D", iris, ("B", "C")),
        ("IP_3D_2", MX.label, ("A",)),
    ]
    assert [line["chargeability_group"] for line in facts] == [2, 1, 1]
    # One window is one fit, and its records are left as they were.
    alone = ({"line_id": "A", "chargeability": MX.label},)
    assert len(chargeability_groups(alone, frozenset())) == 1
    assert "chargeability_group" not in alone[0]


def test_a_line_of_another_chargeability_definition_joins_as_resistivity_only(
    tmp_path, monkeypatch
):
    """Resistivity is one quantity whatever the receiver: the IRIS line joins the GDP-32 lines'
    resistivity fit once it is declared resistivity only, and the run refuses a declaration it
    cannot honour."""

    import pandas as pd

    frame = pd.DataFrame({"line_id": ["A", "B"]})
    iris = "IRIS M chargeability over 240-1840 ms after turn-off"
    facts = ({"line_id": "A", "chargeability": MX.label}, {"line_id": "B", "chargeability": iris})
    monkeypatch.setattr(
        inversion_3d, "_line_readings", lambda support, terrain, datum: (frame, facts)
    )

    class Assessed(Exception):
        pass

    def assessed(readings, settings):
        raise Assessed

    monkeypatch.setattr(inversion_3d, "assess_readings", assessed)

    def invert(*lines):
        return inversion_3d.invert_lines_3d(
            SimpleNamespace(lines=[1, 2]),
            tmp_path,
            data_prefix="T",
            target_epsg=32647,
            terrain_of=None,
            settings=Settings3D(resistivity_only_lines=lines),
        )

    with pytest.raises(Assessed):
        invert("B")
    assert [item["chargeability_inverted"] for item in facts] == [True, False]
    with pytest.raises(ValueError, match=r"does not invert: \['C'\]"):
        invert("B", "C")
    with pytest.raises(ValueError, match="every line is resistivity only"):
        invert("A", "B")


def test_a_resistivity_only_lines_readings_leave_the_chargeability_fit_only():
    import pandas as pd

    qc = pd.DataFrame(
        {
            "line_id": ["A", "B", "B", "B"],
            "use_dc": [True, True, True, False],
            "use_ip": [True, True, True, False],
            "qc_reason": ["", "", "decay_shape_warning_downweighted", "receiver_overload"],
        }
    )
    facts = (
        {"line_id": "A", "chargeability": MX.label},
        {"line_id": "B", "chargeability": "IRIS M chargeability over 240-1840 ms after turn-off"},
    )
    (note,) = inversion_3d._withhold_chargeability(qc, facts, frozenset({"B"}))
    assert qc.use_dc.tolist() == [True, True, True, False]
    assert qc.use_ip.tolist() == [True, False, False, False]
    assert qc.qc_reason.tolist() == [
        "",
        inversion_3d.RESISTIVITY_ONLY,
        inversion_3d.RESISTIVITY_ONLY,
        "receiver_overload",
    ]
    assert note.startswith("B: inverted for resistivity only; its 2 readings")
    assert note.endswith(f"which keeps to {MX.label}.")
    assert inversion_3d._withhold_chargeability(qc, facts, frozenset()) == []


def _stations(path, rows):
    path.write_bytes("".join(f"{','.join(str(v) for v in row)}\r\n" for row in rows).encode())
    return path


def test_header_less_station_tables_place_the_stations_in_the_declared_crs(tmp_path):
    rows = [
        (-200, 271673, 5010996, 1771),
        (-100, 271732, 5011077, 1773),
        (0, 271786, 5011154, 1776),
    ]
    table = _stations(tmp_path / "Line-1.stn", rows)
    delivery = IpLineDelivery("Line-1", tmp_path, None, table)

    with pytest.raises(ValueError, match="no declared source CRS"):
        read_stations(delivery, epsg=32647)
    stations = read_stations(delivery, epsg=32647, source_crs=32647)

    assert stations["station_m"].tolist() == [-200.0, -100.0, 0.0]
    assert stations[["easting", "northing", "elevation_m"]].iloc[0].tolist() == [
        271673.0,
        5010996.0,
        1771.0,
    ]
    assert stations["crs_evidence"].iloc[0] == "configured declaration"
    east, north, height = chainage_mapper(stations)(np.array([-150.0, 0.0]))
    assert east.tolist() == pytest.approx([(271673 + 271732) / 2, 271786])
    assert north.tolist() == pytest.approx([(5010996 + 5011077) / 2, 5011154])
    assert height.tolist() == pytest.approx([1772.0, 1776.0])
    headed = tmp_path / "headed.csv"
    headed.write_text("Station,X,Y,Z\n0,1,2,3\n100,4,5,6\n", encoding="utf-8")
    located = read_stations(
        IpLineDelivery("H", tmp_path, None, headed), epsg=32647, source_crs=32647
    )
    assert located["easting"].tolist() == [1.0, 4.0]


def _declared(tmp_path):
    folder = tmp_path / "Line-4"
    folder.mkdir()
    _dump(
        folder / "Line-4.raw",
        _setup(1, "SYNC", " 9:43:42", 3),
        _setup(2, "TDIP", "10:09:32", 4),
        _reading(10, "10:12:17", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")]),
    )
    _dump(
        folder / "Line-4-2.raw",
        _setup(2, "TDIP", "10:09:32", 4),
        _reading(11, "10:13:37", 800, 1000, [(1, 1, "0.3070", "2.7", "445.2")]),
    )
    _stations(
        folder / "Line-4.csv",
        [(c, 271000 + c, 5010000 + c, 1700) for c in range(-200, 1300, 100)],
    )
    return {
        "root": str(tmp_path),
        "chargeability": {
            "receiver": "Zonge GDP-32 Mx",
            "window_ms": [450, 1100],
            "unit": "mV/V",
            "basis": "declared for the test",
        },
        "lines": [
            {
                "line_id": "Line-4",
                "receiver_files": ["Line-4/Line-4.raw", "Line-4/Line-4-2.raw"],
                "stations": "Line-4/Line-4.csv",
                "receiver_line": "4",
                "area": "Nogoon Tolgoi",
            }
        ],
    }


def test_a_declared_line_names_its_files_and_is_read_from_its_support(tmp_path):
    spec = _declared(tmp_path)
    (delivery,) = declared_deliveries(spec, tmp_path / "config")

    assert [p.name for p in delivery.receivers] == ["Line-4.raw", "Line-4-2.raw"]
    assert delivery.chargeability == ChargeabilityDefinition(
        receiver="Zonge GDP-32 Mx",
        window_ms=(450.0, 1100.0),
        unit="mV/V",
        basis="declared for the test",
    )
    assert {p.name for p in source_paths(spec, tmp_path)} == {
        "Line-4.raw",
        "Line-4-2.raw",
        "Line-4.csv",
    }
    support = build_ip_line_support(
        (),
        tmp_path / "out",
        data_prefix="T",
        target_epsg=32647,
        station_source_crs=32647,
        deliveries=(delivery,),
    )
    assert support is not None
    record = support.lines.iloc[0].to_dict()
    assert record["instrument"] == "Zonge GDP-32"
    assert record["area"] == "Nogoon Tolgoi"
    assert record["raw_readings"] == 2
    assert any("2 receiver files hold parts of one acquisition" in n for n in support.notes)
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text(encoding="utf-8"))
    assert sorted(s["role"] for s in manifest["sources"]) == [
        "receiver raw file",
        "receiver raw file, merged with the first",
        "station coordinates",
    ]
    line = read_line(record)
    assert line is not None and len(line.readings) == 2
    assert [p.name for p in line.sources] == ["Line-4.raw", "Line-4-2.raw"]


def test_a_declared_iris_line_takes_its_chargeability_from_its_file(tmp_path):
    from mining_pipeline.core.ip.iris_binary import FORMAT_VERSION

    spec = _declared(tmp_path)
    folder = tmp_path / "TD-IP-01"
    folder.mkdir()
    # The receiver format is read from the file's opening bytes.
    (folder / "TD-IP-01.bin").write_bytes(FORMAT_VERSION.to_bytes(4, "little") + bytes(252))
    (folder / "TD-IP-01_point.csv").write_text("Station,X,Y,Z\n0,1,1,1\n", encoding="utf-8")
    iris = {
        "line_id": "TD-IP-01",
        "receiver_files": ["TD-IP-01/TD-IP-01.bin"],
        "stations": "TD-IP-01/TD-IP-01_point.csv",
        "area": "Tsagaan Del",
    }
    gdp32, iris_line = declared_deliveries({**spec, "lines": [*spec["lines"], iris]}, tmp_path)
    assert gdp32.chargeability is not None and gdp32.chargeability.receiver == "Zonge GDP-32 Mx"
    assert iris_line.chargeability is None
    own = {**iris, "chargeability": spec["chargeability"]}
    with pytest.raises(ValueError, match="states its own chargeability windows and unit"):
        declared_deliveries({**spec, "lines": [own]}, tmp_path)


def test_a_declaration_is_refused_when_it_reuses_files_or_names_missing_ones(tmp_path):
    spec = _declared(tmp_path)
    doubled = {**spec, "lines": [*spec["lines"], {**spec["lines"][0], "line_id": "Line-4b"}]}
    with pytest.raises(ValueError, match="belongs to one declared IP line"):
        declared_deliveries(doubled, tmp_path)
    missing = {**spec, "lines": [{**spec["lines"][0], "stations": "Line-4/none.csv"}]}
    with pytest.raises(FileNotFoundError, match="none.csv"):
        declared_deliveries(missing, tmp_path)
    with pytest.raises(ValueError, match="Extra inputs"):
        declared_deliveries({**spec, "phase": "11"}, tmp_path)


@pytest.mark.licence_config
def test_nudengiin_khar_reads_mx_as_newmont_msec_over_its_interval():
    """Mx is 1.87 times the integral of V/Vp over 450-1100 ms, so it is msec, not mV/V."""

    config = Path(__file__).resolve().parents[1] / "config" / "geophysics"
    spec = json.loads((config / "nudengiin_khar_ip.json").read_text(encoding="utf-8"))
    declared = LineSpec.model_validate(spec).chargeability
    assert declared is not None
    definition = declared.definition()

    assert (definition.unit, definition.window_ms) == ("ms", (450.0, 1100.0))
    # An Mx of 3.25 ms over the 0.65 s interval is a mean of 5 mV/V.
    assert definition.in_mv_v(np.array([3.25])).tolist() == pytest.approx([5.0])
