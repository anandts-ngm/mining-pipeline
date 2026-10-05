"""Render Phase 02 QGIS projects and operator method notes."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.spatial import vector_io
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

    rasters = [p for p in dict.fromkeys(raster_paths) if p.suffix == ".tif"]
    terrain_name: str | None = None
    for path in sorted(rasters, key=lambda p: p.name):
        try:
            with rasterio.open(path) as reader:
                band_count = reader.count
        except Exception:
            continue
        layer_group = group(path.name)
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
                raster_style=raster_style(path, band_count),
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


def write_method_notes(
    pdir: Path, *, project_prefix: str, epsg: int, sentinel_resolution_m: float
) -> tuple[Path, ...]:
    prefix = project_prefix
    notes = {
        pdir
        / "01_Sentinel2_SNAP13"
        / "04_Indices"
        / f"{prefix}_Sentinel2_Method_Note.md": _SENTINEL_NOTE,
        pdir
        / "02_ASTER_Workflow_v5"
        / "04_Index_Calculation"
        / f"{prefix}_ASTER_Method_Note.md": _ASTER_NOTE,
        pdir
        / "03_KOMPSAT2_ILWIS368_QGIS"
        / "04_Orthorectification"
        / f"{prefix}_KOMPSAT2_Method_Note.md": _KOMPSAT_NOTE,
        pdir
        / "04_ALOS_ASTERGDEM_GlobalMapper_QGIS"
        / "05_Drainage_Watershed"
        / f"{prefix}_Drainage_Watershed_Contour_Method_Note.md": _HYDRO_NOTE,
        pdir
        / "05_Basemap_Google_HighRes"
        / "03_QAQC"
        / f"{prefix}_Basemap_Interpretation_Method_Note.md": _BASEMAP_NOTE,
    }
    for path, text in notes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            text.replace("EPSG:32647", f"EPSG:{epsg}").replace(
                "{{sentinel_target_resolution_m}}",
                f"{sentinel_resolution_m:g}",
            ),
            encoding="utf-8",
        )
    return tuple(sorted(notes))


_SUPPORT_FOOTER = (
    "\n\n> **validation_status:** Support evidence only.  \n"
    "> **limitation:** Not ore proof; requires field/lab validation.\n"
)

_SENTINEL_NOTE = (
    "# Phase 02 — Sentinel-2 indices/masks/composites\n\n"
    "Each registered L2A SAFE archive and the exact pinned supplementary SAFE source is\n"
    "processed separately. Received derivatives retain their own source and quality limits;\n"
    "they do not acquire SAFE calibration or QA by association. The native processing record\n"
    "binds archive SHA-256, metadata and band members, acquisition identity, per-band grids,\n"
    "calibration, product hashes, parameters, code hashes and software versions. Phase 02\n"
    "checks the index, own usable mask and sampled auxiliary products against that record\n"
    "before and after candidate processing; inconsistent acquisitions remain unavailable.\n\n"
    "Surface reflectance = (DN + BOA_ADD_OFFSET) / BOA_QUANTIFICATION_VALUE using metadata\n"
    "for each spectral band. Reflectance is a fraction; indices are dimensionless. Native\n"
    "B02/B03/B04/B08 sampling is 10 m; red-edge B05/B06/B07/B8A and SWIR B11/B12 sampling is\n"
    "20 m, as is SCL. Reflectance uses bilinear resampling and SCL uses nearest-neighbour\n"
    "resampling onto the configured EPSG:32647 grid ({{sentinel_target_resolution_m}} m).\n"
    "A finer delivered grid does not create independent finer geological support. Actual\n"
    "source grids and product-specific nominal support remain recorded in product metadata.\n\n"
    "Quality screening inside the Phase 01 licence-plus-1-km AOI:\n"
    "- NDVI = (B08 − B04) / (B08 + B04); VegetationMask: NDVI > 0.3 or SCL class 4\n"
    "- NDWI = (B03 − B08) / (B03 + B08); WaterMask: NDWI > 0.2 or SCL class 6\n"
    "- CloudShadowMask: SCL classes 1, 2, 3, 8, 9, 10 and 11 (saturation, dark/shadow,\n"
    "  cloud, cirrus and snow); SCL NoData and nonfinite inputs provide no valid support\n"
    "- per-band contributor QA maps native SCL bare/unclassified classes 5 and 7 onto each\n"
    "  spectral source grid, rejects source invalid/fill pixels, then follows that band's\n"
    "  bilinear kernel to the target; every required band's contributing support must qualify\n"
    "- UsablePixelMask: valid pixels outside vegetation, water and cloud/shadow exclusions\n"
    "  with conservative per-band contributor support. Binary masks use 0/1 and 255 NoData;\n"
    "  1 means excluded in exclusion masks and retained in UsablePixelMask\n"
    "Geological ratios are masked to usable support; composites and NDVI/NDWI remain\n"
    "inspectable context. Products are COGs with explicit units, NoData and source metadata.\n\n"
    "Products and formulas:\n"
    "- Natural RGB = B04/B03/B02; Geology RGB = B12/B08/B03; FalseColor = B08/B04/B03\n"
    "- lithology index stack = ratios B11/B12, B08/B11, B04/B03\n"
    "- alteration indices: iron-oxide B04/B02, ferric B11/B08, clay/SWIR B11/B12,\n"
    "  ferrous B12/B08, brightness (B02+B03+B04)/3\n\n"
    "Candidates require coherent high-tail contrast in at least two indices (95th percentile\n"
    "and 10,000 m² minimum area by default). Constant bands do not vote; tied upper plateaus\n"
    "vote only when lower background exists. Source-specific parameters, actual evaluated\n"
    "thresholds and method/code/software identity are retained even for empty results. No\n"
    "threshold is invented where no usable pixels exist. Dates and correlated indices do\n"
    "not supply independent evidence families. Measurement uncertainty remains unknown and\n"
    "no mineral identity, ore, grade, geological uniqueness or drilling readiness is inferred.\n"
    + _SUPPORT_FOOTER
)

_ASTER_NOTE = (
    "# Phase 02 — ASTER calibrated spectral support\n\n"
    "The implemented processing sequence reads scene acquisition date, band gains and solar\n"
    "geometry, applies DN-to-radiance calibration and computes optical TOA reflectance unless\n"
    "declared surface-reflectance products are supplied. VNIR, SWIR and TIR retain independent\n"
    "15 m, 30 m and 90 m grids in the configured projected CRS. TIR indices use at-sensor\n"
    "radiance, not surface emissivity or mineral abundance. Post-March-2008 SWIR is excluded;\n"
    "available VNIR/TIR processing continues and missing SWIR is recorded explicitly.\n\n"
    "Heuristic fill/vegetation/water/shadow/cloud screening precedes relative spectral\n"
    "thresholds (95th percentile by default) inside the analysis AOI. Coincident spectral\n"
    "groups form support polygons at the configured minimum area; correlated responses are\n"
    "hypotheses, not mineral identifications or independent probabilities. The processing JSON\n"
    "records actual formulas, available bands, thresholds, source hashes, software, parameters\n"
    "and limitations. No atmospheric correction or terrain orthorectification is asserted\n"
    "for L1B TOA products. Without an HDF4-capable GDAL the workflow records its data gap.\n"
    + _SUPPORT_FOOTER
)

_KOMPSAT_NOTE = (
    "# Phase 02 — KOMPSAT-2 orthorectification & pan-sharpening\n\n"
    "The pipeline hashes the five registered parent images and every `.txt`, `.rpc` and `.eph`\n"
    "sidecar, validates the embedded RPC and L1G metadata, and uses the registered ALOS-PALSAR\n"
    "DEM for RPC terrain correction onto the exact Phase 01 licence-plus-1-km AOI. Band identity:\n"
    "PN=PAN, M1=Green, M2=Blue, M3=NIR, M4=Red. Steps: ortho each band → EPSG:32647; MS band\n"
    "stack (B1=Blue,B2=Green,B3=Red,B4=NIR); true-colour (R/G/B = Red/Green/Blue); false-colour\n"
    "(NIR/Red/Green); NDVI = (NIR − Red)/(NIR + Red) only with explicit validated band\n"
    "reflectance calibration. Otherwise NDVI is all-NoData and contributes no exposure votes.\n"
    "Brovey RGB pan-sharpen → orthobasemap;\n"
    "Canny/Hough lineament candidates → review GeoPackage. Outcrop, access-track and disturbance\n"
    "layers stay empty until an evidence-based interpretation supplies them. The registered EULA\n"
    "remains absent; processing stays local and excludes provider egress and\n"
    "external publication. Keep .rpc/.eph/.txt with their parent.\n" + _SUPPORT_FOOTER
)

_HYDRO_NOTE = (
    "# Phase 02 — Contour / drainage network / watershed (computed)\n\n"
    "The pipeline produces the raster terrain derivatives (multi-azimuth hillshade, slope,\n"
    "aspect, TRI, profile/plan curvature, flow-accumulation) in 04_Terrain_Derivatives, and the\n"
    "**vector** products below from each current-run DEM whose own profile permits them, using\n"
    "WhiteboxTools. Source DEMs, profiles and multi-azimuth lineament inputs stay separate.\n\n"
    "- Contour (gpkg): interval from the DEM profile, attribute `HEIGHT`.\n"
    "- Drainage network (gpkg): FillDepressions → D8Pointer → D8FlowAccumulation →\n"
    "  ExtractStreams (cell threshold from the DEM profile) → RasterStreamsToVector.\n"
    "- Watershed / catchments (gpkg): Subbasins, one catchment per stream link, slivers below\n"
    "  the configured minimum area dropped. Subbasins rather than Basins: on a clipped DEM the latter returns a single\n"
    "  catchment covering nearly the whole clip, which cannot localize a stream-sediment anomaly.\n"
    "  Pour points are not produced.\n\n"
    "The DEM is cast to float32 with missing cells preserved as nodata -9999 before filling;\n"
    "a range check rejects an invalid filled surface. Raster D8 accumulation is separately\n"
    "recorded as no-depression-fill observed-domain routing. Delivered grid spacing does not\n"
    "establish native terrain resolution: an ASF RTC auxiliary DEM may be resampled SRTM/NED.\n"
    "Source provenance and unknown vertical datum remain explicit in the processing record.\n"
    "Used in Phase 8 stream-sediment / heavy-mineral follow-up.\n" + _SUPPORT_FOOTER
)

_BASEMAP_NOTE = (
    "# Phase 02 — Google / high-resolution basemap interpretation (orchestrated)\n\n"
    "Registered basemap-full inputs are reprojected without clipping; basemap-clip inputs\n"
    "are reprojected and clipped to the licence-plus-1-km AOI. Both use the configured\n"
    "EPSG:32647 grid and are delivered as COGs in 02_Reproject_Clip. Each source's native CRS\n"
    "and resolution are inspected from its raster; input numbers and sampling vary by area.\n"
    "Resampling does not establish finer observation support. These basemaps provide context\n"
    "for manual interpretation of access tracks, exposed outcrop and old workings. Such\n"
    "interpretations require recorded evidence and are not generated by reprojection.\n"
    + _SUPPORT_FOOTER
)
