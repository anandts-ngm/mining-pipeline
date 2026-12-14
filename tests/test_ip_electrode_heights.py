"""IP-02: a line's station heights are compared with the heights its fit stood its electrodes at
once per physical electrode, whatever its roles and however often the readings use it."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.electrode_heights import electrode_heights

REMOTE = 1.0e6
STATIONS = np.arange(0.0, 1201.0, 100.0)


def _readings() -> pd.DataFrame:
    """Pole-dipole readings: A at 0 m in 40 of them, every other station a potential electrode,
    and the 1,200 m station only ever an N electrode, in one reading; B is remote."""

    rows = [
        {"x_a": 0.0, "x_b": REMOTE, "x_m": m, "x_n": m + 100.0, "remote_b": True, "remote_n": False}
        for _ in range(4)
        for m in np.arange(100.0, 1001.0, 100.0)
    ]
    rows.append(
        {"x_a": 600.0, "x_b": REMOTE, "x_m": 1100.0, "x_n": 1200.0, "remote_b": True,
         "remote_n": False}
    )  # fmt: skip
    return pd.DataFrame(rows)


def _station(x):
    return np.interp(x, STATIONS, 1750.0 + 0.1 * STATIONS)


def _terrain(x):
    """The DEM agrees with the station table within 0.5 m except at the 1,200 m station, which it
    puts 149.3 m higher."""

    x = np.asarray(x, dtype=float)
    return _station(x) + np.where(x == 1200.0, 149.3, 0.5 * np.sin(x))


def _summary(readings, station=_station, terrain=_terrain):
    return electrode_heights(
        readings, station, terrain, station_datum="unknown", used_datum="EGM2008"
    )


def test_the_worst_station_counts_though_only_one_potential_electrode_stood_there():
    found = _summary(_readings())
    assert found["state"] == "compared"
    assert found["electrodes"] == len(STATIONS) and found["with_station_height"] == len(STATIONS)
    assert found["max_abs_difference_m"] == pytest.approx(149.3)
    assert found["largest"]["station_m"] == 1200.0 and found["largest"]["roles"] == "N"
    assert found["largest"]["station_table_m"] == pytest.approx(1870.0)
    assert found["largest"]["used_m"] == pytest.approx(2019.3)
    # Both heights keep their own datum.
    assert (found["station_vertical_datum"], found["used_vertical_datum"]) == ("unknown", "EGM2008")
    # The A electrode at 0 m stood in 40 readings and counts once, with its one role.
    first = found["by_electrode"][0]
    assert first["station_m"] == 0.0 and first["roles"] == "A"
    # The remote B is no station of the line.
    assert REMOTE not in {item["station_m"] for item in found["by_electrode"]}


def test_order_and_repetition_of_the_readings_change_nothing():
    readings = _readings()
    found = _summary(readings)
    shuffled = readings.sample(frac=1.0, random_state=3).reset_index(drop=True)
    repeated = pd.concat([shuffled, readings.iloc[-1:], readings.iloc[:5]], ignore_index=True)
    assert _summary(shuffled) == found
    assert _summary(repeated) == found


def test_a_line_without_station_heights_is_not_read_as_one_that_agrees():
    readings = _readings()

    def missing(x):
        return np.full(np.shape(x), np.nan)

    none = _summary(readings, station=missing)
    assert none["state"] == "no station heights" and none["with_station_height"] == 0
    assert none["median_difference_m"] is None and none["max_abs_difference_m"] is None
    assert none["largest"] is None

    def some(x):
        x = np.asarray(x, dtype=float)
        return np.where(x >= 1100.0, np.nan, _station(x))

    partly = _summary(readings, station=some)
    assert partly["state"] == "partly compared"
    assert partly["with_station_height"] == len(STATIONS) - 2
    # The station the DEM disagrees with most has no height in the table, so it is not compared.
    assert partly["max_abs_difference_m"] < 1.0


def test_a_joint_models_line_record_compares_every_electrode_with_its_station(tmp_path):
    """The joint 3-D model's line record: the station table puts every station at 850 m and the
    DEM 20 m lower, except under the 250 m station, where only an M electrode ever stood, 130 m
    higher."""

    from mining_pipeline.core.ip import inversion_3d
    from tests.test_ip_station_geometry import _support

    def terrain(e, n):
        e = np.asarray(e, dtype=float)
        return np.where(np.isclose(e, 500_250.0), 980.0, 830.0)

    _frame, (facts,) = inversion_3d._line_readings(_support(tmp_path, conflict=False), terrain)
    heights = facts["electrode_heights"]
    assert heights["largest"]["station_m"] == 250.0 and heights["largest"]["roles"] == "M"
    assert facts["station_vs_dem_elevation_max_abs_m"] == pytest.approx(130.0)
    assert facts["station_vs_dem_elevation_median_m"] == pytest.approx(-20.0)
    # Eight distinct electrodes along the line; the remote B and N are none of them.
    assert heights["electrodes"] == 8 and heights["state"] == "compared"
