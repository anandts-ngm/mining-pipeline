"""Reproducible processing for native Geometrics MagArrow trial acquisitions."""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.interpretation import processed_geophysics
from mining_pipeline.core.spatial import vector_io

if TYPE_CHECKING:
    from mining_pipeline.core.magnetics.support import CampaignSupport


class MagneticProcessingError(RuntimeError):
    """The configured magnetic acquisition cannot produce a defensible trial package."""


@dataclass(frozen=True)
class MagneticTrialSettings:
    target_epsg: int
    grid_spacing_m: float = 10.0
    block_reduce_m: float = 10.0
    equivalent_source_depth_m: float = 50.0
    equivalent_source_damping: float = 1.0
    production_speed_min_knots: float = 3.0
    production_speed_max_knots: float = 9.0
    fast_tie_speed_min_knots: float = 12.0
    line_heading_tolerance_deg: float = 25.0
    line_min_duration_s: float = 240.0
    line_min_length_m: float = 900.0
    line_buffer_m: float = 35.0


@dataclass(frozen=True)
class MagneticTrialResult:
    output_dir: Path
    source_files: tuple[Path, ...]
    exports_10hz: tuple[Path, ...]
    exports_100hz: tuple[Path, ...]
    geopackage: Path
    rasters: tuple[Path, ...]
    qaqc_workbook: Path
    qgis_project: Path
    manifest: Path
    production_line_count: int
    production_observation_count: int
    crossover_count: int
    invalid_record_count: int
    wmm_total_nt: float
    wmm_declination_deg: float
    wmm_inclination_deg: float
    inversion_ready: bool
    normalization_manifest: Path | None = None

    @property
    def outputs(self) -> tuple[Path, ...]:
        return (
            self.geopackage,
            *self.rasters,
            self.qaqc_workbook,
            self.qgis_project,
            self.manifest,
            *((self.normalization_manifest,) if self.normalization_manifest is not None else ()),
        )


@dataclass(frozen=True)
class _WmmField:
    total_nt: float
    declination_deg: float
    inclination_deg: float
    latitude: float
    longitude: float
    altitude_m: float
    date: str


_CSV_COLUMNS = (
    "Counter",
    "Date",
    "Time",
    "Latitude",
    "Longitude",
    "Mag",
    "MagValid",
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
    "Track",
    "LocationSource",
    "Hdop",
    "FixQuality",
    "SatellitesUsed",
    "Altitude",
    "HeightOverEllipsoid",
    "SpeedOverGround",
)


def registered_ground_terrain(register):
    """The register's active elevation source for subsurface physics, ground models first.

    Sensor heights, mesh topography and electrode elevations need the ground surface, so a
    modelled terrain (GEDTM30) is preferred over surface models that include canopy and
    structures. Only rows declared ``dem-elevation`` with a declared profile qualify; a filename
    never selects terrain, which is how a retired source was once picked up by its name.
    """

    from mining_pipeline.core.methodology import load_phase02_processing_contract

    products = {
        profile.profile_id: profile.product_id
        for profile in load_phase02_processing_contract().dem_profiles
    }
    preference = ("GEDTM30", "COPERNICUS_GLO30", "ALOS_AW3D30")
    candidates = [
        (preference.index(products[record.processing_profile_id]), record.no, record)
        for record in register
        if record.processing_role == "dem-elevation"
        and products.get(record.processing_profile_id) in preference
        and record.filename.casefold().endswith((".tif", ".tiff"))
    ]
    return min(candidates, key=lambda item: item[:2])[2] if candidates else None


def resolve_registered_support_paths(config, register) -> tuple[Path, Path | None]:
    """Resolve support paths once for both input snapshots and scientific consumers."""

    from mining_pipeline.core.datasets import raw_guard

    boundary_record = next(
        (record for record in register if record.no == config.boundary.input_no), None
    )
    if boundary_record is None:
        raise MagneticProcessingError("configured boundary input is absent from the register")
    dem_record = registered_ground_terrain(register)
    selected = [boundary_record]
    if dem_record is not None:
        selected.append(dem_record)
    index = raw_guard.registered_input_index(config.raw_root, selected)
    boundary_path = index.get(boundary_record.filename)
    if boundary_path is None:
        raise MagneticProcessingError(
            f"registered boundary does not resolve under {config.raw_root}: "
            f"{boundary_record.filename}"
        )
    dem_path = index.get(dem_record.filename) if dem_record is not None else None
    return boundary_path, dem_path


def resolve_registered_support(config, register) -> tuple[Any, Path | None]:
    """Resolve the registered boundary and terrain exactly as pipeline inputs bind them."""

    boundary_path, dem_path = resolve_registered_support_paths(config, register)
    boundary_source_epsg = config.boundary.source_epsg or config.crs.source_geographic_epsg
    boundary = vector_io.read_boundary(boundary_path, assume_epsg=boundary_source_epsg).to_crs(
        epsg=config.target_epsg
    )
    return boundary, dem_path


