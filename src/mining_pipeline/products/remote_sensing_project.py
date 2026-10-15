"""Render Phase 02 QGIS projects from declared scientific outputs."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.core.spatial.raster_display import display_range
from mining_pipeline.core.terrain.global_dem import (
    is_retired_terrain,
    read_terrain_contract,
    select_terrain,
)
from mining_pipeline.products import qgis_project

_GROUPS: tuple[tuple[str, str], ...] = (
    ("Sentinel2_", "02_SENTINEL2"),
    ("ASTER-GDEM", "05_TERRAIN"),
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


def raster_style(path: Path, band_count: int, *, terrain_quantity: str | None = None):
    name = path.name
    if terrain_quantity == "hillshade_intensity":
        return qgis_project.gray_style(0.0, 255.0)
    if terrain_quantity in {"slope_angle", "aspect_angle", "elevation"}:
        low, high = display_range(path)
        if terrain_quantity == "aspect_angle":
            return qgis_project.pseudocolor_style(0.0, 360.0, ramp="aspect")
        return qgis_project.pseudocolor_style(
            low, high, ramp="terrain" if terrain_quantity == "elevation" else "spectral"
        )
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


def write_geology_project(
    path: Path,
    *,
    raster_paths,
    vector_paths,
    boundary,
    terrain_path,
    epsg: int,
    data_prefix: str,
    project_name: str,
) -> int:
    """One QGIS project carrying every Phase 02 product, grouped and styled.

    Phase 02 answers where to look: where alteration support sits, which structures show,
    where outcrop is exposed and where terrain allows access. That is a reading task, and it
    needs the layers in one project in a sensible order - not eighty files in six folders.
    """

    import os

    import rasterio

    from mining_pipeline.products import qgis_project

    qgz_path = path

    def rel(path: Path) -> str:
        return Path(os.path.relpath(path, qgz_path.parent)).as_posix()

    layers: list[qgis_project.QgzLayer] = []
    if boundary is not None:
        layers.append(
            qgis_project.QgzLayer(
                name="License Boundary",
                source=f"{rel(boundary)}|layername=license_boundary",
                geometry="MultiPolygon",
                symbol=qgis_project.polygon_outline("227,26,28,255", 0.8),
                group="00_PROJECT_CONTROL",
            )
        )

    rasters = [
        p for p in dict.fromkeys(raster_paths) if p.suffix == ".tif" and not is_retired_terrain(p)
    ]
    if terrain_path is not None and is_retired_terrain(terrain_path):
        terrain_path = None
    selected_terrain = select_terrain(rasters, purpose="surface")
    if selected_terrain is not None:
        terrain_path = selected_terrain
    terrain_name: str | None = None
    for path in sorted(rasters, key=lambda p: p.name):
        try:
            with rasterio.open(path) as reader:
                band_count = reader.count
        except Exception:
            continue
        contract = read_terrain_contract(path)
        quantity = (
            contract.quantities[0].name if contract is not None and contract.quantities else None
        )
        layer_group = (
            "05_TERRAIN" if contract is not None or path == terrain_path else group(path.name)
        )
        # The clipped DEM is the terrain surface, and it is a Phase 02 output - so unlike
        # Phase 01 this project can carry a 3D scene without referencing anything it does
        # not own.
        is_terrain = path == terrain_path
        name = path.stem.replace(f"{data_prefix}_", "")
        if is_terrain and terrain_name is None:
            terrain_name = name
        layers.append(
            qgis_project.QgzLayer(
                name=name,
                source=rel(path),
                geometry="Raster",
                provider="gdal",
                # Only the basemap starts visible: eighty rasters drawn at once is unreadable,
                # and a geologist switches one interpretation layer on at a time.
                visible=layer_group == "01_BASEMAP_REFERENCE" and "HighResolution" in path.name,
                group=layer_group,
                raster_style=raster_style(path, band_count, terrain_quantity=quantity),
            )
        )

    for path in dict.fromkeys(vector_paths):
        if path.suffix != ".gpkg":
            continue
        for layer_name in vector_io.list_gpkg_layers(path):
            geometry = vector_geometry(path, layer_name)
            if geometry is None:
                continue
            layers.append(
                qgis_project.QgzLayer(
                    name=layer_name,
                    source=f"{rel(path)}|layername={layer_name}",
                    geometry=geometry,
                    symbol=vector_symbol(geometry, layer_name),
                    group=group(path.name),
                )
            )

    qgis_project.write_layered_qgz(
        qgz_path,
        epsg=epsg,
        title=f"{project_name} Phase 2 Remote Sensing Geology",
        layers=layers,
        initial_extent=boundary_extent(boundary),
        terrain_layer_name=terrain_name,
    )
    return len(layers)
