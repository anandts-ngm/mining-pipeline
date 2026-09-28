"""Geomagnetic, platform, diurnal and line-level corrections."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def igrf14(frame):
    """Evaluate IGRF-14 at every observation location and UTC date."""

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
    altitude_km = frame.get("gps_altitude_m", 0.0)
    altitude_km = np.nan_to_num(np.asarray(altitude_km, dtype=float), nan=0.0) / 1000.0
    field = {
        "igrf_total_nt": np.empty(len(frame), dtype=float),
        "igrf_declination_deg": np.empty(len(frame), dtype=float),
        "igrf_inclination_deg": np.empty(len(frame), dtype=float),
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


_ROMAN_MONTHS = {
    "I": 1,
    "II": 2,
    "III": 3,
    "IV": 4,
    "V": 5,
    "VI": 6,
    "VII": 7,
    "VIII": 8,
    "IX": 9,
    "X": 10,
    "XI": 11,
    "XII": 12,
}


def parse_base_files(paths: tuple[Path, ...]):
    import pandas as pd

    frames = []
    content_groups: dict[str, list[Path]] = {}
    for path in sorted(paths):
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        content_groups.setdefault(digest, []).append(path)
    for copies in content_groups.values():
        path = copies[0]
        frame = _read_base_file(path, pd)
        if not {"timestamp_utc", "mag_nt"}.issubset(frame.columns):
            raise MagneticCampaignError(
                f"base file {path.name} must contain timestamp_utc and mag_nt"
            )
        frame = frame.copy()
        frame["timestamp_utc"] = pd.to_datetime(
            frame["timestamp_utc"], utc=True, errors="coerce", format="mixed"
        )
        frame["mag_nt"] = pd.to_numeric(frame["mag_nt"], errors="coerce")
        frame["base_source"] = ";".join(sorted(item.name for item in copies))
        frame["_base_parent"] = str(path.parent.resolve())
        frames.append(frame.dropna(subset=["timestamp_utc", "mag_nt"]))
    if not frames:
        raise MagneticCampaignError("no base magnetometer records were supplied")
    frames = _reconcile_gsm_copies(frames)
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
        base_time_basis=("base_time_basis", _join_unique_text),
        base_reconciliation=("base_reconciliation", _join_unique_text),
    )
    result, spike_rejected, spike_threshold = _despike_base_series(result)
    result.attrs["base_qc"] = {
        "base_quality_rejected": quality_rejected,
        "base_spike_rejected": spike_rejected,
        "base_spike_threshold_nt": spike_threshold,
        "base_qc_retained": len(result),
    }
    return result


def _despike_base_series(frame):
    """Remove isolated base excursions while preserving genuine slow diurnal change."""

    result = frame.sort_values("timestamp_utc").reset_index(drop=True).copy()
    noise = _robust_noise(result["mag_nt"].to_numpy(float))
    threshold = max(5.0, 20.0 * noise) if np.isfinite(noise) else 5.0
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


def _read_base_file(path: Path, pd):
    if path.suffix.casefold() == ".parquet":
        frame = pd.read_parquet(path)
    elif _is_gsm19w(path):
        return _parse_gsm19w(path, pd)
    else:
        separator = "\t" if path.suffix.casefold() == ".txt" else ","
        frame = pd.read_csv(path, sep=separator)
    frame = frame.copy()
    frame["base_time_basis"] = "explicit timestamp_utc"
    frame["base_reconciliation"] = "normalized base input"
    frame["_base_format"] = "normalized"
    return frame


_GSM_HEADER_DATE = re.compile(r"(\d{1,2})\s*([IVX]+)\s*(\d{2}|\d{4})\s*$")


def gsm_header_date(line: str) -> datetime | None:
    """Acquisition date from a GEM ``/ID n file NNsurvey.xx  DD MON YY`` header line.

    A base file whose first bytes were lost in the field keeps ``file 15survey.b   10 XI 25``
    without the ``/ID`` prefix, so the survey-file token is accepted as the anchor as well.
    Returns ``None`` for every other line.
    """

    text = line.strip()
    # ``/ID 1 file 01survey.wm  02 XI 25`` normally; a file that lost its first bytes keeps only
    # ``file 15survey.b   10 XI 25`` or ``file 08      .b   02 IX 26`` (the instrument pads the
    # survey name with spaces), so any line that opens with the file token is also accepted.
    if not re.match(r"^(?:/ID\b|file\s)", text):
        return None
    match = _GSM_HEADER_DATE.search(text)
    if match is None:
        return None
    day, roman_month, year = match.groups()
    year_number = int(year)
    if year_number < 100:
        year_number += 2000 if year_number < 70 else 1900
    try:
        return datetime(year_number, _ROMAN_MONTHS[roman_month.upper()], int(day), tzinfo=UTC)
    except (KeyError, ValueError) as exc:
        raise MagneticCampaignError(f"invalid GSM-19 acquisition date in header: {text!r}") from exc


def _is_gsm19w(path: Path) -> bool:
    if path.suffix.casefold() == ".bas":
        return True
    with path.open("r", encoding="utf-8-sig", errors="replace") as source:
        header = "".join(source.readline() for _ in range(64))
    # The ``/time nT sq`` header is distinctive on its own; the ``/Gem Systems`` banner may be lost.
    return re.search(r"(?im)^/time\s+nT\s+sq", header) is not None


_PATH_DATE = re.compile(r"(20\d\d)[._-](\d{2})[._-](\d{2})")
_PATH_MONTH_DAY = re.compile(r"(?<!\d)(\d{2})[._-](\d{2})(?!\d)")


def gsm_date_from_path(path: Path) -> tuple[datetime, str] | None:
    """The acquisition date a headerless GEM file carries only in its folder or file name.

    Field crews save the base record straight from the instrument display without the ``/ID``
    banner; the day then lives in the folder (``2026.09.06``) or the file name
    (``Proton magnetometer09.06.txt``, year from the nearest dated folder). Returns the date
    and the basis it rests on, or None when nothing in the path names a day.
    """

    for part in reversed(path.parts):
        match = _PATH_DATE.search(part)
        if match:
            year, month, day = (int(v) for v in match.groups())
            try:
                return datetime(year, month, day, tzinfo=UTC), f"folder or file name {part!r}"
            except ValueError:
                continue
    year_match = next(
        (re.search(r"20\d\d", part) for part in reversed(path.parts) if re.search(r"20\d\d", part)),
        None,
    )
    month_day = _PATH_MONTH_DAY.search(path.stem)
    if year_match and month_day:
        month, day = (int(v) for v in month_day.groups())
        try:
            return datetime(
                int(year_match.group(0)), month, day, tzinfo=UTC
            ), f"file name {path.name!r} with the year of its folder"
        except ValueError:
            return None
    return None


def _parse_gsm19w(path: Path, pd):
    date = None
    date_basis = "GSM-19W instrument date/time interpreted as UTC against GPS campaign chronology"
    reading = False
    rows = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as source:
        for raw_line in source:
            line = raw_line.strip()
            header_date = gsm_header_date(line)
            if header_date is not None:
                date = header_date
                reading = False
                continue
            if re.match(r"(?i)^/?Gem\s+Systems\s+GSM-", line):
                # Terminal downloads can repeat the instrument banner after the last reading.
                reading = False
                continue
            if re.match(r"(?i)^/time\s+nT\s+sq", line):
                reading = True
                continue
            if not reading or not line or line.startswith("/"):
                continue
            values = re.split(r"\s+", line)
            if len(values) < 2:
                continue
            if date is None:
                inferred = gsm_date_from_path(path)
                if inferred is None:
                    raise MagneticCampaignError(
                        f"base file {path.name} has GSM-19W rows but no dated /ID header "
                        "and no date in its folder or file name"
                    )
                date, source = inferred
                date_basis = (
                    f"no dated /ID header; day taken from the {source}, instrument time "
                    "interpreted as UTC against GPS campaign chronology"
                )
            timestamp = _gsm_timestamp(date, values[0], path)
            try:
                magnetic = float(values[1])
                quality = values[2] if len(values) > 2 else ""
            except ValueError as exc:
                raise MagneticCampaignError(
                    f"base file {path.name} has a malformed GSM-19W field row: {line}"
                ) from exc
            rows.append((timestamp, magnetic, quality))
    if not rows:
        raise MagneticCampaignError(f"base file {path.name} contains no GSM-19W field rows")
    frame = pd.DataFrame(rows, columns=["timestamp_utc", "mag_nt", "base_quality_code"])
    frame["base_time_basis"] = date_basis
    frame["base_reconciliation"] = "single GSM-19W time series"
    frame["_base_format"] = "gsm19w"
    return frame


def _gsm_timestamp(date: datetime, token: str, path: Path) -> datetime:
    whole, _, fraction = token.strip().partition(".")
    # Some GSM-19T exports retain a redundant leading zero when the hour reaches 10.
    if len(whole) == 7 and whole.startswith("0"):
        whole = whole[1:]
    whole = whole.zfill(6)
    if len(whole) != 6 or not whole.isdigit() or (fraction and not fraction.isdigit()):
        raise MagneticCampaignError(f"base file {path.name} has an invalid GSM-19W time: {token}")
    hour, minute, second = (int(whole[:2]), int(whole[2:4]), int(whole[4:]))
    microsecond = int(float(f"0.{fraction or '0'}") * 1e6)
    try:
        return date.replace(hour=hour, minute=minute, second=second, microsecond=microsecond)
    except ValueError as exc:
        raise MagneticCampaignError(
            f"base file {path.name} has an invalid GSM-19W time: {token}"
        ) from exc


def _reconcile_gsm_copies(frames):
    retained = [frame for frame in frames if frame["_base_format"].iloc[0] != "gsm19w"]
    groups: dict[str, list] = {}
    for frame in frames:
        if frame["_base_format"].iloc[0] == "gsm19w":
            groups.setdefault(frame["_base_parent"].iloc[0], []).append(frame)
    for group in groups.values():
        pending = list(group)
        while pending:
            seed = pending.pop(0)
            equivalent = [seed]
            for candidate in tuple(pending):
                if _same_magnetic_series(seed["mag_nt"], candidate["mag_nt"]):
                    equivalent.append(candidate)
                    pending.remove(candidate)
            selected = min(equivalent, key=lambda frame: frame["timestamp_utc"].min()).copy()
            sources = _join_source_names(
                value for frame in equivalent for value in frame["base_source"]
            )
            shifts = [
                abs(
                    (frame["timestamp_utc"].min() - selected["timestamp_utc"].min()).total_seconds()
                )
                / 3600.0
                for frame in equivalent
            ]
            selected["base_source"] = sources
            if len(equivalent) > 1:
                selected["base_time_basis"] = (
                    "GSM-19W equivalent copies reconciled; earliest series aligned to GPS UTC"
                )
                selected["base_reconciliation"] = (
                    f"{len(equivalent)} equivalent copies; maximum time shift "
                    f"{max(shifts):.3f} h; earliest series retained"
                )
            retained.append(selected)
    return retained


def _same_magnetic_series(first, second) -> bool:
    a = np.round(np.asarray(first, dtype=float), 2)
    b = np.round(np.asarray(second, dtype=float), 2)
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if not len(short):
        return not len(long)
    window = min(12, len(short))
    candidates = np.flatnonzero(np.isclose(long[: len(long) - window + 1], short[0]))
    sample = np.unique(np.linspace(0, len(short) - 1, min(200, len(short)), dtype=int))
    for offset in candidates:
        if offset + len(short) > len(long):
            continue
        if np.allclose(
            long[offset + np.arange(window)], short[:window], atol=0.001
        ) and np.allclose(long[offset + sample], short[sample], atol=0.001):
            return True
    return False


def _join_source_names(values) -> str:
    tokens = set()
    for value in values:
        tokens.update(token for token in str(value).split(";") if token)
    return ";".join(sorted(tokens))


def _join_unique_text(values) -> str:
    return " | ".join(sorted({str(value) for value in values if str(value)}))


def apply_base_correction(observations, base, settings: CampaignSettings):
    import pandas as pd

    survey_time = (
        pd.to_datetime(observations["timestamp_utc"], utc=True, format="mixed")
        .dt.as_unit("ns")
        .astype("int64")
        .to_numpy()
        / 1e9
    )
    base_time = (
        pd.to_datetime(base["timestamp_utc"], utc=True, format="mixed")
        .dt.as_unit("ns")
        .astype("int64")
        .to_numpy()
        / 1e9
    )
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
    interpolated = np.full(len(observations), np.nan, dtype=float)
    interpolated[covered] = np.interp(
        survey_time[covered], base_time, base["mag_nt"].to_numpy(float)
    )
    reference = float(np.median(base["mag_nt"]))
    result = observations.copy()
    result["base_mag_nt"] = interpolated
    result["diurnal_variation_nt"] = interpolated - reference
    result["diurnal_corrected_nt"] = (
        result["platform_corrected_nt"] - result["diurnal_variation_nt"]
    )
    basis = (
        _join_unique_text(base["base_time_basis"]) if "base_time_basis" in base else "unspecified"
    )
    sources = _join_source_names(base["base_source"]) if "base_source" in base else "unspecified"
    metrics = {
        "base_cadence_s": cadence,
        "base_max_interpolation_gap_s": maximum_gap,
        "base_coverage_fraction": float(np.mean(covered)),
        "base_reference_nt": reference,
        "base_noise_nt": _robust_noise(base["mag_nt"].to_numpy(float)),
        "base_source_count": len(sources.split(";")) if sources != "unspecified" else 0,
        "base_time_basis": basis,
    }
    metrics.update(base.attrs.get("base_qc", {}))
    return result, metrics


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


def heading_diagnostic(frame) -> dict[str, float | int]:
    import pandas as pd

    heading = pd.to_numeric(frame.get("track_deg"), errors="coerce").to_numpy(float)
    magnetic = pd.to_numeric(frame.get("mag_nt"), errors="coerce").to_numpy(float)
    valid = np.isfinite(heading) & np.isfinite(magnetic)
    if valid.sum() < 100:
        return {"heading_diagnostic_rows": int(valid.sum()), "heading_diagnostic_r2": float("nan")}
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
    }


def level_lines(observations, crossovers, settings: CampaignSettings):
    """Solve additive line offsets from crossover residuals."""

    if crossovers.empty:
        return observations.copy(), {
            "levelled": False,
            "crossover_count": 0,
            "level_network_complete": False,
            "levelled_production_lines": 0,
        }
    production_lines = {str(value) for value in observations["line_id"].unique()}
    network_complete = _level_network_complete(crossovers, production_lines)
    line_ids = sorted(set(crossovers["line_a"]) | set(crossovers["line_b"]))
    lookup = {line_id: index for index, line_id in enumerate(line_ids)}
    matrix = np.zeros((len(crossovers) + 1, len(line_ids)), dtype=float)
    values = np.zeros(len(crossovers) + 1, dtype=float)
    weights = np.ones(len(crossovers) + 1, dtype=float)
    for row_index, row in enumerate(crossovers.itertuples()):
        matrix[row_index, lookup[row.line_a]] = 1.0
        matrix[row_index, lookup[row.line_b]] = -1.0
        values[row_index] = -float(row.residual_nt)
        weights[row_index] = 1.0 / max(float(getattr(row, "uncertainty_nt", 1.0)), 0.01)
    matrix[-1, :] = 1.0
    weights[-1] = 10.0
    weighted = matrix * weights[:, None]
    offsets, *_ = np.linalg.lstsq(weighted, values * weights, rcond=None)
    before = crossovers["residual_nt"].to_numpy(float)
    after = before + np.array(
        [
            offsets[lookup[a]] - offsets[lookup[b]]
            for a, b in zip(crossovers["line_a"], crossovers["line_b"], strict=True)
        ]
    )
    before_rmse = float(np.sqrt(np.mean(np.square(before))))
    after_rmse = float(np.sqrt(np.mean(np.square(after))))
    combined_uncertainty = float(np.sqrt(np.mean(np.square(crossovers["uncertainty_nt"]))))
    passed = (
        network_complete
        and production_lines.issubset(line_ids)
        and after_rmse < before_rmse
        and after_rmse <= settings.crossover_uncertainty_factor * combined_uncertainty
    )
    result = observations.copy()
    result["line_level_offset_nt"] = (
        result["line_id"]
        .map({line_id: float(offsets[index]) for line_id, index in lookup.items()})
        .fillna(0.0)
    )
    result["levelled_nt"] = result["tmi_anomaly_nt"] + result["line_level_offset_nt"]
    return result, {
        "levelled": passed,
        "crossover_count": len(crossovers),
        "level_network_complete": network_complete,
        "levelled_production_lines": len(production_lines & set(line_ids)),
        "crossover_rmse_before_nt": before_rmse,
        "crossover_rmse_after_nt": after_rmse,
        "combined_line_uncertainty_nt": combined_uncertainty,
    }


def _level_network_complete(crossovers, production_lines: set[str]) -> bool:
    if not production_lines:
        return False
    adjacency: dict[str, set[str]] = {}
    for left, right in zip(crossovers["line_a"], crossovers["line_b"], strict=True):
        left, right = str(left), str(right)
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
    if not production_lines.issubset(adjacency):
        return False
    pending = [next(iter(production_lines))]
    reached: set[str] = set()
    while pending:
        node = pending.pop()
        if node in reached:
            continue
        reached.add(node)
        pending.extend(adjacency.get(node, ()))
    return production_lines.issubset(reached)


def correct_crossover_residuals(crossovers, base, compensation_paths, settings):
    """Apply the same production corrections to both sides of each crossover."""

    import pandas as pd

    if crossovers.empty:
        return crossovers.copy()
    rows = []
    for crossover in crossovers.itertuples():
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
    corrected, supplied, _diagnostic = apply_vendor_compensation(frame, compensation_paths)
    if not supplied:
        raise MagneticCampaignError("crossover leveling requires vendor compensation")
    field = igrf14(corrected)
    corrected = pd.concat((corrected, field), axis=1)
    corrected, metrics = apply_base_correction(corrected, base, settings)
    if metrics["base_coverage_fraction"] != 1.0:
        raise MagneticCampaignError("base data do not cover all crossover times")
    corrected["tmi_anomaly_nt"] = corrected["diurnal_corrected_nt"] - corrected["igrf_total_nt"]
    pivot = corrected.pivot(index="crossover_id", columns="side", values="tmi_anomaly_nt")
    result = crossovers.copy()
    result["raw_residual_nt"] = result["residual_nt"]
    result["residual_nt"] = result["crossover_id"].map((pivot["line"] - pivot["tie"]).to_dict())
    return result