def add_phase10_qaqc(
    report,
    configured_root: Path | None,
    trial: MagneticTrialResult | processed_geophysics.TmiSupportResult | CampaignSupport | None,
) -> None:
    from mining_pipeline.core.magnetics.support import CampaignSupport

    if configured_root is None and trial is None:
        return
    from mining_pipeline.core.qaqc import Decision

    if isinstance(trial, CampaignSupport):
        report.add(
            "Completed magnetic campaign consumed",
            "Completed observations reconcile with the manifest and overlap the licence.",
            decision=Decision.PASS,
            note=(
                f"{trial.production_line_count} lines, {trial.observation_count} observations; "
                f"{trial.stage}, {trial.status}. Campaign limitations remain explicit."
            ),
        )
    elif isinstance(trial, processed_geophysics.TmiSupportResult):
        report.add(
            "Delivered TMI consumed without scoring",
            "Every registered redundant export reconciles and physically valid values produce "
            "inspectable support while missing native lineage contributes no target points.",
            decision=Decision.PASS,
            note=(
                f"{trial.observation_count} accepted unique observation(s), "
                f"{trial.inside_licence_count} inside the licence, "
                f"{trial.rejected_count} rejected row(s); production acceptance "
                "PENDING native acquisition and correction lineage."
            ),
        )
    else:
        report.add(
            "UAV magnetic trial consumed without scoring",
            "Resolved native magnetic data produces inspectable qualitative products while "
            "uncorrected evidence contributes no target points.",
            decision=Decision.PASS if trial is not None else Decision.PENDING,
            note=(
                f"{trial.production_line_count} production line(s), "
                f"{trial.production_observation_count} valid 10 Hz observation(s), "
                f"{trial.crossover_count} crossover(s); 3D inversion readiness: NOT READY."
                if trial is not None
                else "Configured source did not produce a native trial or delivered TMI package."
            ),
        )


