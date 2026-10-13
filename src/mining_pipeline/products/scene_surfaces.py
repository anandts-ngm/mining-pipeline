"""Local file closure of model scenes, so a snapshot binds every asset a scene displays."""

from __future__ import annotations

from pathlib import Path


def _scene_local_path(value, parent):
    from urllib.parse import unquote, urlsplit

    value = value.get("path") if isinstance(value, dict) else value
    if not isinstance(value, (str, Path)):
        return None
    path = Path(value)
    if not path.is_absolute():
        link = urlsplit(str(value))
        if link.scheme or link.netloc:
            raise ValueError("diagnostic scene assets require local file references")
        path = Path(parent) / unquote(link.path)
    return path.resolve(strict=True)


def _model_scene_records(item):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.scientific_scene import ScientificScene

    path = Path(item["path"]).resolve(strict=True)
    if item.get("sha256") is not None and sha256_file(path) != item["sha256"]:
        raise ValueError("diagnostic source scene hash differs from its descriptor")
    scene = ScientificScene.read(path)
    requested = set(item.get("node_ids", []))
    bodies = [
        record
        for record in scene.payload.get("bodies", [])
        if not requested or record["node_id"] in requested
    ]
    if requested - {record["node_id"] for record in bodies}:
        raise ValueError("requested diagnostic model node is absent from its source scene")
    return path, scene, bodies


def model_scene_dependencies(records):
    """Every local file a model scene and its selected bodies reference, for input snapshots."""
    from mining_pipeline.core.datasets.scene_transport import (
        read_scene_payload,
        scene_asset_dependencies,
    )

    paths = set()
    for item in records:
        path, _, bodies = _model_scene_records(item)
        paths.add(path)
        paths.update(scene_asset_dependencies(read_scene_payload(path, hydrate=False), path.parent))
        for body in bodies:
            for record in (body, body.get("scientific_metadata") or {}):
                for key in ("authoritative_vtu", "authoritative_vtu_path", "dataset_manifest"):
                    reference = record.get(key)
                    if isinstance(reference, dict) and "provenance" in reference:
                        continue
                    asset = _scene_local_path(reference, path.parent)
                    if asset is not None:
                        paths.update([asset] if asset.is_file() else asset.rglob("*"))
                root = _scene_local_path(record.get("dataset_manifest_asset_root"), path.parent)
                if root is not None:
                    paths.update([root] if root.is_file() else root.rglob("*"))
    return sorted(path for path in paths if path.is_file())
