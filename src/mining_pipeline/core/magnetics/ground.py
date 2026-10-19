"""GSM-19W walking-survey ingestion, correction, QA/QC, and gridding."""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import corrections, interpretation
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.ground_readers import _locate_measurement
from mining_pipeline.core.magnetics.processing import (
    LineDetectionSettings,
    _coverage_layers,
    _detect_production_lines,
    _fourth_difference_noise,
    _survey_axis,
    blanking_distances,
    measured_line_spacing,
)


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


#: Firmware v7 writes ``/X Y elevation nT sq …`` on line 4; v9 adds ``/UTC`` and a UTM-zone line and
#: writes ``/Easting Northing elevation nT sq … position-type …`` on line 13.
_GSM_WALKING_HEADER = re.compile(r"(?im)^/(?:X\s+Y|Easting\s+Northing)\s+elevation\s+nT\s+sq\b")
#: ``/47T`` - the UTM zone and latitude band the v9 firmware records its coordinates in.


def scene_overlays(coverage, lines=None, bounds=None) -> list[dict[str, Any]]:
    """The walked ground as one outline set for the 3-D scene, a class per block.

    The scene draws the walking survey's field as a drape, but a drape stops where the readings
    stop and a reader cannot tell that edge from a gap in the colour. The coverage outline says
    plainly which ground was walked, and on which day, beside the flight coverage.
    """

    if coverage is None or not len(coverage):
        return []
    import pandas as pd
    from shapely.geometry import box

    window = None
    if bounds is not None:
        xmin, ymin, xmax, ymax = (float(v) for v in bounds)
        pad = 0.1 * max(xmax - xmin, ymax - ymin)
        window = box(xmin - pad, ymin - pad, xmax + pad, ymax + pad)

    walked: dict[str, str] = {}
    if lines is not None and len(lines) and "block_id" in getattr(lines, "columns", ()):
        for block_id, frame in lines.groupby("block_id"):
            days = (
                pd.to_datetime(frame["start_utc"], errors="coerce", utc=True).dropna()
                if "start_utc" in frame.columns
                else pd.Series(dtype="datetime64[ns, UTC]")
            )
            if len(days):
                first, last = days.min().date(), days.max().date()
                walked[str(block_id)] = f"{first}" + (f" to {last}" if last != first else "")

    rings: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for record in coverage.to_dict("records"):
        geometry = record.get("geometry")
        if geometry is None or geometry.is_empty:
            continue
        if window is not None:
            if not geometry.intersects(window):
                continue
            geometry = geometry.intersection(window)
        key = str(record.get("block_id") or "walked")
        for ring in _scene_rings(geometry.simplify(4.0, preserve_topology=True)):
            if len(ring) >= 2:
                rings.append({"cls": key, "pts": [[float(x), float(y)] for x, y in ring]})
        counts[key] = counts.get(key, 0) + 1
    if not rings:
        return []
    keys = sorted(counts)
    return [
        {
            "name": "Ground walking survey (GEM GSM-19W)",
            "title": "Where the walking magnetometer went, by block and day",
            "classes": [
                {
                    "key": key,
                    "label": key.removeprefix("GROUND-")
                    + (f" - walked {walked[key]}" if key in walked else ""),
                    "colour": [0.00, 0.75, 0.95],
                    "count": counts[key],
                }
                for key in keys
            ],
            "rings": rings,
        }
    ]


