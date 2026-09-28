"""Run calibrated geological reconnaissance for each configured satellite acquisition."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from mining_pipeline.core.output_profile import OutputProfile
from mining_pipeline.core.remote_sensing.aster_geology import build_mapping
from mining_pipeline.core.remote_sensing.aster_products import resolve_products
from mining_pipeline.core.remote_sensing.aster_spectral import process_scene
from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs


def execute(spec_path: Path, output: Path, *, render=True, output_profile=None):
    from mining_pipeline.products.geological_mapping import write_delivery

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    profile = OutputProfile(output_profile or spec.get("output_profile", "essentials"))
    epsg = int(spec["epsg"])

    def resolve(value):
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (spec_path.parent / path).resolve()

    scenes = spec["scenes"]
    identifiers = [scene["id"] for scene in scenes]
    if not scenes or len(set(identifiers)) != len(identifiers):
        raise ValueError("supply one unique identifier per ASTER acquisition")
    if any(Path(value).name != value or value in {".", ".."} for value in identifiers):
        raise ValueError("scene identifiers must be single directory names")
    boundary = to_target_crs(read_boundary(resolve(spec["boundary"])), epsg)
    analysis = to_target_crs(read_boundary(resolve(spec["analysis_boundary"])), epsg)
    aoi = analysis.geometry.union_all()
    if not aoi.buffer(1).covers(boundary.geometry.union_all()):
        raise ValueError("analysis boundary does not contain the licence")
    sources = {}

    def fingerprint(path, role):
        path = Path(path).resolve()
        if str(path) not in sources:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            sources[str(path)] = {
                "path": str(path),
                "sha256": digest,
                "bytes": path.stat().st_size,
                "role": role,
            }

    fingerprint(resolve(spec["boundary"]), "licence boundary")
    fingerprint(resolve(spec["analysis_boundary"]), "spectral analysis boundary")
    output.mkdir(parents=True, exist_ok=True)
    results = []
    for scene in scenes:
        source = resolve(scene["path"])
        fingerprint(source, "ASTER L1B acquisition")
        destination = output / scene["id"]
        rasters, alterations, spectral = process_scene(
            source,
            destination / "spectral",
            aoi,
            epsg=epsg,
            percentile=spec.get("spectral_percentile", 95),
            min_area_m2=spec.get("minimum_polygon_area_m2", 20000),
            corrected_products=resolve_products(
                scene.get("corrected_products", []), resolve, fingerprint
            ),
        )
        products, frames, geology = build_mapping(
            rasters,
            destination / "mapping",
            aoi=aoi,
            epsg=epsg,
            spec=spec.get("geological_mapping", {}),
            resolve=resolve,
            fingerprint=fingerprint,
        )
        frames.update(
            licence_boundary=boundary,
            analysis_boundary=analysis,
            alteration_hypothesis=alterations,
        )
        evidence = {
            "rasters": rasters + products,
            "frames": frames,
            "metadata": {"aster": spectral, "geological_mapping": geology},
        }
        if render:
            write_delivery(
                destination,
                evidence,
                boundary=boundary,
                output_profile=profile,
                project=f"{spec['project']} | {scene['id']}",
                epsg=epsg,
            )
        results.append(
            {
                "id": scene["id"],
                "directory": str(destination),
                "metadata": evidence["metadata"],
                "artifacts": [
                    {
                        "path": p.relative_to(output).as_posix(),
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    }
                    for p in sorted(destination.rglob("*"))
                    if p.is_file()
                ],
            }
        )
        print(f"Completed ASTER acquisition {scene['id']}", flush=True)
    inventory = {
        "project": spec["project"],
        "epsg": epsg,
        "input_spec": spec,
        "output_profile": profile.value,
        "sources": list(sources.values()),
        "scenes": results,
        "evidence_family": "remote_sensing",
        "comparison_rule": "Overlapping scenes are temporal comparisons within one evidence family.",
    }
    (output / "Geological_Campaign.json").write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )
    return inventory
