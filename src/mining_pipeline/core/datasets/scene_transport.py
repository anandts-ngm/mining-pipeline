"""Strict, hash-verified transport of canonical scientific scene payloads."""

from __future__ import annotations

import hashlib
import math
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.strict_json import parse_json

MAX_SCENE_ASSET_PAYLOAD_BYTES = 16 * 1024 * 1024
_PREFIX = "window.SceneAssets.receive("
_SUFFIX = ");\n"
_FIELDS = (
    ("surfaces", "image", "raster_image"),
    ("textured", "image", "raster_image"),
    ("overlays", "rings", "vector_rings"),
)


def _digest(value):
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("scene asset requires a lowercase SHA256 identity")
    return value


def _parts(value, kind):
    if not isinstance(value, dict) or "scene_asset" not in value:
        return []
    asset = value["scene_asset"]
    if set(value) != {"scene_asset"} or not isinstance(asset, dict) or asset.get("kind") != kind:
        raise ValueError("scene asset kind disagrees with its display field")
    if "parts" in asset:
        if kind != "vector_rings" or set(asset) != {"kind", "parts"}:
            raise ValueError("only vector rings support multipart scene assets")
        parts = asset["parts"]
        if not isinstance(parts, list) or not parts:
            raise ValueError("multipart scene asset requires ordered nonempty parts")
    else:
        parts = [{key: item for key, item in asset.items() if key != "kind"}]
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"path", "sha256", "payload_sha256"}:
            raise ValueError("scene asset reference requires path and file/payload identities")
        _digest(part["sha256"])
        _digest(part["payload_sha256"])
    return parts


def _local_path(parent, reference):
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError("scene asset requires a local file reference")
    link = urlsplit(reference.replace("\\", "/"))
    if link.scheme or link.netloc or link.query or link.fragment or Path(reference).is_absolute():
        raise ValueError("scene assets must use relative local file references")
    return (Path(parent) / unquote(link.path)).resolve(strict=True)


def _validate_payload(value, kind):
    if kind == "raster_image":
        if not isinstance(value, str) or not re.fullmatch(
            r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/]+={0,2}", value
        ):
            raise ValueError("raster image asset requires its original image data URI")
        return
    if not isinstance(value, list):
        raise ValueError("vector rings asset requires an ordered record array")
    for ring in value:
        if not isinstance(ring, dict) or not isinstance(ring.get("pts"), list):
            raise ValueError("vector ring asset requires source point records")
        for point in ring["pts"]:
            if (
                not isinstance(point, list)
                or len(point) < 2
                or any(
                    isinstance(coordinate, bool)
                    or not isinstance(coordinate, (int, float))
                    or not math.isfinite(coordinate)
                    for coordinate in point
                )
            ):
                raise ValueError("vector ring asset coordinates must be finite world coordinates")


def _read_part(part, parent, kind):
    path = _local_path(parent, part["path"])
    # Escaping the outer JavaScript string can expand Unicode and quotes. The
    # decoded JSON text has its own tighter bound and is never evaluated as code.
    if path.stat().st_size > 8 * MAX_SCENE_ASSET_PAYLOAD_BYTES + 1024:
        raise ValueError("scene asset script exceeds its bounded payload envelope")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != part["sha256"]:
        raise ValueError("scene asset file hash differs from its recorded identity")
    script = content.decode("utf8")
    if not script.startswith(_PREFIX) or not script.endswith(_SUFFIX):
        raise ValueError("scene asset has an unsupported callback envelope")
    arguments = parse_json("[" + script[len(_PREFIX) : -len(_SUFFIX)] + "]")
    if not isinstance(arguments, list) or len(arguments) != 2:
        raise ValueError("scene asset callback requires its identity and JSON text")
    identity, text = arguments
    if not isinstance(text, str) or identity != part["payload_sha256"]:
        raise ValueError("scene asset callback identity differs from its reference")
    encoded = text.encode("utf8")
    if len(encoded) > MAX_SCENE_ASSET_PAYLOAD_BYTES:
        raise ValueError("scene asset JSON payload exceeds its byte budget")
    if hashlib.sha256(encoded).hexdigest() != part["payload_sha256"]:
        raise ValueError("scene asset payload hash differs from its recorded identity")
    value = parse_json(text)
    _validate_payload(value, kind)
    if sha256_file(path) != part["sha256"]:
        raise ValueError("scene asset changed during reading")
    return path, value


def scene_asset_dependencies(scene: dict, parent: Path) -> list[Path]:
    """Verify and return every display asset consumed by a transported scene."""
    paths = set()
    for collection, field, kind in _FIELDS:
        for record in scene.get(collection, []):
            for part in _parts(record.get(field), kind):
                path, _ = _read_part(part, parent, kind)
                paths.add(path)
    return sorted(paths)


def resolve_scene_assets(scene: dict, parent: Path) -> dict:
    """Restore original field values without retaining transport-only references."""
    result = dict(scene)
    for collection, field, kind in _FIELDS:
        if collection not in scene:
            continue
        records = []
        for source in scene[collection]:
            record = dict(source)
            parts = _parts(record.get(field), kind)
            if parts:
                values = []
                for part in parts:
                    _, loaded = _read_part(part, parent, kind)
                    if kind == "vector_rings":
                        values.extend(loaded)
                    else:
                        values.append(loaded)
                record[field] = values if kind == "vector_rings" else values[0]
            records.append(record)
        result[collection] = records
    return result


class SceneDocument(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        self.start = self.end = None
        self.feed(text)
        if self.start is None or self.end is None:
            raise ValueError("page has no embedded scene JSON")

    def character_offset(self):
        line, column = self.getpos()
        return sum(len(s) for s in self.text.splitlines(keepends=True)[: line - 1]) + column

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "scene":
            if self.start is not None:
                raise ValueError("multiple scene documents in one page")
            self.start = self.character_offset() + len(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if tag == "script" and self.start is not None and self.end is None:
            self.end = self.character_offset()


def read_scene_payload(path: Path, *, hydrate: bool = True) -> dict:
    """Read HTML or JSON through one strict scene parser and local asset resolver."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.casefold() == ".html":
        document = SceneDocument(text)
        text = text[document.start : document.end]
    scene = parse_json(text, label=f"scene {path}")
    if not isinstance(scene, dict):
        raise ValueError("scene input must contain a JSON object")
    return resolve_scene_assets(scene, path.parent) if hydrate else scene
