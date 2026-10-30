"""Read delivered magnetic point surveys alongside their native acquisitions."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pyogrio

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

VECTOR_SUFFIXES = frozenset({".shp", ".gpkg", ".geojson"})
_ALIASES = {
    "counter": "Counter",
    "date": "Date",
    "time": "Time",
    "latitude": "Latitude",
    "longitude": "Longitude",
    "mag": "Mag",
    "mag_nt": "Mag",
    "total_field_nt": "Mag",
    "magvalid": "MagValid",
    "mag_valid": "MagValid",
    "track": "Track",
    "track_deg": "Track",
    "altitude": "Altitude",
    "gps_altitude_m": "Altitude",
    "heightover": "HeightOverEllipsoid",
    "heightoverellipsoid": "HeightOverEllipsoid",
    "geoid_separation_m": "geoid_separation_m",
    "speedoverg": "SpeedOverGround",
    "speedoverground": "SpeedOverGround",
    "speed_knots": "SpeedOverGround",
    "locationso": "LocationSource",
    "locationsource": "LocationSource",
    "timestamp_utc": "timestamp_utc",
    "ggasentenc": "GgaSentence",
    "ggasentence": "GgaSentence",
    "rmcsentenc": "RmcSentence",
    "rmcsentence": "RmcSentence",
    "line_id": "line_id",
    "block_id": "block_id",
    "line_kind": "line_kind",
    "instrument_id": "instrument_id",
    "field_kind": "field_kind",
    "mag_unit": "mag_unit",
    "uncertainty_nt": "uncertainty_nt",
    "measurement_uncertainty_nt": "measurement_uncertainty_nt",
    "vertical_reference": "vertical_reference",
    "correction_history": "correction_history",
}

for _channel in (
    "CompassX",
    "CompassY",
    "CompassZ",
    "GyroscopeX",
    "GyroscopeY",
    "GyroscopeZ",
    "AccelerometerX",
    "AccelerometerY",
    "AccelerometerZ",
    "ImuTemperature",
    "Hdop",
    "FixQuality",
    "SatellitesUsed",
):
    _ALIASES[_channel.casefold()] = _channel


def survey_layers(path):
    result = []
    for name, geometry in pyogrio.list_layers(path):
        if geometry != "Point":
            continue
        fields = pyogrio.read_info(path, layer=name)["fields"]
        if any(_ALIASES.get(str(f).casefold()) == "Mag" for f in fields):
            result.append(name)
    return result


def dataset_files(path):
    from mining_pipeline.core.spatial.vector_io import dataset_files as components

    return components(path)


def fingerprint(path):
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    records = [
        {"name": p.name, "bytes": p.stat().st_size, "sha256": sha256_file(p)}
        for p in dataset_files(path)
    ]
    import hashlib

    return hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest(), records


def read_points(path):
    from mining_pipeline.core.magnetics.field_columns import measured_field_columns

    frames = []
    for layer in survey_layers(path):
        fields = pyogrio.read_info(path, layer=layer)["fields"]
        columns = [f for f in fields if str(f).casefold() in _ALIASES]
        frame = pyogrio.read_dataframe(path, layer=layer, columns=columns, fid_as_index=True)
        frame["point_record"] = frame.index.astype(str)
        if frame.crs is None:
            raise MagneticCampaignError(f"magnetic points have no CRS: {path}:{layer}")
        frame["source_crs"] = str(frame.crs)
        field_columns = measured_field_columns(frame)
        frame = frame.drop(columns=field_columns[1:])
        columns = [c for c in columns if c not in field_columns[1:]]
        frame = frame.rename(columns={c: _ALIASES[str(c).casefold()] for c in columns})
        locations = frame.to_crs(4326)
        frame["Latitude"], frame["Longitude"] = locations.geometry.y, locations.geometry.x
        frame = pd.DataFrame(frame.drop(columns="geometry"))
        for column in (
            "Counter",
            "Latitude",
            "Longitude",
            "Mag",
            "MagValid",
            "Track",
            "Altitude",
            "SpeedOverGround",
            "HeightOverEllipsoid",
        ):
            if column in frame:
                frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame["point_layer"] = str(layer)
        frames.append(frame)
    if not frames:
        raise MagneticCampaignError(f"no magnetic point layer in {path}")
    return pd.concat(frames, ignore_index=True)


def timestamps(frame):
    if "timestamp_utc" in frame:
        return pd.to_datetime(frame.timestamp_utc, format="mixed", utc=True, errors="coerce")
    if not {"Date", "Time"}.issubset(frame):
        raise MagneticCampaignError("magnetic points require acquisition dates and times")
    day = pd.to_datetime(frame.Date, format="mixed", utc=True, errors="coerce").dt.normalize()
    clock = frame.Time.astype("string").str.strip()
    full = clock.str.fullmatch(r"\d{1,2}:\d{2}:\d{2}(?:\.\d+)?").fillna(False)
    seconds = pd.to_timedelta(clock.where(full), errors="coerce")
    partial = clock.str.fullmatch(r"\d{1,2}:\d{2}(?:\.\d+)?").fillna(False)
    # Shapefile exports can lose the hour in the display-time column. A retained
    # GGA time supplies the hour; minute/second agreement is required, not guessed.
    gga = frame.get("GgaSentence", pd.Series("", index=frame.index)).astype("string")
    nmea = gga.str.extract(r"\$..GGA,([0-9.]+)", expand=False)
    split_gga = gga.str.strip("'\"").str.fullmatch(r"\$..GGA").fillna(False)
    if "RmcSentence" in frame:
        nmea = nmea.where(~split_gga, frame.RmcSentence.astype("string"))
    number = pd.to_numeric(nmea, errors="coerce")
    hour = np.floor(number / 10000)
    minute = np.floor(number % 10000 / 100)
    second = number % 100
    nmea_seconds = hour * 3600 + minute * 60 + second
    partial_seconds = pd.to_timedelta(
        "00:" + clock.where(partial), errors="coerce"
    ).dt.total_seconds()
    agrees = (partial_seconds - (minute * 60 + second)).abs().le(0.11)
    valid = (
        partial & agrees & hour.between(0, 23) & minute.between(0, 59) & second.between(0, 59.999)
    )
    seconds = seconds.where(~valid, pd.to_timedelta(nmea_seconds.where(valid), unit="s"))
    return day + seconds


def survey_axis(frame, settings):
    from mining_pipeline.core.magnetics.processing import MagneticProcessingError, _survey_axis

    try:
        return _survey_axis({"points": frame}, settings.target_epsg, settings)
    except MagneticProcessingError as exc:
        raise MagneticCampaignError("magnetic points have no moving survey observations") from exc
