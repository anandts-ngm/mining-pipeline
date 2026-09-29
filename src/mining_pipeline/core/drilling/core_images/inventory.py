"""Preserve photo identities and camera metadata without interpreting geology."""

from importlib.metadata import version
from pathlib import Path

import pandas as pd
from PIL import Image, ImageOps

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns

SUPPORTED_IMAGES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}


def normalize_photo(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    def read():
        with Image.open(source) as original:
            original.verify()
        with Image.open(source) as original:
            if getattr(original, "n_frames", 1) != 1:
                raise ValueError(
                    f"multi-frame core photograph requires explicit frame selection: {source}"
                )
            exif = original.getexif()
            details = {
                "original_width_px": original.width,
                "original_height_px": original.height,
                "exif_orientation": int(exif.get(274, 1)),
                "camera_make": str(exif.get(271, "")),
                "camera_model": str(exif.get(272, "")),
                "captured_at_camera": str(exif.get(36867, exif.get(306, ""))),
                "camera_utc_offset": str(exif.get(36881, "")),
                "format": original.format,
            }
            oriented = ImageOps.exif_transpose(original)
            oriented.load()
            details.update(width_px=oriented.width, height_px=oriented.height)
        return {"photos": pd.DataFrame([details])}, {
            "coordinate_frame": "EXIF-oriented image; origin top left; x right; y down",
            "depth_reference": "unassigned",
            "camera_time_basis": "camera metadata; timezone only when explicitly present",
        }

    def validate(data):
        frame = data.tables["photos"]
        require_columns(frame, {"width_px", "height_px", "exif_orientation"}, "photos")
        if len(frame) != 1 or (frame[["width_px", "height_px"]] <= 0).any().any():
            raise ValueError("invalid photo dimensions")

    return normalize(
        source,
        family="drilling_core_photo",
        reader=read,
        validator=validate,
        code_paths=[Path(__file__)],
        parameters={"pillow_version": version("Pillow")},
        cache_root=cache_root,
    )


def inventory(root: Path, *, hole_id: str, cache_root: Path | None = None):
    root = root.resolve(strict=True)
    if not hole_id.strip():
        raise ValueError("a declared hole identifier is required")
    files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.casefold() in SUPPORTED_IMAGES
    )
    if not files:
        raise ValueError("no supported core photographs found")
    photos, sources, datasets = [], [], {}
    for source in files:
        data = normalize_photo(source, cache_root=cache_root)
        identity = data.manifest["dependency"]["source_id"]
        sources.append({"photo_id": identity, "relative_path": source.relative_to(root).as_posix()})
        if identity in datasets:
            continue
        datasets[identity] = data
        photos.append(
            data.frame("photos").iloc[0].to_dict()
            | {
                "photo_id": identity,
                "hole_id": hole_id,
                "hole_id_basis": "operator-declared collection; tray alias requires reconciliation",
                "relative_path": source.relative_to(root).as_posix(),
                "bytes": source.stat().st_size,
                "depth_status": "unassigned",
            }
        )
    return pd.DataFrame(photos), pd.DataFrame(sources), datasets
