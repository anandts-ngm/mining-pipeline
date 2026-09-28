"""Bounded presentation interpolation and contours, separate from inversion inputs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import numpy as np


@dataclass(frozen=True)
class MapSurface:
    interpolated: np.ndarray
    smoothed: np.ndarray
    support: np.ndarray


def bin_observations(observations, shape, transform, *, value_column=None):
    """Median selected readings per cell, without interpolation; defaults to corrected anomaly."""
    import pandas as pd
    from rasterio.transform import rowcol

    column = value_column or ("levelled_nt" if "levelled_nt" in observations else "tmi_anomaly_nt")
    rows, cols = rowcol(transform, observations.geometry.x, observations.geometry.y)
    rows, cols = np.asarray(rows), np.asarray(cols)
    values = observations[column].to_numpy(float)
    valid = (rows >= 0) & (rows < shape[0]) & (cols >= 0) & (cols < shape[1]) & np.isfinite(values)
    bins = (
        pd.DataFrame({"row": rows[valid], "col": cols[valid], "value": values[valid]})
        .groupby(["row", "col"])
        .value.agg(["median", "count"])
    )
    grid = np.full(shape, np.nan)
    counts = np.zeros(shape, dtype="uint32")
    index = (
        bins.index.get_level_values(0).to_numpy(int),
        bins.index.get_level_values(1).to_numpy(int),
    )
    grid[index], counts[index] = bins["median"], bins["count"]
    return grid, counts


def fill_between_lines(values, transform, coverage, *, max_gap_m=120.0, smoothing_m=25.0):
    """Fill within each block's hull, bounded by distance to its finite source grid cells.

    Arrays are north-up raster rows. Support is 0 outside, 1 in the input grid,
    2 in the added interpolation. The caller declares whether the input cells contain
    measured medians or equivalent-source predictions.
    """
    from rasterio.features import geometry_mask
    from scipy.interpolate import LinearNDInterpolator
    from scipy.ndimage import distance_transform_edt, gaussian_filter
    from scipy.spatial import QhullError

    if max_gap_m < 0 or smoothing_m < 0:
        raise ValueError("map distances must be nonnegative")
    if transform.b or transform.d or transform.a <= 0 or transform.e >= 0:
        raise ValueError("magnetic maps require an unrotated north-up grid")
    values = np.asarray(values, dtype=float)
    filled = np.full_like(values, np.nan)
    smoothed = np.full_like(values, np.nan)
    support = np.zeros(values.shape, dtype="uint8")
    rows, cols = np.indices(values.shape)
    x = transform.c + (cols + 0.5) * transform.a
    y = transform.f + (rows + 0.5) * transform.e
    for geometry in coverage.geometry:
        original = geometry_mask([geometry], values.shape, transform, invert=True)
        known = original & np.isfinite(values)
        if not known.any():
            continue
        hull = geometry_mask([geometry.convex_hull], values.shape, transform, invert=True)
        distance = distance_transform_edt(~known, sampling=(-transform.e, transform.a))
        candidate = hull & ~known & (distance <= max_gap_m) & (support == 0)
        block = np.where(known, values, np.nan)
        if candidate.any() and known.sum() >= 3:
            try:
                interpolate = LinearNDInterpolator(np.c_[x[known], y[known]], values[known])
                block[candidate] = interpolate(x[candidate], y[candidate])
            except QhullError:
                # Collinear source cells cannot support a 2-D interpolation.
                pass
        valid = np.isfinite(block)
        blurred = block
        if smoothing_m:
            sigma = (smoothing_m / -transform.e, smoothing_m / transform.a)
            weights = gaussian_filter(valid.astype(float), sigma=sigma)
            total = gaussian_filter(np.nan_to_num(block), sigma=sigma)
            blurred = np.divide(total, weights, out=np.full_like(total, np.nan), where=weights > 0)
        # A later block's measured footprint takes precedence over earlier gap filling.
        take = valid & ((support == 0) | known)
        filled[take] = block[take]
        smoothed[take] = blurred[take]
        support[take] = np.where(known[take], 1, 2)
    if not np.isfinite(filled).any():
        raise ValueError("no finite magnetic grid cells intersect the survey coverage")
    return MapSurface(filled, smoothed, support)


def colour_limits(values, *, signed=False):
    finite = np.asarray(values)[np.isfinite(values)]
    if not finite.size:
        raise ValueError("cannot style an empty magnetic field")
    lower, upper = np.percentile(finite, (2, 98))
    if signed:
        limit = max(abs(lower), abs(upper), 1e-6)
        return -float(limit), float(limit)
    return float(lower), float(max(upper, lower + 1e-6))


def contour_layers(values, transform, crs, lower, upper, *, interval_nt=50.0, bands=28):
    """Shared contour vertices give adjacent filled bands identical boundaries, without overlap."""
    import contourpy
    import geopandas as gpd
    from shapely.geometry import LineString, Polygon

    if interval_nt <= 0 or bands < 2:
        raise ValueError("contour interval must be positive and at least two bands are required")
    values = np.asarray(values)
    x = transform.c + (np.arange(values.shape[1]) + 0.5) * transform.a
    y = transform.f + (np.arange(values.shape[0]) + 0.5) * transform.e
    generator = contourpy.contour_generator(
        x=x,
        y=y[::-1],
        z=np.ma.masked_invalid(values[::-1]),
        corner_mask=False,
        fill_type="OuterOffset",
        line_type="Separate",
    )
    finite = values[np.isfinite(values)]
    edges = np.unique(
        np.r_[
            min(float(finite.min()) - 1, lower),
            np.linspace(lower, upper, bands + 1)[1:-1],
            max(float(finite.max()) + 1, upper),
        ]
    )
    polygons = []
    for low, high in zip(edges[:-1], edges[1:], strict=True):
        points, offsets = cast(
            tuple[list[np.ndarray], list[np.ndarray]],
            generator.filled(float(low), float(high)),
        )
        for vertices, rings in zip(points, offsets, strict=True):
            coordinates = [
                vertices[start:end] for start, end in zip(rings[:-1], rings[1:], strict=True)
            ]
            polygon = Polygon(coordinates[0], coordinates[1:])
            if not polygon.is_empty and polygon.area > 0:
                polygons.append(
                    {
                        "lower_nt": low,
                        "upper_nt": high,
                        "anomaly_nt": (low + high) / 2,
                        "geometry": polygon,
                    }
                )
    # Keep pathological ranges from producing thousands of contour levels.
    interval = max(interval_nt, np.ceil(np.ptp(finite) / (80 * interval_nt)) * interval_nt)
    contours = []
    levels = np.arange(np.ceil(finite.min() / interval) * interval, finite.max(), interval)
    for level in levels:
        for points in generator.lines(float(level)):
            if len(points) > 1:
                line = LineString(points)
                if line.length > 0:
                    contours.append({"anomaly_nt": float(level), "geometry": line})
    return (
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            polygons,
            columns=["lower_nt", "upper_nt", "anomaly_nt", "geometry"],
            geometry="geometry",
            crs=crs,
        ),
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            contours, columns=["anomaly_nt", "geometry"], geometry="geometry", crs=crs
        ),
        edges,
        float(interval),
    )


def measured_line_segments(observations, *, max_distance_m=20.0, max_time_s=5.0):
    """Colour successive accepted readings; never connect different sources/lines or data gaps."""
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString

    column = "levelled_nt" if "levelled_nt" in observations else "tmi_anomaly_nt"
    keys = [name for name in ("source_file", "block_id", "line_id") if name in observations]
    records = []
    for _key, frame in observations.groupby(keys):
        frame = frame.sort_values("timestamp_utc")
        xy = np.c_[frame.geometry.x, frame.geometry.y]
        values = frame[column].to_numpy(float)
        times = pd.to_datetime(frame["timestamp_utc"], utc=True, format="mixed")
        gaps = times.diff().dt.total_seconds().to_numpy()
        distance = np.linalg.norm(np.diff(xy, axis=0), axis=1)
        for i in np.flatnonzero(
            (distance > 0)
            & (distance <= max_distance_m)
            & (gaps[1:] > 0)
            & (gaps[1:] <= max_time_s)
            & np.isfinite(values[:-1])
            & np.isfinite(values[1:])
        ):
            records.append(
                {
                    **{key: frame.iloc[i][key] for key in keys},
                    "anomaly_nt": float((values[i] + values[i + 1]) / 2),
                    "geometry": LineString(xy[i : i + 2]),
                }
            )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        records,
        columns=[*keys, "anomaly_nt", "geometry"],
        geometry="geometry",
        crs=observations.crs,
    )
