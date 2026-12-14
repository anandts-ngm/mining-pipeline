"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import numpy as np

REMOTE_M = 9.0e4
#: The IRIS binary format version this reader decodes, the file's first four bytes.
FORMAT_VERSION = 0x80000002

#: The chargeability range of an IRIS receiver, in mV/V. The receiver clips each stack's
#: chargeability to this range and stores the stacks' mean as M and their standard deviation as
#: q. ST-L1 at Nergui Undur shows it: reading 25, three stacks, is stored as M = -199.993 and
#: q = 141.417, the mean and standard deviation of -299.99, -299.99 and 0. A reading whose
#: stacks all sit at one limit is stored at that limit with q = 0, and it is not a measurement.
#: ST-L1 reading 14 holds -299.99 (its windows average -3508) and reading 17 holds 999.99
#: (its windows average 10345), both with a clear overload flag. The values are kept as stored;
#: the reader marks them (``at_full_scale``) and QC sets them aside as overloads.
CHARGEABILITY_LIMITS_MV_V = (-299.99, 999.99)


def at_full_scale(m_mv_v) -> np.ndarray:
    """Which stored chargeabilities lie at either limit of the receiver's range
    (``CHARGEABILITY_LIMITS_MV_V``), an overload its flag can miss."""

    lower, upper = CHARGEABILITY_LIMITS_MV_V
    values = np.asarray(m_mv_v, dtype=float)
    # The limits are stored as float32, which reads back as -299.98999 and 999.98999.
    return (values <= lower + 0.005) | (values >= upper - 0.005)


#: How far a reading's stored total M may lie from the duration-weighted mean of its stored
#: windows and still close (``window_closure``), in mV/V. An estimate from the data: of the
#: 26,027 readings of the IRIS files at Buduunkhad, Nudengiin Khar and Nergui Undur
#: (14 December 2026), all but 126 close within 0.005 mV/V, the rounding of float32 values the
#: receiver averages, none differs by between 0.01 and 0.1, and 37 differ by more, 28 of them
#: with a window at or past a limit of the range, where M is the mean of stacks clipped to the
#: range and the windows are not.
WINDOW_CLOSURE_TOLERANCE_MV_V = 0.01
#: The reconstructed mean, the stored total less it, and what that says (``window_closure``).
WINDOW_CLOSURE_FIELDS = ("m_window_mean_mv_v", "m_window_closure_mv_v", "m_window_closure")


def window_closure(m_mv_v, windows_ms, window_m_mv_v):
    """Each reading's stored total chargeability set against the duration-weighted mean of its
    stored windows, as ``WINDOW_CLOSURE_FIELDS``: the mean (``nan`` with no window of any
    length), the total less it, and ``closes`` within ``WINDOW_CLOSURE_TOLERANCE_MV_V``,
    ``window at or past range limit`` where it does not and a window lies at or past a limit
    of the receiver's range (stacks the receiver clipped), ``differs`` otherwise, or
    ``no windows``.

    A diagnostic of the record only: why a total and its windows disagree is not known from
    the file, so the stored total stays the reading's chargeability and nothing is set aside
    or weighted by it."""

    recorded = np.asarray(m_mv_v, dtype=float)
    means = np.full(len(recorded), np.nan)
    beyond = np.zeros(len(recorded), dtype=bool)
    for row, (durations, values) in enumerate(zip(windows_ms, window_m_mv_v, strict=True)):
        durations, values = np.asarray(durations, float), np.asarray(values, float)
        timed = durations > 0
        if timed.any() and np.isfinite(values[timed]).all():
            means[row] = float((durations[timed] * values[timed]).sum() / durations[timed].sum())
            beyond[row] = bool(at_full_scale(values[timed]).any())
    difference = recorded - means
    closes = np.abs(difference) <= WINDOW_CLOSURE_TOLERANCE_MV_V
    disposition = np.select(
        [np.isnan(means), closes, beyond],
        ["no windows", "closes", "window at or past range limit"],
        default="differs",
    )
    return means, difference, disposition


_HEADER = struct.Struct("<I c 1024s")


_RECORD = struct.Struct("<h h f f h h 4f 4f 4f f f f f f f 20f 20f")


_EXTRA1 = struct.Struct("<B B H 12s f f f f")


_EXTRA2 = struct.Struct("<f f f f")


_EXTRA3 = struct.Struct("<2f")


