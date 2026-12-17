"""Publish bounded offline scene assets without changing their scientific payloads."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scene_transport import (
    _FIELDS,
    _PREFIX,
    _SUFFIX,
    GEOMETRY_FIELDS,
    MAX_SCENE_ASSET_PAYLOAD_BYTES,
    NESTED_GEOMETRY_FIELDS,
    SURFACE_ARRAYS,
    _parts,
    _read_part,
    _validate_payload,
)
from mining_pipeline.core.datasets.scientific_scene import compressed_geometry

MAX_SCENE_MANIFEST_BYTES = 64 * 1024 * 1024
DEFAULT_ASSET_THRESHOLD_BYTES = 64 * 1024 * 1024


def _write_part(text, directory):
    identity = hashlib.sha256(text.encode("utf8")).hexdigest()
    arguments = json.dumps([identity, text], ensure_ascii=True, separators=(",", ":"))[1:-1]
    content = (_PREFIX + arguments + _SUFFIX).encode("ascii")
    digest = hashlib.sha256(content).hexdigest()
    path = directory / f"{digest}.js"
    if path.exists():
        if sha256_file(path) != digest:
            raise ValueError("existing content-addressed scene asset differs from its identity")
    else:
        atomic_bytes(path, content)
    return {"path": f"Scene_Assets/{path.name}", "sha256": digest, "payload_sha256": identity}


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _exceeds_manifest_budget(scene, limit):
    size = 0
    for text in json.JSONEncoder(ensure_ascii=True, allow_nan=False).iterencode(scene):
        size += len(text)
        if size > limit:
            return True
    return False


def _copy_part(part, parent, directory, kind):
    source, _ = _read_part(part, parent, kind)
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != part["sha256"]:
        raise ValueError("scene asset changed during copying")
    target = directory / f"{part['sha256']}.js"
    if target.exists():
        if sha256_file(target) != part["sha256"]:
            raise ValueError("existing content-addressed scene asset differs from its identity")
    else:
        atomic_bytes(target, content)
    if sha256_file(source) != part["sha256"] or sha256_file(target) != part["sha256"]:
        raise ValueError("scene asset changed during copying")
    return {**part, "path": f"Scene_Assets/{target.name}"}


def _pack_cloud(parts, directory):
    """A point cloud's display copy, each of its parts in a file of its own, in order."""

    written = []
    for part in parts:
        _validate_payload(part, "point_cloud")
        text = _encoded(part)
        if len(text.encode("utf8")) > MAX_SCENE_ASSET_PAYLOAD_BYTES:
            raise ValueError("a part of a point cloud exceeds the scene asset byte budget")
        written.append(_write_part(text, directory))
    if not written:
        raise ValueError("a point cloud is drawn from at least one part of its points")
    if len(written) == 1:
        return {"scene_asset": {"kind": "point_cloud", **written[0]}}
    return {"scene_asset": {"kind": "point_cloud", "parts": written}}


def _pack_field(value, kind, directory):
    if kind == "point_cloud":
        return _pack_cloud(value, directory)
    _validate_payload(value, kind)
    if kind in ("raster_image", "model_cells"):
        text = _encoded(value)
        if len(text.encode("utf8")) > MAX_SCENE_ASSET_PAYLOAD_BYTES:
            raise ValueError(
                "raster preview exceeds scene asset byte budget; reduce display maximum_size"
            )
        return {"scene_asset": {"kind": kind, **_write_part(text, directory)}}
    parts, records, size = [], [], 2
    for index, record in enumerate(value):
        text = _encoded(record)
        length = len(text.encode("utf8"))
        if length + 2 > MAX_SCENE_ASSET_PAYLOAD_BYTES:
            raise ValueError(
                f"vector ring {index} exceeds scene asset byte budget "
                f"{MAX_SCENE_ASSET_PAYLOAD_BYTES} bytes; source geometry is not simplified"
            )
        if records and size + length + 1 > MAX_SCENE_ASSET_PAYLOAD_BYTES:
            parts.append(_write_part("[" + ",".join(records) + "]", directory))
            records, size = [], 2
        size += length + bool(records)
        records.append(text)
    if records:
        parts.append(_write_part("[" + ",".join(records) + "]", directory))
    if len(parts) == 1:
        return {"scene_asset": {"kind": kind, **parts[0]}}
    return {"scene_asset": {"kind": kind, "parts": parts}} if parts else []


def _surface_part(record: dict, name: str) -> dict | None:
    """The part of a body's surface at ``name`` (``surface.inside``) whose arrays can wait in a
    file: one that opens with its points and triangles, as the writer makes every part, so
    reading the file puts them back where they were. Any other is left on the record."""

    outer, inner = name.split(".")
    held = record.get(outer)
    piece = held.get(inner) if isinstance(held, dict) else None
    if not isinstance(piece, dict) or tuple(piece)[: len(SURFACE_ARRAYS)] != SURFACE_ARRAYS:
        return None
    return piece


