"""Ingest core photographs and publish a portable, editable review catalogue."""

import json
from pathlib import Path

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.normalized_data import normalize
from mining_pipeline.core.drilling.core_images import annotations as annotation_module
from mining_pipeline.core.drilling.core_images import inventory as inventory_module
from mining_pipeline.core.drilling.core_images.annotations import row_frame, validate_annotations
from mining_pipeline.core.drilling.core_images.inventory import inventory
from mining_pipeline.core.drilling.core_images.logs import photo_logs


def execute(
    photo_root: Path,
    output: Path,
    *,
    hole_id: str,
    annotations: Path | None = None,
    source_manifest: Path | None = None,
):
    from mining_pipeline.products.core_photo_review import write_review

    photo_root, output = photo_root.resolve(strict=True), output.resolve()
    if output.is_relative_to(photo_root) or photo_root.is_relative_to(output):
        raise ValueError("photo inputs and output must be separate directories")
    if annotations is None and (output / "Core_Row_Annotations.json").is_file():
        annotations = output / "Core_Row_Annotations.json"
    annotation_value = (
        json.loads(annotations.read_text(encoding="utf8"))
        if annotations
        else {"version": 1, "rows": []}
    )
    photos, sources, photo_datasets = inventory(photo_root, hole_id=hole_id)
    rows = validate_annotations(annotation_value, set(photos.photo_id))
    annotation_value = {"version": 1, "rows": [row.model_dump(mode="json") for row in rows]}
    provenance = []
    if source_manifest:
        content = json.loads(source_manifest.read_text(encoding="utf8"))
        source_index = dict(zip(sources.relative_path, sources.photo_id, strict=True))
        for item in content["files"]:
            relative = item["relative_path"]
            if source_index.get(relative) != item["sha256"]:
                raise ValueError(f"download provenance does not match photo bytes: {relative}")
            provenance.append({key: item[key] for key in ("id", "url", "relative_path", "sha256")})
    input_contract = {
        "version": 1,
        "hole_id": hole_id,
        "photos": photos.to_dict("records"),
        "sources": sources.to_dict("records"),
        "provenance": provenance,
        "annotations": annotation_value,
        "photo_datasets": {key: value.manifest for key, value in photo_datasets.items()},
    }
    output.mkdir(parents=True, exist_ok=True)
    atomic_bytes(output / "Core_Photo_Manifest.json", b'{"status":"building"}')
    source = output / "Core_Photo_Inputs.json"
    atomic_bytes(
        source,
        json.dumps(
            input_contract, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True
        ).encode("utf8"),
    )
    frames = {"photos": photos, "sources": sources, "rows": row_frame(rows)}

    def read():
        return frames, {
            "hole_id": hole_id,
            "depth_unit": "m",
            "depth_reference": "downhole",
            "depth_mapping": "recorded interval bounds only; no interpolation across photographed rubble or missing core",
            "geology_status": "not_classified",
            "spatial_status": "awaiting_actual_collar_and_survey",
        }

    def validate(data):
        validate_annotations(
            {"version": 1, "rows": annotation_value["rows"]}, set(data.frame("photos").photo_id)
        )

    dataset = normalize(
        source,
        family="drilling_core_photo_collection",
        reader=read,
        validator=validate,
        code_paths=[
            Path(__file__),
            Path(inventory_module.__file__),
            Path(annotation_module.__file__),
        ],
        cache_root=output / "Normalized",
    )
    for name, frame in frames.items():
        atomic_bytes(output / f"Core_{name.title()}.csv", frame.to_csv(index=False).encode("utf8"))
    atomic_bytes(
        output / "Core_Row_Annotations.json", json.dumps(annotation_value, indent=2).encode("utf8")
    )
    files = write_review(output, photo_root=photo_root, photos=photos, rows=rows, hole_id=hole_id)
    interval_file = output / "Core_Interval_Logs.json"
    atomic_bytes(
        interval_file,
        json.dumps(
            {"version": 1, "hole_id": hole_id, "channels": photo_logs(rows)},
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        ).encode("utf8"),
    )
    files.append(interval_file)
    for name, columns in {
        "Drilling_Run_Log_Template.csv": [
            "hole_id",
            "run_id",
            "box_id",
            "from_m",
            "to_m",
            "recovered_length_m",
            "depth_record",
            "date_time",
            "photo_files",
            "core_diameter_mm",
            "recorded_by",
            "notes",
        ],
        "Actual_Collar_Template.csv": [
            "hole_id",
            "easting_m",
            "northing_m",
            "elevation_m",
            "epsg",
            "vertical_datum",
            "azimuth_deg",
            "dip_deg_below_horizontal",
            "survey_record",
            "survey_date",
            "position_method",
            "horizontal_accuracy_m",
            "azimuth_reference_true_grid_or_magnetic",
            "recorded_by",
        ],
        "Downhole_Survey_Template.csv": [
            "hole_id",
            "depth_m",
            "azimuth_deg",
            "dip_deg_below_horizontal",
            "survey_record",
            "instrument",
            "azimuth_reference_true_grid_or_magnetic",
        ],
        "Core_Box_Log_Template.csv": [
            "hole_id",
            "box_id",
            "from_m",
            "to_m",
            "row_reading_order",
            "photo_files",
            "photo_date_time",
            "wet_or_dry",
            "depth_record",
            "recorded_by",
        ],
        "Geological_Log_Template.csv": [
            "hole_id",
            "from_m",
            "to_m",
            "lithology",
            "weathering",
            "alteration",
            "veins",
            "visible_minerals",
            "fractures",
            "sample_ids",
            "logged_by",
            "record_reference",
        ],
    }.items():
        target = output / name
        if not target.exists():
            atomic_bytes(target, pd.DataFrame(columns=columns).to_csv(index=False).encode("utf8"))
    for relative, identity in zip(sources.relative_path, sources.photo_id, strict=True):
        if sha256_file(photo_root / relative) != identity:
            raise ValueError(f"photo changed during publication: {relative}")
    files.extend(sorted(output.glob("*.csv")))
    files.append(output / "Core_Row_Annotations.json")
    manifest = {
        "status": "complete",
        "version": 1,
        "hole_id": hole_id,
        "source_files": len(sources),
        "unique_photos": len(photos),
        "exact_duplicate_files": len(sources) - len(photos),
        "rows": len(rows),
        "depth_referenced_rows": sum(row.from_m is not None for row in rows),
        "normalized_dataset": dataset.directory.relative_to(output).as_posix(),
        "cache_reused": dataset.cache_reused,
        "input_sha256": sha256_file(source),
        "processing": "photo integrity, EXIF orientation, exact-content deduplication, explicit row crops",
        "pending": [
            "confirmed tray-to-hole identifiers",
            "run/box depths and recovery",
            "actual collar and surveys",
            "geologist interval labels",
        ],
        "classification": "not_run",
        "spatial_placement": "not_run",
        "files": {path.relative_to(output).as_posix(): sha256_file(path) for path in files},
    }
    atomic_bytes(output / "Core_Photo_Manifest.json", json.dumps(manifest, indent=2).encode("utf8"))
    return manifest
