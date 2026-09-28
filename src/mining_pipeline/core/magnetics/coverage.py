"""Audited acquisition coverage and coordinate registers for gap-filling fieldwork."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from pyproj import CRS, Transformer
from shapely import force_2d, get_parts, make_valid, maximum_inscribed_circle
from shapely.geometry import Point

from mining_pipeline.core.magnetics.acquisition import discover_campaign, sha256
from mining_pipeline.core.magnetics.processing import _read_converter_csv


def audit_sources(source_root, manifest):
    from mining_pipeline.core.magnetics import points

    inputs = discover_campaign(source_root)
    registered = {row["sha256"]: row for row in manifest["sources"]}
    roles = {
        p: role
        for role in (
            "survey",
            "point_survey",
            "base",
            "ground_survey",
            "vendor_compensation",
            "navigation",
            "reports",
            "ignored",
            "duplicates",
        )
        for p in getattr(inputs, role)
    }
    rows = []
    for path, role in sorted(roles.items()):
        digest = points.fingerprint(path)[0] if role == "point_survey" else sha256(path)
        previous = registered.get(digest)
        required = role not in ("ignored", "duplicates")
        rows.append(
            {
                "relative_path": path.relative_to(source_root).as_posix(),
                "role": role,
                "bytes": path.stat().st_size,
                "sha256": digest,
                "represented_by_hash": previous is not None,
                "processing_disposition": previous.get("processing_disposition", "")
                if previous
                else "",
                "processed_source": previous.get("source_file", "") if previous else "",
                "required": required,
            }
        )
    frame = pd.DataFrame(rows)
    missing = frame[frame.required & ~frame.represented_by_hash]
    if len(missing):
        raise ValueError(
            "Campaign is stale: these acquisition inputs are not represented by hash: "
            + ", ".join(missing.relative_path)
        )
    return frame


def gap_register(gap_geometry, *, crs, ground_coverage=None, min_area_m2=2500.0, min_width_m=20.0):
    crs = CRS(crs)
    if not crs.is_projected or any(a.unit_conversion_factor != 1 for a in crs.axis_info):
        raise ValueError("Gap coordinate registers require a projected CRS in metres")
    if not np.isfinite([min_area_m2, min_width_m]).all() or min_area_m2 < 0 or min_width_m < 0:
        raise ValueError("Gap reporting thresholds must be finite and nonnegative")
    transformer = Transformer.from_crs(crs, 4326, always_xy=True)
    polygons = [
        p
        for p in get_parts(make_valid(force_2d(gap_geometry)))
        if p.geom_type == "Polygon" and p.area > 0
    ]
    polygons.sort(key=lambda p: (-p.area, p.centroid.x, p.centroid.y))
    rows, vertices = [], []
    for i, polygon in enumerate(polygons, 1):
        circle = maximum_inscribed_circle(polygon, tolerance=1.0)
        point = Point(circle.coords[0])
        radius = circle.length
        lon, lat = transformer.transform(point.x, point.y)
        x0, y0, x1, y1 = polygon.bounds
        ground_area = (
            polygon.intersection(ground_coverage).area if ground_coverage is not None else 0.0
        )
        field = polygon.area >= min_area_m2 and 2 * radius >= min_width_m
        gap_id = f"GAP-{i:03d}"
        rows.append(
            {
                "gap_id": gap_id,
                "area_ha": polygon.area / 10000,
                "maximum_empty_width_m": 2 * radius,
                "field_gap": field,
                "easting": point.x,
                "northing": point.y,
                "longitude": lon,
                "latitude": lat,
                "west_easting": x0,
                "south_northing": y0,
                "east_easting": x1,
                "north_northing": y1,
                "ground_coverage_ha": ground_area / 10000,
                "ground_coverage_fraction": ground_area / polygon.area,
                "no_airborne_or_ground_ha": max(0.0, polygon.area - ground_area) / 10000,
                "coordinate_role": "Interior reference point in largest empty circle; not a takeoff or mission waypoint",
                "geometry": polygon,
            }
        )
        for ring_id, ring in enumerate([polygon.exterior, *polygon.interiors]):
            for sequence, (x, y) in enumerate(ring.coords):
                vertex_lon, vertex_lat = transformer.transform(x, y)
                vertices.append(
                    {
                        "gap_id": gap_id,
                        "ring_id": ring_id,
                        "ring_role": "outer" if ring_id == 0 else "hole",
                        "vertex_order": sequence,
                        "easting": x,
                        "northing": y,
                        "longitude": vertex_lon,
                        "latitude": vertex_lat,
                    }
                )
    columns = [
        "gap_id",
        "area_ha",
        "maximum_empty_width_m",
        "field_gap",
        "easting",
        "northing",
        "longitude",
        "latitude",
        "west_easting",
        "south_northing",
        "east_easting",
        "north_northing",
        "ground_coverage_ha",
        "ground_coverage_fraction",
        "no_airborne_or_ground_ha",
        "coordinate_role",
        "geometry",
    ]
    frame = gpd.GeoDataFrame(pd.DataFrame(rows, columns=columns), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    return frame, pd.DataFrame(
        vertices,
        columns=[
            "gap_id",
            "ring_id",
            "ring_role",
            "vertex_order",
            "easting",
            "northing",
            "longitude",
            "latitude",
        ],
    )


def qa_only_locations(manifest, crs):
    records = []
    for source in manifest["sources"]:
        if source.get("processing_disposition") != "QA_ONLY_NO_PRODUCTION_LINE":
            continue
        cache = Path(source["cache_metadata"])
        metadata = json.loads(cache.read_text(encoding="utf-8"))
        artifact = metadata["artifacts"]["10_hz_csv"]
        path = cache.parent / artifact["path"]
        if sha256(path) != artifact["sha256"]:
            raise ValueError(f"Converted acquisition cache hash mismatch: {source['source_file']}")
        raw = _read_converter_csv(path)
        raw = raw[
            raw.Latitude.between(-90, 90)
            & raw.Longitude.between(-180, 180)
            & raw.SpeedOverGround.notna()
        ]
        for row in raw.itertuples():
            records.append(
                {
                    "source_file": source["source_file"],
                    "speed_knots": row.SpeedOverGround,
                    "mag_valid": row.MagValid,
                    "timestamp_utc": row.timestamp.isoformat(),
                    "geometry": Point(row.Longitude, row.Latitude),
                }
            )
    frame = gpd.GeoDataFrame(
        pd.DataFrame(
            records,
            columns=["source_file", "speed_knots", "mag_valid", "timestamp_utc", "geometry"],
        ),
        geometry="geometry",
        crs=4326,
    )  # ty: ignore[no-matching-overload]
    return frame.to_crs(crs)


def execute(campaign, source_root, output, *, min_area_m2=2500.0, min_width_m=20.0):
    from mining_pipeline.products.magnetic_coverage import write_delivery

    campaign, source_root, output = (Path(p).resolve() for p in (campaign, source_root, output))
    manifests = list(campaign.glob("*Campaign_Manifest*.json"))
    packages = list(campaign.glob("*Campaign_Data*.gpkg"))
    if len(manifests) != 1 or len(packages) != 1:
        raise ValueError("Choose a campaign delivery with one manifest and one campaign GeoPackage")
    manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
    audit = audit_sources(source_root, manifest)
    package = packages[0]
    lines = gpd.read_file(package, layer="flight_lines")
    coverage = gpd.read_file(package, layer="survey_coverage")
    source_gaps = gpd.read_file(package, layer="coverage_gaps")
    selected = source_gaps[source_gaps.gap_type == "unsurveyed_between_flight_blocks"]
    known_coverage = force_2d(make_valid(coverage.geometry.union_all()))
    gap_geometry = force_2d(make_valid(selected.geometry.union_all()))
    if gap_geometry.intersection(known_coverage).area > 1.0:
        raise ValueError("Campaign gaps overlap recorded airborne coverage")
    if lines.empty or coverage.empty:
        raise ValueError("Campaign has no retained airborne coverage")
    layers = gpd.list_layers(package).name.tolist()
    ground = (
        gpd.read_file(package, layer="ground_magnetic_coverage")
        if "ground_magnetic_coverage" in layers
        else coverage.iloc[:0].copy()
    )
    ground_lines = (
        gpd.read_file(package, layer="ground_magnetic_lines")
        if "ground_magnetic_lines" in layers
        else lines.iloc[:0].copy()
    )
    ground_union = force_2d(ground.geometry.union_all())
    gaps, vertices = gap_register(
        gap_geometry,
        crs=coverage.crs,
        ground_coverage=ground_union,
        min_area_m2=min_area_m2,
        min_width_m=min_width_m,
    )
    rejected = qa_only_locations(manifest, coverage.crs)
    gaps["qa_only_gps_records"] = [int(rejected.intersects(g).sum()) for g in gaps.geometry]
    points = gaps.copy()
    points.geometry = gpd.points_from_xy(gaps.easting, gaps.northing, crs=gaps.crs)
    envelope = gpd.GeoDataFrame(
        pd.DataFrame(
            {
                "scope": ["Existing airborne campaign envelope; outside is not assessed"],
                "geometry": [known_coverage.union(gap_geometry)],
            }
        ),
        geometry="geometry",
        crs=coverage.crs,
    )  # ty: ignore[no-matching-overload]
    ground_only = ground.copy()
    ground_only.geometry = ground_only.geometry.intersection(gap_geometry)
    ground_only = ground_only[~ground_only.geometry.is_empty]
    frames = {
        "flight_gap": gaps,
        "gap_reference_point": points,
        "accepted_flight_line": lines,
        "airborne_coverage": coverage,
        "survey_envelope": envelope,
        "ground_only_in_airborne_gap": ground_only,
        "ground_survey_line": ground_lines,
    }
    frames["qa_only_acquisition_point"] = rejected
    source_counts = audit[audit.required].groupby("role").size().to_dict()
    dates = sorted({path.split("/")[0] for path in audit.loc[audit.required, "relative_path"]})
    metadata = {
        "project": manifest["project"],
        "epsg": coverage.crs.to_epsg(),
        "campaign_generated_at": manifest["generated_at"],
        "source_dates": dates,
        "source_counts": {k: int(v) for k, v in source_counts.items()},
        "source_hashes_verified": int(audit.required.sum()),
        "duplicates": int((audit.role == "duplicates").sum()),
        "airborne_qa_only_files": audit.loc[
            (audit.role == "survey")
            & (audit.processing_disposition == "QA_ONLY_NO_PRODUCTION_LINE"),
            "relative_path",
        ].tolist(),
        "accepted_flight_lines": len(lines),
        "accepted_airborne_observations": manifest["metrics"]["observations_10hz"],
        "airborne_buffer_m": manifest["settings"]["line_buffer_m"],
        "scope_area_km2": envelope.geometry.area.sum() / 1e6,
        "airborne_covered_km2": known_coverage.area / 1e6,
        "airborne_gap_km2": gap_geometry.area / 1e6,
        "ground_only_in_airborne_gaps_km2": ground_only.geometry.area.sum() / 1e6,
        "gap_polygons": len(gaps),
        "field_gap_polygons": int(gaps.field_gap.sum()),
        "min_field_area_m2": min_area_m2,
        "min_field_width_m": min_width_m,
        "manifest_sha256": sha256(manifests[0]),
        "campaign_package_sha256": sha256(package),
        "notes": [
            "Red polygons have no accepted airborne survey-line coverage under the recorded buffer rule. This is an operational coverage criterion, not the physical sensor footprint.",
            "The scope is the existing airborne survey envelope clipped by the campaign licence, not the whole licence or a confirmed planned-flight boundary. Areas outside the envelope are not assessed.",
            "Ground-only coverage is a separate orange overlay. It does not establish airborne coverage.",
            "Rejected flight files and transit readings may exist in these areas; no accepted survey coverage does not mean no raw record exists.",
            "Missing base-station correction is a processing-quality issue, not an unsurveyed area; it is not added to the red polygons.",
            "Coordinates mark gap interiors and complete polygon rings. They are ground reference coordinates, not executable flight paths; no altitude is assigned.",
        ],
        "live_ai_used": False,
        "external_delivery_used": False,
    }
    output.mkdir(parents=True, exist_ok=True)
    audit.to_csv(output / "Source_Audit.csv", index=False)
    gaps.drop(columns="geometry").to_csv(
        output / "All_Gap_Coordinates.csv", index=False, float_format="%.6f"
    )
    gaps[gaps.field_gap].drop(columns="geometry").to_csv(
        output / "Field_Gap_Coordinates.csv", index=False, float_format="%.6f"
    )
    vertices.to_csv(output / "Gap_Boundary_Vertices.csv", index=False, float_format="%.6f")
    (output / "Coverage_Summary.json").write_text(
        json.dumps(metadata, indent=2, allow_nan=False), encoding="utf-8"
    )
    write_delivery(output, frames, metadata)
    return metadata
