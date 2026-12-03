"""Run calibrated geological reconnaissance for each configured satellite acquisition."""

from __future__ import annotations

import hashlib
import json
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import portable_component as _portable_component
from mining_pipeline.core.output_profile import OutputProfile
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.core.remote_sensing.aster_geology import build_mapping
from mining_pipeline.core.remote_sensing.aster_products import resolve_products
from mining_pipeline.core.remote_sensing.aster_spectral import VEGETATION_NDVI, process_scene
from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData
from mining_pipeline.core.spatial.vector_io import read_boundary, to_target_crs

INVENTORY = "Geological_Campaign.json"
ACQUISITION = "ASTER L1B acquisition"


def _directory_key(identifier: str) -> str:
    """How a delivery file system tells two folder names apart: not by case, and not by Unicode
    normalisation, so "A" and "a", or a composed and a decomposed accent, are one folder."""

    return unicodedata.normalize("NFC", identifier).casefold()


def _made_from(document: dict, key: str) -> str | None:
    """The hash of the acquisition an inventory says made the scene folder ``key``.

    Inventories written before each scene recorded its source still hold the specification
    that made them, and the scene's path there names one recorded acquisition: the one whose
    resolved path ends with it. A scene the inventory cannot tie to one acquisition is unknown.
    """

    for scene in document.get("scenes", []):
        if _directory_key(scene["id"]) == key and scene.get("source_sha256"):
            return scene["source_sha256"]
    specified = (document.get("input_spec") or {}).get("scenes", [])
    path = next((s.get("path") for s in specified if _directory_key(str(s["id"])) == key), None)
    if not path:
        return None
    wanted = Path(path).parts
    hashes = {
        source["sha256"]
        for source in document.get("sources", [])
        if source.get("role") == ACQUISITION
        and Path(source["path"]).parts[-len(wanted) :] == wanted
    }
    return hashes.pop() if len(hashes) == 1 else None


def _refuse_incompatible_output(output: Path, scenes, scene_hashes: dict[str, str]) -> None:
    """An output folder may be rerun from the same acquisitions; it is never written over by
    another one, by a different spelling of one, or where no inventory says what it holds."""

    on_disk = (
        {_directory_key(path.name): path.name for path in output.iterdir() if path.is_dir()}
        if output.is_dir()
        else {}
    )
    document: dict = {}
    if (output / INVENTORY).is_file():
        document = json.loads((output / INVENTORY).read_text(encoding="utf-8"))
    recorded = {_directory_key(scene["id"]) for scene in document.get("scenes", [])}
    for scene in scenes:
        key = _directory_key(scene["id"])
        existing = on_disk.get(key)
        if existing is None:
            continue
        if existing != scene["id"]:
            raise ValueError(
                f"scene {scene['id']!r} would write into the existing folder {existing!r} of {output}; "
                "a case-insensitive file system treats them as one. Use a new output folder."
            )
        made_from = _made_from(document, key) if key in recorded else None
        if made_from is None:
            raise ValueError(
                f"{output / existing} exists but no campaign inventory records what made it; "
                "use a new output folder."
            )
        if made_from != scene_hashes[scene["id"]]:
            raise ValueError(
                f"scene {scene['id']!r} in {output} was made from a different acquisition; use a new "
                "output folder rather than overwrite it."
            )


@dataclass(frozen=True)
class MappingSpecification:
    """A checked specification: its acquisitions and both boundaries in the target CRS."""

    path: Path
    spec: dict
    epsg: int
    scenes: list[dict]
    boundary: Any
    analysis: Any
    aoi: Any

    def resolve(self, value) -> Path:
        return _resolve(self.path, value)


def _resolve(spec_path: Path, value) -> Path:
    """A specification path: absolute as written, otherwise beside the specification."""
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (spec_path.parent / path).resolve()


