"""MagArrow conversion, flight-line geometry and coverage shared by the magnetic campaign."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.spatial import vector_io


class MagneticProcessingError(RuntimeError):
    """Configured magnetic inputs or support cannot be resolved into a defensible product."""


@dataclass(frozen=True)
class LineDetectionSettings:
    """Speed, heading and length limits that separate production traverses from turns."""

    target_epsg: int
    production_speed_min_knots: float = 3.0
    production_speed_max_knots: float = 9.0
    line_heading_tolerance_deg: float = 25.0
    line_min_duration_s: float = 240.0
    line_min_length_m: float = 900.0
    line_buffer_m: float = 35.0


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

    from mining_pipeline.core.methodology import load_terrain_profiles

    products = {
        profile.profile_id: profile.product_id for profile in load_terrain_profiles().dem_profiles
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
    with tempfile.TemporaryDirectory(
        prefix=".magarrow-", dir=output.parent, ignore_cleanup_errors=True
    ) as temporary:
        # The converter writes a working SQLite copy of each flight (a GUID-named .dbt of
        # 30-60 MB) to the system temp folder and never deletes it; one survey's conversions
        # left 46 GB there. Pointing its temp folder here removes them with this directory.
        env["TMP"] = env["TEMP"] = temporary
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
    gps_frames: dict[str, Any], target_epsg: int, settings: LineDetectionSettings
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
    settings: LineDetectionSettings,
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
    settings: LineDetectionSettings | None = None,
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


def _fourth_difference_noise(values: np.ndarray) -> float:
    if values.size < 10:
        return float("nan")
    difference = np.diff(values, n=4)
    median = np.median(difference)
    mad = np.median(np.abs(difference - median))
    return float(1.4826 * mad / math.sqrt(70.0))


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


#: How far a block's grid reaches from its lines, as a fraction of the block's line spacing. Past
#: half a spacing, so the ground between two adjacent lines is gridded from both of them; short
#: of a whole spacing, so a block's edge is not extended a full line beyond its last line.
GRID_BLANKING_SPACING_FRACTION = 0.7


def dominant_axis(lines) -> float:
    """The length-weighted axis of the lines' azimuths, in degrees from north in [0, 180)."""

    angles = np.radians(lines["azimuth_deg"].to_numpy(float) % 180.0) * 2.0
    weights = lines["length_m"].to_numpy(float)
    value = math.atan2(
        float(np.sum(weights * np.sin(angles))), float(np.sum(weights * np.cos(angles)))
    )
    return float(math.degrees(value) / 2.0 % 180.0)


#: Length of the pieces a line's spacing is measured in (:func:`line_spacings`). Short enough
#: that an infill covering part of a line, or a neighbour flown a few degrees off the block's
#: axis, is seen where it is; long enough that every piece holds many readings.
SPACING_PIECE_M = 100.0
#: A line's spacing is at most this multiple of the spacings of the lines it was measured
#: against. A line flown alone beyond a gap, or at the edge of its block beside one, would
#: otherwise take the gap as its spacing and be gridded far out over ground nobody flew.
SPACING_NEIGHBOUR_LIMIT = 1.5