def _pack_geometry(
    record: dict, collection: str, field: str, directory: Path, *, nested: bool = False
) -> None:
    """Move a hidden layer's geometry into one asset file the page loads when the layer is
    first shown: its own geometry fields, or with ``nested`` the arrays of each part of its
    surface (``NESTED_GEOMETRY_FIELDS``). Geometry larger than one asset may hold stays on the
    record, where the manifest's own budget decides; it is never simplified to fit."""

    if field in record:
        return
    if nested:
        parts = {
            name: piece
            for name in NESTED_GEOMETRY_FIELDS.get(collection, ())
            if (piece := _surface_part(record, name)) is not None
        }
        geometry = {
            name: {key: piece[key] for key in SURFACE_ARRAYS} for name, piece in parts.items()
        }
    else:
        geometry = {name: record[name] for name in GEOMETRY_FIELDS[collection] if name in record}
    if not geometry:
        return
    _validate_payload(geometry, "layer_geometry")
    text = _encoded(geometry)
    if len(text.encode("utf8")) > MAX_SCENE_ASSET_PAYLOAD_BYTES:
        return
    reference = _write_part(text, directory)
    held = list(geometry)
    for name in held:
        if nested:
            outer, inner = name.split(".")
            kept = {
                key: value
                for key, value in record[outer][inner].items()
                if key not in SURFACE_ARRAYS
            }
            record[outer] = {**record[outer], inner: kept}
        else:
            del record[name]
    record[field] = {"scene_asset": {"kind": "layer_geometry", "fields": held, **reference}}


def package_scene_assets(
    scene: dict,
    path: Path,
    *,
    source_parent: Path | None = None,
    asset_threshold_bytes: int = DEFAULT_ASSET_THRESHOLD_BYTES,
) -> dict:
    """Prepare a compact manifest while publishing immutable display assets first."""
    from mining_pipeline.strict_json import finite_or_none

    if not isinstance(asset_threshold_bytes, int) or asset_threshold_bytes < 0:
        raise ValueError("scene asset threshold must be a nonnegative byte count")
    path = Path(path)
    result = compressed_geometry(finite_or_none(scene))
    directory = path.parent / "Scene_Assets"
    packed = False
    for collection, field, kind in _FIELDS:
        for record in result.get(collection, []):
            parts = _parts(record.get(field), kind)
            if parts:
                packed = True
                copied = [
                    _copy_part(part, source_parent or path.parent, directory, kind)
                    for part in parts
                ]
                fields = record[field]["scene_asset"].get("fields")
                record[field] = (
                    {
                        "scene_asset": {
                            "kind": kind,
                            **({"fields": fields} if fields is not None else {}),
                            **copied[0],
                        }
                    }
                    if len(copied) == 1
                    else {"scene_asset": {"kind": kind, "parts": copied}}
                )
    # A model's cells are drawn only once the reader asks for a section or a volume of it, and
    # a body or shell that opens hidden is drawn only once the reader shows it, so the cells and
    # the hidden surfaces' arrays wait beside the page however small the scene is. A hidden
    # body's cells and the rest of its surface's record stay in the page: its pieces, box and
    # counts are known before its file is read.
    for record in result.get("models", []):
        if isinstance(record.get("cells"), dict) and not _parts(record["cells"], "model_cells"):
            record["cells"] = _pack_field(record["cells"], "model_cells", directory)
    for record in result.get("bodies", []):
        if record.get("visible_default") is False:
            _pack_geometry(record, "bodies", "geometry", directory, nested=True)
    # A drone point cloud is read only once the reader opens its trench, so its points wait
    # beside the page however small the scene is (``products.scene_clouds``).
    for record in result.get("clouds", []):
        if isinstance(record.get("points"), list):
            record["points"] = _pack_cloud(record["points"], directory)
    if not packed and not _exceeds_manifest_budget(result, asset_threshold_bytes):
        return result
    for collection, field, kind in _FIELDS:
        for record in result.get(collection, []):
            value = record.get(field)
            if _parts(value, kind):
                continue
            # A layer that opens hidden keeps its geometry beside the page until it is shown;
            # one that opens shown is drawn from the page itself.
            if kind == "layer_geometry":
                if record.get("visible_default") is False:
                    _pack_geometry(record, collection, field, directory)
                continue
            if (
                kind == "raster_image"
                and isinstance(value, str)
                and value.startswith("data:image/")
            ) or (kind == "vector_rings" and record.get("visible_default") is False and value):
                record[field] = _pack_field(value, kind, directory)
    return result


def transported_scene(
    path: Path,
    scene: dict,
    *,
    source_parent: Path | None = None,
    asset_threshold_bytes: int = DEFAULT_ASSET_THRESHOLD_BYTES,
) -> dict:
    """``scene`` as the document at ``path`` carries it, its larger fields written as assets
    beside the document."""

    transported = package_scene_assets(
        scene, Path(path), source_parent=source_parent, asset_threshold_bytes=asset_threshold_bytes
    )
    if _exceeds_manifest_budget(transported, MAX_SCENE_MANIFEST_BYTES):
        raise ValueError(
            f"scene manifest exceeds byte budget {MAX_SCENE_MANIFEST_BYTES}; "
            "source metadata and visible geometry are not simplified"
        )
    return transported


def write_scene_document(
    path: Path,
    scene: dict,
    *,
    source_parent: Path | None = None,
    asset_threshold_bytes: int = DEFAULT_ASSET_THRESHOLD_BYTES,
) -> Path:
    """Publish one complete browser scene after its bounded asset closure is available."""
    from mining_pipeline.products.scene_browser import render_scene_html

    path = Path(path)
    transported = transported_scene(
        path, scene, source_parent=source_parent, asset_threshold_bytes=asset_threshold_bytes
    )
    content = (
        render_scene_html(transported)
        if path.suffix.casefold() == ".html"
        else _encoded(transported)
    )
    atomic_bytes(path, content.encode("utf8"))
    return path
