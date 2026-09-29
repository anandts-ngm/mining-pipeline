"""Local reference-image retrieval for core photos, separate from geological confirmation."""

import json
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.drilling.core_images import features, segmentation
from mining_pipeline.core.drilling.core_images.annotations import CoreRow, extract_row
from mining_pipeline.core.drilling.core_images.features import (
    FrozenVision,
    nearest_references,
    unit_vectors,
)


class PredictionInterval(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    from_m: float = Field(ge=0)
    to_m: float = Field(gt=0)
    regions: list[str] = Field(min_length=1)
    depth_record: str = Field(min_length=1)
    interpretation: str = Field(min_length=1)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def increasing(self):
        if self.to_m <= self.from_m:
            raise ValueError("prediction interval must increase")
        return self


class PredictionSpecification(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: Literal[1] = 1
    hole_id: str = Field(min_length=1)
    model_source: str
    model_revision: str = Field(min_length=1)
    model_hashes: dict[str, str]
    regions: list[CoreRow] = Field(min_length=1)
    reference_labels: dict[str, str]
    label_basis: dict[str, str]
    excluded_photos: dict[str, str] = Field(default_factory=dict)
    minimum_similarity: float = Field(default=0.6, ge=-1, le=1)
    minimum_margin: float = Field(default=0.04, ge=0, le=2)
    threshold_basis: str = Field(min_length=1)
    intervals: list[PredictionInterval] = Field(default_factory=list)

    @model_validator(mode="after")
    def references(self):
        ids = [row.annotation_id for row in self.regions]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate crop identities")
        if not set(self.reference_labels) <= set(ids):
            raise ValueError("reference labels must refer to selected regions")
        if len(set(self.reference_labels.values())) < 2:
            raise ValueError("at least two reference classes are required")
        if set(self.reference_labels.values()) != set(self.label_basis):
            raise ValueError("each reference label needs an interpretation basis")
        if any(not set(interval.regions) <= set(ids) for interval in self.intervals):
            raise ValueError("interval references an unavailable crop")
        if any(row.from_m is not None for row in self.regions):
            raise ValueError("supply run intervals separately; image tiles have no inferred depths")
        return self


def _masked(image):
    mask = segmentation.core_mask(image)
    pixels = np.asarray(image.convert("RGB")).copy()
    pixels[~mask] = 127
    return Image.fromarray(pixels), mask


def execute(
    photo_root: Path, catalogue: Path, specification: Path, model_directory: Path, output: Path
):
    from mining_pipeline.core.drilling.core_images import annotations
    from mining_pipeline.products import core_prediction as renderer

    spec = PredictionSpecification.model_validate_json(specification.read_text(encoding="utf8"))
    photo_root = photo_root.resolve(strict=True)
    if output.resolve().is_relative_to(photo_root) or photo_root.is_relative_to(output.resolve()):
        raise ValueError("photo inputs and prediction output must be separate")
    catalogue_manifest = json.loads((catalogue / "Core_Photo_Manifest.json").read_text())
    if (
        catalogue_manifest.get("status") != "complete"
        or sha256_file(catalogue / "Core_Photo_Inputs.json") != catalogue_manifest["input_sha256"]
    ):
        raise ValueError("core-photo catalogue is incomplete or changed")
    inputs = json.loads((catalogue / "Core_Photo_Inputs.json").read_text(encoding="utf8"))
    if spec.hole_id != inputs["hole_id"]:
        raise ValueError("prediction and photo catalogue hole identifiers differ")
    sources = pd.DataFrame(inputs["sources"])
    photo_ids = set(sources.photo_id)
    region_photos = {row.photo_id for row in spec.regions}
    if (
        region_photos & set(spec.excluded_photos)
        or region_photos | set(spec.excluded_photos) != photo_ids
    ):
        raise ValueError("account for every photo with regions or an explicit exclusion")
    source_map = {}
    for row in sources.itertuples():
        path = (photo_root / str(row.relative_path)).resolve()
        if not path.is_relative_to(photo_root) or sha256_file(path) != row.photo_id:
            raise ValueError("original core photo changed")
        source_map[row.photo_id] = path
    for name, digest in spec.model_hashes.items():
        if Path(name).name != name or sha256_file(model_directory / name) != digest:
            raise ValueError("model identity changed")
    identity = {
        "specification_sha256": sha256_file(specification),
        "photos": sorted(photo_ids),
        "implementation": {
            p.relative_to(Path(__file__).parents[2]).as_posix(): sha256_file(p)
            for p in (
                Path(__file__),
                Path(features.__file__),
                Path(segmentation.__file__),
                Path(annotations.__file__),
                Path(renderer.__file__),
            )
        },
        "software": {
            name: version(name) for name in ("torch", "transformers", "Pillow", "numpy", "scipy")
        },
    }
    key = sha256_value(identity)
    manifest_path = output / "Core_Prediction_Manifest.json"
    if manifest_path.is_file():
        previous = json.loads(manifest_path.read_text())
        if (
            previous.get("status") == "complete"
            and previous.get("identity") == key
            and previous.get("files")
            and all(
                (output / name).resolve().is_relative_to(output.resolve())
                and (output / name).is_file()
                and sha256_file(output / name) == value
                for name, value in previous["files"].items()
            )
        ):
            return previous | {"cache_reused": True}
    output.mkdir(parents=True, exist_ok=True)
    (output / "tiles").mkdir(exist_ok=True)
    atomic_bytes(manifest_path, b'{"status":"building"}')
    backend = FrozenVision(model_directory, spec.model_hashes)
    images, records, reference_images, reference_names = [], [], [], []
    for row in spec.regions:
        crop = extract_row(source_map[row.photo_id], row)
        if row.annotation_id in spec.reference_labels:
            reference_images.append(_masked(crop)[0])
            reference_names.append(spec.reference_labels[row.annotation_id])
        for index, (tile, mask, rectangle) in enumerate(segmentation.row_tiles(crop, (0, 0, 1, 1))):
            name = sha256_value([row.model_dump(), index])[:24] + ".jpg"
            tile.save(output / "tiles" / name, quality=90)
            images.append(_masked(tile)[0])
            records.append(
                {
                    "region": row.annotation_id,
                    "photo_id": row.photo_id,
                    "tile": f"tiles/{name}",
                    "crop_bounds": list(row.rectangle),
                    "tile_bounds_in_oriented_crop": list(rectangle),
                    "reference_region": row.annotation_id in spec.reference_labels,
                    **segmentation.appearance_metrics(tile, mask),
                }
            )
    if not images:
        raise ValueError("no core tiles qualified")
    embeddings = backend.encode(images)
    reference_features = backend.encode(reference_images)
    predictions = nearest_references(
        embeddings,
        reference_features,
        reference_names,
        minimum_similarity=spec.minimum_similarity,
        minimum_margin=spec.minimum_margin,
    )
    for record, prediction in zip(records, predictions, strict=True):
        record.update(prediction)
    frame = pd.DataFrame(records)
    frame.to_parquet(output / "Core_Tile_Predictions.parquet", index=False)
    frame.to_csv(output / "Core_Tile_Predictions.csv", index=False)
    np.savez_compressed(
        output / "Core_Features.npz",
        embeddings=embeddings,
        references=unit_vectors(reference_features),
    )
    intervals = []
    for interval in spec.intervals:
        selected = [r for r in records if r["region"] in interval.regions]
        if not selected:
            raise ValueError("prediction interval has no image support")
        intervals.append(
            interval.model_dump()
            | {
                "tile_predictions": dict(Counter(r["prediction"] for r in selected)),
                "photo": selected[0]["tile"],
            }
        )
    report = {
        "hole_id": spec.hole_id,
        "model_source": spec.model_source,
        "model_revision": spec.model_revision,
        "model_files": spec.model_hashes,
        "method": "Frozen DINO CLS features; nearest labelled reference by cosine similarity; reject low similarity or ambiguous class margins",
        "reference_basis": spec.label_basis,
        "threshold_basis": spec.threshold_basis,
        "minimum_similarity": spec.minimum_similarity,
        "minimum_margin": spec.minimum_margin,
        "score_meaning": "Image similarity, not lithology probability or measured mineral content",
        "validation_status": "Initial within-hole visual references; geological accuracy is not independently validated",
        "interval_basis": "Run-level photo-marker interpretation; no pixel-to-depth interpolation",
        "source_photos": len(photo_ids),
        "excluded_photos": spec.excluded_photos,
        "tiles": len(records),
        "regions": len(spec.regions),
        "predictions": dict(Counter(r["prediction"] for r in records)),
        "intervals": intervals,
        "identity_components": identity,
        "records": records,
    }
    atomic_bytes(
        output / "Core_Predictions.json", json.dumps(report, indent=2, allow_nan=False).encode()
    )
    renderer.write_review(output, report)
    for source_id, path in source_map.items():
        if sha256_file(path) != source_id:
            raise ValueError("core photo changed during prediction")
    for name, digest in spec.model_hashes.items():
        if sha256_file(model_directory / name) != digest:
            raise ValueError("model changed during prediction")
    files = [
        "Core_Predictions.json",
        "Core_Tile_Predictions.parquet",
        "Core_Tile_Predictions.csv",
        "Core_Features.npz",
        "Core_Prediction_Review.html",
    ] + [r["tile"] for r in records]
    manifest = {
        "status": "complete",
        "identity": key,
        "hole_id": spec.hole_id,
        "tiles": len(records),
        "cache_reused": False,
        "files": {name: sha256_file(output / name) for name in files},
    }
    atomic_bytes(manifest_path, json.dumps(manifest, indent=2).encode())
    return manifest