def _read_elrec_bin(path: Path):
    """Readings from an IRIS Syscal / Elrec Pro binary file, as the instrument stored them.

    Returns ``(metadata, frame)``: instrument and time from the header, then one row per
    reading with electrode positions (``x_a`` … ``z_n``), ``vp_mv``, ``iab_ma``,
    ``r_ohm`` (V/I), ``rho_a_instrument_ohm_m``, ``m_mv_v`` (total chargeability), ``q`` (the
    instrument's deviation), self-potential, delay and the decay windows as JSON. The layout
    follows the format documented by the reda project (IRIS binary version 2).
    """

    import pandas as pd

    raw = Path(path).read_bytes()
    if len(raw) < _HEADER.size:
        raise ValueError(f"{path} is too short to be a receiver file")
    version, syscal_type, comment = _HEADER.unpack_from(raw, 0)
    text = comment.split(b"\x00")[0].decode("latin-1", "replace").strip()
    parts = [p.strip() for p in comment.decode("latin-1", "replace").split("\x00") if p.strip()]
    metadata = {
        "instrument": parts[0] if parts else text,
        "acquired": parts[1].removeprefix("at ").strip() if len(parts) > 1 else "",
        "format_version": int(version),
        "device_type": int.from_bytes(syscal_type, "big"),
    }
    if version != FORMAT_VERSION:
        raise ValueError(f"{path.name}: unsupported IRIS binary version {version:#x}")
    offset = _HEADER.size
    rows = []
    while offset < len(raw):
        if offset + _RECORD.size > len(raw):
            raise ValueError(f"{path.name}: truncated receiver record at byte {offset}")
        values = _RECORD.unpack_from(raw, offset)
        offset += _RECORD.size
        array_type, more, mtime, mdelay, type_xyz, _skip = values[:6]
        if more not in (0, 1, 2, 3):
            raise ValueError(f"{path.name}: unsupported receiver extension {more}")
        extra_size = (
            (_EXTRA1.size if more else 0)
            + (_EXTRA2.size if more >= 2 else 0)
            + (_EXTRA3.size if more == 3 else 0)
        )
        if offset + extra_size > len(raw):
            raise ValueError(f"{path.name}: truncated receiver extension at byte {offset}")
        if type_xyz != 1:
            raise ValueError(f"{path.name}: unsupported electrode coordinate type {type_xyz}")
        xs, ys, zs = values[6:10], values[10:14], values[14:18]
        sp, vp, iab, rho, m, q = values[18:24]
        tm = values[24:44]
        mx = values[44:64]
        row: dict[str, Any] = {
            "array_type": int(array_type),
            "mtime_ms": float(mtime),
            "mdelay_ms": float(mdelay),
            "x_a": xs[0],
            "x_b": xs[1],
            "x_m": xs[2],
            "x_n": xs[3],
            "y_a": ys[0],
            "y_b": ys[1],
            "y_m": ys[2],
            "y_n": ys[3],
            "z_a": zs[0],
            "z_b": zs[1],
            "z_m": zs[2],
            "z_n": zs[3],
            "sp_mv": float(sp),
            "vp_mv": float(vp),
            "iab_ma": float(iab),
            "rho_a_instrument_ohm_m": float(rho),
            "m_mv_v": float(m),
            "q": float(q),
            "windows_ms": json.dumps([float(v) for v in tm]),
            "window_m_mv_v": json.dumps([float(v) for v in mx]),
        }
        if more > 0:
            channel, flags, number, _name, lat, lon, stacks, rs_check = _EXTRA1.unpack_from(
                raw, offset
            )
            offset += _EXTRA1.size
            row.update(
                {
                    "measurement_num": int(number),
                    "channel": int(channel & 0x0F),
                    "overload": bool(flags & 0x08),
                    "stacks": float(stacks),
                    "rs_check": float(rs_check),
                    "latitude": float(lat),
                    "longitude": float(lon),
                }
            )
        if more >= 2:
            vab, bat_tx, bat_rx, temperature = _EXTRA2.unpack_from(raw, offset)
            offset += _EXTRA2.size
            row.update(
                {
                    "vab_v": float(vab),
                    "battery_tx_v": float(bat_tx),
                    "battery_rx_v": float(bat_rx),
                    "temperature_c": float(temperature),
                }
            )
        if more == 3:
            offset += _EXTRA3.size
        rows.append(row)
    frame = pd.DataFrame(rows)
    if frame.empty:
        raise ValueError(f"{path.name} holds no readings")
    frame["remote_b"] = frame["x_b"].abs() >= REMOTE_M
    frame["remote_n"] = frame["x_n"].abs() >= REMOTE_M
    frame["r_ohm"] = frame["vp_mv"] / frame["iab_ma"]  # mV / mA = ohm
    frame["q_unit"] = "mV/V" if "elrec" in metadata["instrument"].casefold() else "unknown"
    metadata["q_unit"] = str(frame["q_unit"].iloc[0])
    metadata["chargeability_unit"] = "mV/V"
    frame.insert(0, "reading", np.arange(1, len(frame) + 1))
    return metadata, frame
