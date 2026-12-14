"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from mining_pipeline.core.magnetics import base_readers as corrections
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

_UTM_ZONE_LINE = re.compile(r"^/(\d{1,2}[C-HJ-NP-X])\s*$", re.IGNORECASE)
_MIDNIGHT_STEP = corrections.MIDNIGHT_STEP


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
            index, first, second, elevation, magnetic, quality, geographic = located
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
                    "easting_m": float("nan") if geographic else first,
                    "northing_m": float("nan") if geographic else second,
                    "latitude_deg": first if geographic else float("nan"),
                    "longitude_deg": second if geographic else float("nan"),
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
    """The first run of tokens that reads as a GSM-19W walking measurement: ``(index, x, y,
    elevation, field, quality, geographic)``, or ``None``.

    The rover writes its position in the ``X Y`` columns as the GPS was set to give it: projected
    UTM metres (an easting of 100,000-900,000 m, no zone needed when the header names one or the
    project's CRS is meant), or WGS 84 latitude then longitude in decimal degrees, as Nudengiin
    Khar's ``Walk_006_0807-2.txt`` holds them (``045.2175317 096.0986100``). An easting never
    lies within 180 of zero, so the two cannot be confused. A geographic row is believed only
    with decimals in both coordinates and a field the earth can have, since five small integers
    would otherwise pass for one.
    """

    for index in range(max(0, len(tokens) - 4)):
        try:
            first = float(tokens[index])
            second = float(tokens[index + 1])
            elevation = float(tokens[index + 2])
            magnetic = float(tokens[index + 3])
            quality = int(tokens[index + 4])
        except IndexError, ValueError:
            continue
        if not (-500.0 <= elevation <= 9_000.0 and 0 <= quality <= 99):
            continue
        if 100_000.0 <= first <= 900_000.0 and 0.0 <= second <= 10_000_000.0:
            return index, first, second, elevation, magnetic, quality, False
        if (
            -90.0 <= first <= 90.0
            and -180.0 <= second <= 180.0
            and (first, second) != (0.0, 0.0)
            and "." in tokens[index]
            and "." in tokens[index + 1]
            and GEOGRAPHIC_FIELD_RANGE_NT[0] <= magnetic <= GEOGRAPHIC_FIELD_RANGE_NT[1]
        ):
            return index, first, second, elevation, magnetic, quality, True
    return None


#: The total field a geographic row must read to be taken for a measurement: the earth's field
#: lies within 20,000-70,000 nT everywhere (IGRF), with room for strong local anomalies.
GEOGRAPHIC_FIELD_RANGE_NT = (20_000.0, 100_000.0)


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
            microsecond=corrections.fraction_microseconds(fraction),
        )
    except ValueError as exc:
        raise MagneticCampaignError(
            f"ground file {path.name} has an invalid time: {token}"
        ) from exc