def discover_magarrow_converter(explicit: Path | None = None) -> Path:
    """Resolve the official converter without coupling the repository to one installation."""

    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit))
    configured = os.environ.get("MINING_PIPELINE_MAGARROW_CONVERTER")
    if configured:
        candidates.append(Path(configured))
    located = shutil.which("MagArrowConverter.exe") or shutil.which("MagArrowConverter")
    if located:
        candidates.append(Path(located))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.extend(
            sorted(
                (Path(local_app_data) / "mining-pipeline" / "tools" / "geometrics").glob(
                    "MagArrowConverter-*/MagArrowConverter.exe"
                )
            )
        )
    work_root = os.environ.get("MINING_PIPELINE_WORK_ROOT")
    if work_root:
        candidates.extend(
            sorted(
                (Path(work_root).parent / "tools" / "geometrics").glob(
                    "MagArrowConverter-*/MagArrowConverter.exe"
                )
            )
        )
        candidates.extend(
            sorted(
                (Path(work_root) / "tools" / "geometrics").glob(
                    "MagArrowConverter-*/MagArrowConverter.exe"
                )
            )
        )
    candidates.extend(
        sorted(
            Path("C:/MINING_PIPELINE_WORK/tools/geometrics").glob(
                "MagArrowConverter-*/MagArrowConverter.exe"
            )
        )
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise MagneticProcessingError(
        "official MagArrowConverter was not found; set MINING_PIPELINE_MAGARROW_CONVERTER"
    )


def _run_converter(converter: Path, source: Path, output: Path, rate_hz: int) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    private_runtime = converter.parent.parent / "dotnet-8"
    if private_runtime.is_dir():
        env["DOTNET_ROOT"] = str(private_runtime)
        env["PATH"] = str(private_runtime) + os.pathsep + env.get("PATH", "")
    with tempfile.TemporaryDirectory(prefix=".magarrow-", dir=output.parent) as temporary:
        staged = Path(temporary) / output.name
        command = [
            str(converter),
            "type=MA1",
            "format=csv1",
            f"input={source}",
            f"output={staged}",
            f"decimation={rate_hz}",
            "locationsOnly=yes",
            "invalid=yes",
        ]
        completed = subprocess.run(
            command,
            cwd=output.parent,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0 or not staged.is_file():
            detail = (completed.stderr or completed.stdout or "no converter message").strip()
            raise MagneticProcessingError(f"MagArrow export failed for {source.name}: {detail}")
        _validate_export(staged)
        os.replace(staged, output)


def _validate_export(path: Path) -> None:
    with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        first = stream.readline()
    if "Counter" not in first or "Mag" not in first or "Latitude" not in first:
        raise MagneticProcessingError(f"converter output has an unexpected schema: {path}")


def _read_converter_csv(path: Path):
    import pandas as pd

    header = pd.read_csv(path, nrows=0, skipinitialspace=True).columns.str.strip().tolist()
    positions = [header.index(name) for name in _CSV_COLUMNS if name in header]
    frame = pd.read_csv(
        path,
        skipinitialspace=True,
        usecols=positions,
        index_col=False,
        low_memory=False,
    )
    frame.columns = frame.columns.str.strip()
    required = {"Date", "Time", "Latitude", "Longitude", "Mag", "MagValid", "LocationSource"}
    missing = required - set(frame.columns)
    if missing:
        raise MagneticProcessingError(f"{path.name} is missing columns: {sorted(missing)}")
    frame["timestamp"] = pd.to_datetime(
        frame["Date"].astype(str) + " " + frame["Time"].astype(str),
        format="%Y/%m/%d %H:%M:%S.%f",
        utc=True,
        errors="coerce",
    )
    for column in (
        "Latitude",
        "Longitude",
        "Mag",
        "MagValid",
        "Track",
        "Altitude",
        "HeightOverEllipsoid",
        "SpeedOverGround",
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
    ):
        if column in frame:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["source_stem"] = path.stem.removesuffix("_10Hz").removesuffix("_100Hz")
    return frame


def _survey_axis(
    gps_frames: dict[str, Any], target_epsg: int, settings: MagneticTrialSettings
) -> float:
    from pyproj import Transformer

    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    angles: list[np.ndarray] = []
    weights: list[np.ndarray] = []
    for frame in gps_frames.values():
        usable = frame.dropna(subset=["timestamp", "Latitude", "Longitude", "SpeedOverGround"])
        if len(usable) < 2:
            continue
        x, y = transformer.transform(usable["Longitude"], usable["Latitude"])
        dx = np.diff(x)
        dy = np.diff(y)
        distance = np.hypot(dx, dy)
        elapsed = usable["timestamp"].diff().dt.total_seconds().to_numpy()[1:]
        speed = usable["SpeedOverGround"].iloc[1:].to_numpy(dtype=float)
        # Navigation may be 1 Hz even when magnetic readings are 10 Hz. A fixed
        # step-length cutoff biases the axis toward slow turns on faster flights.
        keep = (
            (elapsed > 0)
            & (elapsed <= 14.0)
            & (distance >= 0.5)
            & (distance <= np.maximum(elapsed, 0.0) * 25.0)
            & _between(
                speed,
                settings.production_speed_min_knots,
                settings.production_speed_max_knots,
            )
        )
        angles.append(np.arctan2(dx[keep], dy[keep]))
        weights.append(distance[keep])
    if not angles or not any(values.size for values in angles):
        raise MagneticProcessingError("GPS carries no observations in the production speed range")
    values = np.concatenate(angles)
    sample_weights = np.concatenate(weights)
    doubled = 2.0 * values
    axis = (
        math.atan2(
            float(np.sum(sample_weights * np.sin(doubled))),
            float(np.sum(sample_weights * np.cos(doubled))),
        )
        / 2.0
    )
    return float(math.degrees(axis) % 180.0)


def _between(values: np.ndarray, lower: float, upper: float) -> np.ndarray:
    return (values >= lower) & (values <= upper)


def _detect_production_lines(
    gps_frames: dict[str, Any],
    axis_deg: float,
    target_epsg: int,
    settings: MagneticTrialSettings,
):
    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import LineString

    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    rows: list[dict[str, Any]] = []
    for source_stem, gps in gps_frames.items():
        gps = gps.dropna(subset=["timestamp", "Latitude", "Longitude", "Track", "SpeedOverGround"])
        if gps.empty:
            continue
        axial_delta = np.abs(((gps["Track"].to_numpy(dtype=float) - axis_deg + 90) % 180) - 90)
        mask = gps["SpeedOverGround"].between(
            settings.production_speed_min_knots,
            settings.production_speed_max_knots,
        ).to_numpy() & (axial_delta <= settings.line_heading_tolerance_deg)
        for indices in _directional_true_groups(
            gps["timestamp"],
            gps["Track"].to_numpy(dtype=float),
            mask,
            axis_deg=axis_deg,
            max_gap_s=14.0,
        ):
            segment = gps.iloc[indices]
            duration = (
                segment["timestamp"].iloc[-1] - segment["timestamp"].iloc[0]
            ).total_seconds()
            if duration < settings.line_min_duration_s:
                continue
            x, y = transformer.transform(
                segment["Longitude"].to_numpy(dtype=float),
                segment["Latitude"].to_numpy(dtype=float),
            )
            geometry = LineString(zip(x, y, strict=True))
            direct = math.hypot(x[-1] - x[0], y[-1] - y[0])
            if direct < settings.line_min_length_m or direct / max(geometry.length, 1.0) < 0.85:
                continue
            azimuth = math.degrees(math.atan2(x[-1] - x[0], y[-1] - y[0])) % 360
            cross = float(
                np.median(x) * math.cos(math.radians(axis_deg))
                - np.median(y) * math.sin(math.radians(axis_deg))
            )
            rows.append(
                {
                    "source_stem": source_stem,
                    "start_utc": segment["timestamp"].iloc[0],
                    "end_utc": segment["timestamp"].iloc[-1],
                    "duration_s": duration,
                    "length_m": geometry.length,
                    "straightness": direct / max(geometry.length, 1.0),
                    "azimuth_deg": azimuth,
                    "direction": "N" if y[-1] >= y[0] else "S",
                    "median_speed_knots": float(segment["SpeedOverGround"].median()),
                    "survey_axis_deg": axis_deg,
                    "accepted_gps_samples": len(segment),
                    "sample_coverage_fraction": len(segment)
                    / max(int(indices[-1] - indices[0] + 1), 1),
                    "cross_coordinate_m": cross,
                    "geometry": geometry,
                }
            )
    if not rows:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs=f"EPSG:{target_epsg}"
    )
    lines = lines.sort_values("cross_coordinate_m").reset_index(drop=True)
    spacing = np.diff(lines["cross_coordinate_m"].to_numpy(dtype=float))
    normal_spacing = float(np.median(spacing)) if spacing.size else 0.0
    block_ids: list[int] = []
    block = 1
    for index in range(len(lines)):
        if index and normal_spacing and spacing[index - 1] > normal_spacing * 1.75:
            block += 1
        block_ids.append(block)
    lines["line_id"] = [f"MAG-L{index:03d}" for index in range(1, len(lines) + 1)]
    lines["block_id"] = [f"MAG-B{value:02d}" for value in block_ids]
    lines["spacing_from_previous_m"] = np.r_[np.nan, spacing]
    lines["start_utc"] = lines["start_utc"].map(lambda value: value.isoformat())
    lines["end_utc"] = lines["end_utc"].map(lambda value: value.isoformat())
    return lines


def _true_groups(timestamps, mask: np.ndarray, *, max_gap_s: float) -> list[tuple[int, int]]:
    indices = np.flatnonzero(mask)
    if not indices.size:
        return []
    values = timestamps.reset_index(drop=True)
    groups: list[tuple[int, int]] = []
    start = int(indices[0])
    previous = start
    for raw_index in indices[1:]:
        index = int(raw_index)
        gap = (values.iloc[index] - values.iloc[previous]).total_seconds()
        if gap > max_gap_s:
            groups.append((start, previous))
            start = index
        previous = index
    groups.append((start, previous))
    return groups


def _directional_true_groups(
    timestamps,
    headings: np.ndarray,
    mask: np.ndarray,
    *,
    axis_deg: float,
    max_gap_s: float,
) -> list[np.ndarray]:
    """Group accepted line samples without joining opposite-direction traverses."""

    indices = np.flatnonzero(mask)
    if not indices.size:
        return []
    values = timestamps.reset_index(drop=True)
    along_direction = np.where(
        np.cos(np.radians(headings - axis_deg)) >= 0.0,
        1,
        -1,
    )
    groups: list[list[int]] = [[int(indices[0])]]
    previous = int(indices[0])
    for raw_index in indices[1:]:
        index = int(raw_index)
        gap = (values.iloc[index] - values.iloc[previous]).total_seconds()
        if gap > max_gap_s or along_direction[index] != along_direction[previous]:
            groups.append([])
        groups[-1].append(index)
        previous = index
    return [np.asarray(group, dtype=int) for group in groups if group]


def _production_observations(
    frames,
    gps_frames,
    lines,
    target_epsg: int,
    *,
    settings: MagneticTrialSettings | None = None,
):
    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.magnetics.measurements import usable_readings
    from mining_pipeline.core.magnetics.navigation import interpolate_navigation_speed

    frames = {name: interpolate_navigation_speed(frame) for name, frame in frames.items()}
    selected: list[Any] = []
    for line in lines.itertuples():
        frame = frames[line.source_stem]
        start = pd.Timestamp(line.start_utc)
        end = pd.Timestamp(line.end_utc)
        retained = frame["timestamp"].between(start, end) & usable_readings(frame)
        if settings is not None:
            track = frame["Track"].to_numpy(dtype=float)
            speed = frame["SpeedOverGround"].to_numpy(dtype=float)
            axis = float(getattr(line, "survey_axis_deg", line.azimuth_deg % 180.0))
            tolerance = float(
                getattr(line, "heading_tolerance_deg", settings.line_heading_tolerance_deg)
            )
            axial_delta = np.abs(((track - axis + 90.0) % 180.0) - 90.0)
            retained &= _between(
                speed,
                settings.production_speed_min_knots,
                settings.production_speed_max_knots,
            ) & (axial_delta <= tolerance)
        part = frame[retained].copy()
        if part.empty:
            continue
        gps = gps_frames[line.source_stem]
        part["gps_altitude_m"] = _at_fix_times(gps, "Altitude", part["timestamp"])
        if gps.get("geoid_separation_m", pd.Series(dtype=float)).notna().any():
            part["geoid_separation_m"] = _at_fix_times(gps, "geoid_separation_m", part["timestamp"])
        part["line_id"] = line.line_id
        part["block_id"] = line.block_id
        selected.append(part)
    if not selected:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=[*_OBSERVATION_COLUMNS, "geometry"],
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        )
    return _observation_frame(pd.concat(selected, ignore_index=True), target_epsg)