def line_spacings(lines) -> np.ndarray:
    """Each production line's own spacing: how far it lies from the lines flown beside it.

    One block can join areas flown at different spacings, side by side or one inside another
    (an infill between earlier lines), and at axes a few degrees apart. Sorting all of a block's
    cross-axis coordinates together does not give its spacing then, because lines kilometres
    apart along the axis interleave in that order. The spacing is measured instead along each
    line, in pieces of :data:`SPACING_PIECE_M`. A piece's neighbours are the pieces of the
    block's other production lines that overlap more than half of it along the block's axis,
    each taken at the piece's own position along the axis. On each side the nearest neighbour
    counts, passing over any closer than half its own gap to the next one out: those are the
    same line flown again, or two flights overlapping where they meet. The piece's spacing is
    the nearer of its two sides, so a line beside a missing line still has the spacing of the
    lines it was flown with, and the gap stays a gap. The line's spacing is the length-weighted median of its
    pieces', so neither its ends, where the lines beside it stop short and the nearest neighbour
    is far, nor an infill over less than half of it sets it. An infill over more than half of a
    line does set the whole line's spacing. A gap is not a spacing either: a line is held to
    :data:`SPACING_NEIGHBOUR_LIMIT` times the spacing of the lines its pieces were measured
    against. Ties (``line_role`` ``tie``) and lines with nothing alongside are NaN. Returns
    values in the order of ``lines``.
    """

    from shapely import get_coordinates

    values = np.full(len(lines), np.nan)
    if not len(lines) or "block_id" not in lines:
        return values
    production = (
        lines["line_role"].ne("tie").to_numpy()
        if "line_role" in lines
        else np.ones(len(lines), bool)
    )
    for positions in lines.groupby("block_id").indices.values():
        positions = positions[production[positions]]
        if positions.size < 2:
            continue
        part = lines.iloc[positions]
        axis = math.radians(dominant_axis(part))
        along = np.array((math.sin(axis), math.cos(axis)))
        normal = np.array((-math.cos(axis), math.sin(axis)))
        owner, first, last = [], [], []
        for index, geometry in enumerate(part.geometry):
            coordinates = get_coordinates(geometry)
            if len(coordinates) < 2:
                continue
            travelled = np.r_[0.0, np.cumsum(np.hypot(*np.diff(coordinates, axis=0).T))]
            cuts = np.searchsorted(
                travelled, np.arange(0.0, travelled[-1], SPACING_PIECE_M), side="left"
            )
            breaks = np.unique(np.r_[cuts, len(coordinates) - 1])
            for begin, finish in zip(breaks[:-1], breaks[1:], strict=True):
                owner.append(index)
                first.append(coordinates[begin])
                last.append(coordinates[finish])
        if not owner:
            continue
        owner_index = np.asarray(owner)
        a0, a1 = np.asarray(first) @ along, np.asarray(last) @ along
        c0, c1 = np.asarray(first) @ normal, np.asarray(last) @ normal
        low, high = np.minimum(a0, a1), np.maximum(a0, a1)
        reach = np.where(a1 != a0, a1 - a0, 1.0)
        slant = np.abs(a1 - a0) / np.maximum(np.hypot(a1 - a0, c1 - c0), 1e-9)
        piece = np.full(owner_index.size, np.nan)
        neighbour = np.full(owner_index.size, -1)
        for index in range(owner_index.size):
            width = high[index] - low[index]
            if width <= 0:
                continue
            middle = 0.5 * (low[index] + high[index])
            overlap = np.minimum(high[index], high) - np.maximum(low[index], low)
            alongside = (overlap > 0.5 * width) & (owner_index != owner_index[index])
            if not alongside.any():
                continue
            fraction = (middle - a0) / reach
            cross = np.where(a1 != a0, c0 + (c1 - c0) * fraction, 0.5 * (c0 + c1))
            # Taken at one position along the axis, the cross-axis gap between two parallel lines
            # flown at an angle to the axis is their spacing divided by that angle's cosine.
            offsets = (cross[alongside] - cross[index]) * slant[index]
            piece[index] = _piece_spacing(offsets[offsets > 0], -offsets[offsets < 0])
            if np.isfinite(piece[index]):
                nearest = np.argmin(np.abs(np.abs(offsets) - piece[index]))
                neighbour[index] = owner_index[alongside][nearest]
        width = high - low
        own = np.full(len(part), np.nan)
        for index in np.unique(owner_index):
            measured = (owner_index == index) & np.isfinite(piece)
            if measured.any():
                own[index] = _weighted_median(piece[measured], width[measured])
        for index in np.unique(owner_index):
            measured = (owner_index == index) & (neighbour >= 0)
            beside = own[neighbour[measured]]
            known = np.isfinite(beside)
            if np.isfinite(own[index]) and known.any():
                limit = SPACING_NEIGHBOUR_LIMIT * _weighted_median(
                    beside[known], width[measured][known]
                )
                own[index] = min(own[index], limit)
        values[positions] = own
    return values


