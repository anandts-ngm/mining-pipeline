"""Rebase or copy a scene's local asset links when it is written to a different folder."""

import copy
import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

#: Beside a published core-photo page, the files the page shows and their hashes.
PHOTO_MANIFEST = "Portable_Photo_Manifest.json"


def _map_links(scene: dict, relink: Callable[[str, str], str]) -> dict:
    """A copy of ``scene`` with every local relative link replaced by ``relink(path, kind)``.

    ``kind`` says what the link names: ``page`` (a published core-photo page that shows the
    files beside it), ``directory`` or ``file``. Absolute paths, links with a scheme or host
    and source-custody fields are left as they are.
    """

    result = copy.deepcopy(scene)

    def rebase(record, key, kind="file"):
        value = record.get(key)
        if not value:
            return
        if not isinstance(value, str) or Path(value).is_absolute():
            return
        link = urlsplit(value)
        if link.scheme or link.netloc or not link.path:
            return
        relative = relink(unquote(link.path), kind)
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
        rebase(record, "dataset_manifest_asset_root", "directory")
        metadata = record.get("scientific_metadata")
        if isinstance(metadata, dict):
            asset_reference(metadata, "dataset_manifest")
            rebase(metadata, "dataset_manifest_asset_root", "directory")

    for item in result.get("core_collections", []):
        rebase(item, "url", "page")
    for item in result.get("drill_documents", []):
        rebase(item, "url")
    for hole in result.get("drillholes", []):
        rebase(hole, "core_photos", "page")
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


def rebase_scene_links(scene: dict, source_parent: Path, output_parent: Path) -> dict:
    """Retain local drill/photo references when rendering beside the same asset tree."""

    def relink(relative: str, kind: str) -> str:
        target = (Path(source_parent) / relative).resolve()
        return Path(os.path.relpath(target, output_parent)).as_posix()

    return _map_links(scene, relink)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_file(source: Path, target: Path, expected: str | None = None) -> str:
    from mining_pipeline.core.datasets.atomic import atomic_bytes

    content = source.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError(f"linked scene asset changed since it was published: {source}")
    if not target.is_file() or _digest(target) != digest:
        atomic_bytes(target, content)
    return digest


def copy_scene_links(
    scene: dict, source_parent: Path, output_parent: Path
) -> tuple[dict, dict[str, str]]:
    """A scene whose local links point at copies of their targets beside ``output_parent``.

    A scene exported to another folder must not depend on the folder it came from. Every local
    file, directory and core-photo page the scene links to is copied under ``output_parent``:
    at the same relative path when it lies inside ``source_parent``, otherwise under
    ``Linked_Assets/<folder digest>/`` (one folder per source folder, so a page and its photos
    stay together). A core-photo page brings every file its ``Portable_Photo_Manifest.json``
    lists, each checked against its recorded hash. Written to the scene's own folder, nothing
    moves. Returns the scene and the copied files with their hashes, by path under
    ``output_parent``.
    """

    source_parent, output_parent = Path(source_parent).resolve(), Path(output_parent).resolve()
    copied: dict[str, str] = {}
    if source_parent == output_parent:
        return copy.deepcopy(scene), copied
    placed: dict[Path, str] = {}

    def destination(source: Path) -> str:
        if source.is_relative_to(source_parent):
            return source.relative_to(source_parent).as_posix()
        folder = hashlib.sha256(str(source.parent).encode("utf8")).hexdigest()[:12]
        return f"Linked_Assets/{folder}/{source.name}"

    def bring(source: Path, relative: str, expected: str | None = None) -> None:
        if relative in copied:
            return
        copied[relative] = _copy_file(source, output_parent / relative, expected)

    def relink(link: str, kind: str) -> str:
        source = (source_parent / link).resolve()
        if source in placed:
            return placed[source]
        if not source.exists():
            raise FileNotFoundError(f"scene links to a missing local asset: {link}")
        relative = destination(source)
        if kind == "directory" or source.is_dir():
            # The export may sit inside the linked folder; its own files are not the asset.
            files = (
                item
                for item in source.rglob("*")
                if item.is_file() and not item.is_relative_to(output_parent)
            )
            prefix = "" if relative in ("", ".") else f"{relative}/"
            for path in sorted(files):
                bring(path, prefix + path.relative_to(source).as_posix())
        else:
            bring(source, relative)
        manifest = source.parent / PHOTO_MANIFEST
        if kind == "page" and manifest.is_file():
            prefix = relative.rsplit("/", 1)[0] + "/" if "/" in relative else ""
            listed = json.loads(manifest.read_text(encoding="utf8")).get("files", {})
            for name, digest in listed.items():
                bring(source.parent / name, prefix + name, digest)
            bring(manifest, prefix + PHOTO_MANIFEST)
        placed[source] = relative
        return relative

    return _map_links(scene, relink), copied
