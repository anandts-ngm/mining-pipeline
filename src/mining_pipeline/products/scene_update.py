"""Update embedded scene data while retaining the existing page and inspection UI."""

import json
from html.parser import HTMLParser
from pathlib import Path

from mining_pipeline.core.delivery_refresh import atomic_bytes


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
