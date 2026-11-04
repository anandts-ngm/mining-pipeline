"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from mining_pipeline.core.magnetics import base_readers as corrections
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

_UTM_ZONE_LINE = re.compile(r"^/(\d{1,2}[C-HJ-NP-X])\s*$", re.IGNORECASE)
#: A file's clock passes midnight when a reading's time of day falls this far below the last one.
#: Smaller steps back are not a new day: Nudengiin Khar's Walk_007_0804.txt repeats a half-second
#: time at 09:32:34 and Walk_006_0816.txt replays three readings 28 s ahead around a garbled
#: transfer at 01:10, and moving either file's later readings to the next day would correct them
#: by the next day's base record.
_MIDNIGHT_STEP = timedelta(hours=12)


def _read_gsm_walking_file(path: Path):
    import pandas as pd

    acquisition_date: datetime | None = None
    declared_zone: str | None = None
    previous_timestamp: datetime | None = None
    malformed = 0
    rejected_records = []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as source:
        for line_number, raw_line in enumerate(source, start=1):
            line = raw_line.strip()
            header_date = corrections.gsm_header_date(line)
            if header_date is not None:
                acquisition_date = header_date
            zone_match = _UTM_ZONE_LINE.match(line)
            if zone_match:
                declared_zone = zone_match.group(1).upper()
            tokens = line.split()
            located = _locate_measurement(tokens)
            if located is None:
                continue
            if acquisition_date is None:
                raise MagneticCampaignError(
                    f"ground file {path.name} has observations but no dated /ID header"
                )
            index, easting, northing, elevation, magnetic, quality = located
            try:
                satellite_count = int(tokens[index + 6])
                timestamp = _timestamp(acquisition_date, tokens[index + 8], path)
            except IndexError, ValueError, MagneticCampaignError:
                # A truncated final line or a corrupted serial transfer (control bytes, two
                # records fused on one line) occurs a handful of times per campaign. The row is
                # unusable, but the campaign is not; skip it and report the count.
                malformed += 1
                rejected_records.append(
                    {
                        "source_line": line_number,
                        "raw_text": raw_line.rstrip("\r\n"),
                        "reason": "invalid satellite count or acquisition timestamp",
                    }
                )
                continue
            if previous_timestamp is not None and timestamp < previous_timestamp - _MIDNIGHT_STEP:
                timestamp += timedelta(days=1)
            previous_timestamp = timestamp
            instrument_corrected = float("nan")
            interpolation_code = ""
            if index >= 2 and tokens[1].casefold().startswith("i"):
                try:
                    instrument_corrected = float(tokens[0])
                    interpolation_code = tokens[1]
                except ValueError:
                    pass
            rows.append(
                {
                    "source_file": path.name,
                    "source_line": line_number,
                    "timestamp_utc": timestamp,
                    "easting_m": easting,
                    "northing_m": northing,
                    "gps_altitude_m": elevation,
                    "mag_nt": magnetic,
                    "signal_quality_code": quality,
                    "satellite_count": satellite_count,
                    "instrument_corrected_nt": instrument_corrected,
                    "instrument_interpolation_code": interpolation_code,
                    "declared_utm_zone": declared_zone or "",
                }
            )
    if not rows:
        raise MagneticCampaignError(f"ground file {path.name} contains no GSM-19W observations")
    frame = pd.DataFrame(rows)
    frame.attrs["malformed_rows"] = malformed
    frame.attrs["rejected_records"] = rejected_records
    return frame


def _locate_measurement(tokens: list[str]):
    for index in range(max(0, len(tokens) - 4)):
        try:
            easting = float(tokens[index])
            northing = float(tokens[index + 1])
            elevation = float(tokens[index + 2])
            magnetic = float(tokens[index + 3])
            quality = int(tokens[index + 4])
        except IndexError, ValueError:
            continue
        if (
            100_000.0 <= easting <= 900_000.0
            and 0.0 <= northing <= 10_000_000.0
            and -500.0 <= elevation <= 9_000.0
            and 0 <= quality <= 99
        ):
            return index, easting, northing, elevation, magnetic, quality
    return None


def _timestamp(date: datetime, token: str, path: Path) -> datetime:
    whole, _, fraction = token.strip().partition(".")
    whole = whole.zfill(6)
    if len(whole) != 6 or not whole.isdigit() or (fraction and not fraction.isdigit()):
        raise MagneticCampaignError(f"ground file {path.name} has an invalid time: {token}")
    try:
        return date.replace(
            hour=int(whole[:2]),
            minute=int(whole[2:4]),
            second=int(whole[4:]),
            microsecond=int(float(f"0.{fraction or '0'}") * 1e6),
        )
    except ValueError as exc:
        raise MagneticCampaignError(
            f"ground file {path.name} has an invalid time: {token}"
        ) from exc