def _scene_rings(geometry):
    """Exterior rings of a polygon or multipolygon as coordinate lists."""

    kind = geometry.geom_type
    if kind == "Polygon":
        return [list(geometry.exterior.coords)]
    if kind in {"MultiPolygon", "GeometryCollection"}:
        rings = []
        for part in geometry.geoms:
            rings.extend(_scene_rings(part))
        return rings
    return []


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

    frames = [_parse_gsm_walking_file(path) for path in paths]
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
        frame = _parse_gsm_walking_file(path, cache_root=cache_root)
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
            parsed.append(frame)
    malformed_rows = int(sum(frame.attrs.get("malformed_rows", 0) for frame in parsed))
    raw = pd.concat(parsed, ignore_index=True)
    declared_zones = sorted({zone for zone in raw["declared_utm_zone"].astype(str) if zone})
    for zone in declared_zones:
        zone_epsg = utm_zone_epsg(zone)
        if zone_epsg != settings.target_epsg:
            raise MagneticCampaignError(
                f"ground survey declares UTM zone {zone} (EPSG:{zone_epsg}) but the project CRS "
                f"is EPSG:{settings.target_epsg}"
            )
    raw["signal_quality_valid"] = raw["signal_quality_code"].eq(99)
    raw["satellite_quality_valid"] = raw["satellite_count"].ge(5)
    rolling_median = raw.groupby("source_file", sort=False)["mag_nt"].transform(
        lambda values: values.rolling(11, center=True, min_periods=1).median()
    )
    raw["spike_free"] = raw["mag_nt"].sub(rolling_median).abs().le(50.0)
    raw["field_range_valid"] = raw["mag_nt"].between(40_000.0, 80_000.0)
    raw["qa_usable"] = raw[
        [
            "signal_quality_valid",
            "satellite_quality_valid",
            "spike_free",
            "field_range_valid",
        ]
    ].all(axis=1)

    inverse = Transformer.from_crs(settings.target_epsg, 4326, always_xy=True)
    longitude, latitude = inverse.transform(raw["easting_m"], raw["northing_m"])
    raw["longitude"] = longitude
    raw["latitude"] = latitude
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
        for source, group in raw.groupby("source_file", sort=False)
    }
    try:
        axis = _survey_axis(frames, settings.target_epsg, ground_settings)
        seed_lines = _detect_production_lines(frames, axis, settings.target_epsg, ground_settings)
    except Exception as exc:
        raise MagneticCampaignError(f"ground-line reconstruction failed: {exc}") from exc
    if seed_lines.empty:
        raise MagneticCampaignError("ground survey contains no reconstructable production lines")
    centers = _cluster_centers(seed_lines["cross_coordinate_m"].to_numpy(float), tolerance=15.0)

    along = raw["easting_m"].to_numpy(float) * math.sin(math.radians(axis)) + raw[
        "northing_m"
    ].to_numpy(float) * math.cos(math.radians(axis))
    cross = raw["easting_m"].to_numpy(float) * math.cos(math.radians(axis)) - raw[
        "northing_m"
    ].to_numpy(float) * math.sin(math.radians(axis))
    nearest = np.abs(cross[:, None] - centers[None, :]).argmin(axis=1)
    distance = np.abs(cross - centers[nearest])
    axial_delta = np.abs(((raw["track_deg"].to_numpy(float) - axis + 90.0) % 180.0) - 90.0)
    assigned = (
        raw["qa_usable"].to_numpy(bool)
        & raw["speed_knots"].between(0.1, 8.0).to_numpy()
        & (axial_delta <= 45.0)
        & (distance <= 22.0)
    )
    raw["_line_index"] = np.where(assigned, nearest, -1)
    raw["_along_m"] = along
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        raw.loc[assigned].copy(),
        geometry=gpd.points_from_xy(
            raw.loc[assigned, "easting_m"], raw.loc[assigned, "northing_m"]
        ),
        crs=f"EPSG:{settings.target_epsg}",
    )
    boundary_union = boundary.to_crs(epsg=settings.target_epsg).geometry.union_all()
    outside = ~points.geometry.covered_by(boundary_union)
    points = points.loc[~outside].copy()
    if points.empty:
        raise MagneticCampaignError("all usable ground magnetic readings are outside the licence")

    # A new grid block starts where the gap between neighbouring lines is clearly wider than the
    # survey's own line spacing. The spacing is read from the reconstructed line centres because
    # the GSM-19W export does not declare it: Darkhan Suujiin Khudag was walked at 100 m, other
    # ground surveys at 50 m or less. 80 m remains the floor so tight surveys keep their behaviour.
    center_spacings = np.diff(centers)
    nominal_spacing = float(np.median(center_spacings)) if center_spacings.size else float("nan")
    block_gap_m = max(80.0, 2.5 * nominal_spacing) if np.isfinite(nominal_spacing) else 80.0

    line_rows: list[dict[str, Any]] = []
    retained_indices: list[int] = []
    prior_cross: float | None = None
    block = 1
    for sequence, line_index in enumerate(sorted(points["_line_index"].unique()), start=1):
        part = points.loc[points["_line_index"].eq(line_index)].sort_values("_along_m")
        if len(part) < 30:
            continue
        geometry = LineString((point.x, point.y) for point in part.geometry)
        direct = math.hypot(
            part.geometry.iloc[-1].x - part.geometry.iloc[0].x,
            part.geometry.iloc[-1].y - part.geometry.iloc[0].y,
        )
        if direct < 400.0:
            continue
        center = float(centers[int(line_index)])
        spacing = float("nan") if prior_cross is None else center - prior_cross
        if prior_cross is not None and spacing > block_gap_m:
            block += 1
        line_id = f"GROUND-L{sequence:03d}"
        block_id = f"GROUND-B{block:02d}"
        points.loc[part.index, "line_id"] = line_id
        points.loc[part.index, "block_id"] = block_id
        retained_indices.extend(part.index)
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
                "straightness": float(direct / max(geometry.length, 1.0)),
                "azimuth_deg": float(axis),
                "direction": "E-W",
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
        "Ground line identifiers were absent in the source and reconstructed from traverse geometry.",
        "No ground tie or repeat lines were identified; the ground grid is not line-levelled.",
    ]
    if len(declared_zones) < len(paths) or not declared_zones:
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
    if base is None or base.empty:
        gaps.append("No contemporaneous base record was supplied for the ground survey.")
    elif not base_complete:
        gaps.append("The ground base record does not cover every retained observation.")
    if not base_complete:
        gaps.append(
            "Uncovered ground observations retain the measured field for provisional interpretation; "
            "their diurnal variability is unquantified by the sensor/base noise uncertainty proxy."
        )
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
    points["uncertainty_basis"] = np.where(
        points["diurnal_correction_applied"],
        "sensor/base noise and 1 nT model proxy",
        "sensor/base noise and 1 nT model proxy; diurnal variability unquantified",
    )
    blanking = blanking_distances(
        lines["block_id"],
        measured_line_spacing(lines),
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
        points[interpretation.READING_ELEVATION] = np.where(
            np.isfinite(terrain),
            terrain + float(settings.ground_sensor_height_m),
            points["gps_altitude_m"].to_numpy(float),
        )
    grid_settings = replace(settings, line_buffer_m=30.0, inversion_mode="off")
    grids, transform, _cv_rows, grid_metrics, surface = interpretation.build_interpretation_grids(
        points,
        lines,
        coverage,
        grid_settings,
        induced_magnetization_supported=False,
        terrain_of=terrain_of,
        clearance_m=float(settings.ground_sensor_height_m),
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
        "retained_line_observations": int(len(points)),
        "igrf_height_basis": json.dumps(points["igrf_height_basis"].value_counts().to_dict()),
        "reconstructed_lines": int(len(lines)),
        "survey_axis_deg": float(axis),
        "declared_utm_zones": ",".join(declared_zones) or "none",
        "line_spacing_nominal_m": nominal_spacing,
        "block_gap_threshold_m": block_gap_m,
        "grid_blocks": int(lines["block_id"].nunique()),
        "outside_licence_removed": int(outside.sum()),
        "coverage_area_ha": float(coverage.geometry.area.sum() / 10_000.0),
        "instrument_correction_offset_nt": correction_offset,
        "instrument_correction_residual_rmse_nt": correction_rmse,
        "status": "PROVISIONAL_NON_SCORING",
        "stage": "BASE_CORRECTED" if base_complete else "QA_VALID",
        **base_metrics,
        **{f"grid_{key}": value for key, value in grid_metrics.items()},
        "grid_blanking_by_block": json.dumps(blanking, sort_keys=True),
    }
    points = points.drop(columns=["_line_index", "_along_m"], errors="ignore")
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
    )


def _parse_gsm_walking_file(path: Path, *, cache_root: Path | None = None):
    from .ground_normalization import normalize_ground

    data = normalize_ground(path, cache_root=cache_root)
    frame = data.frame("observations")
    frame["source_file"] = data.manifest["source_name"] if path.is_dir() else path.name
    frame.attrs["normalized_dataset"] = str(data.directory)
    frame.attrs["normalized_source_id"] = data.manifest["dependency"]["source_id"]
    return frame


def _add_motion(frame):
    import pandas as pd

    parts = []
    for _source, part in frame.groupby("source_file", sort=False):
        part = part.sort_values("timestamp_utc").copy()
        delta_seconds = part["timestamp_utc"].diff().dt.total_seconds()
        distance = np.hypot(part["easting_m"].diff(), part["northing_m"].diff())
        part["speed_knots"] = distance.div(delta_seconds).mul(1.943844)
        dx = part["easting_m"].shift(-2) - part["easting_m"].shift(2)
        dy = part["northing_m"].shift(-2) - part["northing_m"].shift(2)
        part["track_deg"] = np.degrees(np.arctan2(dx, dy)) % 360.0
        parts.append(part)
    return pd.concat(parts).sort_index()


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
