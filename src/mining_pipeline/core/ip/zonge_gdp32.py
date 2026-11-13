"""Zonge GDP-32 time-domain IP text dumps (``.raw``), decoded as the receiver wrote them.

A dump is a sequence of records separated by blank lines. Each record opens with the
receiver's record number and a header line::

    TDIP0870 2025-08-18 10:53:16 12.7v D-D  22.6%  32.8 DegC

naming the mode (``TDIP`` readings, ``SYNC`` transmitter synchronisation), the date and time,
the battery, the array, the humidity and the temperature. A setup record follows the header
with the operator, transmitter and a-spacing (``OPER ... TX ID <id> A-SP <a> M``), the job, line
and spread (``JOB <job> LINE <n> <direction> SPREAD <s>``), the amplifier of each channel and the
receiver's serial numbers. Every later record is governed by the setup in force, and the line
of a reading is the ``LINE`` of that setup. The first setup in a file is written at power-on and
often still names the line measured the day before; that is why the line is never taken from
the first header.

A reading record holds ``Tx <station> Rx <station> N ...``, ``<f> Hz <cycles> Cyc Tx Curr <A>``
and one row per receiver channel::

    <ch> ON <n> <Vp> <Mx> <rho> <gain> <SEM> <SP> <contact resistance>

Zonge's own description of the row (TDAVGW v1.15 documentation, "GDP-32 TDIP data block
structure") names the columns: the primary voltage in volts (``m``, ``u`` and ``K`` scale it),
the receiver's Newmont chargeability in ms, the apparent resistivity the receiver computed from
its ``A-SP`` setting, the channel's gain and attenuator setting (``000O``), the standard error of
the mean of the chargeability over the stacked cycles in ms, the self-potential in mV and the
contact resistance in ohms. A ``Windows`` block follows: a row of channel labels and then one row
per decay window, one value per channel. The file itself states no units, window times or
chargeability definition; :mod:`gdp32_normalization` takes the definition from the line's
declaration and converts Mx and its standard error with it.

The ``Windows`` block is aligned in columns under its channel labels, and a value belongs to the
channel whose label it sits under. A column can hold values with no channel row above it (some
records of Nudengiin Khar's ``Line-4.raw`` lost their channel 8 row); such a column is counted and
left out, because without its row it has no voltage, chargeability or separation.

Station numbers are chainage in metres, and every dipole is named by its lower-chainage
electrode: the transmitter dipole ``Tx t`` spans ``t`` to ``t + a``. Channel ``n`` lies ``n``
dipoles beyond the transmitter, on the side of it that ``Rx`` names, and ``Rx`` is normally the
lower-chainage electrode of the nearest channel, so a record gives the dipole length as
``|Rx - Tx| / (n + 1)`` for that channel. A file's dipole length is the one most of its records
give, never ``A-SP``: at Nudengiin Khar the receiver kept ``A-SP 100`` on lines whose electrodes
are 50 m apart. Each channel is placed from ``Tx``, its own ``n`` and that length, the values the
receiver's own apparent resistivity uses. A record whose ``Rx`` disagrees is kept and counted:
in ``Line-11.raw`` the transmitter moved from 450 to 500 while every receiver channel kept its
contact resistance and its separation went from 1 to 2, so the receivers stayed where they were
and only the typed ``Rx`` moved with the transmitter.

The electrodes are labelled so that a reading's geometric factor is positive: ``A`` is the
transmitter electrode nearer the receivers and ``M`` the receiver electrode nearer the
transmitter. The sign of a stored Vp follows how the transmitter was connected at each setup
(on Nudengiin Khar Line-1 it changes from one setup to the next), so ``r_ohm`` takes each
record's majority sign as positive, or the sign of its largest Vp on a tie. A channel whose Vp
disagrees with its record's majority keeps that disagreement as a negative resistance; QC sets
it aside where other readings of its quadripole show the connection was reversed
(``quality.judge_repeats``).

The ``Windows`` values are kept as written (``window_values``). The decay-shape QC reads only
their order and signs, which need neither their unit nor the window times
(``quality.DECAY_WINDOW_COLUMNS``).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

#: The arrays whose station convention is established from delivered files.
ARRAYS = ("D-D",)

_SIGNATURE = re.compile(rb"\A\s*\d+\s*\r?\n\s*(?:TDIP|SYNC)\d{4} \d{4}-\d{2}-\d{2} ")
_HEADER = re.compile(
    r"^(?P<mode>[A-Z]{4})(?P<firmware>\d{4}) (?P<date>\d{4}-\d{2}-\d{2}) +"
    r"(?P<time>\d{1,2}:\d{2}:\d{2}) +(?P<battery_v>-?[\d.]+)v +(?P<array>\S+) +"
    r"(?P<humidity_pct>-?[\d.]+)% +(?P<temperature_c>-?[\d.]+) DegC\s*$"
)
_OPERATOR = re.compile(
    r"^OPER\s+(?P<operator>.*?)\s+TX ID\s+(?P<tx_id>\S+)\s+A-SP\s+(?P<a_spacing>-?[\d.]+)\s+M\s*$"
)
_JOB = re.compile(
    r"^JOB\s+(?P<job>.*?)\s+LINE\s+(?P<line>\S+)\s+(?P<direction>\S+)\s+SPREAD\s+"
    r"(?P<spread>\S+)(?P<options>.*)$"
)
_AMPLIFIER = re.compile(r"^\d+\s+\S+\s+Notch\b.*\bS/N\b")
_FRONT_PANEL = re.compile(r"^Front Panel S/N\s+(?P<front>\S+?),\s*Cal S/N\s+(?P<cal>\S+?),")
_TX_RX = re.compile(r"^Tx\s+(?P<tx>-?[\d.]+)\s+Rx\s+(?P<rx>-?[\d.]+)\s+N\s+(?P<options>.*)$")
_CYCLE = re.compile(
    r"^\s*(?P<frequency>[\d.]+)\s+Hz\s+(?P<cycles>\d+)\s+Cyc\s+Tx Curr\s+(?P<current>-?[\d.]+)\s*$"
)
_SCALE = {"u": 1e-6, "m": 1e-3, "K": 1e3, "k": 1e3, "M": 1e6}
_NUMBER = re.compile(r"^(?P<value>[-+]?(?:\d+\.?\d*|\.\d+))(?P<scale>[umKkM]?)$")


def is_gdp32_text(head: bytes) -> bool:
    """Whether the opening bytes of a file are a GDP-32 dump: a record number, then a header."""

    return bool(_SIGNATURE.match(head))


def scaled(token: str) -> float:
    """A receiver number with its SI suffix applied (``-58.800m`` is -0.0588)."""

    match = _NUMBER.match(token)
    if match is None:
        raise ValueError(f"not a receiver number: {token!r}")
    return float(match["value"]) * _SCALE.get(match["scale"], 1.0)


def _records(text: str):
    """``(first line number, lines)`` of each blank-line-separated record, numbered from 1."""

    block: list[str] = []
    start = 0
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            if not block:
                start = number
            block.append(line.rstrip())
        elif block:
            yield start, block
            block = []
    if block:
        yield start, block


def read_gdp32_tdip(path: Path) -> tuple[dict[str, Any], Any]:
    """Every TDIP channel reading of a GDP-32 dump, placed along its line.

    Returns ``(metadata, frame)``: the receiver's identity, setups, record counts and what was
    left out, then one row per channel reading (see the module docstring). SYNC records are
    counted, not returned: they synchronise the receiver with the transmitter and carry no
    chargeability.
    """

    import pandas as pd

    path = Path(path)
    raw = path.read_bytes()
    if not is_gdp32_text(raw[:256]):
        raise ValueError(f"{path.name} is not a Zonge GDP-32 text dump")
    setups: list[dict[str, Any]] = []
    setup: dict[str, Any] | None = None
    records: list[dict[str, Any]] = []
    sync_records = 0
    serials: set[tuple[str, str]] = set()
    for start, lines in _records(raw.decode("ascii")):
        where = f"{path.name} line {start}"
        if len(lines) < 2 or not lines[0].strip().isdigit():
            raise ValueError(f"{where}: a record opens with its number and a header")
        header = _HEADER.match(lines[1].strip())
        if header is None:
            raise ValueError(f"{where}: unrecognised record header {lines[1].strip()!r}")
        body = lines[2:]
        if body and body[0].startswith("OPER"):
            setup = _setup(header, body, start, where)
            serials.update(setup.pop("serials"))
            setups.append(setup)
        elif header["mode"] == "SYNC":
            sync_records += 1
        elif header["mode"] != "TDIP":
            raise ValueError(f"{where}: unsupported record mode {header['mode']}")
        elif setup is None or setup["mode"] != "TDIP":
            raise ValueError(f"{where}: a TDIP reading must follow a TDIP setup header")
        else:
            records.append(_record(int(lines[0]), header, body, setup, start, where))
    if not records:
        raise ValueError(f"{path.name} holds no TDIP readings")
    length = dipole_length(records)
    frame = pd.DataFrame([row for record in records for row in _place(record, length)])
    frame.insert(0, "reading", np.arange(1, len(frame) + 1))
    lines_read = sorted(set(frame["line_label"]))
    orphans = [
        {"record": r["record"], "channels": r["orphan_channels"]}
        for r in records
        if r["orphan_channels"]
    ]
    metadata = {
        "instrument": "Zonge GDP-32",
        "format": "Zonge GDP-32 TDIP text dump",
        "firmware_tags": sorted({str(s["firmware"]) for s in setups}),
        "receiver_serials": [f"front panel {f}, calibration {c}" for f, c in sorted(serials)],
        "operators": sorted({str(s["operator"]) for s in setups if s["mode"] == "TDIP"}),
        "acquired": str(frame["acquired"].iloc[0]),
        "acquired_last": str(frame["acquired"].iloc[-1]),
        "distinct_times": int(frame.drop_duplicates("record")["acquired"].nunique()),
        "records": len(records),
        "sync_records": sync_records,
        "lines": lines_read,
        "dipole_length_m": length,
        "receiver_a_spacing_m": sorted({float(s["a_spacing_m"]) for s in setups}),
        "rx_inconsistent_records": [r["record"] for r in records if not _rx_agrees(r, length)],
        "window_columns_without_channel_row": orphans,
        "setups": setups,
        "setups_naming_another_line": [
            {k: s[k] for k in ("mode", "time", "line", "source_line")}
            for s in setups
            if s["line"] not in lines_read
        ],
        "time_reference": "receiver clock, local; the file records no time zone",
    }
    return metadata, frame


def dipole_length(records) -> float:
    """The dipole length most records give by ``|Rx - Tx| / (n + 1)`` for their nearest channel.

    Most records' ``Rx`` is the nearest channel's electrode, so the majority settles the length;
    without a majority the file's geometry is not established and it is refused.
    """

    lengths = Counter(
        round(abs(r["rx"] - r["tx"]) / (min(c["n"] for c in r["channels"]) + 1), 6) for r in records
    )
    length, count = lengths.most_common(1)[0]
    if count * 2 <= len(records) or length <= 0:
        raise ValueError(
            f"no dipole length is shared by most records: {dict(lengths.most_common(4))}"
        )
    return float(length)


def _rx_agrees(record, length) -> bool:
    nearest = min(c["n"] for c in record["channels"])
    return abs(abs(record["rx"] - record["tx"]) - (nearest + 1) * length) < 1e-6


def _setup(header, body, start, where) -> dict[str, Any]:
    operator = _OPERATOR.match(body[0].strip())
    job = _JOB.match(body[1].strip()) if len(body) > 1 else None
    if operator is None or job is None:
        raise ValueError(f"{where}: a setup header needs its OPER and JOB lines")
    serials = set()
    for line in body[2:]:
        front = _FRONT_PANEL.match(line.strip())
        if front is not None:
            serials.add((front["front"], front["cal"]))
        elif not _AMPLIFIER.match(line.strip()):
            raise ValueError(f"{where}: unrecognised setup line {line.strip()!r}")
    return {
        "mode": header["mode"],
        "firmware": header["firmware"],
        "time": _timestamp(header),
        "array": header["array"],
        "operator": operator["operator"],
        "tx_id": operator["tx_id"],
        "a_spacing_m": float(operator["a_spacing"]),
        "job": job["job"],
        "line": job["line"],
        "spread_direction": job["direction"],
        "spread": job["spread"],
        "options": job["options"].strip(),
        "source_line": start + 1,
        "serials": serials,
    }


def _timestamp(header) -> str:
    hour, rest = header["time"].split(":", 1)
    return f"{header['date']}T{int(hour):02d}:{rest}"


def _record(number, header, body, setup, start, where) -> dict[str, Any]:
    """One TDIP record's stations, current and channels, before they are placed."""

    if header["array"] not in ARRAYS:
        raise ValueError(
            f"{where}: array {header['array']} has no established station convention; "
            f"supported: {', '.join(ARRAYS)}"
        )
    if len(body) < 4 or (tx_rx := _TX_RX.match(body[0].strip())) is None:
        raise ValueError(f"{where}: a reading record opens with its Tx and Rx stations")
    if (cycle := _CYCLE.match(body[1])) is None:
        raise ValueError(f"{where}: a reading record gives its frequency, cycles and current")
    try:
        windows_at = body.index("Windows")
    except ValueError:
        raise ValueError(f"{where}: a reading record ends with its Windows block") from None
    rows = [line.split() for line in body[2:windows_at]]
    if not rows or any(len(c) != 10 or c[1] != "ON" for c in rows):
        raise ValueError(f"{where}: a channel row holds ten fields and its channel is ON")
    columns = _window_columns(body[windows_at + 1 :], where)
    channels = []
    for offset, fields in enumerate(rows):
        channel = int(fields[0])
        if channel not in columns:
            raise ValueError(f"{where}: channel {channel} has no window values")
        channels.append(
            {
                "channel": channel,
                "n": int(fields[2]),
                "vp": scaled(fields[3]),
                "fields": fields,
                "windows": columns[channel],
                "source_line": start + 4 + offset,
            }
        )
    separations = [int(fields[2]) for fields in rows]
    tx, rx = float(tx_rx["tx"]), float(tx_rx["rx"])
    if rx == tx or min(separations) < 1 or len(set(separations)) != len(separations):
        raise ValueError(f"{where}: channels need distinct separations n >= 1 and Rx apart from Tx")
    return {
        "record": number,
        "acquired": _timestamp(header),
        "header": header,
        "setup": setup,
        "tx": tx,
        "rx": rx,
        "frequency_hz": float(cycle["frequency"]),
        "cycles": int(cycle["cycles"]),
        "current_a": float(cycle["current"]),
        "channels": channels,
        "orphan_channels": sorted(set(columns) - {c["channel"] for c in channels}),
        "line_start": start,
        "line_end": start + 1 + len(body),
    }


