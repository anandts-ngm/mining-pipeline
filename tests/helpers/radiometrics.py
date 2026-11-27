"""Synthetic Medusa mDOS recordings and onboard-analysis tables for the radiometrics tests."""

from __future__ import annotations

import json
import math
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


#: Synthetic survey values per record before counting noise, and their relative counting sigma.
SURVEY_VALUES = {
    "k_pct": 1.5,
    "eth_ppm": 10.0,
    "tc_cps_at_reference": 160.0,
    "eu_ppm": 3.0,
}
SURVEY_RELATIVE_COUNTING = {
    "k_pct": 0.10,
    "eth_ppm": 0.12,
    "tc_cps_at_reference": 0.04,
    "eu_ppm": 0.3,
}


def survey_leg(x0, y0, x1, y1, step_m=12.0) -> pd.DataFrame:
    count = int(round(math.hypot(x1 - x0, y1 - y0) / step_m)) + 1
    return pd.DataFrame(
        {
            "x": np.linspace(x0, x1, count),
            "y": np.linspace(y0, y1, count),
            "heading_deg": math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360,
            "qc_speed": True,
        }
    )


def survey_turn(x, y) -> pd.DataFrame:
    """Three slow records between legs, which no line may take."""

    return pd.DataFrame({"x": [x] * 3, "y": [y] * 3, "heading_deg": np.nan, "qc_speed": False})


def survey_flight(
    name: str, legs, *, start_ms: float, level: float = 0.0, rng=None
) -> pd.DataFrame:
    parts = []
    for leg in legs:
        parts.append(survey_leg(*leg))
        parts.append(survey_turn(leg[2], leg[3]))
    frame = pd.concat(parts, ignore_index=True)
    frame["recording"] = name
    frame["export"] = name[:8]
    frame["centre_time_ms"] = start_ms + 3000.0 * np.arange(len(frame))
    # Readings of three one-second spectra, 12 m apart on the legs: 4 m/s.
    frame["spectra_in_window"] = 3
    frame["horizontal_speed_m_s"] = np.where(frame.qc_speed, 4.0, 0.0)
    frame["along_track_m"] = np.concatenate(
        [[0.0], np.cumsum(np.hypot(np.diff(frame.x), np.diff(frame.y)))]
    )
    frame["qc_position"] = True
    frame["clearance_m"] = 30.0
    frame["accepted"] = frame.qc_speed
    frame["footprint_clearance_m"] = 30.0
    frame["equivalent_clearance_m"] = 30.0
    frame["air_density_kg_m3"] = 0.95
    # A smooth ground field, scaled by the flight's level, with counting noise.
    field = 1 + 0.1 * np.sin(frame.x / 150.0) * np.cos(frame.y / 170.0)
    for column, value in SURVEY_VALUES.items():
        relative = SURVEY_RELATIVE_COUNTING[column]
        noise = 1 + relative * rng.standard_normal(len(frame)) if rng is not None else 1.0
        scale = math.exp(level) if column != "eu_ppm" else 1.0
        frame[column] = value * field * scale * noise
        frame[f"{column}_sigma_counting"] = value * field * scale * relative
        frame[f"{column}_sigma_height"] = 0.0
        frame[f"{column}_sigma_counting_floor"] = 0.0
        frame[f"{column}_sigma"] = frame[f"{column}_sigma_counting"]
    return frame


def synthetic_survey(levels: dict[str, float], *, seed: int | None = 0) -> pd.DataFrame:
    """North-south lines 40 m apart flown two to a flight, east-west ties 100 m apart flown two
    to a flight, and a second, north-east block over the same ground with its own north-west
    tie. Without a seed the records carry no counting noise."""

    rng = np.random.default_rng(seed) if seed is not None else None
    flights = []
    start = 1_790_000_000_000.0
    for index in range(10):
        legs = [
            (80.0 * index, 0.0, 80.0 * index, 600.0),
            (80.0 * index + 40, 600.0, 80.0 * index + 40, 0.0),
        ]
        name = f"P{index:02d}"
        flights.append(
            survey_flight(name, legs, start_ms=start, level=levels.get(name, 0.0), rng=rng)
        )
        start += 3_600_000
    for index, y in enumerate((50.0, 250.0, 450.0)):
        name = f"T{index:02d}"
        legs = [(-20.0, y, 790.0, y), (790.0, y + 100, -20.0, y + 100)]
        flights.append(
            survey_flight(name, legs, start_ms=start, level=levels.get(name, 0.0), rng=rng)
        )
        start += 3_600_000
    north_east = [(200.0 + 40 * i, 0.0 - 40 * i, 600.0 + 40 * i, 400.0 - 40 * i) for i in range(4)]
    flights.append(survey_flight("N00", north_east, start_ms=start, rng=rng))
    start += 3_600_000
    flights.append(survey_flight("N01", [(220.0, 380.0, 520.0, 80.0)], start_ms=start, rng=rng))
    records = pd.concat(flights, ignore_index=True)
    return records
