"""Consume calibrated geological campaigns as one remote-sensing evidence family."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import pandas as pd

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    require_regular_file_under,
)
from mining_pipeline.core.datasets.scientific_contract import HashedAsset
from mining_pipeline.core.remote_sensing import aster_spectral
from mining_pipeline.strict_json import load_json


@dataclass(frozen=True)
class GeologicalCampaignResult:
    polygon_file: Path
    record_path: Path
    source_root: Path
    source_manifest_sha256: str
    output_payloads: tuple[HashedAsset, ...]
    acquisition_ids: tuple[str, ...]

    def __iter__(self):
        return iter((self.polygon_file, self.record_path))


def _manifest(root):
    path = require_regular_file_under(
        root, root / "Geological_Campaign.json", description="geological campaign manifest"
    )
    document = load_json(path, label="geological campaign manifest")
    if not isinstance(document, dict) or not document.get("scenes"):
        raise ValueError("geological campaign must declare source acquisitions")
    return path, document


def _artifacts(root, scene):
    if not scene.get("artifacts"):
        raise ValueError("geological campaign has no verified product inventory")
    assets = {}
    for item in scene["artifacts"]:
        try:
            relative = canonical_relative_path(item["path"])
            path = require_regular_file_under(
                root, root / relative, description="geological campaign artifact"
            )
        except ValueError as error:
            raise ValueError(
                "geological campaign artifact escapes its delivery directory"
            ) from error
        if path in assets:
            raise ValueError("geological campaign repeats an artifact identity")
        assets[path] = HashedAsset(name=relative, path=relative, sha256=item["sha256"])
    return assets


def source_files(root):
    root = Path(root).resolve()
    manifest, document = _manifest(root)
    files = [manifest]
    for scene in document["scenes"]:
        files.extend(_artifacts(root, scene))
    return tuple(dict.fromkeys(files))


def _validate_sources(root):
    manifest, document = _manifest(root)
    manifest_hash = sha256_file(manifest)
    validated = []
    acquisitions = set()
    for scene in document["scenes"]:
        spectral = scene.get("metadata", {}).get("aster", {})
        if "canonical_source_manifest" not in spectral:
            raise ValueError(
                "Legacy geological campaign lacks canonical spectral declarations; regenerate from its immutable acquisitions before analytical use. Source files are preserved."
            )
        assets = _artifacts(root, scene)
        for path, item in assets.items():
            if sha256_file(path) != item.sha256:
                raise ValueError(f"geological campaign product changed: {path}")
        records = [path for path in assets if path.name == "ASTER_Processing.json"]
        packages = [path for path in assets if path.name == "Geological_Mapping.gpkg"]
        if len(records) != 1 or len(packages) != 1:
            raise ValueError(
                "expected one canonical ASTER record and geological map per acquisition"
            )
        record = records[0]
        if load_json(record, label="canonical ASTER record") != spectral:
            raise ValueError(
                "geological campaign spectral metadata differs from its canonical record"
            )
        if scene.get("source_sha256") != spectral["source_sha256"]:
            raise ValueError("geological campaign acquisition differs from its canonical source")
        aster_spectral.verify_scientific_contracts(record.parent, spectral)
        required = {record.parent / spectral["canonical_source_manifest"]}
        required.update(
            record.parent / asset["path"]
            for product in spectral["products"]
            for asset in product["scientific_contract"]["provenance"]["payloads"]
        )
        if not required <= set(assets):
            raise ValueError("geological campaign inventory omits a canonical spectral dependency")
        acquisitions.update(spectral["source_scientific_contract"]["acquisition_ids"])
        validated.append((scene, packages[0]))
    if sha256_file(manifest) != manifest_hash:
        raise ValueError("geological campaign manifest changed during verification")
    return manifest, manifest_hash, validated, tuple(sorted(acquisitions))


def verify_result(result: GeologicalCampaignResult) -> GeologicalCampaignResult:
    manifest, fingerprint, _, acquisitions = _validate_sources(result.source_root)
    if fingerprint != result.source_manifest_sha256 or acquisitions != result.acquisition_ids:
        raise ValueError("geological campaign source generation changed after materialization")
    root = result.record_path.parent
    if result.polygon_file.parent != root or {item.path for item in result.output_payloads} != {
        result.record_path.name,
        result.polygon_file.name,
    }:
        raise ValueError("geological campaign output descriptor differs from its bound products")
    for item in result.output_payloads:
        path = require_regular_file_under(
            root, root / str(item.path), description="materialized geological campaign product"
        )
        if sha256_file(path) != item.sha256:
            raise ValueError("materialized geological campaign product changed")
    if sha256_file(result.record_path) != sha256_file(manifest):
        raise ValueError("materialized campaign record differs from the verified source")
    return result


def materialize(root, output, *, epsg) -> GeologicalCampaignResult:
    root, output = Path(root).resolve(), Path(output).resolve()
    manifest, fingerprint, scenes, acquisitions = _validate_sources(root)
    if output == root or output.is_relative_to(root):
        raise ValueError("materialized campaign output must not overwrite its source delivery")
    frames = []
    for scene, path in scenes:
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
                "candidate_basis": "Canonical calibrated ASTER coincident spectral responses; temporal scenes count as one evidence family",
            }
        )
    merged_frame = gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]
    output.mkdir(parents=True, exist_ok=True)
    package = output / "ASTER_High_Alteration_Support_Polygons.gpkg"
    merged_frame.to_file(package, layer="aster_high_alteration_support", driver="GPKG")
    frame.to_file(package, layer="source_scene_hypotheses", driver="GPKG")
    copied = output / manifest.name
    copied.write_bytes(manifest.read_bytes())
    result = GeologicalCampaignResult(
        polygon_file=package,
        record_path=copied,
        source_root=root,
        source_manifest_sha256=fingerprint,
        output_payloads=tuple(
            HashedAsset(name=path.name, path=path.name, sha256=sha256_file(path))
            for path in (package, copied)
        ),
        acquisition_ids=acquisitions,
    )
    return verify_result(result)
