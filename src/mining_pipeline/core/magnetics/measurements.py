"""Georeferenced magnetic measurements and acquisition paths for full-coverage mapping."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError


def usable_readings(
    frame,
    *,
    time="timestamp",
    field="Mag",
    quality="MagValid",
    latitude="Latitude",
    longitude="Longitude",
):
    """The acceptance rule every geometry adapter applies before it chooses readings.

    A reading is usable when it has a time, a position, a finite positive total field and no
    instrument flag marking it invalid. A source that records no quality flag at all has not
    flagged its readings invalid, so its readings are judged on the other tests alone.
    """
    recorded = (
        frame["mag_valid_recorded"].astype(bool)
        if "mag_valid_recorded" in frame
        else pd.Series(quality in frame, index=frame.index)
    )
    flag = frame[quality] if quality in frame else pd.Series(np.nan, index=frame.index)
    values = pd.to_numeric(frame[field], errors="coerce").to_numpy(float)
    return (
        frame[time].notna()
        & (flag.eq(1) | ~recorded)
        & (np.isfinite(values) & (values > 0))
        & frame[latitude].between(-90, 90)
        & frame[longitude].between(-180, 180)
    )


def filter_measurements(frames, settings, *, dem_path=None, deduplicate=True):
    """Select supported measurements before choosing supplied or detected path geometry."""
    from pyproj import Transformer

    from mining_pipeline.core.magnetics.navigation import interpolate_navigation_speed

    projector = Transformer.from_crs(4326, settings.target_epsg, always_xy=True)
    selected, records = {}, []
    identities = set()
    maximum_gap = max(2.0 * settings.navigation_tolerance_s, 0.0)
    path_tolerance = min(0.1, settings.grid_spacing_m / 100.0)
    for source, original in frames.items():
        frame = interpolate_navigation_speed(original.sort_values("timestamp"))
        basic = usable_readings(frame)
        altitude = _navigation_heights(frame, maximum_gap)
        located = basic.to_numpy() & np.isfinite(altitude)
        clearance = _terrain_clearance(frame, altitude, located, projector, dem_path, settings)
        grounded = (
            located
            & (settings.minimum_terrain_clearance_m > 0)
            & (clearance < settings.minimum_terrain_clearance_m)
        )
        valid = located & ~grounded
        record = {
            "source": source,
            "input_rows": len(frame),
            "invalid_field_time_or_position": int((~basic).sum()),
            "missing_bracketed_height": int((basic & ~np.isfinite(altitude)).sum()),
            "below_minimum_terrain_clearance": int(grounded.sum()),
            "terrain_clearance_unknown": int((located & ~np.isfinite(clearance)).sum()),
            "terrain_clearance_basis": settings.terrain_clearance_basis,
            "path_simplification_tolerance_m": path_tolerance,
        }
        separation = (
            _navigation_heights(frame, maximum_gap, column="geoid_separation_m")
            if "geoid_separation_m" in frame
            else None
        )
        frame = frame.loc[valid].copy()
        frame["Altitude"] = altitude[valid]
        if separation is not None:
            frame["geoid_separation_m"] = separation[valid]
        before = len(frame)
        if deduplicate:
            columns = ["timestamp", "Mag", "Latitude", "Longitude", "Altitude"]
            columns += [
                c
                for c in (
                    "instrument_id",
                    "correction_history",
                    "vertical_reference",
                    "mag_valid_recorded",
                    "MagValid",
                    "Counter",
                    "measurement_uncertainty_nt",
                )
                if c in frame
            ]
            keys = frame[columns].astype(object).where(frame[columns].notna(), None)
            keep = []
            for key in keys.itertuples(index=False, name=None):
                # Column names prevent frames with different recorded metadata from colliding.
                identity = (tuple(columns), key)
                keep.append(identity not in identities)
                identities.add(identity)
            frame = frame.iloc[np.flatnonzero(keep)].copy()
        record["duplicate_measurements"] = before - len(frame)
        record["selected_rows"] = len(frame)
        records.append(record)
        if frame.empty:
            continue
        for column in ("Track", "SpeedOverGround"):
            if column not in frame:
                frame[column] = np.nan
        selected[source] = frame
    return selected, records


def select_measurements(frames, settings, *, dem_path=None, deduplicate=True):
    """Build acquisition paths from measurements passing the common selection rules."""
    import geopandas as gpd
    from pyproj import Transformer
    from shapely.geometry import LineString, Point

    selected, records = filter_measurements(
        frames, settings, dem_path=dem_path, deduplicate=deduplicate
    )
    projector = Transformer.from_crs(4326, settings.target_epsg, always_xy=True)
    maximum_gap = max(2.0 * settings.navigation_tolerance_s, 0.0)
    path_tolerance = min(0.1, settings.grid_spacing_m / 100.0)
    rows = []
    for source, original in selected.items():
        frame = original.reset_index(drop=True)
        selected[source] = frame
        x, y = projector.transform(frame.Longitude, frame.Latitude)
        elapsed = frame.timestamp.diff().dt.total_seconds().to_numpy()
        distance = np.r_[0.0, np.hypot(np.diff(x), np.diff(y))]
        # A time gap or a navigation jump cannot become a fictitious connecting survey path.
        split = (
            (elapsed > maximum_gap)
            | (elapsed <= 0)
            | (distance > 25.0 * np.nan_to_num(elapsed) + settings.grid_spacing_m)
        )
        split[0] = False
        for indices in np.split(np.arange(len(frame)), np.flatnonzero(split)):
            if not indices.size:
                continue
            part = frame.iloc[indices]
            coordinates = np.column_stack((x[indices], y[indices]))
            geometry = (
                LineString(coordinates).simplify(path_tolerance)
                if len(np.unique(coordinates, axis=0)) > 1
                else Point(coordinates[0])
            )
            dx, dy = coordinates[-1] - coordinates[0]
            azimuth = math.degrees(math.atan2(dx, dy)) % 360
            rows.append(
                {
                    "source_stem": source,
                    "selection_start_row": int(indices[0]),
                    "selection_end_row": int(indices[-1]),
                    "start_utc": part.timestamp.iloc[0].isoformat(),
                    "end_utc": part.timestamp.iloc[-1].isoformat(),
                    "duration_s": float(
                        (part.timestamp.iloc[-1] - part.timestamp.iloc[0]).total_seconds()
                    ),
                    "length_m": geometry.length,
                    "straightness": math.hypot(dx, dy) / geometry.length
                    if geometry.length
                    else 0.0,
                    "azimuth_deg": azimuth,
                    "survey_axis_deg": azimuth % 180,
                    "direction": "N" if dy >= 0 else "S",
                    "median_speed_knots": float(part.SpeedOverGround.median()),
                    "accepted_gps_samples": int(part.LocationSource.eq("G").sum()),
                    "sample_coverage_fraction": 1.0,
                    "line_acceptance": "ALL_VALID_MEASUREMENTS",
                    "geometry_role": "ACQUISITION_PATH",
                    "geometry": geometry,
                }
            )
    if not rows:
        raise MagneticCampaignError(
            "no valid georeferenced magnetic measurements with known heights"
        )
    return (
        selected,
        gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=settings.target_epsg),  # ty: ignore[no-matching-overload]
        records,
    )


def observations_from_paths(frames, paths, target_epsg):
    parts = []
    for path in paths.itertuples():
        part = (
            frames[path.source_stem]
            .iloc[path.selection_start_row : path.selection_end_row + 1]
            .copy()
        )
        part["line_id"], part["block_id"] = path.line_id, path.block_id
        part["gps_altitude_m"] = part.Altitude
        parts.append(part)
    result = observation_frame(pd.concat(parts, ignore_index=True), target_epsg)
    result["survey_selection"] = "all_valid"
    return result


def _terrain_clearance(frame, altitude, located, projector, dem_path, settings):
    """Sensor height above the terrain model; NaN where the reading or the terrain is unknown."""
    clearance = np.full(len(frame), np.nan)
    if dem_path is None or not located.any():
        return clearance
    import geopandas as gpd

    x, y = projector.transform(
        frame.Longitude.to_numpy(float)[located], frame.Latitude.to_numpy(float)[located]
    )
    points = gpd.GeoDataFrame(geometry=gpd.points_from_xy(x, y), crs=settings.target_epsg)  # ty: ignore[no-matching-overload]
    terrain = sample_raster(dem_path, points) + float(settings.dem_vertical_offset_m or 0.0)
    clearance[located] = altitude[located] - terrain
    return clearance


def rebuild_acquisition_paths(observations, lines, boundary, settings):
    """Preserve acquisition order and gaps without noding paths at their own crossings."""
    from shapely import get_parts
    from shapely.geometry import GeometryCollection, LineString, MultiLineString, Point

    result = lines[lines.line_id.isin(observations.line_id)].copy()
    tolerance = min(0.1, settings.grid_spacing_m / 100)
    for line_id, group in observations.groupby("line_id", sort=False):
        group = group.assign(
            path_time=pd.to_datetime(group.timestamp_utc, utc=True, format="ISO8601")
        ).sort_values("path_time", kind="stable")
        xy = np.column_stack((group.geometry.x, group.geometry.y))
        elapsed = group.path_time.diff().dt.total_seconds().to_numpy()
        gaps = (elapsed <= 0) | (elapsed > 2 * settings.navigation_tolerance_s)
        gaps |= np.r_[False, np.hypot(*np.diff(xy, axis=0).T)] > (
            25 * np.nan_to_num(elapsed) + settings.grid_spacing_m
        )
        if "acquisition_sequence" in group:
            gaps |= group.acquisition_sequence.diff().fillna(1).to_numpy() != 1
        gaps[0] = False
        parts = []
        for coordinates in np.split(xy, np.flatnonzero(gaps)):
            if len(np.unique(coordinates, axis=0)) == 1:
                parts.append(Point(coordinates[0]))
                continue
            path = LineString(coordinates)
            simplified = path.simplify(tolerance)
            if boundary.covers(simplified):
                parts.append(simplified)
                continue
            # Clip only individual acquisition segments. Intersecting a whole looping path
            # nodes every self-crossing and loses both continuity and repeat traversals.
            chain = []
            for start, end in zip(coordinates[:-1], coordinates[1:], strict=True):
                clipped = LineString([start, end]).intersection(boundary)
                for segment in get_parts(clipped):
                    if segment.geom_type != "LineString" or segment.is_empty:
                        continue
                    vertices = list(segment.coords)
                    if np.linalg.norm(np.asarray(vertices[-1]) - start) < np.linalg.norm(
                        np.asarray(vertices[0]) - start
                    ):
                        vertices.reverse()
                    if chain and np.allclose(chain[-1], vertices[0], rtol=0, atol=1e-7):
                        chain.extend(vertices[1:])
                    else:
                        if len(chain) > 1:
                            parts.append(LineString(chain))
                        chain = vertices
            if len(chain) > 1:
                parts.append(LineString(chain))
        geometry = (
            parts[0]
            if len(parts) == 1
            else MultiLineString(parts)
            if all(p.geom_type == "LineString" for p in parts)
            else GeometryCollection(parts)
        )
        index = result.index[result.line_id.eq(line_id)][0]
        result.at[index, "geometry"] = geometry
        result.at[index, "length_m"] = geometry.length
    for column in ("survey_axis_deg", "spacing_from_previous_m", "cross_coordinate_m"):
        result[column] = np.nan
    return result


def _navigation_heights(frame, maximum_gap_s, column="Altitude"):
    """A navigation-fix quantity at every reading, interpolated only between nearby fixes."""
    fixes = (
        frame.loc[frame.LocationSource.eq("G"), ["timestamp", column]]
        .replace([np.inf, -np.inf], np.nan)
        .dropna()
        .sort_values("timestamp")
        .drop_duplicates("timestamp")
    )
    result = np.full(len(frame), np.nan)
    if fixes.empty:
        return result
    origin = fixes.timestamp.iloc[0]
    times = (frame.timestamp - origin).dt.total_seconds().to_numpy(float)
    fix_times = (fixes.timestamp - origin).dt.total_seconds().to_numpy(float)
    if len(fixes) == 1:
        result[times == fix_times[0]] = float(fixes[column].iloc[0])
        return result
    right = np.searchsorted(fix_times, times, side="left").clip(1, len(fixes) - 1)
    left = right - 1
    within = (times >= fix_times[left]) & (times <= fix_times[right])
    supported = within & (
        (fix_times[right] - fix_times[left] <= maximum_gap_s)
        | (times == fix_times[left])
        | (times == fix_times[right])
    )
    result[supported] = np.interp(times[supported], fix_times, fixes[column])
    return result


#: The columns of an observation frame, in order.
OBSERVATION_COLUMNS = [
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


def observation_frame(frame, target_epsg):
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
    keep = list(OBSERVATION_COLUMNS)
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


def sample_raster(path: Path, points) -> np.ndarray:
    from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

    if points.crs is None:
        raise ValueError("magnetic observation CRS is missing")
    epsg = points.crs.to_epsg()
    if epsg is None:
        points = points.to_crs(4326)
        epsg = 4326
    terrain = RasterTerrain(path, epsg=epsg, fallback=np.nan)
    return terrain(points.geometry.x.to_numpy(float), points.geometry.y.to_numpy(float))