def _window_columns(block: list[str], where: str) -> dict[int, list[float]]:
    """The window values of each channel label, read by the column each value sits under."""

    if len(block) < 2:
        raise ValueError(f"{where}: the Windows block holds its labels and at least one row")
    labels = [(m.end(), int(m.group())) for m in re.finditer(r"\d+", block[0])]
    if not labels:
        raise ValueError(f"{where}: the Windows block has no channel labels")
    ends = np.asarray([end for end, _label in labels])
    spacing = float(np.min(np.diff(ends))) if len(ends) > 1 else 8.0
    columns: dict[int, list[float]] = {}
    for depth, line in enumerate(block[1:]):
        for token in re.finditer(r"\S+", line):
            nearest = int(np.argmin(np.abs(ends - token.end())))
            if abs(ends[nearest] - token.end()) >= spacing / 2:
                raise ValueError(f"{where}: window value {token.group()!r} is under no label")
            values = columns.setdefault(labels[nearest][1], [])
            if len(values) != depth:
                raise ValueError(f"{where}: channel {labels[nearest][1]} misses a window value")
            values.append(scaled(token.group()))
    count = len(block) - 1
    if any(len(values) != count for values in columns.values()):
        raise ValueError(f"{where}: every channel holds a value in every window row")
    return columns