def load_specification(spec_path: Path) -> MappingSpecification:
    """Read and check a specification before any acquisition is read."""
    spec_path = Path(spec_path).resolve()
    spec = read_specification(spec_path, "interpretation.geological-mapping")
    epsg = int(spec["epsg"])

    def resolve(value) -> Path:
        return _resolve(spec_path, value)

    scenes = spec["scenes"]
    identifiers = [scene["id"] for scene in scenes]
    if not scenes:
        raise ValueError("supply one unique identifier per ASTER acquisition")
    if any(Path(value).name != value or value in {".", ".."} for value in identifiers):
        raise ValueError("scene identifiers must be single directory names")
    for value in identifiers:
        _portable_component(value)
    keys = [_directory_key(value) for value in identifiers]
    if len(set(keys)) != len(keys):
        clashing = sorted(
            value for value, key in zip(identifiers, keys, strict=True) if keys.count(key) > 1
        )
        raise ValueError(
            "supply one unique identifier per ASTER acquisition: "
            f"{', '.join(map(repr, clashing))} name one directory on a case-insensitive file system"
        )
    boundary = to_target_crs(read_boundary(resolve(spec["boundary"])), epsg)
    analysis = to_target_crs(read_boundary(resolve(spec["analysis_boundary"])), epsg)
    aoi = analysis.geometry.union_all()
    if not aoi.buffer(1).covers(boundary.geometry.union_all()):
        raise ValueError("analysis boundary does not contain the licence")
    return MappingSpecification(spec_path, spec, epsg, scenes, boundary, analysis, aoi)


def execute(spec_path: Path, output: Path, *, render=True, output_profile=None):
    from mining_pipeline.products.geological_mapping import write_delivery

    loaded = load_specification(spec_path)
    spec, epsg, scenes, resolve = loaded.spec, loaded.epsg, loaded.scenes, loaded.resolve
    boundary, analysis, aoi = loaded.boundary, loaded.analysis, loaded.aoi
    output = Path(output).resolve()
    profile = OutputProfile(output_profile or spec.get("output_profile", "essentials"))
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
    for scene in scenes:
        fingerprint(resolve(scene["path"]), ACQUISITION)
    scene_hashes = {scene["id"]: sources[str(resolve(scene["path"]))]["sha256"] for scene in scenes}
    _refuse_incompatible_output(output, scenes, scene_hashes)
    output.mkdir(parents=True, exist_ok=True)
    results, unavailable = [], []
    for scene in scenes:
        source = resolve(scene["path"])
        destination = output / scene["id"]
        try:
            rasters, alterations, spectral = process_scene(
                source,
                destination / "spectral",
                aoi,
                epsg=epsg,
                percentile=spec.get("spectral_percentile", 95),
                min_area_m2=spec.get("minimum_polygon_area_m2", 20000),
                vegetation_ndvi=spec.get("vegetation_ndvi", VEGETATION_NDVI),
                corrected_products=resolve_products(
                    scene.get("corrected_products", []), resolve, fingerprint
                ),
            )
        except NoUsableData as error:
            # A scene with nothing to map (every pixel screened out, say) is left out and said
            # to be, as the satellite processing leaves one out, rather than stopping the
            # campaign; its partial folder goes, so no reader takes it for a mapped scene.
            if destination.exists():
                shutil.rmtree(destination)
            unavailable.append(
                {
                    "id": scene["id"],
                    "source": str(source),
                    "source_sha256": scene_hashes[scene["id"]],
                    "reason": str(error),
                }
            )
            print(f"ASTER acquisition {scene['id']} left out: {error}", flush=True)
            continue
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
                "source": str(source),
                "source_sha256": scene_hashes[scene["id"]],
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
    if not results:
        raise NoUsableData(
            "no ASTER acquisition has anything to map: "
            + "; ".join(f"{item['id']}: {item['reason']}" for item in unavailable)
        )
    inventory = {
        "project": spec["project"],
        "epsg": epsg,
        "input_spec": spec,
        "output_profile": profile.value,
        "sources": list(sources.values()),
        "scenes": results,
        "unavailable_scenes": unavailable,
        "evidence_family": "remote_sensing",
        "comparison_rule": "Overlapping scenes are temporal comparisons within one evidence family.",
    }
    (output / INVENTORY).write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )
    return inventory
