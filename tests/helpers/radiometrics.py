"""Synthetic Medusa mDOS recordings and onboard-analysis tables for the radiometrics tests."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.radiometrics.fsa_operator import ONBOARD_OUTPUTS

CHANNELS = 16
#: Stabilised values per analysis record: two metadata values, then 10 keV count bins to 3 MeV.
STABILISED = 300
ENCRYPTED_CALIBRATION = "NOT-A-REAL-CALIBRATION"
START_MS = 1_789_000_000_000
#: Metres per degree of latitude near 46 deg N on the WGS 84 ellipsoid.
METRES_PER_DEGREE_LATITUDE = 111_151.0


def _line(record: dict) -> str:
    return json.dumps([record], separators=(",", ":"))


def headers(*, k40_unit: str = "Bq/kg") -> list[dict]:
    """The header records an mDOS recording opens with, for a small synthetic instrument."""

    return [
        {
            "mcf_name": "ms-test_3x6csi_01-01-26_kuthcs.a1",
            "encrypted_mcf_string": ENCRYPTED_CALIBRATION,
        },
        {"MedusaID": "MS-700.TEST", "mDOSVersion": "V4.0 build 9"},
        {
            "classID": "GPS",
            "eID": "GPS_0001",
            "sensorConfig": "{}",
            "sensorMeasures": [
                {"measureLabel": "Lat", "measureUnit": "degree"},
                {"measureLabel": "Lon", "measureUnit": "degree"},
                {"measureLabel": "HeightMSL", "measureUnit": "meter"},
            ],
        },
        {
            "classID": "Lidar",
            "eID": "LIDAR_external",
            "sensorConfig": {"Serial": "SF20", "Interval": 1000},
            "sensorMeasures": [
                {
                    "measureLabel": "lheight",
                    "measureUnit": "m",
                    "measureLow": -1,
                    "measureHigh": 100,
                }
            ],
        },
        {
            "classID": "Spectrometer",
            "eID": "SPECTRO_0001",
            "sensorConfig": {"Serial": 1, "Channels": CHANNELS, "Gain": "20.5", "Firmware": "1"},
            "sensorMeasures": [
                {"measureLabel": "Spectrum", "measureUnit": "cnts", "array_size": CHANNELS},
                {"measureLabel": "Livetime", "measureUnit": "s"},
                {"measureLabel": "Realtime", "measureUnit": "s"},
            ],
        },
        {
            "classID": "Gamman",
            "eID": "STABSPECTRO_0001",
            "sensorConfig": {"GammanConfig": {"Fitmode": 1, "analysisMCFfile": "default"}},
            "sensorMeasures": [
                {"measureLabel": "K40", "measureUnit": k40_unit},
                {"measureLabel": "StabSpectrum", "measureUnit": "cnts", "array_size": STABILISED},
                {"measureLabel": "Livetime", "measureUnit": "s"},
                {"measureLabel": "Dose", "measureUnit": "muGy/h"},
            ],
        },
    ]


def write_recording(
    path: Path,
    *,
    seconds: int = 9,
    clock_offset_ms: int = 1300,
    seed: int = 0,
    nul_pad: bool = True,
    truncate_last: bool = False,
    extra_lines: tuple[str, ...] = (),
    k40_unit: str = "Bq/kg",
    unfixed_seconds: int = 1,
    laser: tuple[float, ...] | None = None,
    north_m_s: float = 0.0,
) -> Path:
    """Write a recording: one spectrum, fix, laser range and PTH per second, an analysis per 3 s.

    Each analysis record is stamped with the time of the first of the three spectra it sums,
    as the instrument does, and its total equals their totals. The fixes hover in one place
    unless ``north_m_s`` moves them north.
    """

    rng = np.random.default_rng(seed)
    lines = [_line(item) for item in headers(k40_unit=k40_unit)]
    totals: list[int] = []
    for second in range(seconds):
        stamp = START_MS + 1000 * second
        spectrum = rng.poisson(5, CHANNELS).astype(int).tolist()
        totals.append(sum(spectrum))
        lines.append(
            _line(
                {
                    "eID": "SPECTRO_0001",
                    "vT": stamp,
                    "v": {
                        "Spectrum": spectrum,
                        "Livetime": 0.997,
                        "Realtime": 1.0,
                        "Total": sum(spectrum),
                        "Countrate": sum(spectrum),
                        "Cosmics": spectrum[-1],
                    },
                }
            )
        )
        fixed = second >= unfixed_seconds
        lines.append(
            _line(
                {
                    "eID": "GPS_0001",
                    "vT": stamp,
                    "v": {
                        "Date": stamp + clock_offset_ms,
                        "Lat": 46.15 + north_m_s * second / METRES_PER_DEGREE_LATITUDE
                        if fixed
                        else 0,
                        "Lon": 92.5 if fixed else 0,
                        "Height": 2000.0,
                        "HeightMSL": 2050.0,
                        "hAcc": 2.5,
                        "vAcc": 3.0,
                        "gpsFix": 3 if fixed else 0,
                        "rtkFix": 0,
                        "noSat": 20,
                        "pDOP": 1.2,
                        "gSpeed": 40,
                        "sAcc": 1,
                    },
                }
            )
        )
        lines.append(
            _line(
                {
                    "eID": "LIDAR_external",
                    "vT": stamp,
                    "v": {"lheight": laser[second] if laser else 25.0, "ltemp": 20.0},
                }
            )
        )
        lines.append(
            _line(
                {"eID": "PTH_0001", "vT": stamp, "v": {"Press": 815.0, "Temp": 25.0, "Hum": 30.0}}
            )
        )
        if second % 3 == 2:
            total = sum(totals[-3:])
            stabilised = [2.991, 0.585, *rng.poisson(10, STABILISED - 2).astype(float).tolist()]
            lines.append(
                _line(
                    {
                        "eID": "STABSPECTRO_0001",
                        "vT": stamp - 2000,
                        "v": {
                            "K40": 500.0,
                            "sK40": 70.0,
                            "U238": 40.0,
                            "sU238": 12.0,
                            "Th232": 45.0,
                            "sTh232": 9.0,
                            "Cs137": 10.0,
                            "sCs137": 8.0,
                            "Q": 0.51,
                            "A1": 0.69,
                            "Dose": 0.05,
                            "Total": total,
                            "Countrate": total // 3,
                            "Cosmics": 0,
                            "Realtime": 3.0,
                            "Livetime": 2.991,
                            "StabSpectrum": stabilised,
                        },
                    }
                )
            )
    lines.append(
        _line({"eID": "MARKER", "vT": START_MS, "v": {"type": "startStop", "value": "start"}})
    )
    lines.extend(extra_lines)
    data = ("\n".join(lines) + "\n").encode("utf8")
    if truncate_last:
        data += b'[{"eID":"SPECTRO_0001","vT":1,"v":{"Spectrum":[1,2'
    if nul_pad:
        data += b"\x00" * (4096 - len(data) % 4096)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def operator_tables(
    *, recordings: int = 4, records: int = 200, bins: int = 20, seed: int = 1
) -> tuple[list[tuple[str, pd.DataFrame]], np.ndarray, np.ndarray]:
    """Onboard-analysis tables produced by a known linear operator, with Poisson sigmas."""

    rng = np.random.default_rng(seed)
    weights = rng.normal(0.0, 1.0, (len(ONBOARD_OUTPUTS), bins))
    intercept = rng.normal(0.0, 1.0, len(ONBOARD_OUTPUTS))
    tables = []
    for index in range(recordings):
        counts = rng.poisson(rng.uniform(5, 50, (records, bins))).astype(float)
        livetime = np.full(records, 2.99)
        rates = counts / livetime[:, None]
        outputs = rates @ weights.T + intercept
        sigma = np.sqrt((counts[:, None, :] * weights[None] ** 2).sum(axis=2)) / livetime[:, None]
        frame = pd.DataFrame(
            {
                "analysis_valid": True,
                "livetime_s": livetime,
                "stabilised_spectrum": [[2.99, 0.585, *row] for row in counts.tolist()],
            }
        )
        for column, (output, sigma_column) in enumerate(ONBOARD_OUTPUTS.items()):
            frame[output] = outputs[:, column]
            frame[sigma_column] = sigma[:, column]
        tables.append((f"recording-{index}", frame))
    return tables, weights, intercept
