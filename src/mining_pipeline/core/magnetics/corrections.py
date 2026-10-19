"""Geomagnetic, platform, diurnal and line-level corrections."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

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
    noise, the levelling residual and 1 nT for the main-field model. The reading's own error is
    the larger of the uncertainty recorded with the measurement and the line's estimated sensor
    noise. Both describe the same instrument error, so they are not added, and processing can
    only make a recorded measurement less certain, never more.
    """
    estimated = np.nan_to_num(observations["sensor_noise_nt"].to_numpy(float), nan=1.0)
    recorded = recorded_measurement_uncertainty(observations)
    reading = np.fmax(recorded, estimated)
    return np.sqrt(reading**2 + base_nt**2 + level_nt**2 + 1.0**2)


def recorded_measurement_uncertainty(observations) -> np.ndarray:
    """The uncertainty a source recorded for each reading; NaN where it recorded none."""
    count = len(observations)
    recorded = np.asarray(
        observations.get("measurement_uncertainty_nt", np.full(count, np.nan)), dtype=float
    )
    return np.where(np.isfinite(recorded) & (recorded > 0), recorded, np.nan)


def parse_base_files(paths: tuple[Path, ...]):
    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_value

    from .ground_normalization import base_date_parameters

    frames = []
    sources = {}
    set_aside: list[dict] = []
    read_by_digest: dict[str, Path] = {}
    invalid: dict[str, int] = {}
    retained: dict[str, int] = {}
    content_groups: dict[str, list[Path]] = {}
    source_hashes: dict[str, str] = {}
    for path in sorted(paths):
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        identity = sha256_value({"source": digest, **base_date_parameters(path)})
        content_groups.setdefault(identity, []).append(path)
        source_hashes[identity] = digest
    for identity, copies in content_groups.items():
        path = copies[0]
        try:
            frame = _read_base_file(path, pd)
            if not {"timestamp_utc", "mag_nt"}.issubset(frame.columns):
                raise MagneticCampaignError(
                    f"base file {path.name} must contain timestamp_utc and mag_nt"
                )
        except MagneticCampaignError as exc:
            # A base file that cannot be read or placed in time is set aside with its reason, so
            # the bases that can be read still correct the survey; only when none can does the
            # campaign stop.
            set_aside.append(
                {
                    "paths": [str(item.resolve()) for item in copies],
                    "source_sha256": source_hashes[identity],
                    "reason": str(exc),
                }
            )
            continue
        read_by_digest.setdefault(source_hashes[identity], path)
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
            "date_interpretation": base_date_parameters(path),
            "normalized_dataset": frame.attrs.get("normalized_dataset"),
            "invalid_records": invalid[identity],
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
        "base_sources_rejected": len(set_aside),
        "base_sources_without_valid_records": json.dumps(unusable_sources),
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
    from .ground_normalization import normalize_base

    data = normalize_base(path)
    frame = data.frame("observations")
    frame.attrs["normalized_dataset"] = str(data.directory)
    return frame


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
    result["interpretation_field_nt"] = result["diurnal_corrected_nt"].fillna(
        result["platform_corrected_nt"]
    )
    metrics["base_corrected_observations"] = int(result["diurnal_correction_applied"].sum())
    metrics["base_uncorrected_observations"] = int((~result["diurnal_correction_applied"]).sum())
    return result, metrics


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
    solved, *_ = np.linalg.lstsq(weighted, values * weights, rcond=None)
    offsets = {line_id: float(solved[index]) for line_id, index in lookup.items()}
    result["line_level_offset_nt"] = result["line_id"].map(offsets).fillna(0.0)
    result["levelled_nt"] = result["tmi_anomaly_nt"] + result["line_level_offset_nt"]
    return result, offsets


def crossover_residuals_after(crossovers, offsets) -> np.ndarray:
    """Each crossover's residual once both of its lines carry their offsets."""

    return crossovers["residual_nt"].to_numpy(float) + np.array(
        [
            offsets.get(line, 0.0) - offsets.get(tie, 0.0)
            for line, tie in zip(crossovers["line_a"], crossovers["line_b"], strict=True)
        ],
        dtype=float,
    )


def rms(values) -> float:
    values = np.asarray(values, dtype=float)
    return float(np.sqrt(np.mean(np.square(values)))) if values.size else float("nan")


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


LEVEL_ACCEPTED = "accepted"
LEVEL_PARTLY_ACCEPTED = "partly_accepted"
LEVEL_REJECTED = "rejected"
LEVEL_NOT_LEVELLED = "not_levelled"
LEVEL_UNTIED = "untied"


def network_parts(crossovers) -> list[list[str]]:
    """The lines of each connected part of the crossover network, largest part first."""

    adjacency: dict[str, set[str]] = {}
    for left, right in zip(crossovers["line_a"], crossovers["line_b"], strict=True):
        left, right = str(left), str(right)
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
    parts: list[list[str]] = []
    reached: set[str] = set()
    for start in sorted(adjacency):
        if start in reached:
            continue
        part: set[str] = set()
        pending = [start]
        while pending:
            node = pending.pop()
            if node not in part:
                part.add(node)
                pending.extend(adjacency[node])
        reached |= part
        parts.append(sorted(part))
    return sorted(parts, key=lambda part: (-len(part), part[0]))