def _at_fix_times(gps, column: str, timestamps) -> np.ndarray:
    fixes = gps.dropna(subset=["timestamp", column])
    return np.interp(
        timestamps.astype("int64").to_numpy(dtype=float),
        fixes["timestamp"].astype("int64").to_numpy(dtype=float),
        fixes[column].to_numpy(dtype=float),
    )


_OBSERVATION_COLUMNS = [
    "line_id",
    "block_id",
    "source_file",
    "timestamp_utc",
    "easting_m",
    "northing_m",
    "gps_altitude_m",
    "mag_nt",
    "latitude",
    "longitude",
    "mag_valid",
    "track_deg",
    "speed_knots",
    "speed_interpolated",
]


def _observation_frame(frame, target_epsg):
    import geopandas as gpd
    from pyproj import Transformer

    frame = frame.copy()
    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    x, y = transformer.transform(
        frame["Longitude"].to_numpy(dtype=float),
        frame["Latitude"].to_numpy(dtype=float),
    )
    frame["easting_m"] = x
    frame["northing_m"] = y
    frame["mag_nt"] = frame["Mag"].astype(float)
    frame["timestamp_utc"] = frame["timestamp"].map(lambda value: value.isoformat())
    frame["source_file"] = frame["source_stem"] + ".magdata"
    frame["latitude"] = frame["Latitude"]
    frame["longitude"] = frame["Longitude"]
    frame["mag_valid"] = frame["MagValid"]
    frame["track_deg"] = frame.get("Track")
    frame["speed_knots"] = frame.get("SpeedOverGround")
    keep = list(_OBSERVATION_COLUMNS)
    keep.extend(
        column
        for column in (
            "source_id",
            "source_record",
            "normalization_valid",
            "mag_valid_recorded",
            "measurement_uncertainty_nt",
            "geoid_separation_m",
            "vertical_reference",
            "field_kind",
            "correction_history",
            "instrument_id",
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
        )
        if column in frame
    )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame[keep],
        geometry=gpd.points_from_xy(frame["easting_m"], frame["northing_m"]),
        crs=f"EPSG:{target_epsg}",
    )


