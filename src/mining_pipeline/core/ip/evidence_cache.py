"""Reuse verified static geological products when the survey design changes."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, TypedDict

import geopandas as gpd

from mining_pipeline.core.datasets.environment_identity import computation_identity


def numerical_identity():
    return computation_identity(
        (
            "mining_pipeline.core.remote_sensing.aster_spectral",
            "mining_pipeline.core.remote_sensing.aster_geology",
        )
    )


class StaticEvidence(TypedDict):
    rasters: list[dict[str, Any]]
    frames: dict[str, gpd.GeoDataFrame]
    metadata: dict[str, Any]


def configuration(spec):
    evidence = spec.get("planning_evidence", {})
    return {
        "epsg": spec["epsg"],
        "boundary": spec.get("boundary"),
        "samples": spec.get("samples"),
        "aster": evidence.get("aster"),
        "geological_mapping": evidence.get("geological_mapping"),
        "metal_elements": spec.get("metal_elements"),
        "rock_sample_types": spec.get("rock_sample_types"),
    }


def input_selection(spec, resolve):
    evidence = spec.get("planning_evidence", {})
    aster, geology = evidence.get("aster", {}), evidence.get("geological_mapping", {})
    items = [spec["boundary"], spec["samples"]]
    items += [{"path": aster[key]} for key in ("scene", "analysis_boundary") if key in aster]
    for product in aster.get("corrected_products", []):
        items.extend(product["bands"].values())
        if product.get("valid_mask"):
            items.append({"path": product["valid_mask"]})
    items += geology.get("observations", []) + geology.get("structures", [])
    items += geology.get("stratigraphy", {}).get("sources", [])
    paths = set()
    for item in items:
        root = resolve(item["path"])
        selected = sorted(root.rglob(item["glob"])) if item.get("glob") else [root]
        if not selected:
            raise ValueError(f"no static evidence inputs found: {root}")
        paths.update(str(p.resolve()) for p in selected)
    return sorted(paths)


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def save(output, result, spec, sources, *, resolve):
    output = Path(output).resolve()
    folder = output / "evidence"
    folder.mkdir(parents=True, exist_ok=True)
    package = folder / "Static_Evidence.gpkg"
    package.unlink(missing_ok=True)
    for name, frame in result["frames"].items():
        frame.to_file(package, layer=name, driver="GPKG")
    rasters = []
    for record in result["rasters"]:
        record = dict(record)
        for key in ("path", "class_path"):
            if key in record:
                record[key] = Path(record[key]).resolve().relative_to(output).as_posix()
        rasters.append(record)
    files = sorted(
        {
            package,
            *[Path(output / r[k]) for r in rasters for k in ("path", "class_path") if k in r],
            *[
                p
                for name in ("aster", "geology")
                for p in (folder / name).rglob("*")
                if p.is_file()
            ],
        }
    )
    record = {
        "numerical_identity": numerical_identity(),
        "configuration": configuration(spec),
        "input_selection": input_selection(spec, resolve),
        "sources": sources,
        "rasters": rasters,
        "frames": list(result["frames"]),
        "package": package.relative_to(output).as_posix(),
        "metadata": result["metadata"],
        "files": [{"path": p.relative_to(output).as_posix(), "sha256": digest(p)} for p in files],
    }
    path = folder / "Static_Evidence.json"
    path.write_text(json.dumps(record, indent=2, allow_nan=False), encoding="utf8")
    return path


def load(path, output, spec, fingerprint, *, resolve) -> StaticEvidence:
    path, output = Path(path).resolve(), Path(output).resolve()
    record = json.loads(path.read_text(encoding="utf8"))
    if record.get("numerical_identity") != numerical_identity():
        raise ValueError("static evidence code/runtime changed; rebuild the geological products")
    if record["configuration"] != configuration(spec):
        raise ValueError("static evidence settings changed; rebuild the geological products")
    if record["input_selection"] != input_selection(spec, resolve):
        raise ValueError("static evidence input selection changed; rebuild the geological products")
    root = path.parent.parent
    for source in record["sources"]:
        if digest(source["path"]) != source["sha256"]:
            raise ValueError(f"static evidence input changed: {source['path']}")
        fingerprint(Path(source["path"]), source["role"])
    for file in record["files"]:
        source = (root / file["path"]).resolve()
        destination = (output / file["path"]).resolve()
        if not source.is_relative_to(root) or not destination.is_relative_to(output):
            raise ValueError("static evidence artifact lies outside its delivery")
        if digest(source) != file["sha256"]:
            raise ValueError(f"static evidence artifact changed: {source}")
        if source != destination:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    rasters = []
    for item in record["rasters"]:
        item = dict(item)
        for key in ("path", "class_path"):
            if key in item:
                item[key] = str(output / item[key])
        rasters.append(item)
    frames = {
        name: gpd.read_file(output / record["package"], layer=name) for name in record["frames"]
    }
    result: StaticEvidence = {"rasters": rasters, "frames": frames, "metadata": record["metadata"]}
    save(output, result, spec, record["sources"], resolve=resolve)
    return result
