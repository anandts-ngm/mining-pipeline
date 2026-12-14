"""GSM-19W walking-survey ingestion, correction, QA/QC, and gridding."""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import corrections, equivalent_sources, interpretation
from mining_pipeline.core.magnetics.contracts import (
    CampaignSettings,
    CampaignStatus,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.ground_readers import _locate_measurement
from mining_pipeline.core.magnetics.processing import (
    LineDetectionSettings,
    _coverage_layers,
    _fourth_difference_noise,
    _survey_axis,
)
from mining_pipeline.core.survey_lines import assign_blanking


@dataclass(frozen=True)
class GroundCampaign:
    observations: Any
    lines: Any
    coverage: Any
    grids: dict[str, np.ndarray]
    transform: Any
    metrics: dict[str, float | int | str | bool]
    gaps: tuple[str, ...]
    source_files: tuple[Path, ...]
    #: Coverage-gap polygons from the line buffers; kept so a ground-only campaign can publish them.
    coverage_gaps: Any = None
    #: The elevation each grid cell was predicted at, south row first like the grids.
    prediction_surface: Any = None
    #: How well each grid cell is measured (``interpretation.grid_support``): ``distance_m``,
    #: ``error_nt`` and the ``inferred`` cells, south row first like the grids.
    support: Any = None


#: Firmware v7 writes ``/X Y elevation nT sq …`` on line 4; v9 adds ``/UTC`` and a UTM-zone line and
#: writes ``/Easting Northing elevation nT sq … position-type …`` on line 13.
_GSM_WALKING_HEADER = re.compile(r"(?im)^/(?:X\s+Y|Easting\s+Northing)\s+elevation\s+nT\s+sq\b")
#: ``/47T`` - the UTM zone and latitude band the v9 firmware records its coordinates in.


def is_gsm_walking_survey(path: Path) -> bool:
    """Recognise a GEM GSM-19W/GW rover export from its column header and its rows.

    A file that lost its ``/Gem Systems`` banner still carries the column header, and the header
    sits on line 13 in v9 exports, so the banner is not required and 40 lines are inspected.

    The header alone is not enough to believe. An airborne survey is sometimes re-exported
    through the same GEM tooling: it copies the ``/X Y elevation nT sq ...`` line verbatim but
    writes only the columns through the time, dropping the signal quality and satellite count
    that the walking gate reads. Such a file is the flight wearing the rover's header, and
    accepting it would either abort the campaign or, if the columns happened to line up, carry
    the flight height into ground observations that are modelled a couple of metres above
    terrain. A measurement row therefore has to be found before the header is trusted, located
    by the same rule the parser uses so there is one definition of a walking row.
    """

    if path.suffix.casefold() not in {".txt", ".csv"}:
        return False
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as source:
            head = [source.readline() for _ in range(40)]
            if not _GSM_WALKING_HEADER.search("".join(head)):
                return False
            # Enough rows that a run of malformed lines after the header cannot decide it.
            body = itertools.chain(head, itertools.islice(source, 400))
            return any(_locate_measurement(line.split()) is not None for line in body)
    except OSError:
        return False


def utm_zone_epsg(zone: str) -> int:
    """EPSG code of a UTM zone-and-band label such as ``47T`` (bands N-X are northern)."""

    number = int(zone[:-1])
    if not 1 <= number <= 60:
        raise MagneticCampaignError(f"invalid UTM zone: {zone}")
    northern = zone[-1].upper() >= "N"
    return (32600 if northern else 32700) + number


def estimate_dem_vertical_alignment(
    paths: tuple[Path, ...],
    *,
    dem_path: Path | None,
    boundary,
    settings: CampaignSettings,
) -> tuple[float, dict[str, float | int | str | bool]]:
    """Estimate a DEM-to-survey vertical offset from located ground GPS elevations."""

    metrics: dict[str, float | int | str | bool] = {
        "dem_vertical_offset_applied": False,
        "dem_vertical_offset_m": 0.0,
        "dem_vertical_offset_basis": "no usable ground-to-DEM alignment",
    }
    if not paths or dem_path is None or not Path(dem_path).is_file():
        return 0.0, metrics

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

    frames = [_parse_gsm_walking_file(path, epsg=settings.target_epsg) for path in paths]
    frame = pd.concat(frames, ignore_index=True)
    usable = (
        frame["signal_quality_code"].eq(99)
        & frame["satellite_count"].ge(5)
        & frame["gps_altitude_m"].notna()
    )
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame.loc[usable].copy(),
        geometry=gpd.points_from_xy(
            frame.loc[usable, "easting_m"], frame.loc[usable, "northing_m"]
        ),
        crs=f"EPSG:{settings.target_epsg}",
    )
    if boundary is not None and not boundary.empty:
        boundary_union = boundary.to_crs(points.crs).geometry.union_all()
        points = points.loc[points.geometry.covered_by(boundary_union)].copy()
    if len(points) < 100:
        metrics["dem_ground_alignment_observations"] = len(points)
        return 0.0, metrics

    terrain_of = RasterTerrain(dem_path, epsg=settings.target_epsg, fallback=np.nan)
    terrain = terrain_of(points.geometry.x.to_numpy(float), points.geometry.y.to_numpy(float))
    delta = points["gps_altitude_m"].to_numpy(float) - terrain
    delta = delta[np.isfinite(terrain) & np.isfinite(delta)]
    if delta.size < 100:
        metrics["dem_ground_alignment_observations"] = int(delta.size)
        return 0.0, metrics

    median = float(np.median(delta))
    robust_sigma = 1.4826 * float(np.median(np.abs(delta - median)))
    q25, q75 = np.percentile(delta, (25.0, 75.0))
    iqr = float(q75 - q25)
    stable = robust_sigma <= 8.0 and iqr <= 12.0
    metrics.update(
        {
            "dem_ground_alignment_observations": int(delta.size),
            "dem_ground_offset_median_m": median,
            "dem_ground_offset_robust_sigma_m": robust_sigma,
            "dem_ground_offset_iqr_m": iqr,
            "dem_vertical_offset_applied": stable,
            "dem_vertical_offset_m": median if stable else 0.0,
            "dem_vertical_offset_basis": (
                "median ground GPS elevation minus DEM; empirical datum alignment"
                if stable
                else "ground GPS minus DEM offset was not spatially stable"
            ),
        }
    )
    return (median if stable else 0.0), metrics