def _sample_raster(path: Path, points) -> np.ndarray:
    from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

    if points.crs is None:
        raise ValueError("magnetic observation CRS is missing")
    epsg = points.crs.to_epsg()
    if epsg is None:
        points = points.to_crs(4326)
        epsg = 4326
    terrain = RasterTerrain(path, epsg=epsg, fallback=np.nan)
    return terrain(points.geometry.x.to_numpy(float), points.geometry.y.to_numpy(float))


def _wmm_field(observations) -> _WmmField:
    from wmm import wmm_calc

    first_date = min(observations["timestamp_utc"]).split("T", maxsplit=1)[0]
    year, month, day = (int(value) for value in first_date.split("-"))
    latitude = float(observations["latitude"].median())
    longitude = float(observations["longitude"].median())
    altitude = float(observations["gps_altitude_m"].median())
    model = wmm_calc()
    model.setup_time(year, month, day)
    model.setup_env(latitude, longitude, altitude, unit="m", msl=True)
    values = model.get_all()
    return _WmmField(
        total_nt=float(values["f"][0]),
        declination_deg=float(values["dec"][0]),
        inclination_deg=float(values["inc"][0]),
        latitude=latitude,
        longitude=longitude,
        altitude_m=altitude,
        date=first_date,
    )


def _line_noise_metrics(lines, observations, exports_by_source):
    import pandas as pd

    from mining_pipeline.core.magnetics.acquisition import read_export

    hundred_hz = {source: read_export(path) for source, path in exports_by_source.items()}
    lines = lines.copy()
    noise_10: list[float] = []
    noise_100: list[float] = []
    counts_100: list[int] = []
    for line in lines.itertuples():
        ten = observations.loc[observations["line_id"].eq(line.line_id), "mag_nt"].to_numpy(float)
        frame = hundred_hz[line.source_stem]
        start = pd.Timestamp(line.start_utc)
        end = pd.Timestamp(line.end_utc)
        values = frame.loc[
            frame["timestamp_utc"].between(start, end)
            & frame["mag_valid"].eq(1)
            & frame["mag_nt"].notna(),
            "mag_nt",
        ].to_numpy(float)
        noise_10.append(_fourth_difference_noise(ten))
        noise_100.append(_fourth_difference_noise(values))
        counts_100.append(len(values))
    lines["noise_10hz_nt"] = noise_10
    lines["noise_100hz_nt"] = noise_100
    lines["observations_100hz"] = counts_100
    return lines


def _fourth_difference_noise(values: np.ndarray) -> float:
    if values.size < 10:
        return float("nan")
    difference = np.diff(values, n=4)
    median = np.median(difference)
    mad = np.median(np.abs(difference - median))
    return float(1.4826 * mad / math.sqrt(70.0))


