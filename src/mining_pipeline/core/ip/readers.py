"""Receiver data readers, preserving measurements and acquisition metadata."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import numpy as np

REMOTE_M = 9.0e4
_HEADER = struct.Struct("<I c 1024s")
_RECORD = struct.Struct("<h h f f h h 4f 4f 4f f f f f f f 20f 20f")
_EXTRA1 = struct.Struct("<B B H 12s f f f f")
_EXTRA2 = struct.Struct("<f f f f")
_EXTRA3 = struct.Struct("<2f")


def read_elrec_bin(path: Path):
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
    if version != 0x80000002:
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
            "windows_ms": json.dumps([round(float(v), 3) for v in tm]),
            "window_m_mv_v": json.dumps([round(float(v), 4) for v in mx]),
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


def receiver_file(line):
    """Resolve the acquisition recorded during discovery, retaining legacy support tables."""
    source = line.get("source_file")
    folder = Path(str(line.get("source_folder") or ""))
    if isinstance(source, str) and source:
        path = Path(source)
        path = path if path.is_absolute() else folder / path
        if not path.is_file():
            raise FileNotFoundError(path)
        return path
    line_id = str(line["line_id"]).casefold()
    candidates = (
        [p for p in folder.iterdir() if p.suffix.casefold() == ".bin"] if folder.is_dir() else []
    )
    exact = [p for p in candidates if p.stem.casefold() == line_id]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        raise ValueError(f"{line['line_id']}: ambiguous receiver files in {folder}")
    return None
