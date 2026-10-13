"""Rebase a scene's local asset links when it is rendered beside a different folder."""

import copy
import os
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit


def rebase_scene_links(scene: dict, source_parent: Path, output_parent: Path) -> dict:
    """Retain local drill/photo references when rendering beside the same asset tree."""
    result = copy.deepcopy(scene)

    def rebase(record, key):
        value = record.get(key)
        if not value:
            return
        if not isinstance(value, str) or Path(value).is_absolute():
            return
        link = urlsplit(value)
        if link.scheme or link.netloc or not link.path:
            return
        target = (source_parent / unquote(link.path)).resolve()
        relative = Path(os.path.relpath(target, output_parent)).as_posix()
        record[key] = urlunsplit(("", "", quote(relative, safe="/"), link.query, link.fragment))

    def asset_reference(record, key):
        reference = record.get(key)
        if isinstance(reference, dict):
            if "path" in reference and "provenance" not in reference:
                rebase(reference, "path")
        elif isinstance(reference, str):
            rebase(record, key)

    def scene_assets(record):
        asset_reference(record, "authoritative_vtu")
        rebase(record, "authoritative_vtu_path")
        asset_reference(record, "dataset_manifest")
        rebase(record, "dataset_manifest_asset_root")
        metadata = record.get("scientific_metadata")
        if isinstance(metadata, dict):
            asset_reference(metadata, "dataset_manifest")
            rebase(metadata, "dataset_manifest_asset_root")

    for item in (*result.get("core_collections", []), *result.get("drill_documents", [])):
        rebase(item, "url")
    for hole in result.get("drillholes", []):
        rebase(hole, "core_photos")
        for channel in hole.get("logs", []):
            for interval in channel.get("intervals", []):
                rebase(interval, "photo")
    for collection in ("bodies", "geology", "nodes", "surfaces", "overlays", "drillholes"):
        for record in result.get(collection, []):
            scene_assets(record)
            for field in ("image", "rings"):
                value = record.get(field)
                if isinstance(value, dict) and isinstance(value.get("scene_asset"), dict):
                    asset = value["scene_asset"]
                    for part in asset.get("parts", [asset]):
                        rebase(part, "path")
    return result