def _detect_fast_tie(gps_frames, lines, target_epsg: int, settings: MagneticTrialSettings):
    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import LineString

    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    candidates: list[dict[str, Any]] = []
    for source_stem, gps in gps_frames.items():
        gps = gps.dropna(subset=["timestamp", "Latitude", "Longitude", "SpeedOverGround"])
        mask = gps["SpeedOverGround"].ge(settings.fast_tie_speed_min_knots).to_numpy()
        for start_index, end_index in _true_groups(gps["timestamp"], mask, max_gap_s=6.0):
            segment = gps.iloc[start_index : end_index + 1]
            if len(segment) < 2:
                continue
            duration = (
                segment["timestamp"].iloc[-1] - segment["timestamp"].iloc[0]
            ).total_seconds()
            x, y = transformer.transform(segment["Longitude"], segment["Latitude"])
            geometry = LineString(zip(x, y, strict=True))
            if duration >= 60 and geometry.length >= 500:
                crossed_lines = int(sum(geometry.distance(line) <= 50 for line in lines.geometry))
                candidates.append(
                    {
                        "tie_id": "MAG-QA-TIE-01",
                        "source_stem": source_stem,
                        "start_utc": segment["timestamp"].iloc[0],
                        "end_utc": segment["timestamp"].iloc[-1],
                        "duration_s": duration,
                        "length_m": geometry.length,
                        "median_speed_knots": float(segment["SpeedOverGround"].median()),
                        "production_lines_crossed": crossed_lines,
                        "status": "QA_ONLY_SPEED_EXCEEDS_PRODUCTION_LIMIT",
                        "geometry": geometry,
                    }
                )
    if not candidates:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
    best = max(
        candidates,
        key=lambda item: (item["production_lines_crossed"], item["length_m"]),
    )
    best["start_utc"] = best["start_utc"].isoformat()
    best["end_utc"] = best["end_utc"].isoformat()
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [best], geometry="geometry", crs=f"EPSG:{target_epsg}"
    )


def _crossover_qa(frames, gps_frames, lines, observations, target_epsg, settings):
    import geopandas as gpd
    import pandas as pd

    tie_line = _detect_fast_tie(gps_frames, lines, target_epsg, settings)
    if tie_line.empty:
        return tie_line, gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            columns=["geometry"], geometry="geometry", crs=lines.crs
        )
    tie = tie_line.iloc[0]
    frame = frames[tie["source_stem"]]
    tie_points = frame[
        frame["timestamp"].between(pd.Timestamp(tie["start_utc"]), pd.Timestamp(tie["end_utc"]))
        & frame["MagValid"].eq(1)
        & frame["Mag"].notna()
        & frame["Latitude"].notna()
        & frame["Longitude"].notna()
    ].copy()
    tie_points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        tie_points,
        geometry=gpd.points_from_xy(tie_points["Longitude"], tie_points["Latitude"]),
        crs="EPSG:4326",
    ).to_crs(lines.crs)
    rows: list[dict[str, Any]] = []
    for line in lines.itertuples():
        distances = tie_points.geometry.distance(line.geometry)
        tie_point = tie_points.loc[distances.idxmin()]
        distance = float(distances.min())
        if distance > 50:
            continue
        production = observations[observations["line_id"].eq(line.line_id)]
        nearest = production.loc[production.geometry.distance(tie_point.geometry).idxmin()]
        rows.append(
            {
                "crossover_id": f"MAG-X{len(rows) + 1:03d}",
                "line_id": line.line_id,
                "tie_id": tie["tie_id"],
                "separation_m": distance,
                "line_mag_nt": float(nearest["mag_nt"]),
                "tie_mag_nt": float(tie_point["Mag"]),
                "residual_nt": float(tie_point["Mag"] - nearest["mag_nt"]),
                "levelling_applied": False,
                "qa_status": "REVIEW",
                "geometry": tie_point.geometry,
            }
        )
    return tie_line, gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs=lines.crs
    )


def _buffer_survey_paths(geometries, distance_m):
    from shapely import get_parts, union_all
    from shapely.geometry import LineString

    buffers = []
    for part in get_parts(np.array(geometries, dtype=object, copy=True)):
        if part.geom_type == "LineString" and len(part.coords) > 512:
            coordinates = np.asarray(part.coords)
            # Buffering the union of overlapping subpaths preserves the survey footprint
            # without constructing one enormous self-intersection graph for a winding flight.
            buffers.extend(
                LineString(coordinates[start : start + 512]).buffer(distance_m)
                for start in range(0, len(coordinates) - 1, 511)
            )
        else:
            buffers.append(part.buffer(distance_m))
    return union_all(buffers)