#: The GSM-19 reading-quality code ``xy`` (GEM Systems, GSM-19 v7.0 instruction manual, release
#: 7.4, March 2008, section 5.4.5 "Evaluating Signal Quality"): ``x`` is the measurement time the
#: reading achieved, "a sort of gradient indicator", 9 when the full time was accomplished and 0
#: when it was too short; ``y`` is the area under the signal amplitude over that time, 9 for
#: optimal conditions and 0 for an unacceptable reading. Only 99, both at their best, is valid.
VALID_SIGNAL_QUALITY = 99
#: A reading further than this from the running median of the valid readings around it, the
#: window that many readings of its own track, is a spike. Judgement, unchanged since the first
#: walking runs: about four seconds of walking either side at one reading a second.
SPIKE_LIMIT_NT = 50.0
SPIKE_WINDOW = 11
#: The method of record's field range, the same wherever the survey lies. Judgement, unchanged
#: since the first walking runs: it holds the main field of Mongolia (about 57,000-59,000 nT)
#: with room for strong anomalies, but not a main field below 40,000 nT, as over South America
#: and the southern Atlantic (audit of 13cc647d, MAG-05).
FIXED_FIELD_RANGE_NT = (40_000.0, 80_000.0)
#: The total field a GSM-19 Overhauser magnetometer reads: 10,000 to 120,000 nT (GEM Systems,
#: GSM-19 specifications). A reading outside it is no measurement of the field.
GSM19_OPERATING_RANGE_NT = (10_000.0, 120_000.0)


