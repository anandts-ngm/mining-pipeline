"""QGIS presentation rules shared by Phase 02 remote-sensing products."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.terrain.drone_survey import display_range
from mining_pipeline.products import qgis_project

_GROUPS: tuple[tuple[str, str], ...] = (
    ("Sentinel2_", "02_SENTINEL2"),
    ("KOMPSAT2_", "04_KOMPSAT2"),
    ("ASTER-GDEM", "05_TERRAIN"),
    ("ALOS-PALSAR", "05_TERRAIN"),
    ("ASTER_", "03_ASTER_ALTERATION"),
    ("Contours", "06_DRAINAGE"),
    ("Drainage", "06_DRAINAGE"),
    ("Watersheds", "06_DRAINAGE"),
    ("RemoteSensing_Anomalies", "07_RS_INTERPRETATION"),
    ("Lineament", "07_RS_INTERPRETATION"),
    ("Outcrop", "07_RS_INTERPRETATION"),
    ("GoogleMaps", "01_BASEMAP_REFERENCE"),
    ("HighResolution", "01_BASEMAP_REFERENCE"),
    ("GeoreferencedSatelliteRaster", "01_BASEMAP_REFERENCE"),
)


def group(name: str) -> str:
    return next((group for token, group in _GROUPS if token in name), "08_OTHER")


def raster_style(path: Path, band_count: int):
    name = path.name
    if band_count >= 3:
        low, high = display_range(path, bands=(1, 2, 3))
        return qgis_project.rgb_style(minimum=low, maximum=high)
    if "Hillshade" in name:
        return qgis_project.gray_style(0.0, 255.0)
    if "Mask" in name or "Binary" in name:
        return qgis_project.gray_style(0.0, 1.0)
    if "NDVI" in name or "NDWI" in name:
        return qgis_project.diverging_style(1.0)
    low, high = display_range(path)
    if "Curvature" in name:
        return qgis_project.diverging_style(max(abs(low), abs(high)))
    if "Aspect" in name:
        return qgis_project.pseudocolor_style(0.0, 360.0, ramp="aspect")
    if "SlopeDeg" in name:
        return qgis_project.pseudocolor_style(0.0, max(high, 1.0), ramp="spectral")
    if "DEM" in name and "Clip" in name:
        return qgis_project.pseudocolor_style(low, high, ramp="terrain")
    return qgis_project.pseudocolor_style(low, high, ramp="spectral")


def vector_geometry(path: Path, layer: str) -> str | None:
    import geopandas as gpd

    try:
        frame = gpd.read_file(path, layer=layer, rows=1)
    except Exception:
        return None
    if frame.empty or frame.geometry.iloc[0] is None:
        return None
    return {
        "Point": "Point",
        "MultiPoint": "Point",
        "LineString": "LineString",
        "MultiLineString": "MultiLineString",
        "Polygon": "Polygon",
        "MultiPolygon": "MultiPolygon",
    }.get(frame.geometry.iloc[0].geom_type)


def vector_symbol(geometry: str, layer: str):
    if geometry in {"LineString", "MultiLineString"}:
        colour = "30,120,220,255" if "drainage" in layer else "20,20,20,255"
        return qgis_project.line_symbol(colour, 0.3)
    if geometry in {"Polygon", "MultiPolygon"}:
        colour = "200,120,40,255" if "alteration" in layer else "120,120,120,255"
        return qgis_project.polygon_outline(colour, 0.4)
    return qgis_project.point_symbol("220,60,20,255", 1.6)


def boundary_source(phase01_directory: Path) -> Path | None:
    if not phase01_directory.is_dir():
        return None
    return next(iter(sorted(phase01_directory.glob("*LicenseBoundary*.gpkg"))), None)


def boundary_extent(source: Path | None):
    import geopandas as gpd

    if source is None:
        return None
    try:
        minx, miny, maxx, maxy = gpd.read_file(source, layer="license_boundary").total_bounds
    except Exception:
        return None
    margin = max(maxx - minx, maxy - miny) * 0.1
    return qgis_project.QgzExtent(minx - margin, miny - margin, maxx + margin, maxy + margin)