def levelling_verdicts(crossovers, lines, *, uncertainty_factor: float):
    """Each line's place in the levelling network and each survey block's verdict.

    ``crossovers`` are the levelling evidence, with ``residual_after_nt`` (the misfit left in the
    delivered field) and the uncertainty terms of :func:`add_height_uncertainty`. ``lines``
    carries ``line_id`` and ``block_id``. A crossover belongs to the block of its production
    line (``line_a``).

    A block whose crossovers keep a misfit within ``uncertainty_factor`` times their RMS
    uncertainty is accepted when one connected network ties every one of its lines. It is
    partly accepted when some lines are untied, or when its network falls into parts that no
    crossover joins: each such line and each part keeps its own mean level, so the levels
    between them are the survey's own. A misfit beyond the tolerance rejects the block, and a
    block no crossover reaches is not levelled.

    Returns ``(line_status, blocks)``: a frame indexed by ``line_id`` with ``level_status``
    (accepted, rejected or untied), ``level_network_part`` (0 when untied) and
    ``level_crossovers``, and one record per block.
    """

    import pandas as pd

    if crossovers.empty:
        crossovers = pd.DataFrame(columns=["line_a", "line_b"])
    parts = network_parts(crossovers)
    part_of = {line: index for index, part in enumerate(parts, start=1) for line in part}
    block_of = dict(zip(lines["line_id"].astype(str), lines["block_id"].astype(str), strict=True))
    production = crossovers["line_a"].astype(str)
    ties = crossovers["line_b"].astype(str)
    crossover_block = production.map(block_of).fillna(ties.map(block_of))
    counts = pd.concat([production, ties]).value_counts()
    blocks = []
    verdict_of: dict[str, str] = {}
    for block_id, block_lines in lines.groupby(lines["block_id"].astype(str), sort=True):
        identifiers = sorted(block_lines["line_id"].astype(str))
        own = crossover_block.eq(block_id).to_numpy()
        evidence = crossovers.loc[own]
        untied = [line for line in identifiers if line not in part_of]
        block_parts = sorted({part_of[line] for line in identifiers if line in part_of})
        record = {
            "block_id": block_id,
            "crossovers": len(evidence),
            "lines": len(identifiers),
            "tied_lines": len(identifiers) - len(untied),
            "untied_lines": untied,
            "network_parts": len(block_parts),
            "part_ties": [
                sorted(set(ties[own][production[own].map(part_of).eq(part)]))
                for part in block_parts
            ],
            "rms_before_nt": rms(finite_column(evidence, "residual_nt")),
            "rms_after_nt": rms(finite_column(evidence, "residual_after_nt")),
            "uncertainty_rms_nt": rms(finite_column(evidence, "uncertainty_nt")),
            "noise_uncertainty_rms_nt": rms(finite_column(evidence, "noise_uncertainty_nt")),
            "height_uncertainty_rms_nt": rms(finite_column(evidence, "height_uncertainty_nt")),
        }
        record["tolerance_nt"] = uncertainty_factor * record["uncertainty_rms_nt"]
        if evidence.empty:
            verdict = LEVEL_NOT_LEVELLED
        elif not record["rms_after_nt"] <= record["tolerance_nt"]:
            verdict = LEVEL_REJECTED
        elif untied or len(block_parts) > 1:
            verdict = LEVEL_PARTLY_ACCEPTED
        else:
            verdict = LEVEL_ACCEPTED
        record["verdict"] = verdict
        verdict_of[block_id] = verdict
        blocks.append(record)
    identifiers = lines["line_id"].astype(str).tolist()
    passed = [
        verdict_of[block_of[line]] in {LEVEL_ACCEPTED, LEVEL_PARTLY_ACCEPTED}
        for line in identifiers
    ]
    status = pd.DataFrame(
        {
            "level_status": [
                LEVEL_UNTIED
                if line not in part_of
                else (LEVEL_ACCEPTED if accepted else LEVEL_REJECTED)
                for line, accepted in zip(identifiers, passed, strict=True)
            ],
            "level_network_part": [part_of.get(line, 0) for line in identifiers],
            "level_crossovers": [int(counts.get(line, 0)) for line in identifiers],
        },
        index=pd.Index(identifiers, name="line_id"),
    )
    return status, blocks


def finite_column(frame, column: str) -> np.ndarray:
    """The finite values of ``column``; none when the frame does not carry it."""

    values = frame[column].to_numpy(float) if column in frame else np.array([], dtype=float)
    return values[np.isfinite(values)]


def campaign_level_verdict(blocks) -> str:
    """One verdict for the survey from its blocks' verdicts."""

    verdicts = {block["verdict"] for block in blocks}
    if LEVEL_REJECTED in verdicts:
        return LEVEL_REJECTED
    if not verdicts or verdicts == {LEVEL_NOT_LEVELLED}:
        return LEVEL_NOT_LEVELLED
    if verdicts == {LEVEL_ACCEPTED}:
        return LEVEL_ACCEPTED
    return LEVEL_PARTLY_ACCEPTED


def correct_crossover_residuals(crossovers, base, compensation_paths, settings):
    """Apply the same production corrections to both sides of each crossover.

    Vendor platform compensation is applied when it was supplied and otherwise left out, as it
    is from the readings themselves: the residual then compares the two sides exactly as the
    levelled observations will be compared.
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
    field = igrf14(corrected)
    corrected = pd.concat((corrected, field), axis=1)
    corrected, metrics = apply_base_correction(corrected, base, settings)
    if metrics["base_coverage_fraction"] != 1.0:
        raise MagneticCampaignError("base data do not cover all crossover times")
    corrected["tmi_anomaly_nt"] = corrected["diurnal_corrected_nt"] - corrected["igrf_total_nt"]
    pivot = corrected.pivot(index="crossover_id", columns="side", values="tmi_anomaly_nt")
    updated = result["crossover_id"].map((pivot["line"] - pivot["tie"]).to_dict())
    result.loc[updated.notna(), "residual_nt"] = updated.dropna()
    result["production_corrections_applied"] = updated.notna()
    return result