def _piece_spacing(above: np.ndarray, below: np.ndarray) -> float:
    """The nearer side's spacing, from the distances to the neighbours on each side.

    On a side with several neighbours, any closer than half its gap to the next one out is a
    repeat. A side with a single neighbour cannot be judged that way; it counts as a repeat
    when it is closer than half the other side's spacing (a line flown twice at the edge of its
    block).
    """

    sides = [_nearest_beyond_repeats(side) for side in (above, below) if side.size]
    if len(sides) == 2:
        (first, judged_first), (second, judged_second) = sides
        if not judged_first and first < 0.5 * second:
            return second
        if not judged_second and second < 0.5 * first:
            return first
    return min((value for value, _judged in sides), default=float("nan"))


def _nearest_beyond_repeats(distances: np.ndarray) -> tuple[float, bool]:
    """The nearest distance that is not a repeat, and whether there was a farther one to judge by."""

    ordered = np.sort(distances)
    index = 0
    while index + 1 < ordered.size and ordered[index] < 0.5 * (ordered[index + 1] - ordered[index]):
        index += 1
    return float(ordered[index]), ordered.size > 1


def measured_line_spacing(lines) -> dict[str, float]:
    """Each block's production-line spacing: the length-weighted median of its lines' own.

    The lines' own spacings are the ``line_spacing_m`` column when present and
    :func:`line_spacings` otherwise. A block none of whose lines has a spacing is left out.
    """

    own = (
        lines["line_spacing_m"].to_numpy(float)
        if "line_spacing_m" in lines
        else line_spacings(lines)
    )
    lengths = lines.geometry.length.to_numpy(float)
    spacing: dict[str, float] = {}
    for block_id, positions in lines.groupby("block_id").indices.items():
        values, weights = own[positions], lengths[positions]
        finite = np.isfinite(values) & (values > 0)
        if finite.any():
            spacing[str(block_id)] = _weighted_median(values[finite], weights[finite])
    return spacing


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    if not cumulative[-1] > 0:
        return float(np.median(values))
    return float(values[order][np.searchsorted(cumulative, 0.5 * cumulative[-1])])


def blanking_distances(
    block_ids,
    spacing: dict[str, float],
    *,
    configured_m: float | None,
    floor_m: float,
    line_spacing=None,
) -> dict[str, dict]:
    """Per block: the measured line spacing, the grid blanking distance and how it was chosen.

    The distance is :data:`GRID_BLANKING_SPACING_FRACTION` of the block's ``spacing``, never less
    than ``floor_m`` (the configured line buffer); an explicitly configured distance overrides
    it. A block without a measured spacing takes the floor. Given each line's own spacing
    (``line_spacing``, in the order of ``block_ids``), the record also carries the range of its
    lines' spacings and the widest of their distances (``blanking_distance_max_m``), which is how
    far the block's grid has to reach.
    """

    blocks = np.asarray([str(value) for value in block_ids], dtype=object)
    own = None if line_spacing is None else np.asarray(line_spacing, dtype=float)
    result: dict[str, dict] = {}
    for block_id in sorted(set(blocks)):
        measured = spacing.get(block_id)
        spread = np.array([])
        if own is not None:
            spread = own[(blocks == block_id) & np.isfinite(own)]
        if configured_m is not None:
            distance, basis = float(configured_m), "configured grid_blanking_distance_m"
        elif measured is not None:
            distance = max(float(floor_m), GRID_BLANKING_SPACING_FRACTION * measured)
            if spread.size and spread.max() > 1.25 * spread.min():
                basis = (
                    f"{GRID_BLANKING_SPACING_FRACTION:g} x each production line's own spacing "
                    f"({spread.min():.0f}-{spread.max():.0f} m, length-weighted median "
                    f"{measured:.1f} m), at least the {floor_m:g} m line buffer"
                )
            else:
                basis = (
                    f"{GRID_BLANKING_SPACING_FRACTION:g} x measured production-line spacing "
                    f"({measured:.1f} m), at least the {floor_m:g} m line buffer"
                )
        else:
            distance, basis = float(floor_m), "line buffer; no line spacing could be measured"
        widest = distance
        if configured_m is None and spread.size:
            widest = max(
                distance, float(floor_m), GRID_BLANKING_SPACING_FRACTION * float(spread.max())
            )
        result[block_id] = {
            "line_spacing_m": float(measured) if measured is not None else float("nan"),
            "line_spacing_min_m": float(spread.min()) if spread.size else float("nan"),
            "line_spacing_max_m": float(spread.max()) if spread.size else float("nan"),
            "blanking_distance_m": distance,
            "blanking_distance_max_m": widest,
            "blanking_basis": basis,
        }
    return result


