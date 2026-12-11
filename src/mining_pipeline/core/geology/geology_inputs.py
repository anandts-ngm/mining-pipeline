"""Located geological observations and source-attributed stratigraphic context."""

from __future__ import annotations

import geopandas as gpd
import pandas as pd
from shapely import force_2d

from mining_pipeline.core.geology.field_mapping import (
    _canonicalise,
    _deduplicate,
    _shared_identifiers,
)
from mining_pipeline.core.spatial.vector_io import read_layer_as_written, to_target_crs


def read_observations(specs, *, resolve, fingerprint, epsg, aoi):
    frames, inventory = [], []
    for spec in specs:
        root = resolve(spec["path"])
        paths = sorted(root.rglob(spec["glob"])) if spec.get("glob") else [root]
        if not paths:
            raise ValueError(f"no geological observation databases found: {root}")
        for path in paths:
            fingerprint(path, "field geological observations")
            frame = _canonicalise(read_layer_as_written(path, spec.get("layer")))
            inventory.append({"source": str(path), "records": len(frame)})
            if frame.empty:
                continue
            frame = to_target_crs(frame, epsg)
            frame.geometry = frame.geometry.map(force_2d)
            frame["source_capture"] = (
                path.relative_to(root).as_posix() if root.is_dir() else path.name
            )
            frames.append(frame[frame.intersects(aoi)])
    if not frames:
        empty = gpd.GeoDataFrame(pd.DataFrame({"geometry": []}), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
        return empty, {"sources": inventory, "duplicates": 0}
    merged = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=epsg)  # ty: ignore[no-matching-overload]
    deduplicated = _deduplicate(merged, "observation")
    merged, duplicates = deduplicated.frame, deduplicated.dropped
    fields = [
        "observation_id",
        "work_date",
        "rock_type",
        "rock_description",
        "alteration",
        "alteration_2",
        "alteration_3",
        "alteration_intensity",
        "mineralization",
        "mineralization_2",
        "mineralization_3",
        "mineralization_intensity",
        "str_type",
        "str_strike",
        "str_dip_angle",
        "str_dip_dir",
        "str_dip_azimuth",
        "str_reliability",
        "str_method",
        "str_note",
        "gps_accuracy_m",
        "source_capture",
        "edit_conflict",
        "geometry",
    ]
    return merged[[c for c in fields if c in merged]].reset_index(drop=True), {
        "sources": inventory,
        "duplicates": duplicates,
        "retained": len(merged),
        "identifier_conflicts": sorted(_shared_identifiers(merged, "observation")),
        "superseded_edits": deduplicated.superseded,
        "edit_conflicts": list(deduplicated.conflicts),
    }


def stratigraphic_context(spec, *, resolve, fingerprint):
    """Order supplied source interpretations without assigning ages to spectral polygons."""
    result = dict(spec)
    sources = []
    for item in spec.get("sources", []):
        source = resolve(item["path"])
        if not source.is_file():
            raise FileNotFoundError(source)
        fingerprint(source, "geological map / stratigraphic source")
        sources.append(dict(item, path=str(source)))
    source_ids = {s["id"] for s in sources}
    units = spec.get("units", [])
    for unit in units:
        if unit.get("source_id") not in source_ids or not unit.get("description"):
            raise ValueError("stratigraphic units require a resolvable source and description")
    result["sources"] = sources
    result["units"] = sorted(units, key=lambda u: u["order_youngest_first"])
    result["thickness_status"] = (
        "Unknown; equal-height boxes are schematic, not measured thickness."
    )
    result["spatial_assignment"] = (
        "Regional source context; ages are not assigned to ASTER domains."
    )
    return result