def _coverage_layers(lines, boundary_union, settings):
    import geopandas as gpd

    rows: list[dict[str, Any]] = []
    gap_rows: list[dict[str, Any]] = []
    for block_id, block_lines in lines.groupby("block_id"):
        buffered = _buffer_survey_paths(block_lines.geometry, settings.line_buffer_m)
        geometry = buffered.intersection(boundary_union)
        if geometry.is_empty:
            # A block flown wholly outside the licence contributes no in-licence coverage.
            # Record it as a gap so the field QA finding survives into the deliverables,
            # instead of dropping the block and letting interpretation gridding index a row that
            # does not exist.
            gap_rows.append(
                {
                    "gap_id": f"MAG-GAP-{len(gap_rows) + 1:03d}",
                    "gap_type": "flight_block_outside_licence",
                    "area_m2": buffered.area,
                    "status": "DATA_GAP",
                    "geometry": buffered,
                    "block_id": block_id,
                }
            )
            continue
        rows.append(
            {
                "block_id": block_id,
                "line_count": len(block_lines),
                "buffer_m": settings.line_buffer_m,
                "coverage_status": "LOCAL_QUALITATIVE_ONLY",
                "geometry": geometry,
            }
        )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=["block_id", "line_count", "buffer_m", "coverage_status", "geometry"],
        geometry="geometry",
        crs=lines.crs,
    )
    envelope = _union_all(lines.geometry.convex_hull).convex_hull.intersection(boundary_union)
    uncovered = envelope.difference(_union_all(coverage.geometry)) if len(coverage) else envelope
    if not uncovered.is_empty:
        gap_rows.append(
            {
                "gap_id": f"MAG-GAP-{len(gap_rows) + 1:03d}",
                "gap_type": "unsurveyed_between_flight_blocks",
                "area_m2": uncovered.area,
                "status": "DATA_GAP",
                "geometry": uncovered,
                "block_id": None,
            }
        )
    gaps = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        gap_rows,
        columns=["gap_id", "gap_type", "area_m2", "status", "block_id", "geometry"],
        geometry="geometry",
        crs=lines.crs,
    )
    return coverage, gaps


def _source_rows(native_files, exports_10hz, exports_100hz, converter):
    from mining_pipeline.core.magnetics.qaqc import source_labels

    rows: list[dict[str, Any]] = []
    converter_sha = _sha256(converter)
    labels = source_labels(native_files)
    for native, ten, hundred in zip(native_files, exports_10hz, exports_100hz, strict=True):
        metadata = _native_header_metadata(native)
        rows.append(
            {
                "source_file": native.name,
                "source_path": str(native.resolve()),
                "source_label": labels[native],
                "source_sha256": _sha256(native),
                "source_bytes": native.stat().st_size,
                "instrument": metadata["instrument"],
                "serial_number": metadata["serial_number"],
                "firmware": metadata["firmware"],
                "export_10hz": ten.name,
                "export_10hz_path": str(ten.resolve()),
                "export_10hz_sha256": _sha256(ten),
                "export_100hz": hundred.name,
                "export_100hz_path": str(hundred.resolve()),
                "export_100hz_sha256": _sha256(hundred),
                "converter": converter.name,
                "converter_sha256": converter_sha,
            }
        )
    return rows


def _native_header_metadata(path: Path) -> dict[str, str]:
    import re

    text = path.open("rb").read(256).decode("latin-1", errors="ignore")
    serial = re.search(r"\d{4}[A-Z]\d{9}", text)
    firmware = re.search(r"\d+\.\d+\.\d+", text)
    instrument = "Geometrics MagArrow" if "Geometrics MagArrow" in text else "MagArrow"
    return {
        "instrument": instrument,
        "serial_number": serial.group(0) if serial else "not decoded",
        "firmware": firmware.group(0) if firmware else "not decoded",
    }


