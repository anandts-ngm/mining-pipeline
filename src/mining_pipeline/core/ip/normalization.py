"""Receiver observations before electrode positioning, QC or inversion."""

from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns

_UNITS = {
    "electrodes": "m",
    "vp_mv": "mV",
    "sp_mv": "mV",
    "iab_ma": "mA",
    "rho_a_instrument_ohm_m": "ohm m",
    "r_ohm": "ohm",
    "m_mv_v": "mV/V",
    "windows_ms": "ms",
    "window_m_mv_v": "mV/V",
}


def _validate(data: NormalizedData) -> None:
    if (
        data.metadata.get("units") != _UNITS
        or data.metadata.get("coordinate_reference") != "instrument_local"
    ):
        raise ValueError("IP normalization requires declared instrument coordinates and units")
    readings = data.tables["readings"]
    require_columns(
        readings,
        {
            "reading",
            "vp_mv",
            "iab_ma",
            "r_ohm",
            "m_mv_v",
            "q",
            "q_unit",
            "windows_ms",
            "window_m_mv_v",
            "normalization_valid",
        }
        | {f"{axis}_{electrode}" for axis in "xyz" for electrode in "abmn"},
        "IP readings",
    )
    if readings.reading.isna().any() or readings.reading.duplicated().any():
        raise ValueError("IP reading identity must be unique within a receiver export")
    for name in ("windows_ms", "window_m_mv_v"):
        if not all(
            isinstance(values, (list, np.ndarray)) and len(values) == 20
            for values in readings[name]
        ):
            raise ValueError("IRIS receiver records must retain all twenty decay windows")
    expected = _valid(readings)
    if not readings.normalization_valid.eq(expected).all():
        raise ValueError("IP normalization validity disagrees with recorded values")


def _valid(frame):
    columns = ["vp_mv", "iab_ma", "m_mv_v"] + [f"{a}_{e}" for a in "xyz" for e in "abmn"]
    return np.isfinite(frame[columns].to_numpy(dtype=float)).all(axis=1) & frame.iab_ma.ne(0)


def normalize_ip(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    from . import iris_binary as readers

    def read():
        import json

        metadata, frame = readers._read_elrec_bin(source)
        for name in ("windows_ms", "window_m_mv_v"):
            frame[name] = frame[name].map(json.loads)
        frame["normalization_valid"] = _valid(frame)
        return {"readings": frame}, {
            "instrument": metadata,
            "units": _UNITS,
            "coordinate_reference": "instrument_local",
            "vertical_reference": "unspecified",
            "validity_scope": "finite electrode/measurement values and nonzero current; inversion QC is separate",
        }

    return normalize(
        source,
        family="ip_observations",
        reader=read,
        validator=_validate,
        code_paths=[Path(__file__), Path(readers.__file__)],
        cache_root=cache_root,
    )
