"""Read analytical values from received geochemical grids and delineate high-tail support."""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_PERCENTILE = 95.0
DEFAULT_MIN_AREA_M2 = 10_000.0
_ELEMENT = re.compile(r"(?:^|_)([A-Za-z][A-Za-z0-9]*)_PPM_Grid$", re.IGNORECASE)


def element_from_name(path: Path) -> str:
    match = _ELEMENT.search(Path(path).stem)
    if match is None:
        raise ValueError(f"geochemical grid filename does not identify an element: {path.name}")
    token = match.group(1)
    return token[:1].upper() + token[1:].lower()


def analytical_band(reader) -> int:
    """Return the value band, refusing rendered RGB exports with no analytical channel."""

    if reader.driver == "NWT_GRD" and reader.count >= 4:
        return 4
    if reader.count == 1:
        return 1
    raise ValueError(
        f"{reader.name} is a {reader.count}-band rendered raster, not an analytical value grid"
    )


def anomaly_polygons(
    path: Path,
    aoi,
    *,
    target_epsg: int,
    percentile: float = DEFAULT_PERCENTILE,
    min_area_m2: float = DEFAULT_MIN_AREA_M2,
):
    """Return p-percentile polygons from the grid's analytical channel within ``aoi``.

    The received grid is already an interpolation, so this function does not reconstruct assays or
    claim a validated anomaly. It extracts the declared numerical channel, calculates one exact
    scene/AOI threshold, polygonises coherent high-tail cells, and carries that limitation forward.
    """

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio.features import shapes
    from rasterio.mask import mask as raster_mask
    from scipy import ndimage
    from shapely.geometry import mapping, shape

    if not 0 < percentile < 100:
        raise ValueError("percentile must be between 0 and 100")
    path = Path(path)
    with rasterio.open(path) as reader:
        if reader.crs is None:
            raise ValueError(f"geochemical grid has no CRS: {path}")
        band = analytical_band(reader)
        source_aoi = aoi
        if source_aoi.crs is None:
            raise ValueError("geochemical-grid AOI has no CRS")
        if source_aoi.crs != reader.crs:
            source_aoi = source_aoi.to_crs(reader.crs)
        geometries = [
            mapping(geometry) for geometry in source_aoi.geometry if not geometry.is_empty
        ]
        if not geometries:
            raise ValueError("geochemical-grid AOI has no usable geometry")
        try:
            values, transform = raster_mask(
                reader, geometries, crop=True, filled=False, indexes=band
            )
        except ValueError:
            return _empty(target_epsg)
        valid_values = np.asarray(np.ma.compressed(values), dtype="float64")
        valid_values = valid_values[np.isfinite(valid_values)]
        if not valid_values.size:
            return _empty(target_epsg)
        threshold = float(np.percentile(valid_values, percentile))
        valid = ~np.ma.getmaskarray(values)
        candidates = valid & np.isfinite(np.asarray(values)) & (np.asarray(values) >= threshold)
        simplify_tolerance = 0.0
        if reader.crs.is_projected:
            pixel_area = abs(transform.a * transform.e - transform.b * transform.d)
            simplify_tolerance = float(np.sqrt(pixel_area))
            minimum_pixels = max(1, int(np.ceil(min_area_m2 / pixel_area)))
            labels, _count = ndimage.label(
                candidates, structure=ndimage.generate_binary_structure(2, 1)
            )
            component_sizes = np.bincount(labels.ravel())
            retained = component_sizes >= minimum_pixels
            retained[0] = False
            candidates = retained[labels]
        polygons = [
            shape(geometry)
            for geometry, value in shapes(
                candidates.astype("uint8"), mask=candidates, transform=transform
            )
            if value == 1
        ]
        source_crs = reader.crs

    if not polygons:
        return _empty(target_epsg)
    element = element_from_name(path)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "element": [element] * len(polygons),
            "threshold_ppm": [threshold] * len(polygons),
            "percentile": [percentile] * len(polygons),
            "source_file": [path.name] * len(polygons),
            "source_band": [band] * len(polygons),
            "validation_status": ["Historical derived-grid support"] * len(polygons),
            "limitation": [
                "Received interpolated grid; p95 is calculated from its numerical channel within "
                "the licence context. Confirm against sample-level assays and QA/QC; not ore proof"
            ]
            * len(polygons),
        },
        geometry=polygons,
        crs=source_crs,
    )
    if frame.crs is None or frame.crs.to_epsg() != target_epsg:
        frame = frame.to_crs(epsg=target_epsg)
    frame = frame[frame.geometry.area >= min_area_m2].reset_index(drop=True)
    if len(frame):
        if simplify_tolerance:
            frame["geometry"] = frame.geometry.simplify(simplify_tolerance, preserve_topology=True)
        frame["area_ha"] = (frame.geometry.area / 10_000.0).round(3)
    return frame


def _empty(target_epsg: int):
    import geopandas as gpd

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "element": [],
            "threshold_ppm": [],
            "percentile": [],
            "source_file": [],
            "source_band": [],
            "validation_status": [],
            "limitation": [],
            "area_ha": [],
        },
        geometry=[],
        crs=f"EPSG:{target_epsg}",
    )
