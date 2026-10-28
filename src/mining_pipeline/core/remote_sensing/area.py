"""Native-grid AOI windows and polygon masks shared by satellite adapters."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import numpy as np
from rasterio.errors import WindowError
from rasterio.features import geometry_mask, geometry_window
from rasterio.windows import Window
from rasterio.windows import transform as window_transform

from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData


@dataclass(frozen=True)
class AreaWindow:
    window: Any
    transform: Any
    geometry: Any = None


def bounds_frame(bounds):
    """A scene's declared ``bounds`` (``coordinates`` west, south, east, north in ``crs``) as a
    one-rectangle frame."""

    import geopandas as gpd
    from shapely.geometry import box

    coordinates = np.asarray(bounds.get("coordinates"), dtype=float)
    if (
        coordinates.shape != (4,)
        or not np.isfinite(coordinates).all()
        or not (coordinates[0] < coordinates[2] and coordinates[1] < coordinates[3])
    ):
        raise ValueError(
            "satellite bounds require increasing finite coordinates; split dateline-crossing areas into polygons"
        )
    return gpd.GeoDataFrame({"geometry": [box(*coordinates)]}, crs=bounds["crs"])  # ty: ignore[no-matching-overload]


def bounded_area(aoi, bounds):
    """The campaign area restricted to a scene's declared bounds, or the bounds alone where the
    campaign declares no area. Each area row keeps its identity, so per-licence coverage holds."""

    if bounds is None:
        return aoi
    rectangle = bounds_frame(bounds)
    if aoi is None:
        return rectangle
    clipped = aoi.clip(rectangle.to_crs(aoi.crs).geometry.iloc[0])
    clipped = clipped[~clipped.geometry.is_empty]
    if clipped.empty:
        raise NoUsableData("the scene's declared bounds do not overlap the campaign area")
    return clipped


def prepare_area(aoi, crs, transform, width: int, height: int, *, bounds=None) -> AreaWindow:
    if crs is None or transform.determinant == 0 or not np.isfinite(tuple(transform)).all():
        raise ValueError("satellite AOI selection requires a valid source CRS and affine")
    full = Window.from_slices((0, height), (0, width))
    geometry = None
    if aoi is not None:
        if (
            aoi.crs is None
            or aoi.empty
            or aoi.geometry.is_empty.any()
            or not aoi.geometry.is_valid.all()
        ):
            raise ValueError("satellite AOI requires valid nonempty geometry and an explicit CRS")
        if not set(aoi.geom_type) <= {"Polygon", "MultiPolygon"}:
            raise ValueError("satellite AOI must contain polygons")
        geometry = aoi.to_crs(crs).geometry.union_all()
    if bounds is not None:
        rectangle = bounds_frame(bounds).to_crs(crs).geometry.iloc[0]
        geometry = rectangle if geometry is None else geometry.intersection(rectangle)
    if geometry is None:
        return AreaWindow(full, transform)
    if geometry.is_empty or geometry.area <= 0:
        raise NoUsableData("requested satellite areas do not overlap")
    grid = SimpleNamespace(transform=transform, width=width, height=height)
    try:
        window = geometry_window(grid, [geometry])
    except WindowError as exc:
        raise NoUsableData("requested area and satellite source grid do not overlap") from exc
    return AreaWindow(window, window_transform(window, transform), geometry)


def source_window(area: AreaWindow, window):
    return Window.from_slices(
        (
            area.window.row_off + window.row_off,
            area.window.row_off + window.row_off + window.height,
        ),
        (area.window.col_off + window.col_off, area.window.col_off + window.col_off + window.width),
    )


def valid_pixels(area: AreaWindow, window):
    shape = int(window.height), int(window.width)
    if area.geometry is None:
        return np.ones(shape, dtype=bool)
    return geometry_mask(
        [area.geometry], shape, window_transform(window, area.transform), invert=True
    )


def declaration(area: AreaWindow):
    import json

    return {
        "source_window": [
            int(area.window.col_off),
            int(area.window.row_off),
            int(area.window.width),
            int(area.window.height),
        ],
        "polygon_in_source_crs": json.loads(json.dumps(area.geometry.__geo_interface__))
        if area.geometry is not None
        else None,
        "mask_rule": "Pixel centre inside declared polygon; outside pixels are unknown",
    }