def _place(record, length):
    """Each channel reading with its electrodes, from ``Tx``, its ``n`` and the dipole length."""

    tx, setup, header = record["tx"], record["setup"], record["header"]
    voltages = np.asarray([c["vp"] for c in record["channels"]])
    counts = Counter(np.sign(voltages[voltages != 0]).tolist())
    positive, negative = counts.get(1.0, 0), counts.get(-1.0, 0)
    polarity = (
        (1.0 if positive > negative else -1.0)
        if positive != negative
        else float(np.sign(voltages[int(np.argmax(np.abs(voltages)))]) or 1.0)
    )
    above = record["rx"] > tx
    current_ma = record["current_a"] * 1000.0
    for channel in record["channels"]:
        n, fields = channel["n"], channel["fields"]
        # A is the transmitter electrode nearer the receivers and M the receiver electrode
        # nearer the transmitter, which makes the geometric factor positive.
        if above:
            x_a, x_b, x_m = tx + length, tx, tx + (n + 1) * length
            x_n = x_m + length
        else:
            x_a, x_b, x_m = tx, tx + length, tx - n * length
            x_n = x_m - length
        yield {
            "record": record["record"],
            "acquired": record["acquired"],
            "line_label": setup["line"],
            "setup_time": setup["time"],
            "array_code": header["array"],
            "receiver_a_spacing_m": setup["a_spacing_m"],
            "spread_direction": setup["spread_direction"],
            "tx_station_m": tx,
            "rx_station_m": record["rx"],
            "rx_agrees": _rx_agrees(record, length),
            "dipole_length_m": length,
            "frequency_hz": record["frequency_hz"],
            "cycles": record["cycles"],
            "iab_ma": current_ma,
            "channel": channel["channel"],
            "n": n,
            "vp_mv": channel["vp"] * 1000.0,
            "vp_text": fields[3],
            "polarity": polarity,
            "sign_agrees": bool(np.sign(channel["vp"]) in (0.0, polarity)),
            "r_ohm": polarity * channel["vp"] * 1000.0 / current_ma,
            "m_receiver": float(fields[4]),
            "rho_a_instrument_ohm_m": scaled(fields[5]),
            "gain_setting": fields[6],
            "q_receiver": float(fields[7]),
            "sp_mv": float(fields[8]),
            "contact_resistance_ohm": scaled(fields[9]),
            "window_values": channel["windows"],
            "battery_v": float(header["battery_v"]),
            "temperature_c": float(header["temperature_c"]),
            "humidity_pct": float(header["humidity_pct"]),
            **{f"x_{end}": value for end, value in zip("abmn", (x_a, x_b, x_m, x_n), strict=True)},
            **{f"{axis}_{end}": 0.0 for axis in "yz" for end in "abmn"},
            "remote_b": False,
            "remote_n": False,
            "source_line": channel["source_line"],
            "record_line_start": record["line_start"],
            "record_line_end": record["line_end"],
        }
