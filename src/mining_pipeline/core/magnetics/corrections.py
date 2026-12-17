"""Geomagnetic, platform, diurnal and line-level corrections."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import heading_compensation
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.survey_lines import network_parts, rms, solve_offsets

ELLIPSOIDAL_DECLARED = "declared ellipsoidal altitude"
RECEIVER_GEOID = "altitude above mean sea level plus the receiver's geoid separation"
MODELLED_GEOID = "altitude above mean sea level plus the EGM96 geoid separation"
NO_ALTITUDE = "no altitude; evaluated on the ellipsoid"


def ellipsoidal_heights(frame) -> tuple[np.ndarray, np.ndarray]:
    """Sensor heights above the WGS 84 ellipsoid, on which IGRF is defined, and how each was found.

    GNSS receivers report altitude above the geoid (mean sea level) together with the geoid's
    separation from the ellipsoid, as NMEA GGA does; the ellipsoidal height is their sum. A source
    that declares its altitudes ellipsoidal is used as recorded. Where no separation was recorded,
    the altitude is taken as above mean sea level and geomaglib's EGM96 geoid supplies it.
    """
    from geomaglib.util import alt_to_ellipsoid_height

    count = len(frame)
    altitude = np.asarray(frame.get("gps_altitude_m", np.full(count, np.nan)), dtype=float)
    separation = np.asarray(frame.get("geoid_separation_m", np.full(count, np.nan)), dtype=float)
    reference = frame.get("vertical_reference")
    declared = (
        np.zeros(count, dtype=bool)
        if reference is None
        else reference.astype("string").str.casefold().str.contains("ellipsoid").fillna(False)
        & ~reference.astype("string").str.casefold().str.contains("geoid").fillna(False)
    )
    declared = np.asarray(declared, dtype=bool)
    height = np.where(declared, altitude, altitude + separation)
    basis = np.where(declared, ELLIPSOIDAL_DECLARED, RECEIVER_GEOID).astype(object)
    modelled = ~declared & np.isfinite(altitude) & ~np.isfinite(separation)
    if modelled.any():
        height[modelled] = 1000.0 * np.asarray(
            alt_to_ellipsoid_height(
                altitude[modelled] / 1000.0,
                frame["latitude"].to_numpy(float)[modelled],
                frame["longitude"].to_numpy(float)[modelled],
            ),
            dtype=float,
        )
        basis[modelled] = MODELLED_GEOID
    unknown = ~np.isfinite(height)
    height[unknown] = 0.0
    basis[unknown] = NO_ALTITUDE
    return height, basis


def igrf14(frame):
    """Evaluate IGRF-14 at every observation location, ellipsoidal height and UTC date."""

    import geomaglib
    import pandas as pd
    from geomaglib.legendre import Flattened_Chaos_Legendre1
    from geomaglib.magmath import GeomagElements, mag_SPH_summation, rotate_magvec
    from geomaglib.sh_loader import load_coef, timely_modify_magnetic_model
    from geomaglib.sh_vars import comp_sh_vars
    from geomaglib.util import geod_to_geoc_lat

    required = frame[["timestamp_utc", "latitude", "longitude"]].notna().all(axis=1)
    if not bool(required.all()):
        raise MagneticCampaignError(
            f"IGRF-14 needs valid UTC and coordinates; {int((~required).sum())} rows are invalid"
        )
    timestamps = pd.to_datetime(frame["timestamp_utc"], utc=True, format="mixed")
    decimal_year = timestamps.dt.year + (
        (
            timestamps - pd.to_datetime(timestamps.dt.year.astype(str) + "-01-01", utc=True)
        ).dt.total_seconds()
        / (
            pd.to_datetime((timestamps.dt.year + 1).astype(str) + "-01-01", utc=True)
            - pd.to_datetime(timestamps.dt.year.astype(str) + "-01-01", utc=True)
        ).dt.total_seconds()
    )
    latitude = frame["latitude"].to_numpy(float)
    longitude = frame["longitude"].to_numpy(float)
    height_m, height_basis = ellipsoidal_heights(frame)
    altitude_km = height_m / 1000.0
    field = {
        "igrf_total_nt": np.empty(len(frame), dtype=float),
        "igrf_declination_deg": np.empty(len(frame), dtype=float),
        "igrf_inclination_deg": np.empty(len(frame), dtype=float),
        "igrf_ellipsoidal_height_m": height_m,
        "igrf_height_basis": height_basis,
    }
    coefficient_path = Path(geomaglib.__file__).parent / "cof" / "IGRF14_sv.COF"
    campaign_days = timestamps.dt.floor("D")
    for day in sorted(campaign_days.unique()):
        selection = campaign_days.eq(day)
        index = np.flatnonzero(selection.to_numpy())
        base_year = int(timestamps.iloc[index[0]].year)
        base_year -= base_year % 5
        if base_year < 1900 or base_year > 2025:
            raise MagneticCampaignError(f"IGRF-14 does not cover campaign year {base_year}")
        coefficients = load_coef(
            coefficient_path,
            skip_two_columns=True,
            load_sv=True,
            load_year=base_year,
        )
        coefficients = timely_modify_magnetic_model(
            coefficients, float(np.median(decimal_year.iloc[index]))
        )
        degree = int((math.sqrt(8 * len(coefficients["g"]) + 1) - 3) / 2)
        radius, geocentric_latitude = geod_to_geoc_lat(latitude[index], altitude_km[index])
        radius = np.asarray(radius)
        geocentric_latitude = np.asarray(geocentric_latitude)
        spherical = comp_sh_vars(
            longitude[index],
            radius,  # ty: ignore[invalid-argument-type]
            geocentric_latitude,  # ty: ignore[invalid-argument-type]
            degree,
        )
        legendre = Flattened_Chaos_Legendre1(degree, 90.0 - geocentric_latitude)
        theta, phi, radial = mag_SPH_summation(
            degree,
            spherical,
            coefficients["g"],
            coefficients["h"],
            legendre,
            geocentric_latitude,
        )
        north, east, down = rotate_magvec(theta, phi, radial, geocentric_latitude, latitude[index])
        elements = GeomagElements(north, east, down).get_all_base()
        field["igrf_total_nt"][index] = elements["f"]
        field["igrf_declination_deg"][index] = elements["dec"]
        field["igrf_inclination_deg"][index] = elements["inc"]
    return pd.DataFrame(field, index=frame.index)


def observation_uncertainty(observations, *, base_nt: float, level_nt: float) -> np.ndarray:
    """One standard deviation per reading, in nT, for gridding and inversion weights.

    The terms are combined as independent errors: the reading's own error, the base-station
    noise, the levelling residual, 1 nT for the main-field model and the error of the reading's
    diurnal correction where the base record has no reading close to it
    (``diurnal_gap_uncertainty_nt``, from :func:`apply_base_correction`): the diurnal variation
    it keeps outside every base record, or the measured error of interpolating across a gap.
    The reading's own error is the larger of the uncertainty recorded with the measurement and
    the line's estimated sensor noise. Both describe the same instrument error, so they are not
    added, and processing can only make a recorded measurement less certain, never more. The
    error of a reading's position is added once its gradient is known, by the inversion that
    bins it (``numerical_inversion._prepare_block_averaged``).
    """
    estimated = np.nan_to_num(observations["sensor_noise_nt"].to_numpy(float), nan=1.0)
    recorded = recorded_measurement_uncertainty(observations)
    reading = np.fmax(recorded, estimated)
    gap = np.nan_to_num(
        np.asarray(observations.get("diurnal_gap_uncertainty_nt", 0.0), dtype=float), nan=0.0
    )
    return np.sqrt(reading**2 + base_nt**2 + level_nt**2 + 1.0**2 + gap**2)


def recorded_measurement_uncertainty(observations) -> np.ndarray:
    """The uncertainty a source recorded for each reading; NaN where it recorded none."""
    count = len(observations)
    recorded = np.asarray(
        observations.get("measurement_uncertainty_nt", np.full(count, np.nan)), dtype=float
    )
    return np.where(np.isfinite(recorded) & (recorded > 0), recorded, np.nan)


def parse_base_files(paths: tuple[Path, ...], settings: CampaignSettings | None = None):
    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_value

    from .ground_normalization import base_date_parameters

    # A licence declares its mis-dated base records once (`magnetic_survey`), and a campaign over
    # part of the licence (one area, one day) holds only some of them, so a declared file that is
    # not among this campaign's base records is recorded, not refused. Windows file names ignore
    # case (the Nudengiin Khar records mix `Base_0820.txt` and `base_0821.txt`), and so does the
    # match.
    declared_names = (
        {name.casefold(): name for name, _day in settings.base_record_dates}
        if settings is not None
        else {}
    )
    declared_days = (
        {name.casefold(): day for name, day in settings.base_record_dates}
        if settings is not None
        else {}
    )
    declared_contents: dict[str, set[str]] = {}

    def record_date(path: Path) -> tuple[str, str] | None:
        day = declared_days.get(path.name.casefold())
        return None if day is None or settings is None else (day, settings.base_record_dates_basis)

    frames = []
    sources = {}
    set_aside: list[dict] = []
    read_by_digest: dict[str, Path] = {}
    invalid: dict[str, int] = {}
    malformed: dict[str, int] = {}
    retained: dict[str, int] = {}
    content_groups: dict[str, list[Path]] = {}
    source_hashes: dict[str, str] = {}
    for path in sorted(paths):
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        identity = sha256_value({"source": digest, **base_date_parameters(path, record_date(path))})
        content_groups.setdefault(identity, []).append(path)
        source_hashes[identity] = digest
        if path.name.casefold() in declared_days:
            declared_contents.setdefault(path.name.casefold(), set()).add(digest)
    # One declared day names one record: copies of it are the same bytes, but a file of the same
    # name and other content (another campaign's record) cannot be meant by the same declaration.
    ambiguous = sorted(
        declared_names[name] for name, digests in declared_contents.items() if len(digests) > 1
    )
    if ambiguous:
        raise MagneticCampaignError(
            "base_record_dates names "
            + ", ".join(ambiguous)
            + ", which match base records of different content; a declared day names one record"
        )
    for identity, copies in content_groups.items():
        path = copies[0]
        try:
            frame = _read_base_file(path, pd, record_date(path))
            if not {"timestamp_utc", "mag_nt"}.issubset(frame.columns):
                raise MagneticCampaignError(
                    f"base file {path.name} must contain timestamp_utc and mag_nt"
                )
        except MagneticCampaignError as exc:
            # A base file that cannot be read or placed in time is set aside with its reason, so
            # the bases that can be read still correct the survey; only when none can does the
            # campaign stop. A file with a declared day is the exception: the declaration is the
            # run's own setting, so a day that cannot be applied stops the run rather than
            # quietly dropping the record it was written for.
            if record_date(path) is not None:
                raise
            set_aside.append(
                {
                    "paths": [str(item.resolve()) for item in copies],
                    "source_sha256": source_hashes[identity],
                    "reason": str(exc),
                }
            )
            continue
        read_by_digest.setdefault(source_hashes[identity], path)
        malformed[identity] = int(frame.attrs.get("malformed_rows", 0))
        frame = frame.copy()
        frame["timestamp_utc"] = pd.to_datetime(
            frame["timestamp_utc"], utc=True, errors="coerce", format="mixed"
        )
        frame["mag_nt"] = pd.to_numeric(frame["mag_nt"], errors="coerce")
        frame["base_source"] = ";".join(sorted(item.name for item in copies))
        frame["base_source_ids"] = identity
        frame["base_source_records"] = [f"{identity}:{index + 1}" for index in range(len(frame))]
        usable = frame.timestamp_utc.notna() & np.isfinite(frame.mag_nt)
        invalid[identity] = int((~usable).sum())
        retained[identity] = int(usable.sum())
        sources[identity] = {
            "paths": [str(item.resolve()) for item in copies],
            "source_sha256": source_hashes[identity],
            "date_interpretation": base_date_parameters(path, record_date(path)),
            "normalized_dataset": frame.attrs.get("normalized_dataset"),
            "invalid_records": invalid[identity],
            "malformed_rows_skipped": malformed[identity],
        }
        frames.append(frame.loc[usable])
    for item in set_aside:
        twin = read_by_digest.get(item["source_sha256"])
        if twin is not None:
            item["reason"] += f"; same bytes as {twin.parent.name}/{twin.name}, which was read"
    if not frames:
        raise MagneticCampaignError(
            "no base magnetometer file could be read: "
            + "; ".join(item["reason"] for item in set_aside)
            if set_aside
            else "no base magnetometer records were supplied"
        )
    unusable_sources = sorted(
        content_groups[identity][0].name for identity, count in retained.items() if not count
    )
    combined = pd.concat(frames, ignore_index=True).sort_values("timestamp_utc")
    if combined.empty:
        raise MagneticCampaignError("base magnetometer files contain no valid UTC field values")
    quality_rejected = 0
    if {"_base_format", "base_quality_code"}.issubset(combined.columns):
        gsm = combined["_base_format"].eq("gsm19w")
        quality = pd.to_numeric(combined["base_quality_code"], errors="coerce")
        rejected = gsm & quality.notna() & quality.ne(99)
        quality_rejected = int(rejected.sum())
        combined = combined.loc[~rejected].copy()
    if combined.empty:
        raise MagneticCampaignError("base magnetometer QA rejected every field value")
    combined, transients = _exclude_edge_transients(combined)
    spread = combined.groupby("timestamp_utc")["mag_nt"].agg(
        lambda values: values.max() - values.min()
    )
    if bool((spread > 0.05).any()):
        timestamp = spread[spread > 0.05].index[0]
        raise MagneticCampaignError(
            f"base magnetometer copies conflict at {timestamp}; reconcile their field values"
        )
    result = combined.groupby("timestamp_utc", as_index=False).agg(
        mag_nt=("mag_nt", "median"),
        base_source=("base_source", _join_source_names),
        base_source_ids=("base_source_ids", _join_source_names),
        base_source_records=("base_source_records", _join_source_names),
        base_time_basis=("base_time_basis", _join_unique_text),
        base_reconciliation=("base_reconciliation", _join_unique_text),
    )
    result, spike_rejected, spike_threshold = _despike_base_series(result)
    result.attrs["base_sources"] = sources
    result.attrs["base_rejected_sources"] = set_aside
    result.attrs["base_qc"] = {
        "base_invalid_rejected": sum(invalid.values()),
        "base_malformed_rows_skipped": sum(malformed.values()),
        "base_sources_rejected": len(set_aside),
        "base_sources_without_valid_records": json.dumps(unusable_sources),
        "base_quality_rejected": quality_rejected,
        "base_edge_transient_rejected": sum(item["readings"] for item in transients),
        "base_edge_transients": json.dumps(transients),
        "base_spike_rejected": spike_rejected,
        "base_spike_threshold_nt": spike_threshold,
        "base_qc_retained": len(result),
        "base_record_dates_applied": json.dumps(
            sorted(declared_names[name] for name in declared_contents)
        ),
        "base_record_dates_absent": json.dumps(
            sorted(declared_names[name] for name in set(declared_days) - set(declared_contents))
        ),
    }
    return result


#: The minutes at each end of a base record's run of readings that are judged for a transient,
#: and the minutes beside them whose trend they are judged against. The transients seen at Nergui
#: Undur lasted 12-172 s.
EDGE_WINDOW_S = 300.0
EDGE_REFERENCE_S = 300.0


def _spike_threshold(values: np.ndarray) -> float:
    """The departure no diurnal change makes over a few readings: 5 nT, or 20 times the series'
    reading-to-reading noise where that is larger."""

    noise = _robust_noise(values)
    return max(5.0, 20.0 * noise) if np.isfinite(noise) else 5.0


def _record_runs(time: np.ndarray) -> list[tuple[int, int]]:
    """The runs of a record's readings (start and stop positions) that no gap of more than a
    minute, or ten readings, breaks: the instrument was stopped across a longer one."""

    elapsed = np.diff(time)
    positive = elapsed[elapsed > 0]
    cadence = float(np.median(positive)) if positive.size else 1.0
    breaks = np.flatnonzero(elapsed > max(60.0, 10.0 * cadence)) + 1
    return list(zip(np.r_[0, breaks].tolist(), np.r_[breaks, len(time)].tolist(), strict=True))


def _exclude_edge_transients(combined):
    """The base readings without the transients at the ends of each record's runs, and a record
    of each transient excluded.

    A GSM-19 base station set up, or packed up, reads tens to hundreds of nanotesla off the field
    for its first or last minute or two: the sensor settling, or the operator and their equipment
    beside it. At Nergui Undur most records of September and October 2026 began so, and the
    starts of the 7 October and 25 September records were applied as daily variation to MAG-L474
    (up to -281 nT) and MAG-L783 (up to -127 nT); the spike filter, which compares a reading with
    the median of the ten around it, follows a transient that lasts longer than that. A run of
    readings lasting at least 15 minutes is judged at each end: the trend of the field over the
    five minutes beside the end window (a Theil-Sen line, so a spike there does not set it) is
    extended over the end's five minutes, and every reading from the end up to the last one
    departing from it by more than the spike threshold is excluded. The threshold is the spike
    filter's (``_spike_threshold``, 5 nT at Nergui Undur); judged against a trend rather than a
    level, a steady diurnal change is not taken for a transient, and only a change in the trend
    within the window could be. The readings a transient covered are then outside the record, or bridged to the next valid base
    reading, as the gap rules of ``apply_base_correction`` say.
    """

    from scipy.stats import theilslopes

    keep = np.ones(len(combined), dtype=bool)
    transients: list[dict] = []
    identities = combined["base_source_ids"].to_numpy()
    for identity in sorted(set(identities.tolist())):
        positions = np.flatnonzero(identities == identity)
        rows = combined.iloc[positions]
        order = np.argsort(epoch_seconds(rows["timestamp_utc"]), kind="stable")
        positions = positions[order]
        time = epoch_seconds(rows["timestamp_utc"])[order]
        field = rows["mag_nt"].to_numpy(float)[order]
        threshold = _spike_threshold(field)
        for start, stop in _record_runs(time):
            t, x = time[start:stop], field[start:stop]
            if t[-1] - t[0] < 2 * EDGE_WINDOW_S + EDGE_REFERENCE_S:
                continue
            for edge in ("start", "end"):
                if edge == "start":
                    window = t < t[0] + EDGE_WINDOW_S
                    reference = (t >= t[0] + EDGE_WINDOW_S) & (
                        t < t[0] + EDGE_WINDOW_S + EDGE_REFERENCE_S
                    )
                else:
                    window = t > t[-1] - EDGE_WINDOW_S
                    reference = (t <= t[-1] - EDGE_WINDOW_S) & (
                        t > t[-1] - EDGE_WINDOW_S - EDGE_REFERENCE_S
                    )
                if reference.sum() < 3:
                    continue
                slope, intercept, *_ = theilslopes(x[reference], t[reference] - t[0])
                departure = x - (intercept + slope * (t - t[0]))
                beyond = np.flatnonzero(window & (np.abs(departure) > threshold))
                if not beyond.size:
                    continue
                cut = (
                    np.arange(0, beyond.max() + 1)
                    if edge == "start"
                    else np.arange(beyond.min(), len(t))
                )
                keep[positions[start + cut]] = False
                worst = int(cut[np.argmax(np.abs(departure[cut]))])
                transients.append(
                    {
                        "record": str(rows["base_source"].iloc[0]),
                        "base_source_ids": str(identity),
                        "edge": edge,
                        "readings": len(cut),
                        "from_utc": _utc_text(t[cut[0]]),
                        "to_utc": _utc_text(t[cut[-1]]),
                        "largest_departure_nt": round(float(departure[worst]), 2),
                        "threshold_nt": threshold,
                        "trend_nt_per_minute": round(float(slope) * 60.0, 3),
                    }
                )
    return combined.loc[keep], transients


def _utc_text(seconds: float) -> str:
    import pandas as pd

    return pd.Timestamp(seconds, unit="s", tz="UTC").isoformat()


def _despike_base_series(frame):
    """Remove isolated base excursions while preserving genuine slow diurnal change."""

    result = frame.sort_values("timestamp_utc").reset_index(drop=True).copy()
    threshold = _spike_threshold(result["mag_nt"].to_numpy(float))
    elapsed = result["timestamp_utc"].diff().dt.total_seconds()
    positive = elapsed[elapsed > 0]
    cadence = float(positive.median()) if not positive.empty else 1.0
    segment = elapsed.gt(max(60.0, 10.0 * cadence)).cumsum()
    local_median = result.groupby(segment, sort=False)["mag_nt"].transform(
        lambda values: values.rolling(11, center=True, min_periods=3).median()
    )
    spikes = result["mag_nt"].sub(local_median).abs().gt(threshold)
    rejected = int(spikes.sum())
    return result.loc[~spikes].reset_index(drop=True), rejected, threshold


def _read_base_file(path: Path, pd, record_date: tuple[str, str] | None = None):
    from .ground_normalization import normalize_base

    data = normalize_base(path, record_date=record_date)
    frame = data.frame("observations")
    frame.attrs["normalized_dataset"] = str(data.directory)
    rejected = data.tables.get("rejected_records")
    frame.attrs["malformed_rows"] = 0 if rejected is None else len(rejected)
    return frame


def _base_record_count(base) -> int:
    """How many base records corrected the survey: one per content read, so byte-identical
    copies count once while records that share a file name (every day's ``Base.txt``) each
    count."""

    column = "base_source_ids" if "base_source_ids" in base else "base_source"
    if column not in base:
        return 0
    return len(_join_source_names(base[column]).split(";"))


def _join_source_names(values) -> str:
    tokens = set()
    for value in values:
        tokens.update(token for token in str(value).split(";") if token)
    return ";".join(sorted(tokens))


def _join_unique_text(values) -> str:
    return " | ".join(sorted({str(value) for value in values if str(value)}))


def apply_optional_base_correction(observations, base, settings: CampaignSettings):
    """Keep unavailable corrections null while retaining a provisional interpretation field."""
    if base is None or base.empty:
        result = observations.copy()
        for column in ("base_mag_nt", "diurnal_variation_nt", "diurnal_corrected_nt"):
            result[column] = np.nan
        metrics = {"base_coverage_fraction": 0.0}
    else:
        result, metrics = apply_base_correction(observations, base, settings)
    result["diurnal_correction_applied"] = result["diurnal_corrected_nt"].notna()
    shift = result.get("base_gap_shift_nt", 0.0)
    result["interpretation_field_nt"] = result["diurnal_corrected_nt"].fillna(
        result["platform_corrected_nt"] - shift
    )
    metrics["base_corrected_observations"] = int(result["diurnal_correction_applied"].sum())
    metrics["base_uncorrected_observations"] = int((~result["diurnal_correction_applied"]).sum())
    return result, metrics


def epoch_seconds(timestamps) -> np.ndarray:
    """UTC timestamps as seconds since 1970, the scale base and survey times are compared on."""
    import pandas as pd

    return (
        pd.to_datetime(timestamps, utc=True, format="mixed")
        .dt.as_unit("ns")
        .astype("int64")
        .to_numpy()
        / 1e9
    )


def apply_base_correction(observations, base, settings: CampaignSettings):
    import pandas as pd

    survey_time = epoch_seconds(observations["timestamp_utc"])
    base_time = epoch_seconds(base["timestamp_utc"])
    if len(base_time) < 2:
        raise MagneticCampaignError("diurnal correction requires at least two base readings")
    cadence = float(np.median(np.diff(base_time)))
    maximum_gap = min(
        settings.base_gap_ceiling_s,
        max(settings.base_gap_floor_s, 5.0 * cadence),
    )
    insertion = np.searchsorted(base_time, survey_time)
    interior = (insertion > 0) & (insertion < len(base_time))
    exact = (insertion < len(base_time)) & (
        base_time[np.clip(insertion, 0, len(base_time) - 1)] == survey_time
    )
    left = np.clip(insertion - 1, 0, len(base_time) - 1)
    right = np.clip(insertion, 0, len(base_time) - 1)
    covered = exact | (interior & ((base_time[right] - base_time[left]) <= maximum_gap))
    field = base["mag_nt"].to_numpy(float)
    record = (
        base["base_source"].astype(str).to_numpy()
        if "base_source" in base
        else np.zeros(len(base), dtype=int)
    )
    record_levels = (
        base.groupby("base_source")["mag_nt"].median()
        if "base_source" in base
        else pd.Series({"base": float(np.median(field))})
    )
    if settings.base_station_fixed:
        # A station that stood at one place reads one steady field, so every record is measured
        # against one datum and each day's readings keep the level of every other day. Taken
        # about its own median instead, each record would move its day by that median's offset:
        # Nudengiin Khar's 26 record medians spread over 25 nT (sd 5.9), and its close readings
        # of different days disagreed by 5.8 nT RMS in level against 1.1 nT under one datum.
        datum = settings.base_station_datum_nt
        datum = float(np.median(record_levels.to_numpy(float))) if datum is None else float(datum)
        levels = np.full(len(base), datum)
        reference_basis = (
            "one datum for every base record ("
            + (
                "declared"
                if settings.base_station_datum_nt is not None
                else "the median of the records' medians"
            )
            + f"): the station stood at one place; {settings.base_station_basis}"
        )
    else:
        # A base station set up somewhere else reads a different steady field: at Nergui Undur
        # the day medians run from 58,958 to 59,369 nT, and on 18 September two records of one
        # day differ by 230 nT. Only the change in time is diurnal, so each record is taken about
        # its own median, the level where its station stood; one level for every record would
        # shift each day's readings by its station's local anomaly.
        levels = (
            base.groupby("base_source")["mag_nt"].transform("median").to_numpy(float)
            if "base_source" in base
            else np.full(len(base), float(np.median(field)))
        )
        datum = float(np.median(record_levels.to_numpy(float)))
        reference_basis = "each base record's own median, the field where its station stood"
    interpolated = np.full(len(observations), np.nan, dtype=float)
    interpolated[covered] = np.interp(survey_time[covered], base_time, field)
    variation = np.full(len(observations), np.nan, dtype=float)
    variation[covered] = np.interp(survey_time[covered], base_time, field - levels)
    # A reading outside every base record has no base reading of its moment. Under one datum it
    # is still moved by the station's typical field less that datum, so it keeps the level of the
    # corrected readings (a declared datum can lie 100 nT from the field the station read); each
    # record measured against its own median moves it by nothing. What is left is the diurnal
    # variation of its moment, unknown reading by reading, so such a reading carries that
    # variation's RMS as an uncertainty of its own.
    shift = float(np.median(field)) - datum if settings.base_station_fixed else 0.0
    gap_uncertainty = float(np.sqrt(np.nanmean(np.square(field - levels - shift))))
    bridge_error = _bridge_errors(
        base_time,
        field,
        record,
        candidates=~covered & interior & (record[left] == record[right]),
        left=left,
        maximum_gap=maximum_gap,
        ceiling_nt=gap_uncertainty,
    )
    bridged = np.isfinite(bridge_error)
    corrected = covered | bridged
    interpolated[bridged] = np.interp(survey_time[bridged], base_time, field)
    variation[bridged] = np.interp(survey_time[bridged], base_time, field - levels)
    result = observations.copy()
    result["base_mag_nt"] = interpolated
    result["diurnal_variation_nt"] = variation
    result["diurnal_corrected_nt"] = (
        result["platform_corrected_nt"] - result["diurnal_variation_nt"]
    )
    result["base_gap_shift_nt"] = np.where(corrected, 0.0, shift)
    result["diurnal_gap_uncertainty_nt"] = np.where(
        covered, 0.0, np.where(bridged, bridge_error, gap_uncertainty)
    )
    bridged_widths = (base_time[right] - base_time[left])[bridged]
    basis = (
        _join_unique_text(base["base_time_basis"]) if "base_time_basis" in base else "unspecified"
    )
    metrics = {
        "base_cadence_s": cadence,
        "base_max_interpolation_gap_s": maximum_gap,
        "base_coverage_fraction": float(np.mean(corrected)),
        "base_bridged_observations": int(bridged.sum()),
        "base_bridged_max_gap_s": float(bridged_widths.max()) if bridged.any() else 0.0,
        "base_bridge_uncertainty_max_nt": float(bridge_error[bridged].max())
        if bridged.any()
        else 0.0,
        "base_reference_nt": datum,
        "base_reference_basis": reference_basis,
        "base_station_fixed": bool(settings.base_station_fixed),
        "base_record_level_spread_nt": float(np.std(record_levels.to_numpy(float), ddof=1))
        if len(record_levels) > 1
        else 0.0,
        "base_gap_observations": int((~corrected).sum()),
        "base_gap_uncertainty_nt": gap_uncertainty,
        "base_record_levels_nt": json.dumps(
            {str(source): round(float(level), 2) for source, level in record_levels.items()},
            sort_keys=True,
        ),
        "base_noise_nt": _robust_noise(base["mag_nt"].to_numpy(float)),
        "base_source_count": _base_record_count(base),
        "base_time_basis": basis,
    }
    metrics.update(base.attrs.get("base_qc", {}))
    return result, metrics


#: The fewest cuts of a gap's width the base record must hold, where it runs unbroken, before
#: the interpolation error at that width is believed and the gap bridged.
BRIDGE_MIN_CUTS = 30


def _bridge_errors(
    base_time, field, record, *, candidates, left, maximum_gap, ceiling_nt
) -> np.ndarray:
    """Per survey reading, the measured error of interpolating the base field across its gap.

    A reading that falls in a gap of one base record (``candidates``: the record runs on both
    sides) wider than ``maximum_gap`` can still be corrected by interpolating linearly across the
    gap, as the record is between its readings anyway. How well that works is measured on the
    record itself: gaps of the same width are cut out of every stretch it runs unbroken, the
    field inside each is predicted from the cut's two ends, and the RMS difference from what was
    recorded is that width's error (at Nudengiin Khar 0.10-0.24 nT for 30-420 s gaps, against a
    10.8 nT spread of the field about its datum). A gap is bridged only where the record held at
    least ``BRIDGE_MIN_CUTS`` such cuts and the error is below ``ceiling_nt``, the uncertainty the
    reading would carry unbridged; elsewhere the value is NaN.
    """

    errors = np.full(len(candidates), np.nan)
    if not candidates.any():
        return errors
    stretch = np.r_[0, np.cumsum((np.diff(base_time) > maximum_gap) | (record[1:] != record[:-1]))]
    cadence = float(np.median(np.diff(base_time)))
    for gap_start in np.unique(left[candidates]):
        width = float(base_time[gap_start + 1] - base_time[gap_start])
        step = max(1, int(round(width / cadence)))
        starts = np.arange(0, len(base_time), step)
        ends = np.searchsorted(base_time, base_time[starts] + width)
        usable = ends < len(base_time)
        starts, ends = starts[usable], ends[usable]
        usable = (stretch[ends] == stretch[starts]) & (ends - starts >= 2)
        starts, ends = starts[usable], ends[usable]
        if len(starts) < BRIDGE_MIN_CUTS:
            continue
        counts = ends - starts - 1
        offsets = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
        inside = np.repeat(starts, counts) + offsets + 1
        first, last = np.repeat(starts, counts), np.repeat(ends, counts)
        weight = (base_time[inside] - base_time[first]) / (base_time[last] - base_time[first])
        predicted = field[first] + weight * (field[last] - field[first])
        rms = float(np.sqrt(np.mean(np.square(field[inside] - predicted))))
        if rms < ceiling_nt:
            errors[candidates & (left == gap_start)] = rms
    return errors


def _robust_noise(values: np.ndarray) -> float:
    if len(values) < 5:
        return float("nan")
    differences = np.diff(values)
    median = np.median(differences)
    return float(1.4826 * np.median(np.abs(differences - median)) / math.sqrt(2.0))


def apply_vendor_compensation(observations, paths: tuple[Path, ...]):
    import pandas as pd

    result = observations.copy()
    if not paths:
        result["platform_correction_nt"] = 0.0
        result["platform_corrected_nt"] = result["mag_nt"]
        return result, False, heading_diagnostic(result)
    corrections = []
    for path in paths:
        frame = pd.read_parquet(path) if path.suffix.casefold() == ".parquet" else pd.read_csv(path)
        if {"heading_deg", "correction_nt"}.issubset(frame.columns):
            heading = pd.Series(np.mod(pd.to_numeric(frame["heading_deg"], errors="coerce"), 360.0))
            correction = pd.Series(pd.to_numeric(frame["correction_nt"], errors="coerce"))
            valid = heading.notna() & correction.notna()
            if int(valid.sum()) < 4:
                raise MagneticCampaignError(f"vendor compensation curve is too short: {path.name}")
            order = np.argsort(heading[valid].to_numpy())
            x = heading[valid].to_numpy()[order]
            y = correction[valid].to_numpy()[order]
            query = np.mod(result["track_deg"].to_numpy(float), 360.0)
            values = np.interp(query, np.r_[x - 360, x, x + 360], np.r_[y, y, y])
            corrections.append(values)
        elif {"timestamp_utc", "corrected_mag_nt"}.issubset(frame.columns):
            source = frame[["timestamp_utc", "corrected_mag_nt"]].copy()
            source["timestamp_utc"] = pd.to_datetime(
                source["timestamp_utc"], utc=True, format="mixed"
            )
            source = source.sort_values("timestamp_utc")
            query = result[["timestamp_utc", "mag_nt"]].copy()
            query["_row_order"] = np.arange(len(query))
            matched = pd.merge_asof(
                query.sort_values("timestamp_utc"),
                source,
                on="timestamp_utc",
                direction="nearest",
                tolerance=pd.Timedelta(milliseconds=150),
            ).sort_values("_row_order")
            if matched["corrected_mag_nt"].isna().any():
                raise MagneticCampaignError(
                    f"vendor corrected series does not cover every survey reading: {path.name}"
                )
            corrections.append(
                matched["corrected_mag_nt"].to_numpy(float) - result["mag_nt"].to_numpy(float)
            )
        else:
            raise MagneticCampaignError(f"unrecognized vendor compensation schema in {path.name}")
    correction = np.sum(np.vstack(corrections), axis=0)
    result["platform_correction_nt"] = correction
    result["platform_corrected_nt"] = result["mag_nt"] + correction
    diagnostic = heading_diagnostic(result)
    diagnostic["vendor_files"] = len(paths)
    return result, True, diagnostic


def heading_diagnostic(frame) -> dict[str, float | int | str]:
    import pandas as pd

    heading = pd.to_numeric(frame.get("track_deg"), errors="coerce").to_numpy(float)
    magnetic = pd.to_numeric(frame.get("mag_nt"), errors="coerce").to_numpy(float)
    valid = np.isfinite(heading) & np.isfinite(magnetic)
    if valid.sum() < 100:
        return {
            "heading_diagnostic_rows": int(valid.sum()),
            "heading_diagnostic_r2": float("nan"),
            "heading_diagnostic_use": heading_compensation.HARMONIC_FIT_NOTE,
        }
    radians = np.radians(heading[valid])
    design = np.column_stack(
        [
            np.ones(valid.sum()),
            *(
                component
                for harmonic in range(1, 4)
                for component in (np.sin(harmonic * radians), np.cos(harmonic * radians))
            ),
        ]
    )
    response = (
        magnetic[valid]
        - pd.Series(magnetic[valid]).rolling(201, center=True, min_periods=21).median().to_numpy()
    )
    finite = np.isfinite(response)
    coefficients, *_ = np.linalg.lstsq(design[finite], response[finite], rcond=None)
    fitted = design[finite] @ coefficients
    denominator = float(np.sum(np.square(response[finite] - np.mean(response[finite]))))
    r2 = (
        1.0 - float(np.sum(np.square(response[finite] - fitted))) / denominator
        if denominator
        else 0.0
    )
    return {
        "heading_diagnostic_rows": int(finite.sum()),
        "heading_diagnostic_r2": r2,
        "heading_diagnostic_peak_to_peak_nt": float(np.ptp(fitted)),
        "heading_diagnostic_use": heading_compensation.HARMONIC_FIT_NOTE,
    }


def level_lines(observations, crossovers):
    """Additive line offsets from crossover residuals, each weighted by its uncertainty.

    Returns the readings with ``line_level_offset_nt`` and ``levelled_nt``, and the offset of
    every line the crossovers reach. Crossovers fix only the differences between lines, so each
    connected part of the network is levelled about its own mean: a part keeps the mean level
    the survey recorded, and a line no crossover reaches keeps its own level.
    """

    result = observations.copy()
    if crossovers.empty:
        result["line_level_offset_nt"] = 0.0
        result["levelled_nt"] = result["tmi_anomaly_nt"]
        return result, {}
    offsets = solve_offsets(
        crossovers["line_a"],
        crossovers["line_b"],
        crossovers["residual_nt"],
        crossovers.get("uncertainty_nt", 1.0),
    )
    result["line_level_offset_nt"] = result["line_id"].map(offsets).fillna(0.0)
    result["levelled_nt"] = result["tmi_anomaly_nt"] + result["line_level_offset_nt"]
    return result, offsets


#: The terms :func:`add_height_uncertainty` builds a crossover's uncertainty from, each in a
#: ``<term>_uncertainty_nt`` column (``survey_lines.levelling_verdicts``).
CROSSOVER_UNCERTAINTY_TERMS = ("noise", "height")


def add_height_uncertainty(crossovers, vertical_gradient_nt_per_m):
    """Each crossover's uncertainty with the field's change between its two reading heights.

    The two readings at a crossover may be up to ``crossover_height_tolerance_m`` apart in
    height, and the field differs between them by about the local vertical gradient times that
    separation. The term is added in quadrature to the sensor-noise term the crossover was built
    with (``noise_uncertainty_nt``). Where no gradient or height is known at a crossover, the
    noise term stands alone and ``uncertainty_basis`` says so.
    """

    result = crossovers.copy()
    noise = result["noise_uncertainty_nt"].to_numpy(float)
    gradient = np.abs(np.asarray(vertical_gradient_nt_per_m, dtype=float))
    height = gradient * result["height_separation_m"].to_numpy(float)
    known = np.isfinite(height)
    result["vertical_gradient_nt_per_m"] = gradient
    result["height_uncertainty_nt"] = height
    result["uncertainty_nt"] = np.hypot(noise, np.where(known, height, 0.0))
    result["uncertainty_basis"] = np.where(
        known,
        "interpolated sensor noise and vertical gradient times height separation; "
        "interpolation and position uncertainty unquantified",
        "interpolated sensor noise only: no vertical gradient or height at the crossover",
    )
    return result


#: An overlap tie needs at least this many reading pairs, the bar the airborne-ground overlap
#: comparison sets (:func:`interpretation.overlap_agreement`).
MIN_OVERLAP_READING_PAIRS = 20

#: The standard error of a median is this factor times the spread's standard deviation over the
#: square root of the count, for normally distributed values.
_MEDIAN_STANDARD_ERROR = math.sqrt(math.pi / 2.0)


@dataclass(frozen=True)
class NetworkOverlap:
    """How the parts of each block's crossover network overlap, and the shift each part took.

    ``parts`` are the crossover network's parts in :func:`survey_lines.network_parts` order,
    numbered from 1. ``ties`` has one row per pair of lines from two parts, ``joins`` one record
    per pair of parts that overlap (:func:`overlap_ties`). ``shifts`` maps a part to the level
    shift :func:`join_parts` applied to it.
    """

    parts: list[list[str]]
    ties: Any
    joins: list[dict]
    shifts: dict[int, float] = field(default_factory=dict)

    def part_of(self) -> dict[str, int]:
        return {line: number for number, part in enumerate(self.parts, start=1) for line in part}

    def accepted_ties(self):
        """The line pairs of accepted joins, which connect network parts like crossovers."""

        accepted = {(join["part_a"], join["part_b"]) for join in self.joins if join.get("accepted")}
        if not accepted or self.ties.empty:
            return self.ties.iloc[:0]
        keys = list(zip(self.ties["part_a"], self.ties["part_b"], strict=True))
        return self.ties.loc[[key in accepted for key in keys]]


def overlap_ties(
    observations,
    crossovers,
    lines,
    *,
    radius_m: float,
    height_tolerance_m: float,
    min_line_pairs: int,
    min_reading_pairs: int = 1,
) -> NetworkOverlap:
    """Where the parts of each block's crossover network overlap, and their level difference.

    Crossovers fix the levels within a part of the network but say nothing about how two parts
    that no crossover joins sit against each other. Readings of the two parts taken close
    together do: each reading of the later part is paired with the nearest reading of the
    earlier within ``radius_m`` and ``height_tolerance_m``, by the survey-overlap pairing
    (:func:`interpretation.overlap_pairs`). Readings along one pair of lines share that pair's
    level errors, so each pair of lines is one tie, as one crossover is, and its residual is the
    median difference of its readings. A line pair with fewer than ``min_reading_pairs`` reading
    pairs touches the other part at a point or two, and one reading beside an anomaly would then
    stand for the whole pair; it is set aside and counted in ``line_pairs_set_aside``.

    ``ties`` has one row per counted line pair: ``block_id``, ``part_a`` and ``part_b``, ``line_a`` (in
    ``part_a``) and ``line_b``, ``pairs``, ``residual_nt`` (``line_a`` less ``line_b``), the
    median horizontal ``distance_m`` and absolute ``height_separation_m``, the median midpoint
    and ``noise_uncertainty_nt``, the two readings' sensor noise combined. ``joins`` has one
    record per pair of parts that overlap: ``offset_nt``, the median of its ties' residuals
    (part ``a`` less part ``b``); ``spread_nt``, their scaled median absolute deviation;
    ``standard_error_nt`` of the median from that spread; the counted reading pairs' gain fit
    (:func:`interpretation.pair_agreement`); and ``sufficient``, whether it holds at least
    ``min_line_pairs`` counted line pairs and :data:`MIN_OVERLAP_READING_PAIRS` reading pairs.
    """

    import pandas as pd

    from mining_pipeline.core.magnetics.interpretation import overlap_pairs, pair_agreement

    parts = network_parts(crossovers) if not crossovers.empty else []
    block_of = dict(zip(lines["line_id"].astype(str), lines["block_id"].astype(str), strict=True))
    line_ids = observations["line_id"].astype(str)
    columns = [
        "block_id",
        "part_a",
        "part_b",
        "line_a",
        "line_b",
        "pairs",
        "residual_nt",
        "distance_m",
        "height_separation_m",
        "easting_m",
        "northing_m",
        "noise_uncertainty_nt",
    ]
    rows: list[dict] = []
    joins: list[dict] = []
    numbered = list(enumerate(parts, start=1))
    for first_number, first_part in numbered:
        for second_number, second_part in numbered[first_number:]:
            block = block_of.get(first_part[0])
            if block is None or block != block_of.get(second_part[0]):
                continue
            first = observations.loc[line_ids.isin(first_part).to_numpy()]
            second = observations.loc[line_ids.isin(second_part).to_numpy()]
            pairs = overlap_pairs(
                first, second, radius_m=radius_m, height_tolerance_m=height_tolerance_m
            )
            if pairs.empty:
                continue
            noise = np.hypot(
                _sensor_noise(first)[pairs["first_index"]],
                _sensor_noise(second)[pairs["second_index"]],
            )
            frame = pairs.assign(
                line_a=first["line_id"].astype(str).to_numpy()[pairs["first_index"]],
                line_b=second["line_id"].astype(str).to_numpy()[pairs["second_index"]],
                difference_nt=pairs["first_nt"] - pairs["second_nt"],
                height_nt=pairs["height_separation_m"].abs(),
                noise_sq=noise**2,
            )
            line_pairs = (
                frame.groupby(["line_a", "line_b"], sort=True)
                .agg(
                    pairs=("difference_nt", "size"),
                    residual_nt=("difference_nt", "median"),
                    distance_m=("distance_m", "median"),
                    height_separation_m=("height_nt", "median"),
                    easting_m=("easting_m", "median"),
                    northing_m=("northing_m", "median"),
                    noise_sq=("noise_sq", "mean"),
                )
                .reset_index()
            )
            line_pairs["noise_uncertainty_nt"] = np.sqrt(line_pairs.pop("noise_sq"))
            counted = line_pairs["pairs"].ge(min_reading_pairs).to_numpy()
            set_aside = line_pairs.loc[~counted]
            line_pairs = line_pairs.loc[counted]
            kept = frame.set_index(["line_a", "line_b"]).index.isin(
                list(zip(line_pairs["line_a"], line_pairs["line_b"], strict=True))
            )
            rows.extend(
                {"block_id": block, "part_a": first_number, "part_b": second_number, **record}
                for record in line_pairs.to_dict("records")
            )
            residuals = line_pairs["residual_nt"].to_numpy(float)
            offset = float(np.median(residuals)) if residuals.size else float("nan")
            spread = (
                1.4826 * float(np.median(np.abs(residuals - offset)))
                if residuals.size
                else float("nan")
            )
            agreement = pair_agreement(
                frame.loc[kept, "second_nt"],
                frame.loc[kept, "first_nt"],
                min_pairs=MIN_OVERLAP_READING_PAIRS,
            )
            joins.append(
                {
                    "block_id": block,
                    "part_a": first_number,
                    "part_b": second_number,
                    "line_pairs": len(line_pairs),
                    "pairs": int(kept.sum()),
                    "line_pairs_set_aside": len(set_aside),
                    "pairs_set_aside": int(set_aside["pairs"].sum()),
                    "offset_nt": offset,
                    "spread_nt": spread,
                    "standard_error_nt": _MEDIAN_STANDARD_ERROR
                    * spread
                    / math.sqrt(max(len(residuals), 1)),
                    "reading_median_nt": None
                    if agreement is None
                    else agreement.median_difference_nt,
                    "gain": None if agreement is None else agreement.gain,
                    "prefers_gain": bool(agreement is not None and agreement.prefers_gain),
                    "sufficient": len(line_pairs) >= min_line_pairs
                    and int(kept.sum()) >= MIN_OVERLAP_READING_PAIRS,
                }
            )
    return NetworkOverlap(parts=parts, ties=pd.DataFrame(rows, columns=columns), joins=joins)


def _sensor_noise(frame) -> np.ndarray:
    values = frame["sensor_noise_nt"] if "sensor_noise_nt" in frame else np.ones(len(frame))
    return np.nan_to_num(np.asarray(values, dtype=float), nan=1.0)


def join_parts(observations, offsets, overlap: NetworkOverlap, *, accepted_only: bool):
    """Shift the parts that overlap ties join so their overlap agrees.

    The joins used are the sufficient ones, or only the accepted ones with ``accepted_only``.
    Each is a measured difference between two parts, weighted by its standard error, and the
    parts it connects are shifted together as :func:`survey_lines.solve_offsets` shifts lines.
    A joined network keeps the mean level of its lines, each part weighing as many lines as it
    holds; a part no join reaches keeps its own level. The shift is added to the line offsets of the
    crossover levelling and to the levelled readings, replacing any shift applied before.

    Returns ``(observations, offsets, overlap)``, with each join marked ``applied``.
    """

    used = [
        join
        for join in overlap.joins
        if join["sufficient"] and (join.get("accepted", False) or not accepted_only)
    ]
    shifts = (
        {
            int(part): shift
            for part, shift in solve_offsets(
                [join["part_a"] for join in used],
                [join["part_b"] for join in used],
                [join["offset_nt"] for join in used],
                [join["standard_error_nt"] for join in used],
                sizes={str(number): len(part) for number, part in enumerate(overlap.parts, 1)},
            ).items()
        }
        if used
        else {}
    )
    change = {
        line: shifts.get(number, 0.0) - overlap.shifts.get(number, 0.0)
        for line, number in overlap.part_of().items()
    }
    result = observations.copy()
    step = result["line_id"].astype(str).map(change).fillna(0.0).to_numpy(float)
    result["line_level_offset_nt"] = result["line_level_offset_nt"] + step
    result["levelled_nt"] = result["levelled_nt"] + step
    offsets = {line: float(value + change.get(line, 0.0)) for line, value in offsets.items()}
    applied = {id(join) for join in used}
    joins = [{**join, "applied": id(join) in applied} for join in overlap.joins]
    return result, offsets, replace(overlap, joins=joins, shifts=shifts)


def accept_overlap_ties(
    overlap: NetworkOverlap,
    *,
    vertical_gradient_nt_per_m,
    horizontal_gradient_nt_per_m,
    uncertainty_factor: float,
    block_tolerance_nt: dict[str, float],
) -> NetworkOverlap:
    """Whether each overlap join is accepted, judged as the crossover levelling is judged.

    A tie's two readings are up to the pairing radius apart across the ground and up to the
    height tolerance apart in height, so its uncertainty adds to the sensor noise the field's
    change over both: the absolute vertical gradient times the height separation, as for a
    crossover (:func:`add_height_uncertainty`), and the horizontal gradient (THDR) times the
    horizontal distance. The gradients are those of the grid at the tie, given one value per
    tie. A join is accepted when it is sufficient, when the misfit left at its ties after the
    shifts is within ``uncertainty_factor`` times their RMS uncertainty, and when the standard
    error of its offset is within ``block_tolerance_nt``, the tolerance the block's crossover
    misfit is held to. The standard error is that of a median of the ties, from their spread or
    from their RMS uncertainty, whichever is larger.
    """

    ties = overlap.ties.copy()
    noise = ties["noise_uncertainty_nt"].to_numpy(float)
    vertical = np.abs(np.asarray(vertical_gradient_nt_per_m, dtype=float)) * ties[
        "height_separation_m"
    ].to_numpy(float)
    horizontal = np.abs(np.asarray(horizontal_gradient_nt_per_m, dtype=float)) * ties[
        "distance_m"
    ].to_numpy(float)
    ties["height_uncertainty_nt"] = vertical
    ties["distance_uncertainty_nt"] = horizontal
    ties["uncertainty_nt"] = np.sqrt(
        noise**2 + np.nan_to_num(vertical) ** 2 + np.nan_to_num(horizontal) ** 2
    )
    ties["residual_after_nt"] = ties["residual_nt"].to_numpy(float) + np.array(
        [
            overlap.shifts.get(int(first), 0.0) - overlap.shifts.get(int(second), 0.0)
            for first, second in zip(ties["part_a"], ties["part_b"], strict=True)
        ],
        dtype=float,
    )
    joins = []
    for join in overlap.joins:
        own = ties.loc[ties["part_a"].eq(join["part_a"]) & ties["part_b"].eq(join["part_b"])]
        uncertainty = rms(own["uncertainty_nt"])
        standard_error = (
            _MEDIAN_STANDARD_ERROR
            * max(join["spread_nt"], uncertainty)
            / math.sqrt(max(len(own), 1))
        )
        record = {
            **join,
            "rms_after_nt": rms(own["residual_after_nt"]),
            "uncertainty_rms_nt": uncertainty,
            "tolerance_nt": uncertainty_factor * uncertainty,
            "standard_error_nt": standard_error,
            "block_tolerance_nt": float(block_tolerance_nt.get(join["block_id"], float("nan"))),
        }
        record["accepted"] = bool(
            join["sufficient"]
            and record["rms_after_nt"] <= record["tolerance_nt"]
            and standard_error <= record["block_tolerance_nt"]
        )
        joins.append(record)
    return replace(overlap, ties=ties, joins=joins)


#: Microlevelling's across-line high-pass cuts at this many line spacings, so a level error on
#: one or two adjacent lines passes and a broader anomaly does not.
DECORRUGATION_ACROSS_LINE_SPACINGS = 4.0
#: Its along-line low-pass cuts at this many line spacings: a line's level error is constant or
#: drifts slowly along it, while an anomaly the line crosses is shorter.
DECORRUGATION_ALONG_LINE_SPACINGS = 10.0
#: Order of the two Butterworth responses.
DECORRUGATION_ORDER = 4
MICROLEVEL_METHOD = (
    f"directional decorrugation of the gridded field (Minty 1991): Butterworth order "
    f"{DECORRUGATION_ORDER}, high-pass across the lines at {DECORRUGATION_ACROSS_LINE_SPACINGS:g} "
    f"line spacings and low-pass along them at {DECORRUGATION_ALONG_LINE_SPACINGS:g}; the "
    "corrugation in each reading's cell is subtracted from the lines no tie crosses (every "
    "production line when microlevel_all_lines is set), in passes with a regrid after each "
    "until a line's median change falls below microlevel_convergence_nt or the pass limit, "
    "the accumulated correction limited in amplitude"
)
#: The caveat every product carries when all lines, tied ones included, are microlevelled.
MICROLEVEL_ALL_LINES_WARNING = (
    "every production line is microlevelled (opt-in microlevel_all_lines): the decorrugation "
    "removes anything narrow across the lines and long along them, so real geology parallel "
    "to the flight lines can be suppressed"
)


def decorrugation_noise(grid, spacing_m: float, *, azimuth_deg: float, line_spacing_m: float):
    """The corrugation of a gridded field along flight lines of ``azimuth_deg`` (Minty 1991).

    A level error on a flight line puts a stripe in the grid that is narrow across the lines
    and long along them. A Butterworth high-pass across the lines and a low-pass along them
    keep that stripe and little else. ``grid`` is south row first; its blank cells are filled
    with the nearest value and the grid is mirrored at its edges before the transform, so
    neither a blank nor an edge is a step parallel to the lines. Returns the corrugation on the
    grid's cells, NaN where the grid is blank.
    """

    from scipy import ndimage

    values = np.asarray(grid, dtype=float)
    finite = np.isfinite(values)
    if not finite.any():
        return np.full(values.shape, np.nan)
    nearest = ndimage.distance_transform_edt(~finite, return_distances=False, return_indices=True)
    filled = values[tuple(nearest)]
    width = math.ceil(DECORRUGATION_ALONG_LINE_SPACINGS * line_spacing_m / spacing_m)
    pad = (width, width)
    padded = np.pad(filled - float(filled.mean()), width, mode="symmetric")
    k_north = 2 * np.pi * np.fft.fftfreq(padded.shape[0], d=spacing_m)[:, None]
    k_east = 2 * np.pi * np.fft.fftfreq(padded.shape[1], d=spacing_m)[None, :]
    azimuth = math.radians(azimuth_deg)
    along = np.abs(k_east * math.sin(azimuth) + k_north * math.cos(azimuth))
    across = np.abs(-k_east * math.cos(azimuth) + k_north * math.sin(azimuth))
    across_cut = 2 * np.pi / (DECORRUGATION_ACROSS_LINE_SPACINGS * line_spacing_m)
    along_cut = 2 * np.pi / (DECORRUGATION_ALONG_LINE_SPACINGS * line_spacing_m)
    order = 2 * DECORRUGATION_ORDER
    with np.errstate(divide="ignore"):
        high_pass = 1.0 / np.sqrt(1.0 + (across_cut / across) ** order)
    response = np.where(across > 0, high_pass, 0.0) / np.sqrt(1.0 + (along / along_cut) ** order)
    noise = np.fft.ifft2(np.fft.fft2(padded) * response).real
    noise = noise[pad[0] : pad[0] + values.shape[0], pad[1] : pad[1] + values.shape[1]]
    return np.where(finite, noise, np.nan)


def microlevel_pass(
    observations, noise, transform, *, line_ids, limit_nt: float, min_change_nt: float = 0.0
):
    """One microlevelling pass: remove the gridded corrugation (:func:`decorrugation_noise`).

    Each reading of ``line_ids`` gives up the corrugation in its grid cell. The correction
    accumulates over passes in ``microlevel_nt``, subtracted from ``levelled_nt``, and is held
    within ``limit_nt`` either way, so a line-parallel anomaly cannot be removed beyond that.
    A line whose median change in this pass would be below ``min_change_nt`` has converged and
    is left as it is, and every reading of another line is left exactly as it was. Returns
    ``(observations, changes)``: the median change of each line corrected in this pass.
    """

    from mining_pipeline.core.magnetics.anomalies import grid_values_at

    result = observations.copy()
    if "microlevel_nt" not in result:
        result["microlevel_nt"] = 0.0
    line_of = result["line_id"].astype(str).to_numpy()
    names = sorted({str(line) for line in line_ids})
    chosen = np.isin(line_of, names)
    sampled = grid_values_at(
        noise,
        transform,
        result["easting_m"].to_numpy(float)[chosen],
        result["northing_m"].to_numpy(float)[chosen],
    )
    total = result["microlevel_nt"].to_numpy(float).copy()
    levelled = result["levelled_nt"].to_numpy(float).copy()
    before = total[chosen]
    after = np.clip(before + np.nan_to_num(sampled, nan=0.0), -limit_nt, limit_nt)
    step = after - before
    selected = line_of[chosen]
    applied = np.zeros(selected.size, dtype=bool)
    changes: dict[str, float] = {}
    for line in names:
        own = selected == line
        if not own.any():
            continue
        change = float(np.median(step[own]))
        if abs(change) < min_change_nt:
            continue
        changes[line] = change
        applied |= own
    positions = np.flatnonzero(chosen)[applied]
    total[positions] = after[applied]
    levelled[positions] -= step[applied]
    result["microlevel_nt"] = total
    result["levelled_nt"] = levelled
    return result, changes


def microlevel_summary(observations, line_ids, *, limit_nt: float) -> list[dict]:
    """Per line of ``line_ids``, the correction microlevelling left on its readings.

    ``microlevel_nt`` is the median correction, ``microlevel_max_abs_nt`` the largest, and
    ``microlevel_limited_fraction`` the share of readings held at ``limit_nt``.
    """

    line_of = observations["line_id"].astype(str).to_numpy()
    total = (
        observations["microlevel_nt"].to_numpy(float)
        if "microlevel_nt" in observations
        else np.zeros(len(observations))
    )
    records = []
    for line in sorted({str(line) for line in line_ids}):
        own = total[line_of == line]
        if not own.size:
            continue
        records.append(
            {
                "line_id": line,
                "readings": int(own.size),
                "microlevel_nt": float(np.median(own)),
                "microlevel_max_abs_nt": float(np.max(np.abs(own))),
                "microlevel_limited_fraction": float(np.mean(np.abs(own) >= limit_nt - 1e-9)),
            }
        )
    return records


def correct_crossover_residuals(crossovers, base, compensation_paths, settings):
    """Apply the same production corrections to both sides of each crossover.

    Vendor platform compensation is applied when it was supplied and otherwise left out, as it
    is from the readings themselves, and so is a declared measured heading correction
    (``heading_compensation``), by each side's own track. The base correction is the readings' own
    (:func:`apply_optional_base_correction`): a side whose time the base record covers is
    corrected and one outside it keeps its measured field, as a reading taken then does. The
    residual then compares the two sides exactly as the levelled observations will be compared.
    """

    import pandas as pd

    if crossovers.empty:
        return crossovers.copy()
    result = crossovers.copy()
    result["raw_residual_nt"] = result["residual_nt"]
    result["production_corrections_applied"] = False
    supported = crossovers.loc[~crossovers["qa_only"]] if "qa_only" in crossovers else crossovers
    if supported.empty:
        return result
    rows = []
    for crossover in supported.itertuples():
        for side in ("line", "tie"):
            rows.append(
                {
                    "crossover_id": crossover.crossover_id,
                    "side": side,
                    "timestamp_utc": getattr(crossover, f"{side}_timestamp_utc"),
                    "latitude": getattr(crossover, f"{side}_latitude"),
                    "longitude": getattr(crossover, f"{side}_longitude"),
                    "gps_altitude_m": getattr(crossover, f"{side}_altitude_m"),
                    "track_deg": getattr(crossover, f"{side}_track_deg"),
                    "mag_nt": getattr(crossover, f"{side}_mag_nt"),
                }
            )
    frame = pd.DataFrame(rows)
    frame["timestamp_utc"] = pd.to_datetime(
        frame["timestamp_utc"], utc=True, errors="coerce", format="mixed"
    )
    corrected, _supplied, _diagnostic = apply_vendor_compensation(frame, compensation_paths)
    corrected, _counts = heading_compensation.apply(
        corrected, settings.measured_heading_compensation
    )
    field = igrf14(corrected)
    corrected = pd.concat((corrected, field), axis=1)
    corrected, _metrics = apply_optional_base_correction(corrected, base, settings)
    corrected["tmi_anomaly_nt"] = corrected["interpretation_field_nt"] - corrected["igrf_total_nt"]
    pivot = corrected.pivot(index="crossover_id", columns="side", values="tmi_anomaly_nt")
    updated = result["crossover_id"].map((pivot["line"] - pivot["tie"]).to_dict())
    result.loc[updated.notna(), "residual_nt"] = updated.dropna()
    result["production_corrections_applied"] = updated.notna()
    return result
