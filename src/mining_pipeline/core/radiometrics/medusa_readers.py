"""Decode Medusa mDOS JSON recordings into one table per measurement stream.

An mDOS recording (one file per start/stop of the instrument) is line-delimited JSON. Every line
holds a one-element list. The leading lines declare the calibration file, the system and each
sensor; every later line is a measurement ``{"eID": stream, "vT": unit clock, "v": values}``,
where ``vT`` is the instrument's own clock in milliseconds since 1970 (UTC).

Exports pad most files with NUL bytes up to a 4 KiB boundary, and a logger stopped mid-write
leaves a truncated last line. Both are decoded here and counted; nothing is repaired. This module
only decodes: it does not judge validity, align streams in time or attach units beyond the
sensor declarations the file itself carries.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

#: Measurement streams by the prefix of their ``eID``. The stabilised-spectrum stream carries the
#: onboard full-spectrum analysis; ``SPECTRO_`` alone is the raw spectrometer.
STREAM_PREFIXES = {
    "SPECTRO_": "spectra",
    "STABSPECTRO_": "analysis",
    "GPS_": "gnss",
    "LIDAR_": "laser",
    "PTH_": "atmosphere",
}
MARKER_STREAM = "MARKER"
STREAMS = (*STREAM_PREFIXES.values(), "markers")


@dataclass(frozen=True)
class SensorDefinition:
    """One sensor declared in a recording header, with its declared measures."""

    stream: str
    class_id: str
    config: dict
    measures: dict[str, dict]


@dataclass(frozen=True)
class MdosRecording:
    """The decoded content of one recording file, with what could not be decoded."""

    path: Path
    size_bytes: int
    nul_padding_bytes: int
    system: dict = field(default_factory=dict)
    calibration_file: str | None = None
    #: SHA-256 of the encrypted calibration string exactly as stored; it identifies the
    #: calibration in use without decrypting it.
    calibration_sha256: str | None = None
    sensors: tuple[SensorDefinition, ...] = ()
    streams: dict[str, pd.DataFrame] = field(default_factory=dict)
    #: One-based line number and byte length of every line that is not a decodable record.
    unparsed_lines: tuple[tuple[int, int], ...] = ()
    #: Measurement records whose stream is not one this reader decodes, counted by ``eID``.
    unknown_streams: dict[str, int] = field(default_factory=dict)
    line_count: int = 0

    @property
    def is_empty(self) -> bool:
        return self.size_bytes == 0

    def sensor(self, stream: str) -> SensorDefinition | None:
        """The header definition behind a decoded stream, when the file declares one."""

        for sensor in self.sensors:
            if _stream_of(sensor.stream) == stream:
                return sensor
        return None


def _stream_of(event_id: str) -> str | None:
    if event_id == MARKER_STREAM:
        return "markers"
    for prefix, stream in STREAM_PREFIXES.items():
        if event_id.startswith(prefix):
            return stream
    return None


def _sensor(record: dict) -> SensorDefinition:
    config = record.get("sensorConfig")
    if isinstance(config, str):
        # The GNSS header stores its configuration as JSON text ("{}").
        try:
            config = json.loads(config)
        except json.JSONDecodeError:
            config = {"text": config}
    measures = {
        str(item.get("measureLabel")): {
            key: value for key, value in item.items() if key != "measureLabel"
        }
        for item in record.get("sensorMeasures", ())
        if isinstance(item, dict)
    }
    return SensorDefinition(
        stream=str(record.get("eID", "")),
        class_id=str(record.get("classID", "")),
        config=config if isinstance(config, dict) else {},
        measures=measures,
    )


def read_recording(path: Path) -> MdosRecording:
    """Decode one mDOS recording. A 0-byte file is an empty recording, not an error."""

    path = Path(path)
    raw = path.read_bytes()
    if not raw:
        return MdosRecording(path=path, size_bytes=0, nul_padding_bytes=0)
    body = raw.rstrip(b"\x00")
    system: dict = {}
    calibration_file = calibration_sha256 = None
    sensors: list[SensorDefinition] = []
    rows: dict[str, list[dict]] = {name: [] for name in STREAMS}
    unparsed: list[tuple[int, int]] = []
    unknown: dict[str, int] = {}
    lines = body.split(b"\n")
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            decoded = json.loads(line)
        except json.JSONDecodeError:
            unparsed.append((number, len(line)))
            continue
        if not (isinstance(decoded, list) and len(decoded) == 1 and isinstance(decoded[0], dict)):
            unparsed.append((number, len(line)))
            continue
        record = decoded[0]
        if "v" not in record:
            if "encrypted_mcf_string" in record or "mcf_name" in record:
                calibration_file = record.get("mcf_name")
                encrypted = record.get("encrypted_mcf_string")
                if isinstance(encrypted, str):
                    calibration_sha256 = hashlib.sha256(encrypted.encode("utf8")).hexdigest()
            elif "sensorMeasures" in record:
                sensors.append(_sensor(record))
            else:
                system.update(record)
            continue
        event_id = str(record.get("eID", ""))
        stream = _stream_of(event_id)
        values = record.get("v")
        if stream is None or not isinstance(values, dict):
            unknown[event_id] = unknown.get(event_id, 0) + 1
            continue
        rows[stream].append(
            {"line": number, "event_id": event_id, "unit_time_ms": record.get("vT"), **values}
        )
    return MdosRecording(
        path=path,
        size_bytes=len(raw),
        nul_padding_bytes=len(raw) - len(body),
        system=system,
        calibration_file=calibration_file,
        calibration_sha256=calibration_sha256,
        sensors=tuple(sensors),
        streams={name: pd.DataFrame.from_records(items) for name, items in rows.items()},
        unparsed_lines=tuple(unparsed),
        unknown_streams=unknown,
        line_count=sum(1 for line in lines if line.strip()),
    )


def looks_like_recording(path: Path) -> bool:
    """Whether a file is an mDOS recording, judged from its first line.

    A 0-byte file counts: mDOS leaves one behind as the empty project it opens after an export,
    and the campaign inventory records it rather than ignoring it.
    """

    path = Path(path)
    if path.stat().st_size == 0:
        return True
    with path.open("rb") as stream:
        first = stream.readline(1 << 20).rstrip(b"\x00\r\n")
    try:
        decoded = json.loads(first)
    except json.JSONDecodeError:
        return False
    return (
        isinstance(decoded, list)
        and len(decoded) == 1
        and isinstance(decoded[0], dict)
        and bool({"mcf_name", "MedusaID", "sensorMeasures"} & set(decoded[0]))
    )
