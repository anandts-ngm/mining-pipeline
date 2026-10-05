"""Update embedded scene data while retaining the existing page and inspection UI."""

import copy
import json
import os
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from mining_pipeline.core.datasets.atomic import atomic_bytes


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


def update_overlays(
    path: Path, overlays: list[dict], *, epsg: int, replace_prefixes: tuple[str, ...] = ()
) -> dict:
    text = path.read_text(encoding="utf8")
    document = SceneDocument(text)
    scene = json.loads(text[document.start : document.end])
    if int(scene["epsg"]) != epsg:
        raise ValueError(f"scene and pXRF coordinate systems differ: {path}")
    previous = scene.get("overlays", [])
    scene["overlays"] = [
        o
        for o in previous
        if o.get("source_family") != "pxrf_campaign"
        and not any(o.get("name", "").startswith(p) for p in replace_prefixes)
    ] + overlays
    content = json.dumps(scene, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    atomic_bytes(path, (text[: document.start] + content + text[document.end :]).encode("utf8"))
    return {
        "overlays_before": len(previous),
        "overlays_after": len(scene["overlays"]),
        "drillholes_preserved": len(scene.get("drillholes", [])),
        "bodies_preserved": len(scene.get("bodies", [])),
    }
