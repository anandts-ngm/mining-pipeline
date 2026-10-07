"""Where each dataset actually covers ground, as a map layer rather than a spreadsheet row.

An audit that lists 79 files tells a geologist what exists. It does not tell them whether the
1:50,000 geology sheet reaches the licence, whether the satellite scenes overlap, or where the
survey has no terrain data at all. Those are spatial questions and they need spatial answers, so
each dataset's footprint is recorded as a polygon carrying the provenance that decides how much
authority it has - source scale, native CRS, resolution.

Footprints follow the outer pixel edges, including rotated or sheared affine transforms. They
describe the raster extent, not the locations of valid observations within its NoData mask.
Source edges are densified before reprojection to approximate their transformed curves; the
accuracy of that approximation depends on the extent and the CRS transformation.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from math import isfinite
from pathlib import Path

#: Segments per source edge for approximating nonlinear CRS transformations.
_EDGE_SEGMENTS = 25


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


def _densified_outline(corners, count: int = _EDGE_SEGMENTS):
    """The affine footprint with every corner and intermediate edge vertices."""

    from shapely.geometry import Polygon

    ring = []
    for edge, (x0, y0) in enumerate(corners):
        x1, y1 = corners[(edge + 1) % len(corners)]
        ring.extend((x0 + (x1 - x0) * i / count, y0 + (y1 - y0) * i / count) for i in range(count))
    return Polygon(ring)


def _validate_outline(outline, entry: CoverageEntry, *, stage: str) -> None:
    if (
        not all(isfinite(value) for point in outline.exterior.coords for value in point)
        or outline.is_empty
        or not isfinite(outline.area)
        or outline.area <= 0
        or not outline.is_valid
    ):
        raise ValueError(
            f"Raster {entry.dataset_id!r} ({entry.path}) has an invalid {stage} footprint"
        )


def raster_coverage(entry: CoverageEntry, *, target_epsg: int) -> dict[str, object] | None:
    """Footprint and provenance, ``None`` for unreadable data, or an invalid-geometry error.

    A raster that will not open is not an error here - Phase 01 exists partly to find those, and
    the file still gets an audit row. It simply has no footprint to draw.
    Readable rasters with invalid georeferencing raise an error identifying the source rather
    than appearing as valid coverage or an empty successful audit.
    """

    import rasterio
    from pyproj import CRS, Transformer
    from pyproj.exceptions import ProjError
    from shapely.errors import GEOSException
    from shapely.ops import transform as shapely_transform

    try:
        with rasterio.open(entry.path) as reader:
            crs = reader.crs
            width, height = reader.width, reader.height
            affine = reader.transform
            corners = tuple(
                affine * pixel_corner
                for pixel_corner in ((0, 0), (width, 0), (width, height), (0, height))
            )
            resolution = abs(float(reader.res[0]))
            band_count = reader.count
    except Exception:
        return None
    if crs is None:
        return None

    native = CRS.from_user_input(crs)
    target = CRS.from_epsg(target_epsg)
    determinant = affine.a * affine.e - affine.b * affine.d
    if (
        not all(isfinite(value) for value in tuple(affine)[:6])
        or not isfinite(determinant)
        or determinant == 0
        or not all(isfinite(value) for corner in corners for value in corner)
    ):
        raise ValueError(
            f"Raster {entry.dataset_id!r} ({entry.path}) has an invalid affine footprint"
        )
    try:
        outline = _densified_outline(corners)
    except GEOSException as exc:
        raise ValueError(
            f"Raster {entry.dataset_id!r} ({entry.path}) has an invalid source footprint: {exc}"
        ) from exc
    _validate_outline(outline, entry, stage="source")
    if native != target:
        try:
            project = partial(
                Transformer.from_crs(native, target, always_xy=True).transform, errcheck=True
            )
            outline = shapely_transform(project, outline)
        except (ProjError, GEOSException) as exc:
            raise ValueError(
                f"Raster {entry.dataset_id!r} ({entry.path}) footprint projection failed: {exc}"
            ) from exc
        _validate_outline(outline, entry, stage="projected")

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
