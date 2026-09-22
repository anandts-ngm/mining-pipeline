"""Resolve a portable planning specification and execute the drill-target search."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import geopandas as gpd
import pandas as pd

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.evidence import (
    UnsupportedVolumeError,
    read_geochemistry,
    read_volume,
)
from mining_pipeline.core.drilling.planning import plan_holes
from mining_pipeline.core.magnetics.bodies import terrain_sampler
from mining_pipeline.core.vector_io import read_boundary, to_target_crs


def execute(spec_path: Path, output: Path, *, render=True):
    from mining_pipeline.products.drill_programme import write_delivery

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    epsg = int(spec["epsg"])
    from pyproj import CRS

    crs = CRS.from_epsg(epsg)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info):
        raise ValueError("drill planning requires a projected CRS with metre units")
    settings = Settings(**spec.get("settings", {}))

    def path(value):
        p = Path(value).expanduser()
        return p.resolve() if p.is_absolute() else (spec_path.parent / p).resolve()

    def frame(item):
        if isinstance(item, list):
            return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat([frame(x) for x in item], ignore_index=True), crs=f"EPSG:{epsg}"
            )
        return to_target_crs(gpd.read_file(path(item["path"]), layer=item["layer"]), epsg)

    output.mkdir(parents=True, exist_ok=True)
    equipment = json.loads(path(spec["equipment"]).read_text(encoding="utf-8"))
    rigs = [Rig(**item) for item in equipment["rigs"]]
    boundary = to_target_crs(read_boundary(path(spec["boundary"])), epsg)
    planning_boundary = None
    search_area = boundary.geometry.union_all()
    if spec.get("planning_boundary"):
        planning_boundary = to_target_crs(read_boundary(path(spec["planning_boundary"])), epsg)
        search_area = search_area.intersection(planning_boundary.geometry.union_all())
        if search_area.is_empty or search_area.area <= 0:
            raise ValueError("planning boundary has no area inside the licence")
    terrain = terrain_sampler(path(spec["terrain"]), epsg=epsg, fallback_elevation=float("nan"))
    ip_lines = frame(spec["ip_lines"])
    magnetic_lines = frame(spec["magnetic_lines"])
    footprints = frame(spec["magnetic_footprints"])
    sources = []

    def fingerprint(p, role):
        with p.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        sources.append({"path": str(p), "role": role, "sha256": digest, "bytes": p.stat().st_size})

    if planning_boundary is not None:
        fingerprint(path(spec["planning_boundary"]), "drill search boundary")

    for root in spec["source_roots"]:
        source_root = path(root)
        if not source_root.is_dir():
            raise FileNotFoundError(source_root)
        for p in sorted(source_root.rglob("*")):
            if p.is_file() and p.suffix.lower() in {
                ".csv",
                ".xlsx",
                ".gpkg",
                ".bin",
                ".magdata",
                ".stn",
                ".dat",
            }:
                fingerprint(p, "acquisition/archive")
    verified_magnetic_sources = 0
    verified_ip_sources = 0
    if spec.get("ip_campaign_manifest"):
        ip_campaign = json.loads(path(spec["ip_campaign_manifest"]).read_text(encoding="utf-8"))
        represented = {Path(s["path"]).resolve() for s in ip_campaign["sources"]}
        acquired = {
            p.resolve()
            for root in spec.get("ip_source_roots", spec["source_roots"])
            for p in path(root).rglob("*.bin")
        }
        if acquired - represented:
            raise ValueError(
                "IP acquisitions are absent from the selected campaign; refresh it before planning"
            )
        for source in ip_campaign["sources"]:
            source_path = Path(source["path"])
            with source_path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != source["sha256"]:
                raise ValueError(f"IP source changed since inversion: {source_path}")
            verified_ip_sources += 1
    if spec.get("magnetic_campaign_manifest"):
        campaign = json.loads(path(spec["magnetic_campaign_manifest"]).read_text(encoding="utf-8"))
        represented = {Path(s["source_path"]).resolve() for s in campaign["sources"]}
        acquired = {
            p.resolve() for root in spec["source_roots"] for p in path(root).rglob("*.magdata")
        }
        missing = acquired - represented
        if missing:
            raise ValueError(
                f"{len(missing)} magnetic acquisitions are absent from the selected campaign; refresh it before planning"
            )
        for source in campaign["sources"]:
            source_path = Path(source["source_path"])
            with source_path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != source["sha256"]:
                raise ValueError(f"magnetic acquisition changed since inversion: {source_path}")
            verified_magnetic_sources += 1
        applied = (
            campaign["metrics"].get("dem_vertical_offset_m", 0)
            if campaign["metrics"].get("dem_vertical_offset_applied")
            else 0
        )
        for volume in spec["volumes"]:
            if volume["family"] == "magnetic" and float(
                volume.get("elevation_shift_m", 0)
            ) != -float(applied):
                raise ValueError(
                    "magnetic mesh shift does not undo the campaign DEM reference offset"
                )
    model_specs = []
    for item in spec["volumes"]:
        item = dict(item, path=path(item["path"]))
        if planning_boundary is not None:
            item["planning_area"] = search_area
        fingerprint(item["path"], "inverted model")
        if item.get("metadata_path"):
            metadata_path = path(item["metadata_path"])
            fingerprint(metadata_path, "inversion fit and quality")
            value = json.loads(metadata_path.read_text(encoding="utf-8"))
            for key in item["fit_keys"]:
                value = value[key]
            item["normalized_rms"] = float(value)
        if item["family"] == "magnetic":
            subset = footprints[
                footprints[spec.get("magnetic_scope_column", "block_id")] == item["scope"]
            ]
            if subset.empty:
                raise ValueError(f"no acquired magnetic footprint for {item['scope']}")
            item["footprint"] = subset.geometry.union_all()
        model_specs.append(item)
    geochem_specs = [dict(item, path=path(item["path"])) for item in spec["geochemistry"]]
    chemistry, thresholds = read_geochemistry(geochem_specs, target_epsg=epsg)
    volumes, excluded_models = [], []
    for item in model_specs:
        try:
            volumes.append(
                read_volume(
                    item, terrain=terrain, settings=settings, ip_lines=ip_lines.geometry.union_all()
                )
            )
        except UnsupportedVolumeError as exc:
            excluded_models.append({"model": item["name"], "reason": str(exc)})
    if not volumes:
        raise ValueError("none of the model volumes meets the requested evidence support")
    print(
        f"Loaded {len(volumes)} model volumes, {chemistry.sample_id.nunique()} located analytical samples",
        flush=True,
    )
    holes, candidates, profiles, rejected = plan_holes(
        volumes,
        chemistry,
        terrain=terrain,
        boundary=search_area,
        epsg=epsg,
        rigs=rigs,
        settings=settings,
    )
    holes.to_csv(output / "Drill_Collars.csv", index=False)
    surface_context = []
    if spec.get("surface_context"):
        from mining_pipeline.core.drilling.context import summarize

        for item in spec["surface_context"]:
            fingerprint(path(item["path"]), "mapped surface context")
        context = summarize(holes, spec["surface_context"], resolve=path, epsg=epsg)
        context.to_csv(output / "Drill_Surface_Context.csv", index=False)
        surface_context = context.to_dict("records")
    candidates.to_csv(output / "Drill_Candidates.csv", index=False)
    chemistry.to_csv(output / "Geochemistry_Results.csv", index=False)
    thresholds.to_csv(output / "Geochemistry_Thresholds.csv", index=False)
    for row in holes.to_dict("records"):
        profiles[row["candidate_id"]].to_csv(
            output / f"{row['drill_hole_id']}_Model_Profile.csv", index=False
        )
    metadata = {
        "project": spec["project"],
        "epsg": epsg,
        "settings": asdict(settings),
        "equipment": equipment,
        "coordinate_convention": "Easting/northing in project CRS; azimuth clockwise from grid north, dip negative below horizontal; length measured downhole",
        "elevation_convention": "common input DEM reference; magnetic meshes shifted explicitly as specified",
        "sources": sources,
        "input_spec": spec,
        "rejected_candidates": rejected,
        "excluded_models": excluded_models,
        "surface_context": surface_context,
        "model_thresholds": [
            {
                "name": v.name,
                "family": v.family,
                "quantity": v.quantity,
                "threshold": v.threshold,
                "supported_cells": int(v.valid.sum()),
                "doi_available": v.doi_available,
                "doi_threshold": v.doi_threshold,
                "normalized_rms": v.normalized_rms,
            }
            for v in volumes
        ],
        "initial_metres": float(holes.loc[holes.stage == "INITIAL", "planned_depth_m"].sum()),
        "reserve_metres": float(holes.loc[holes.stage == "RESERVE", "planned_depth_m"].sum()),
        "score": "drill-search-v1; relative utility only; not Phase 10 merit, ore probability or economic value",
        "limits": spec.get("limits", []),
        "live_ai_provider_used": False,
        "external_delivery_used": False,
        "verified_magnetic_sources": verified_magnetic_sources,
        "verified_ip_sources": verified_ip_sources,
    }
    (output / "Drill_Programme.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    if render:
        write_delivery(
            output,
            holes=holes,
            chemistry=chemistry,
            volumes=volumes,
            profiles=profiles,
            metadata=metadata,
            terrain=terrain,
            terrain_path=path(spec["terrain"]),
            boundary=boundary,
            planning_boundary=planning_boundary,
            ip_lines=ip_lines,
            magnetic_lines=magnetic_lines,
            context_rasters=[
                (item["name"], path(item["path"])) for item in spec.get("context_rasters", [])
            ],
        )
    print(
        holes[
            [
                "drill_hole_id",
                "stage",
                "easting",
                "northing",
                "azimuth_deg",
                "dip_deg",
                "planned_depth_m",
            ]
        ].to_string(index=False),
        flush=True,
    )
    return holes
