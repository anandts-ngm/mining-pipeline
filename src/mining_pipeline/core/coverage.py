"""Where each dataset actually covers ground, as a map layer rather than a spreadsheet row.

An audit that lists 79 files tells a geologist what exists. It does not tell them whether the
1:50,000 geology sheet reaches the licence, whether the satellite scenes overlap, or where the
survey has no terrain data at all. Those are spatial questions and they need spatial answers, so
each dataset's footprint is recorded as a polygon carrying the provenance that decides how much
authority it has - source scale, native CRS, resolution.

Footprints are reprojected to the project CRS by densifying the source outline before
transforming it. A raster in geographic coordinates has curved edges in a projected CRS, and
transforming four corners alone would cut the corners off its real coverage.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: Vertices per footprint edge when reprojecting. Enough that the error from treating a
#: transformed edge as straight stays well below one pixel at these scales.
_EDGE_VERTICES = 25


@dataclass(frozen=True)
class CoverageEntry:
    """One dataset whose ground coverage is being recorded."""

    dataset_id: str
    category: str
    path: Path
    #: Map scale the dataset was compiled at, where that is a meaningful property of it.
    #: A fault traced from a 1:500,000 sheet is not equivalent to one from a 1:50,000 sheet.
    source_scale: str = ""
    confidence: str = ""
    note: str = ""


def _densified_outline(bounds, count: int = _EDGE_VERTICES):
    """The bounds rectangle with intermediate vertices along each edge."""

    from shapely.geometry import Polygon

    left, bottom, right, top = bounds
    xs = [left + (right - left) * i / count for i in range(count)]
    ys = [bottom + (top - bottom) * i / count for i in range(count)]
    ring = (
        [(x, bottom) for x in xs]
        + [(right, y) for y in ys]
        + [(x, top) for x in reversed(xs)]
        + [(left, y) for y in reversed(ys)]
    )
    return Polygon(ring)


def raster_coverage(entry: CoverageEntry, *, target_epsg: int) -> dict[str, object] | None:
    """Footprint and provenance for one raster, or ``None`` when it cannot be read.

    A raster that will not open is not an error here - Phase 01 exists partly to find those, and
    the file still gets an audit row. It simply has no footprint to draw.
    """

    import rasterio
    from pyproj import CRS, Transformer
    from shapely.ops import transform as shapely_transform

    try:
        with rasterio.open(entry.path) as reader:
            crs = reader.crs
            bounds = reader.bounds
            width, height = reader.width, reader.height
            resolution = abs(float(reader.res[0]))
            band_count = reader.count
    except Exception:
        return None
    if crs is None:
        return None

    outline = _densified_outline(bounds)
    native = CRS.from_user_input(crs)
    target = CRS.from_epsg(target_epsg)
    if native != target:
        project = Transformer.from_crs(native, target, always_xy=True).transform
        outline = shapely_transform(project, outline)

    native_epsg = native.to_epsg()
    # Metres per pixel is only meaningful once the resolution is in a projected unit; a degree
    # figure would read as sub-metre precision on a 30 m product.
    metric = native.axis_info and native.axis_info[0].unit_name in {"metre", "meter"}
    return {
        "dataset_id": entry.dataset_id,
        "category": entry.category,
        "filename": entry.path.name,
        "native_epsg": native_epsg if native_epsg is not None else 0,
        "declared_crs_matches_target": bool(native_epsg == target_epsg),
        "width_px": width,
        "height_px": height,
        "band_count": band_count,
        "pixel_size_m": round(resolution, 4) if metric else 0.0,
        "pixel_size_native": round(resolution, 8),
        "size_bytes": entry.path.stat().st_size,
        "source_scale": entry.source_scale,
        "confidence": entry.confidence,
        "note": entry.note,
        "geometry": outline,
    }


COVERAGE_COLUMNS = [
    "dataset_id",
    "category",
    "filename",
    "native_epsg",
    "declared_crs_matches_target",
    "width_px",
    "height_px",
    "band_count",
    "pixel_size_m",
    "pixel_size_native",
    "size_bytes",
    "source_scale",
    "confidence",
    "note",
    "geometry",
]


def coverage_index(entries: list[CoverageEntry], *, target_epsg: int):
    """A footprint layer for every readable raster in ``entries``.

    Returns an empty typed layer rather than nothing when no raster is readable, so the
    deliverable exists and says "no coverage" instead of going missing.
    """

    import geopandas as gpd

    rows = [
        row
        for row in (raster_coverage(entry, target_epsg=target_epsg) for entry in entries)
        if row is not None
    ]
    if not rows:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {name: [] for name in COVERAGE_COLUMNS},
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        )
    frame = gpd.GeoDataFrame(rows, geometry="geometry", crs=f"EPSG:{target_epsg}")  # ty: ignore[no-matching-overload]
    return frame.reindex(columns=COVERAGE_COLUMNS)
