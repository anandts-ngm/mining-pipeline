"""Phase 03 map and QGIS presentation products."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from mining_pipeline.core.datasets import naming
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import pdf_map

SYNTHESIS_GROUPS: dict[str, str] = {
    "license_boundary": "00_PROJECT_CONTROL",
    "buffer_5km_10km_20km_25km": "00_PROJECT_CONTROL",
    "tectonic_terrane_context_polygon": "01_TECTONIC_TERRANE",
    "metallogenic_zones_polygon": "02_REGIONAL_METALLOGENY",
    "ore_district_node_context_polygon": "02_REGIONAL_METALLOGENY",
    "geology_units_200k_polygon": "03_REGIONAL_GEOLOGY_200K",
    "geology_units_50k_polygon": "04_LOCAL_GEOLOGY_50K",
    "faults_structures_line": "04_LOCAL_GEOLOGY_50K",
    "intrusive_contacts_line": "04_LOCAL_GEOLOGY_50K",
    "dyke_vein_line": "04_LOCAL_GEOLOGY_50K",
    "mineral_occurrences_point": "05_MINERAL_OCCURRENCES",
    "mineralized_points_point": "05_MINERAL_OCCURRENCES",
    "prospectivity_target_zones_polygon": "06_HISTORICAL_PROSPECTIVITY",
    "source_material_observation_point": "06_HISTORICAL_PROSPECTIVITY",
    "source_material_route_line": "06_HISTORICAL_PROSPECTIVITY",
    "source_material_trench_pit_point": "06_HISTORICAL_PROSPECTIVITY",
    "cmcs_nearest_occurrences_point": "07_CMCS_MRPAM_CONTEXT",
}

SYNTHESIS_SYMBOLS: dict[str, tuple[str, float]] = {
    "license_boundary": ("227,26,28,255", 0.8),
    "buffer_5km_10km_20km_25km": ("120,120,120,255", 0.4),
    "tectonic_terrane_context_polygon": ("90,60,150,255", 0.7),
    "metallogenic_zones_polygon": ("102,13,140,255", 0.6),
    "ore_district_node_context_polygon": ("160,80,180,255", 0.5),
    "geology_units_200k_polygon": ("140,120,90,255", 0.3),
    "geology_units_50k_polygon": ("110,90,60,255", 0.3),
    "faults_structures_line": ("20,20,20,255", 0.5),
    "intrusive_contacts_line": ("200,60,20,255", 0.5),
    "dyke_vein_line": ("230,120,20,255", 0.35),
    "mineral_occurrences_point": ("200,20,20,255", 2.2),
    "mineralized_points_point": ("240,140,0,255", 2.4),
    "prospectivity_target_zones_polygon": ("20,140,80,255", 0.7),
    "source_material_observation_point": ("40,90,190,255", 1.6),
    "source_material_route_line": ("40,90,190,255", 0.3),
    "source_material_trench_pit_point": ("120,60,20,255", 1.8),
    "cmcs_nearest_occurrences_point": ("150,20,150,255", 2.0),
}

PHASE02_SUPPORT: tuple[tuple[str, str, str | None], ...] = (
    ("ALOS-PALSAR_DEM_12p5m_UTM47N_Clip5km", "Terrain (ALOS-PALSAR DEM)", "terrain"),
    ("ALOS-PALSAR_DEM_12p5m_UTM47N_Hillshade_Az315", "Hillshade 315 deg", None),
    ("ASTER_Alteration_Support_Class", "ASTER alteration support class", "spectral"),
    ("ASTER_Porphyry_Target_Score", "ASTER alteration score", "spectral"),
    ("Sentinel2_Geology_RGB_B12_B08_B03", "Sentinel-2 geological composite", "rgb"),
    ("KOMPSAT2_Pansharpened_Orthobasemap", "KOMPSAT-2 pansharpened basemap", "rgb"),
)

PHASE02_SUPPORT_VECTORS: tuple[tuple[str, str, float], ...] = (
    ("KOMPSAT2_Lineament_Outcrop_Interpretation", "180,20,180,255", 0.4),
    ("DEM_Lineament_Draft", "150,60,150,255", 0.3),
    ("DEM_Drainage_Network", "30,120,220,255", 0.3),
)


def write_context_maps(
    output_root: Path,
    evidence_path: Path,
    evidence_layers: Collection[str],
    boundary: tuple,
    *,
    target_epsg: int,
    data_prefix: str,
    project_code: str,
    project_name: str,
    crs_label: str,
    run_id: str,
    dry_run: bool,
) -> tuple[Path, Path]:
    def geometries(layer_name: str) -> tuple:
        if dry_run or layer_name not in evidence_layers:
            return ()
        frame = vector_io.read_layer(evidence_path, layer_name)
        if frame.crs is None or frame.crs.to_epsg() != target_epsg:
            raise ValueError(f"Phase 03 map layer {layer_name} is not in the target CRS")
        return tuple(geometry for geometry in frame.geometry if not geometry.is_empty)

    rings = geometries("buffer_5km_10km_20km_25km")
    metallogenic = geometries("metallogenic_zones_polygon")
    ore_context = geometries("ore_district_node_context_polygon")
    occurrences = (
        *geometries("cmcs_nearest_occurrences_point"),
        *geometries("mineralized_points_point"),
    )
    regional_path = (
        output_root
        / "03_Regional_Metallogenic_1M500K"
        / naming.data_name(data_prefix, "RegionalMetallogenic_Context_Map", version=1, ext="pdf")
    )
    pdf_map.write_map_pdf(
        regional_path,
        title="Phase 3 Regional Metallogenic Context Map",
        subtitle=f"{project_code} / {project_name} - regional context only",
        crs_label=crs_label,
        run_id=run_id,
        layers=(
            pdf_map.MapLayer(
                "25 km context rings", rings, stroke=(0.35, 0.35, 0.35), line_width=0.9, dashed=True
            ),
            pdf_map.MapLayer(
                "Metallogenic context", metallogenic, stroke=(0.55, 0.0, 0.75), line_width=1.4
            ),
            pdf_map.MapLayer(
                "Ore district/node context", ore_context, stroke=(0.9, 0.28, 0.0), line_width=1.4
            ),
            pdf_map.MapLayer("Licence boundary", boundary, stroke=(0.0, 0.2, 0.75), line_width=2.0),
        ),
        notes=(
            "Only exact manifest-authorized metallogenic geometry is drawn.",
            (
                "No reviewed metallogenic zone geometry is present; the map records that gap."
                if not metallogenic and not ore_context
                else "Regional geometry remains historical/contextual support evidence."
            ),
        ),
        footer="Historical/contextual support only - not mineralization proof.",
        empty_message=(
            "Dry-run layout only; no source geometry was opened."
            if dry_run
            else "No usable regional context geometry was available."
        ),
    )
    cmcs_path = (
        output_root
        / "08_CMCS_MRPAM_Buffer_Check_5km_10km_20km_25km"
        / naming.data_name(data_prefix, "CMCS_Context_Map", version=1, ext="pdf")
    )
    pdf_map.write_map_pdf(
        cmcs_path,
        title="Phase 3 CMCS/MRPAM Context Map",
        subtitle=f"{project_code} / {project_name} - 5/10/20/25 km context",
        crs_label=crs_label,
        run_id=run_id,
        layers=(
            pdf_map.MapLayer(
                "CMCS 5/10/20/25 km rings",
                rings,
                stroke=(0.35, 0.35, 0.35),
                line_width=0.9,
                dashed=True,
            ),
            pdf_map.MapLayer(
                "Context occurrences",
                occurrences,
                stroke=(0.65, 0.0, 0.0),
                fill=(0.92, 0.08, 0.08),
                line_width=1.2,
            ),
            pdf_map.MapLayer("Licence boundary", boundary, stroke=(0.0, 0.2, 0.75), line_width=2.0),
        ),
        notes=(
            "The 25 km ring is an occurrence-coverage tool, not a mineralization boundary.",
            (
                "No external CMCS occurrence geometry is present; available registered points only."
                if not occurrences
                else "Displayed occurrences remain historical/contextual support evidence."
            ),
        ),
        footer="Context only - not proof of mineralization inside the licence.",
        empty_message=(
            "Dry-run layout only; no source geometry was opened."
            if dry_run
            else "No usable CMCS context geometry was available."
        ),
    )
    return regional_path, cmcs_path