def assign_blanking(lines, *, configured_m: float | None, floor_m: float, measure: bool = True):
    """Each line's own spacing and blanking distance, and each block's blanking record.

    Adds ``line_spacing_m`` (:func:`line_spacings`) and ``blanking_distance_m`` to a copy of
    ``lines``: a production line with a spacing of its own is buffered by
    :data:`GRID_BLANKING_SPACING_FRACTION` of it, never less than ``floor_m``; a tie, or a line
    with nothing alongside, takes its block's distance; a configured distance applies to every
    line. ``measure`` false (survey paths that are not flight lines) leaves every spacing
    unmeasured and every line at the floor. Returns ``(lines, blanking)``, ``blanking`` from
    :func:`blanking_distances`.
    """

    result = lines.copy()
    own = line_spacings(result) if measure else np.full(len(result), np.nan)
    result["line_spacing_m"] = own
    blanking = blanking_distances(
        result["block_id"],
        measured_line_spacing(result) if measure else {},
        configured_m=configured_m,
        floor_m=floor_m,
        line_spacing=own,
    )
    block_distance = (
        result["block_id"]
        .astype(str)
        .map({block: record["blanking_distance_m"] for block, record in blanking.items()})
        .to_numpy(float)
    )
    if configured_m is not None:
        distance = np.full(len(result), float(configured_m))
    else:
        distance = np.where(
            np.isfinite(own),
            np.maximum(float(floor_m), GRID_BLANKING_SPACING_FRACTION * np.nan_to_num(own)),
            block_distance,
        )
    result["blanking_distance_m"] = distance
    return result, blanking


def _coverage_layers(lines, boundary_union, settings, distances: dict[str, dict] | None = None):
    """Each block's coverage polygon and the gaps between blocks.

    A block's polygon is its lines buffered each by its own ``blanking_distance_m`` when the
    lines carry one (:func:`assign_blanking`), else by the block's blanking distance from
    :func:`blanking_distances` when given, and by ``settings.line_buffer_m`` otherwise. The
    recorded ``buffer_m`` is the widest buffer, how far the block's grid has to reach.
    """

    import geopandas as gpd
    import shapely

    rows: list[dict[str, Any]] = []
    gap_rows: list[dict[str, Any]] = []
    for block_id, block_lines in lines.groupby("block_id"):
        blanking = (distances or {}).get(str(block_id), {})
        buffer_m = float(blanking.get("blanking_distance_m", settings.line_buffer_m))
        if "blanking_distance_m" in block_lines:
            own = block_lines["blanking_distance_m"].to_numpy(float).round(1)
            buffer_m = float(own.max())
            buffered = shapely.union_all(
                [
                    _buffer_survey_paths(block_lines.geometry[own == value], float(value))
                    for value in np.unique(own)
                ]
            )
        else:
            buffered = _buffer_survey_paths(block_lines.geometry, buffer_m)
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
                "buffer_m": buffer_m,
                "line_spacing_m": float(blanking.get("line_spacing_m", float("nan"))),
                "buffer_basis": str(blanking.get("blanking_basis", "line buffer")),
                "coverage_status": "LOCAL_QUALITATIVE_ONLY",
                "geometry": geometry,
            }
        )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows,
        columns=[
            "block_id",
            "line_count",
            "buffer_m",
            "line_spacing_m",
            "buffer_basis",
            "coverage_status",
            "geometry",
        ],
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


def _union_all(series):
    return series.union_all() if hasattr(series, "union_all") else series.unary_union