def _inversion_readiness(
    dem_path: Path | None,
    crossovers,
    *,
    available=None,
    observations=None,
    lines=None,
    ties=None,
    gaps=None,
):
    """What an inversion of this survey would still need, read from the data at hand.

    ``available`` is the campaign's classified inputs (base, compensation and navigation files
    found beside the survey), which the diagnostic mode lists but never applies. Requirements the
    supplied data cannot speak to are ``NOT_ASSESSED`` rather than declared missing.
    """

    import pandas as pd

    def names(paths) -> str:
        listed = sorted(Path(path).name for path in paths)
        return ", ".join(listed[:5]) + (f" and {len(listed) - 5} more" if len(listed) > 5 else "")

    base = tuple(getattr(available, "base", ()) or ())
    compensation = tuple(getattr(available, "vendor_compensation", ()) or ())
    navigation = tuple(getattr(available, "navigation", ()) or ())
    rows: list[tuple[str, str, str]] = [
        (
            "same_day_base_station",
            "SUPPLIED_NOT_APPLIED" if base else "NOT_SUPPLIED",
            f"{len(base)} base record(s) beside the survey ({names(base)}); the diagnostic mode "
            "does not apply diurnal correction, and same-day coverage was not checked."
            if base
            else "No base magnetometer record was supplied; diurnal correction is unavailable.",
        ),
        (
            "heading_compensation_calibration",
            "SUPPLIED_NOT_APPLIED" if compensation else "NOT_SUPPLIED",
            f"Compensation file(s) supplied ({names(compensation)}) but not applied in the "
            "diagnostic mode."
            if compensation
            else "No vendor heading/platform compensation was supplied.",
        ),
        (
            "sensor_position_and_lag",
            "NOT_ASSESSED",
            (
                f"Precision navigation supplied ({names(navigation)}) but not substituted; "
                if navigation
                else "No precision navigation was supplied; "
            )
            + "sensor offsets and magnetic lag were not assessed.",
        ),
    ]
    if gaps is None:
        rows.append(("continuous_lateral_coverage", "NOT_ASSESSED", "Coverage was not assessed."))
    elif len(gaps):
        areas = (
            gaps.groupby(gaps["gap_type"].astype(str))["area_m2"].sum()
            if {"gap_type", "area_m2"} <= set(gaps.columns)
            else pd.Series(dtype=float)
        )
        rows.append(
            (
                "continuous_lateral_coverage",
                "GAPS_RECORDED",
                f"{len(gaps)} coverage gap(s) inside the licence: "
                + "; ".join(f"{kind} {float(area):,.0f} m2" for kind, area in areas.items())
                + ". Inversion support is absent there.",
            )
        )
    else:
        rows.append(
            (
                "continuous_lateral_coverage",
                "NO_GAP_RECORDED",
                "No coverage gap was recorded inside the licence at the configured line buffer.",
            )
        )
    crossing = 0
    if ties is not None and len(ties) and "production_lines_crossed" in ties:
        crossing = int(ties["production_lines_crossed"].max())
    residuals = (
        crossovers["residual_nt"].abs()
        if crossovers is not None and len(crossovers) and "residual_nt" in crossovers
        else pd.Series(dtype=float)
    )
    residual_text = (
        f"{len(residuals)} crossover(s), largest |residual| {float(residuals.max()):.2f} nT"
        if len(residuals)
        else "0 crossover(s)"
    )
    tie_statuses = (
        sorted(set(ties["status"].astype(str)))
        if ties is not None and len(ties) and "status" in ties
        else []
    )
    rows.append(
        (
            "orthogonal_tie_lines",
            ("DETECTED_" + "_".join(tie_statuses)) if tie_statuses else "NOT_DETECTED",
            (
                f"{len(ties)} tie traverse(s) crossing up to {crossing} production line(s); "
                if tie_statuses and ties is not None
                else "No tie traverse was detected; "
            )
            + residual_text
            + "; no levelling was applied.",
        )
    )
    if dem_path and Path(dem_path).is_file():
        sampled = (
            int(observations["agl_m"].notna().sum())
            if observations is not None and "agl_m" in observations
            else None
        )
        rows.append(
            (
                "terrain_surface",
                "SUPPLIED",
                f"{Path(dem_path).name}"
                + (
                    f"; terrain sampled under {sampled} of {len(observations)} readings"
                    if sampled is not None and observations is not None
                    else ""
                )
                + "; vertical datum not validated.",
            )
        )
    else:
        rows.append(("terrain_surface", "NOT_SUPPLIED", "No terrain raster was supplied."))
    rows.extend(
        (requirement, "NOT_ASSESSED", f"{what} The diagnostic mode reads none.")
        for requirement, what in (
            (
                "petrophysical_susceptibility",
                "Susceptibility and density measurements by lithology/alteration constrain an "
                "inversion's bounds.",
            ),
            (
                "remanence_constraints",
                "Remanence measurements decide whether induced-only magnetisation is justified.",
            ),
            (
                "geological_voxel_model",
                "Units, contacts, structures, bounds and active cells guide an inversion.",
            ),
        )
    )
    noise = (
        lines["noise_10hz_nt"].to_numpy(float)
        if lines is not None and len(lines) and "noise_10hz_nt" in lines
        else np.array([])
    )
    noise = noise[np.isfinite(noise)]
    rows.append(
        (
            "uncertainty_model",
            "DIAGNOSTIC_ONLY" if noise.size else "NOT_ASSESSED",
            f"Line noise (fourth difference, 10 Hz) on {noise.size} line(s), 95th percentile "
            f"{float(np.percentile(noise, 95)):.3f} nT; corrected repeatability and tie residual "
            "uncertainty are not modelled."
            if noise.size
            else "No line noise estimate; corrected repeatability is not modelled.",
        )
    )
    rows.append(
        (
            "simpeg_runtime",
            "AVAILABLE" if importlib.util.find_spec("simpeg") is not None else "NOT_INSTALLED",
            "Software availability only; it does not make the survey inversion-ready.",
        )
    )
    return pd.DataFrame(rows, columns=["requirement", "status", "required_action"])


def _union_all(series):
    return series.union_all() if hasattr(series, "union_all") else series.unary_union


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
