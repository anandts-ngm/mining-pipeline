"""Shared Phase 03 QGIS styles and scientific context selections."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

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
    ("Sentinel2_Geology_RGB_B12_B08_B03", "Sentinel-2 geological composite", "rgb"),
)


def phase02_raster_support(paths: Iterable[Path]):
    """Select one declared terrain family and its source-bound display derivatives."""
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.terrain.global_dem import (
        is_retired_terrain,
        read_terrain_contract,
        select_terrain,
    )

    candidates = tuple(sorted(path for path in paths if not is_retired_terrain(path)))
    selected = select_terrain(candidates, purpose="surface")
    support = []
    if selected is not None:
        parent = read_terrain_contract(selected)
        if parent is None:
            raise ValueError("Selected terrain has no scientific contract")
        product = parent.provenance.parameters["terrain_product"]
        parent_hash = sha256_file(selected)
        support.append((selected, f"Terrain ({product['product_id']})", "terrain", "elevation"))
        for quantity, display, ramp in (
            ("hillshade_intensity", "Hillshade", None),
            ("slope_angle", "Slope (degrees)", "spectral"),
        ):
            for path in candidates:
                contract = read_terrain_contract(path)
                if contract is None or quantity not in {q.name for q in contract.quantities}:
                    continue
                if (
                    contract.provenance.source_id == parent.provenance.source_id
                    and contract.provenance.parameters.get("terrain_product") == product
                    and contract.provenance.parameters.get("parent_elevation_sha256") == parent_hash
                ):
                    support.append((path, f"{display} ({product['product_id']})", ramp, quantity))
                    break
    for marker, display, ramp in PHASE02_SUPPORT:
        source = next((path for path in candidates if marker in path.name), None)
        if source is not None:
            support.append((source, display, ramp, "spectral_composite"))
    return tuple(support)


PHASE02_SUPPORT_VECTORS: tuple[tuple[str, str, float], ...] = (
    ("DEM_Lineament_Draft", "150,60,150,255", 0.3),
    ("DEM_Drainage_Network", "30,120,220,255", 0.3),
)
