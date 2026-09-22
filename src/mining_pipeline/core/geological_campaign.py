"""Consume calibrated geological campaigns as one remote-sensing evidence family."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import geopandas as gpd
import pandas as pd


def source_files(root):
    root = Path(root).resolve()
    manifest = root / "Geological_Campaign.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    files = [manifest]
    for scene in document["scenes"]:
        if not scene.get("artifacts"):
            raise ValueError("geological campaign has no verified product inventory")
        for item in scene["artifacts"]:
            path = (root / item["path"]).resolve()
            if not path.is_relative_to(root):
                raise ValueError("geological campaign artifact escapes its delivery directory")
            files.append(path)
    return tuple(dict.fromkeys(files))


def materialize(root, output, *, epsg):
    root, output = Path(root), Path(output)
    source_files(root)
    manifest = root / "Geological_Campaign.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    frames = []
    for scene in document["scenes"]:
        packages = [
            a for a in scene["artifacts"] if Path(a["path"]).name == "Geological_Mapping.gpkg"
        ]
        if len(packages) != 1:
            raise ValueError("expected one geological map package per acquisition")
        item = packages[0]
        path = root / item["path"]
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != item["sha256"]:
            raise ValueError(f"geological campaign product changed: {path}")
        layers = set(gpd.list_layers(path).name)
        expected = int(scene["metadata"]["aster"]["polygons"])
        if "alteration_hypothesis" not in layers:
            if expected:
                raise ValueError("declared ASTER anomalies are missing from the map package")
            continue
        frame = gpd.read_file(path, layer="alteration_hypothesis").to_crs(epsg=epsg)
        if len(frame) != expected:
            raise ValueError("ASTER polygon counts disagree with campaign metadata")
        frame["scene_id"] = scene["id"]
        frame["acquisition_date"] = scene["metadata"]["aster"]["acquisition_date"]
        frames.append(frame)
    if not frames:
        raise ValueError("configured geological campaign contains no mapped spectral anomalies")
    frame = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=epsg)  # ty: ignore[no-matching-overload]
    merged = frame.geometry.union_all()
    records = []
    for geometry in getattr(merged, "geoms", [merged]):
        matching = frame[frame.intersects(geometry)]
        records.append(
            {
                "geometry": geometry,
                "area_m2": geometry.area,
                "scene_ids": ";".join(sorted(matching.scene_id.unique())),
                "acquisition_dates": ";".join(sorted(matching.acquisition_date.unique())),
                "evidence_family": "remote_sensing",
                "candidate_basis": "Calibrated ASTER coincident spectral responses; temporal scenes count as one evidence family",
            }
        )
    merged_frame = gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
    output.mkdir(parents=True, exist_ok=True)
    package = output / "ASTER_High_Alteration_Support_Polygons.gpkg"
    merged_frame.to_file(package, layer="aster_high_alteration_support", driver="GPKG")
    frame.to_file(package, layer="source_scene_hypotheses", driver="GPKG")
    copied = output / manifest.name
    shutil.copy2(manifest, copied)
    return [package, copied]