def walking_field_range(raw, settings) -> dict:
    """The total-field range a walking survey's readings are screened against, and its basis.

    Under ``walking_field_range`` ``fixed`` it is :data:`FIXED_FIELD_RANGE_NT`. Under
    ``main_field`` it is the IGRF-14 total field at the median position and time of the readings
    that have both, ``walking_field_range_half_width_nt`` either side, within
    :data:`GSM19_OPERATING_RANGE_NT`; the main field changes by tens of nanotesla across a
    licence, nothing beside the half-width.
    """

    import pandas as pd

    if settings.walking_field_range == "fixed":
        low, high = FIXED_FIELD_RANGE_NT
        return {
            "method": "fixed",
            "minimum_nt": low,
            "maximum_nt": high,
            "basis": "the same range wherever the survey lies (judgement)",
        }
    known = raw[["timestamp_utc", "latitude", "longitude"]].notna().all(axis=1)
    if not known.any():
        raise MagneticCampaignError(
            "the main-field range needs readings with a position and a time"
        )
    located = raw.loc[known]
    times = pd.to_datetime(located["timestamp_utc"], utc=True, format="mixed")
    middle = pd.DataFrame(
        {
            "timestamp_utc": [times.sort_values().iloc[len(times) // 2]],
            "latitude": [float(located["latitude"].median())],
            "longitude": [float(located["longitude"].median())],
        }
    )
    main = float(corrections.igrf14(middle)["igrf_total_nt"].iloc[0])
    half = float(settings.walking_field_range_half_width_nt)
    low = max(GSM19_OPERATING_RANGE_NT[0], main - half)
    high = min(GSM19_OPERATING_RANGE_NT[1], main + half)
    return {
        "method": "main_field",
        "minimum_nt": low,
        "maximum_nt": high,
        "main_field_nt": main,
        "half_width_nt": half,
        "basis": "IGRF-14 total field at the readings' median position and time, the half-width "
        "either side, within the GSM-19's operating range of 10,000-120,000 nT",
    }


def flag_reading_quality(raw, field_range=FIXED_FIELD_RANGE_NT):
    """``raw`` (one row per walking reading, ``_track`` naming its file) with its QA flags:
    signal quality, satellites, spike, field range (``field_range``, minimum and maximum in nT,
    :func:`walking_field_range`), and ``qa_usable`` for all of them.

    A reading is judged a spike against the running median of the valid readings of its track
    alone (quality 99 and within the field range), never against readings the instrument itself
    marked as cut short or weak. Where a walker stands over a steep gradient most readings carry
    low codes and the odd one reaches 99: at Nogoon Tolgoi on 2 August 2025 (Walk_007_0802.txt)
    a two-minute stop from 10:10:02 to 10:12:08 UTC read 54,500-63,700 nT, 122 of its 127
    readings under codes 05-86 and 13 of them zero, and its five readings at 99 all read about
    62,400 nT, beside 58,400-58,540 nT on the line before. Judged among every reading the stop's
    own invalid values made the median, and its 10:10:17 reading passed into a bin of three
    readings that then held 89 % of the scalar fit's misfit.
    """

    raw["signal_quality_valid"] = raw["signal_quality_code"].eq(VALID_SIGNAL_QUALITY)
    raw["satellite_quality_valid"] = raw["satellite_count"].ge(5)
    raw["field_range_valid"] = raw["mag_nt"].between(*field_range)
    valid = raw["mag_nt"].where(raw["signal_quality_valid"] & raw["field_range_valid"])

    def running_median(values):
        kept = values.dropna()
        median = kept.rolling(SPIKE_WINDOW, center=True, min_periods=1).median()
        # An invalid reading takes the median beside it, so its own flag still says whether it
        # departs from the field there.
        return median.reindex(values.index).ffill().bfill()

    median = valid.groupby(raw["_track"], sort=False).transform(running_median)
    raw["spike_free"] = raw["mag_nt"].sub(median).abs().le(SPIKE_LIMIT_NT)
    raw["qa_usable"] = raw[
        ["signal_quality_valid", "satellite_quality_valid", "spike_free", "field_range_valid"]
    ].all(axis=1)
    return raw


def process_ground_campaign(
    paths: tuple[Path, ...],
    *,
    base,
    boundary,
    settings: CampaignSettings,
    cache_root: Path | None = None,
    terrain_of=None,
) -> GroundCampaign:
    """Reconstruct, correct and grid a GSM-19W walking survey.

    With ``terrain_of`` (the campaign terrain in the readings' vertical frame) each reading is
    modelled at the terrain plus ``settings.ground_sensor_height_m``, the sensor on its staff,
    and the grids are predicted on that same draped surface; off the terrain model a reading
    keeps its GPS altitude.
    """

    import geopandas as gpd
    import pandas as pd
    from pyproj import Transformer
    from shapely.geometry import LineString

    if not paths:
        raise MagneticCampaignError("no ground magnetic survey was supplied")
    import json

    parsed = []
    source_records = []
    seen = set()
    duplicate_rows = 0
    for path in paths:
        frame = _parse_gsm_walking_file(path, epsg=settings.target_epsg, cache_root=cache_root)
        identity = frame.attrs["normalized_source_id"]
        duplicate = identity in seen
        source_records.append(
            {
                "source": str(path),
                "source_id": identity,
                "dataset": frame.attrs["normalized_dataset"],
                "rows": len(frame),
                "disposition": "DUPLICATE_EXPORT" if duplicate else "RETAINED",
            }
        )
        if duplicate:
            duplicate_rows += len(frame)
        else:
            seen.add(identity)
            # A walker's record is one file. Files are named by day and walker, so two folders can
            # hold files of the same name; the track is the file's full path, not its name.
            frame["_track"] = str(path)
            parsed.append(frame)
    malformed_rows = int(sum(frame.attrs.get("malformed_rows", 0) for frame in parsed))
    geographic_files = {
        str(frame["source_file"].iloc[0]): int(frame.attrs["geographic_positions"])
        for frame in parsed
        if frame.attrs.get("geographic_positions")
    }
    raw = pd.concat(parsed, ignore_index=True)
    declared_zones = sorted({zone for zone in raw["declared_utm_zone"].astype(str) if zone})
    for zone in declared_zones:
        zone_epsg = utm_zone_epsg(zone)
        if zone_epsg != settings.target_epsg:
            raise MagneticCampaignError(
                f"ground survey declares UTM zone {zone} (EPSG:{zone_epsg}) but the project CRS "
                f"is EPSG:{settings.target_epsg}"
            )
    inverse = Transformer.from_crs(settings.target_epsg, 4326, always_xy=True)
    longitude, latitude = inverse.transform(raw["easting_m"], raw["northing_m"])
    raw["longitude"] = longitude
    raw["latitude"] = latitude
    field_range = walking_field_range(raw, settings)
    raw = flag_reading_quality(raw, (field_range["minimum_nt"], field_range["maximum_nt"]))
    raw = _add_motion(raw)
    ground_settings = LineDetectionSettings(
        target_epsg=settings.target_epsg,
        production_speed_min_knots=0.1,
        production_speed_max_knots=8.0,
        line_heading_tolerance_deg=35.0,
        line_min_duration_s=120.0,
        line_min_length_m=400.0,
        line_buffer_m=30.0,
    )
    frames = {
        source: group.rename(
            columns={
                "timestamp_utc": "timestamp",
                "latitude": "Latitude",
                "longitude": "Longitude",
                "gps_altitude_m": "Altitude",
                "mag_nt": "Mag",
                "track_deg": "Track",
                "speed_knots": "SpeedOverGround",
            }
        ).assign(LocationSource="G", MagValid=group["qa_usable"].astype(int).to_numpy())
        for source, group in raw.groupby("_track", sort=False)
    }
    try:
        axis = _survey_axis(frames, settings.target_epsg, ground_settings)
    except Exception as exc:
        raise MagneticCampaignError(f"ground-line reconstruction failed: {exc}") from exc
    sin_axis, cos_axis = math.sin(math.radians(axis)), math.cos(math.radians(axis))
    easting = raw["easting_m"].to_numpy(float)
    northing = raw["northing_m"].to_numpy(float)
    raw["_along_m"] = easting * sin_axis + northing * cos_axis
    raw["_cross_m"] = easting * cos_axis - northing * sin_axis
    raw["_pass"] = _label_passes(raw)
    on_pass = (
        raw["qa_usable"].to_numpy(bool)
        & raw["speed_knots"].between(0.1, 8.0).to_numpy()
        & raw["_pass"].ge(0).to_numpy()
    )
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        raw.loc[on_pass].copy(),
        geometry=gpd.points_from_xy(raw.loc[on_pass, "easting_m"], raw.loc[on_pass, "northing_m"]),
        crs=f"EPSG:{settings.target_epsg}",
    )
    boundary_union = boundary.to_crs(epsg=settings.target_epsg).geometry.union_all()
    outside = ~points.geometry.covered_by(boundary_union)
    points = points.loc[~outside].copy()
    if points.empty:
        raise MagneticCampaignError("all usable ground magnetic readings are outside the licence")

    passes = []
    for _pass, part in points.groupby("_pass", sort=False):
        part = part.sort_values("timestamp_utc")
        extent = float(part["_along_m"].max() - part["_along_m"].min())
        if len(part) < 30 or extent < ground_settings.line_min_length_m:
            continue
        passes.append((float(part["_cross_m"].median()), part["timestamp_utc"].iloc[0], part))
    if not passes:
        raise MagneticCampaignError("ground survey contains no reconstructable production lines")
    passes.sort(key=lambda item: (item[0], item[1]))
    nominal_spacing = _line_spacing(
        np.asarray([item[0] for item in passes]),
        np.asarray([len(item[2]) for item in passes], dtype=float),
        np.asarray([[item[2]["_along_m"].min(), item[2]["_along_m"].max()] for item in passes]),
    )
    # A new grid block starts where neighbouring lines are clearly further apart than the
    # survey's own line spacing: Darkhan Suujiin Khudag was walked at 100 m, Nudengiin Khar at
    # 100 m with its walkers straying tens of metres either side, other ground surveys at 50 m
    # or less. 80 m remains the floor so tight surveys keep their behaviour.
    block_gap_m = max(80.0, 2.5 * nominal_spacing) if np.isfinite(nominal_spacing) else 80.0

    line_rows: list[dict[str, Any]] = []
    retained_indices: list[int] = []
    prior_cross: float | None = None
    block = 1
    for sequence, (center, _start, part) in enumerate(passes, start=1):
        geometry = LineString((point.x, point.y) for point in part.geometry)
        extent = float(part["_along_m"].max() - part["_along_m"].min())
        spacing = float("nan") if prior_cross is None else center - prior_cross
        if prior_cross is not None and spacing > block_gap_m:
            block += 1
        line_id = f"GROUND-L{sequence:03d}"
        block_id = f"GROUND-B{block:02d}"
        points.loc[part.index, "line_id"] = line_id
        points.loc[part.index, "block_id"] = block_id
        retained_indices.extend(part.index)
        heading = axis if part["_along_m"].iloc[-1] >= part["_along_m"].iloc[0] else axis + 180.0
        line_rows.append(
            {
                "line_id": line_id,
                "block_id": block_id,
                "source_stem": ";".join(sorted(part["source_file"].unique())),
                "start_utc": part["timestamp_utc"].min().isoformat(),
                "end_utc": part["timestamp_utc"].max().isoformat(),
                "duration_s": float(
                    (part["timestamp_utc"].max() - part["timestamp_utc"].min()).total_seconds()
                ),
                "length_m": float(geometry.length),
                "straightness": float(extent / max(geometry.length, 1.0)),
                "azimuth_deg": float(heading % 360.0),
                "direction": "NESW"[int(((heading % 360.0) + 45.0) % 360.0 // 90.0)],
                "median_speed_knots": float(part["speed_knots"].median()),
                "cross_coordinate_m": center,
                "spacing_from_previous_m": spacing,
                "geometry": geometry,
            }
        )
        prior_cross = center
    points = points.loc[retained_indices].copy()
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        line_rows, geometry="geometry", crs=points.crs
    )
    if points.empty or lines.empty:
        raise MagneticCampaignError("ground survey line reconstruction retained no usable data")

    points["platform_corrected_nt"] = points["mag_nt"]
    gaps = [
        "Ground line identifiers were absent in the source; each walker's pass along the survey "
        "axis was taken as one line.",
        "No ground tie or repeat lines were identified; the ground grid is not line-levelled.",
    ]
    if geographic_files:
        gaps.append(
            f"{_listed(sorted(geographic_files))} recorded positions as WGS 84 latitude and "
            f"longitude ({sum(geographic_files.values()):,} readings); they were projected to "
            f"EPSG:{settings.target_epsg}."
        )
    if any(
        not frame.attrs.get("geographic_positions")
        and not frame["declared_utm_zone"].astype(str).str.len().gt(0).any()
        for frame in parsed
    ):
        gaps.append(
            "Not every GSM-19W header declares a UTM zone; undeclared coordinates were validated "
            "in the project CRS."
        )
    if malformed_rows:
        gaps.append(
            f"{malformed_rows} malformed GSM-19W row(s) (truncated lines or corrupted serial "
            "transfers) were skipped."
        )
    points, base_metrics = corrections.apply_optional_base_correction(points, base, settings)
    base_complete = bool(base_metrics["base_coverage_fraction"] == 1.0)
    gaps.extend(_base_gaps(base, base_metrics))
    igrf = corrections.igrf14(points)
    for column in igrf:
        points[column] = igrf[column]
    points["tmi_anomaly_nt"] = points["interpretation_field_nt"] - points["igrf_total_nt"]
    points["levelled_nt"] = points["tmi_anomaly_nt"]
    noise = points.groupby("line_id")["mag_nt"].agg(
        lambda values: _fourth_difference_noise(values.to_numpy(float))
    )
    lines["noise_1hz_nt"] = lines["line_id"].map(noise)
    points["sensor_noise_nt"] = points["line_id"].map(noise)
    base_noise = float(base_metrics.get("base_noise_nt", 1.0))
    if not np.isfinite(base_noise):
        base_noise = 1.0
    points["uncertainty_nt"] = corrections.observation_uncertainty(
        points, base_nt=base_noise, level_nt=0.0
    )
    points["uncertainty_basis"] = np.select(
        (
            ~points["diurnal_correction_applied"],
            np.asarray(points.get("diurnal_gap_uncertainty_nt", np.zeros(len(points))), float)
            > 0.0,
        ),
        (
            "sensor/base noise, 1 nT model proxy and the RMS diurnal variation of the base records",
            "sensor/base noise, 1 nT model proxy and the measured error of bridging a base gap",
        ),
        default="sensor/base noise and 1 nT model proxy",
    )
    points.attrs["position_error"] = _position_error(points, nominal_spacing, settings)
    lines, blanking = assign_blanking(
        lines,
        configured_m=settings.grid_blanking_distance_m,
        floor_m=ground_settings.line_buffer_m,
    )
    coverage, coverage_gaps = _coverage_layers(lines, boundary_union, ground_settings, blanking)
    corrected_by_block = points.groupby("block_id")["diurnal_correction_applied"].mean()
    fraction = coverage["block_id"].map(corrected_by_block)
    coverage["coverage_status"] = np.select(
        (fraction.eq(1), fraction.gt(0)),
        ("GROUND_BASE_CORRECTED_PROVISIONAL", "GROUND_BASE_PARTIAL_PROVISIONAL"),
        default="GROUND_BASE_UNAVAILABLE_PROVISIONAL",
    )
    if terrain_of is not None:
        terrain = np.asarray(
            terrain_of(points["easting_m"].to_numpy(float), points["northing_m"].to_numpy(float)),
            dtype=float,
        )
        points[equivalent_sources.READING_ELEVATION] = np.where(
            np.isfinite(terrain),
            terrain + float(settings.ground_sensor_height_m),
            points["gps_altitude_m"].to_numpy(float),
        )
    grid_settings = replace(settings, line_buffer_m=30.0, inversion_mode="off")
    grids, transform, _cv_rows, grid_metrics, surface, support = (
        interpretation.build_interpretation_grids(
            points,
            lines,
            coverage,
            grid_settings,
            induced_magnetization_supported=False,
            terrain_of=terrain_of,
            clearance_m=float(settings.ground_sensor_height_m),
        )
    )

    comparable = points[["instrument_corrected_nt", "diurnal_corrected_nt"]].dropna()
    correction_offset = float("nan")
    correction_rmse = float("nan")
    if not comparable.empty:
        difference = comparable["instrument_corrected_nt"] - comparable["diurnal_corrected_nt"]
        correction_offset = float(difference.median())
        correction_rmse = float(np.sqrt(np.mean((difference - correction_offset) ** 2)))
    metrics: dict[str, float | int | str | bool] = {
        "source_records": int(len(raw)),
        "duplicate_export_rows": duplicate_rows,
        "normalized_sources": json.dumps(source_records),
        "malformed_rows_skipped": malformed_rows,
        "signal_quality_99_records": int(raw["signal_quality_valid"].sum()),
        "satellite_quality_records": int(
            (raw["signal_quality_valid"] & raw["satellite_quality_valid"]).sum()
        ),
        "spike_free_records": int(raw["qa_usable"].sum()),
        "field_range": json.dumps(field_range),
        "outside_field_range_records": int((~raw["field_range_valid"]).sum()),
        "retained_line_observations": int(len(points)),
        "igrf_height_basis": json.dumps(points["igrf_height_basis"].value_counts().to_dict()),
        "reconstructed_lines": int(len(lines)),
        "survey_axis_deg": float(axis),
        "walking_passes": int(raw.loc[raw["_pass"].ge(0), "_pass"].nunique()),
        "declared_utm_zones": ",".join(declared_zones) or "none",
        "geographic_position_files": json.dumps(geographic_files, sort_keys=True),
        "line_spacing_nominal_m": nominal_spacing,
        "block_gap_threshold_m": block_gap_m,
        "grid_blocks": int(lines["block_id"].nunique()),
        "outside_licence_removed": int(outside.sum()),
        "coverage_area_ha": float(coverage.geometry.area.sum() / 10_000.0),
        "instrument_correction_offset_nt": correction_offset,
        "instrument_correction_residual_rmse_nt": correction_rmse,
        "status": CampaignStatus.PROVISIONAL_NON_SCORING.value,
        "stage": "BASE_CORRECTED" if base_complete else "QA_VALID",
        **base_metrics,
        **{f"grid_{key}": value for key, value in grid_metrics.items()},
        "grid_blanking_by_block": json.dumps(blanking, sort_keys=True),
        "position_error": json.dumps(points.attrs["position_error"], sort_keys=True),
    }
    points = points.drop(columns=["_pass", "_along_m", "_cross_m", "_track"], errors="ignore")
    return GroundCampaign(
        observations=points,
        lines=lines,
        coverage=coverage,
        grids=grids,
        transform=transform,
        metrics=metrics,
        gaps=tuple(gaps),
        source_files=paths,
        coverage_gaps=coverage_gaps,
        prediction_surface=surface,
        support=support,
    )


def _base_gaps(base, base_metrics: dict) -> list[str]:
    """What the base correction left uncorrected or bridged, as the run's gap sentences."""

    if base is None or base.empty:
        return ["No contemporaneous base record was supplied for the ground survey."]
    gaps = []
    if base_metrics["base_coverage_fraction"] != 1.0:
        gaps.append(
            f"{base_metrics['base_gap_observations']:,} walking reading(s) lie outside the base "
            "record or across a gap in it too wide to bridge. They keep the measured field "
            "(shifted by the datum less the station's typical field where one fixed station is "
            "declared) and carry the base field's RMS variation about its levels "
            f"({base_metrics['base_gap_uncertainty_nt']:.2f} nT) as an uncertainty of their own, "
            "which weights them down in the gridding fit."
        )
    if base_metrics.get("base_bridged_observations"):
        gaps.append(
            f"{base_metrics['base_bridged_observations']:,} walking reading(s) fall in gaps of up "
            f"to {base_metrics['base_bridged_max_gap_s']:.0f} s within one base record; the base "
            "field was interpolated linearly across each gap, whose error measured on the "
            "record's own unbroken stretches (at most "
            f"{base_metrics['base_bridge_uncertainty_max_nt']:.2f} nT RMS) they carry as an "
            "uncertainty."
        )
    return gaps


def _position_error(points, spacing: float, settings: CampaignSettings) -> dict:
    """The walking readings' position error measured from their own repeats
    (``repeat_pairs.position_error``), where the settings ask for it, on the bins the inversion
    draws: half the line spacing, 5 to 25 m. Only readings a base record corrected take part,
    since one outside every record keeps the diurnal variation of its moment."""

    if not settings.inversion_position_error_estimate:
        return {"status": "NOT_REQUESTED"}
    from .corrections import epoch_seconds
    from .repeat_pairs import plane_gradients, position_error

    bin_m = float(np.clip(spacing / 2.0, 5.0, 25.0)) if np.isfinite(spacing) else 25.0
    x = points["easting_m"].to_numpy(float)
    y = points["northing_m"].to_numpy(float)
    values = points["levelled_nt"].where(points["diurnal_correction_applied"]).to_numpy(float)
    record = position_error(
        x,
        y,
        values,
        epoch_seconds(points["timestamp_utc"]),
        plane_gradients(x, y, values, bin_m),
        basis_scale=f"each {bin_m:g} m bin's readings: a plane where they spread across their "
        "line, else their along-line slope times the square root of two",
    )
    return {**record, "bin_m": bin_m}


def _parse_gsm_walking_file(path: Path, *, epsg: int | None = None, cache_root: Path | None = None):
    """One walking file's readings, every position in projected metres.

    A file whose GPS wrote WGS 84 latitude and longitude (``ground_readers._locate_measurement``)
    is projected to ``epsg``, the survey's CRS; such a file needs it, and says so where it is not
    given. ``geographic_positions`` counts the readings projected.
    """

    from .ground_normalization import normalize_ground

    data = normalize_ground(path, cache_root=cache_root)
    frame = data.frame("observations")
    geographic = frame["easting_m"].isna() & frame["latitude_deg"].notna()
    if geographic.any():
        if epsg is None:
            raise MagneticCampaignError(
                f"ground file {path.name} records latitude and longitude, which need the "
                "survey's CRS to be projected to"
            )
        from pyproj import Transformer

        forward = Transformer.from_crs(4326, epsg, always_xy=True)
        easting, northing = forward.transform(
            frame.loc[geographic, "longitude_deg"].to_numpy(float),
            frame.loc[geographic, "latitude_deg"].to_numpy(float),
        )
        frame.loc[geographic, "easting_m"] = easting
        frame.loc[geographic, "northing_m"] = northing
    frame = frame.drop(columns=["latitude_deg", "longitude_deg"])
    frame["source_file"] = data.manifest["source_name"] if path.is_dir() else path.name
    frame.attrs["normalized_dataset"] = str(data.directory)
    frame.attrs["normalized_source_id"] = data.manifest["dependency"]["source_id"]
    frame.attrs["geographic_positions"] = int(geographic.sum())
    # Counted from the verified rejected records, not taken from a recorded attribute.
    frame.attrs["malformed_rows"] = len(data.tables["rejected_records"])
    return frame


def _listed(names: list[str]) -> str:
    """Names in a sentence: up to three in full, else the first three and how many more."""

    if len(names) > 3:
        return f"{', '.join(names[:3])} and {len(names) - 3} more file(s)"
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _add_motion(frame):
    import pandas as pd

    parts = []
    for _track, part in frame.groupby("_track", sort=False):
        part = part.sort_values("timestamp_utc").copy()
        delta_seconds = part["timestamp_utc"].diff().dt.total_seconds()
        distance = np.hypot(part["easting_m"].diff(), part["northing_m"].diff())
        part["speed_knots"] = distance.div(delta_seconds).mul(1.943844)
        dx = part["easting_m"].shift(-2) - part["easting_m"].shift(2)
        dy = part["northing_m"].shift(-2) - part["northing_m"].shift(2)
        part["track_deg"] = np.degrees(np.arctan2(dx, dy)) % 360.0
        parts.append(part)
    return pd.concat(parts).sort_index()


#: A walker's pass along a line ends where the net movement along the survey axis reverses.
#: The movement is the change of the along-axis coordinate across this window, so a stagger of
#: a few metres back and forth does not end the pass.
_PASS_WINDOW_S = 60.0
#: Less net along-axis movement than this across the window is a pause, a detour round an
#: obstacle, a crossing to the next line or a turn, not progress along the line. It is a slow
#: walk (about 0.17 m/s): at Nudengiin Khar 20 m left out 19 % of the moving readings, walkers
#: picking their way over rough ground, against 6 % at 10 m.
_PASS_MIN_NET_M = 10.0
#: A pause or detour of up to this long, after which the walker carries on the same way, stays
#: in the pass; a longer one, or a turn back, ends it.
_PASS_MAX_PAUSE_S = 300.0
#: A gap in the record longer than this ends the pass.
_PASS_MAX_GAP_S = 60.0


def _label_passes(raw) -> np.ndarray:
    """Number each walker's passes along the survey axis; -1 for readings in no pass.

    A GSM-19W file carries no line numbers, and walkers stray tens of metres either side of the
    line they walk, so a line is neither a straight run of readings nor a band of positions. It
    is one pass: the walker sets off along the line and keeps going the same way until turning
    back for the next one. Readings taken while turning, crossing to the next line or standing
    longer than a pause belong to no pass.
    """

    labels = np.full(len(raw), -1, dtype=np.int64)
    position = {index: row for row, index in enumerate(raw.index)}
    next_label = 0
    for _track, part in raw.groupby("_track", sort=False):
        part = part.sort_values("timestamp_utc")
        seconds = (part["timestamp_utc"] - part["timestamp_utc"].iloc[0]).dt.total_seconds()
        times = seconds.to_numpy(float)
        along = part["_along_m"].to_numpy(float)
        net = np.interp(times + _PASS_WINDOW_S / 2.0, times, along) - np.interp(
            times - _PASS_WINDOW_S / 2.0, times, along
        )
        direction = np.where(net >= _PASS_MIN_NET_M, 1, np.where(net <= -_PASS_MIN_NET_M, -1, 0))
        gap = np.r_[False, np.diff(times) > _PASS_MAX_GAP_S]
        local = np.full(len(part), -1, dtype=np.int64)
        current_direction = 0
        last_moving = -1
        for row in range(len(part)):
            if gap[row]:
                current_direction = 0
            if direction[row] == 0:
                continue
            if (
                direction[row] == current_direction
                and times[row] - times[last_moving] <= _PASS_MAX_PAUSE_S
            ):
                local[last_moving : row + 1] = next_label - 1
            else:
                current_direction = int(direction[row])
                local[row] = next_label
                next_label += 1
            last_moving = row
        labels[[position[index] for index in part.index]] = local
    return labels


#: Passes within this distance across the axis whose stretches along it overlap are one walked
#: area; each area keeps its own line positions.
_AREA_REACH_M = 300.0


def _line_spacing(centres: np.ndarray, weights: np.ndarray, along: np.ndarray) -> float:
    """The survey's line spacing, read from where its passes lie across the survey axis.

    ``centres`` are the passes' median cross-axis positions, ``weights`` their reading counts
    and ``along`` their (start, end) along the axis. Passes walked along one line scatter about
    it as the walker strays, so the gaps between neighbouring pass centres are not the spacing.
    The spacing is the period at which the centres line up. Their weighted phase coherence is
    computed within each walked area, because separate areas lay their lines out from different
    origins (Nergui Undur's 50 m areas sit 25 m out of step), and the areas' coherences are
    added. An area counts only for periods up to half its width, since any narrow set of lines
    lines up at a period wider than itself, and only periods that areas holding half the
    readings count for are considered. The longest period from 10 to 500 m that is a local peak
    within 90 % of the strongest is taken, because a regular survey also lines up at half or a
    third of its spacing. Where no period lines the centres up (an irregular survey), the median
    gap between clusters of centres within 15 m is used instead.
    """

    finite = np.isfinite(centres)
    centres, weights, along = centres[finite], weights[finite], along[finite]
    if centres.size < 2:
        return float("nan")
    clusters = _cluster_centers(centres, tolerance=15.0)
    fallback = float(np.median(np.diff(clusters))) if clusters.size > 1 else float("nan")
    periods = np.arange(10.0, 500.25, 0.25)
    total = np.zeros(periods.size)
    counted = np.zeros(periods.size)
    contributing: list[np.ndarray] = []
    areas = _walked_areas(centres, along)
    for area in np.unique(areas):
        members = areas == area
        if members.sum() < 3:
            continue
        usable = periods <= np.ptp(centres[members]) / 2.0
        if not usable.any():
            continue
        phases = np.exp(2j * np.pi * centres[members, None] / periods[None, usable])
        total[usable] += np.abs(weights[members] @ phases)
        counted[usable] += weights[members].sum()
        contributing.append(weights[members])
    covered = counted >= 0.5 * weights.sum()
    if not covered.any():
        return fallback
    coherence = np.where(covered, total / np.maximum(counted, 1e-12), -np.inf)
    padded = np.r_[-np.inf, coherence, -np.inf]
    peaks = covered & (coherence >= padded[:-2]) & (coherence >= padded[2:])
    strongest = float(coherence[peaks].max()) if peaks.any() else 0.0
    counts = np.concatenate(contributing)
    effective = counts.sum() ** 2 / float(np.sum(counts**2))
    if strongest < 3.0 / math.sqrt(effective):
        return fallback
    return float(periods[peaks & (coherence >= 0.9 * strongest)].max())


def _walked_areas(centres: np.ndarray, along: np.ndarray) -> np.ndarray:
    """Group passes into walked areas: passes within ``_AREA_REACH_M`` across the axis whose
    stretches along it overlap are joined, and the groups are the connected sets."""

    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import connected_components

    near = np.abs(centres[:, None] - centres[None, :]) <= _AREA_REACH_M
    overlap = np.maximum(along[:, None, 0], along[None, :, 0]) < np.minimum(
        along[:, None, 1], along[None, :, 1]
    )
    _count, labels = connected_components(csr_matrix(near & overlap), directed=False)
    return labels


def _cluster_centers(values: np.ndarray, *, tolerance: float) -> np.ndarray:
    clusters: list[list[float]] = []
    for value in sorted(float(item) for item in values if np.isfinite(item)):
        if not clusters or value - float(np.mean(clusters[-1])) > tolerance:
            clusters.append([value])
        else:
            clusters[-1].append(value)
    if not clusters:
        raise MagneticCampaignError("ground-line reconstruction produced no cross-line centers")
    return np.asarray([np.mean(cluster) for cluster in clusters], dtype=float)
