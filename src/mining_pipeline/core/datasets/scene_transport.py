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
#: A view's ``surfaces`` are the images that may lie on its ground, one at a time: the satellite
#: natural colour (``licence_scene.ground_picture``, the owner's decision of 11 December 2026) and
#: the magnetic grids in their package's colours (``licence_scene.magnetic_pictures``, the owner's
#: decision of 14 December 2026), images without values. A view written before the owner's
#: decisions of 9 December 2026 holds
#: other ground images with value grids, shells drawn as surfaces (``GEOMETRY_FIELDS``) and
#: model cells with tents (``EARLIER_MODEL_CELL_FIELDS``). No view is written with them now, but
#: the pages written then are still recorded deliverables (``config/deliverables``) that ``site
#: publish`` reads and copies with their assets, so the transport reads them until each is
#: replaced.
_FIELDS = (
    ("surfaces", "image", "raster_image"),
    ("surfaces", "values", "value_grid"),
    ("textured", "image", "raster_image"),
    ("textured", "stretch_image", "raster_image"),
    ("overlays", "rings", "vector_rings"),
    ("bodies", "geometry", "layer_geometry"),
    ("textured", "geometry", "layer_geometry"),
    ("models", "cells", "model_cells"),
    ("clouds", "points", "point_cloud"),
)
#: The kinds whose field is a list kept in several files beside the page, in order: an outline
#: layer's rings, each file holding a run of them, and a drone point cloud's display copy
#: (``products.scene_clouds``), each file holding one part of its points.
MULTIPART_KINDS = ("vector_rings", "point_cloud")
#: The fields of a part of a point cloud's display copy: its points, and as base64 text each
#: point's three 16-bit steps and two bytes of zeros and its colour and a byte of zeros, each in
#: meshoptimizer's vertex codec.
POINT_CLOUD_FIELDS = ("count", "positions", "colours")
#: How a 3-D model's cells are written (``products.scene_model_cells``), and the fields of the
#: record: the encoding, the octree's lowest corner, finest side, root cells along each axis,
#: depth and cell count, and as base64 text its node codes and each cell's value, flags and
#: depth-of-investigation index.
MODEL_CELLS_ENCODING = "octree_cells"
MODEL_CELL_FIELDS = (
    "encoding", "origin", "finest_m", "roots", "depth", "count", "tree", "values", "flags", "doi",
)  # fmt: skip
#: The fields of a view written before 9 December 2026, which also held each cell's tent reaches
#: and the pairs of cells whose tents cut another's.
EARLIER_MODEL_CELL_FIELDS = (*MODEL_CELL_FIELDS, "reach", "cuts")
_MODEL_CELL_ARRAYS = ("tree", "values", "flags", "doi")
#: The fields of an earlier view's ground image's value grid: its encoding, cells across and up,
#: least value, step and unit, and the deflated steps as base64 text; and, for a grid cut into
#: steps of its log10, its ``space`` (``VALUE_GRID_SPACES``).
VALUE_GRID_FIELDS = ("encoding", "width", "height", "offset", "step", "unit", "data")
VALUE_GRID_SPACES = ("linear", "log10")
#: The record fields a ``layer_geometry`` asset holds, by collection: a textured mesh's
#: vertices, triangles and texture coordinates, and an earlier view's shell's surface, its solid
#: inside the depth of investigation, its part beyond it and its faint whole. The asset's reference names the
#: ones it holds (``fields``), and reading the scene puts them back on the record in place of the
#: reference.
GEOMETRY_FIELDS = {
    "bodies": ("vertices", "faces", "doi_solid", "beyond_doi", "display_shell"),
    "textured": ("vertices", "faces", "uv"),
}
_SURFACE_FIELDS = ("doi_solid", "beyond_doi", "display_shell")
#: The parts of a body's surface between its cells' centres (``surface``, its part inside the
#: depth of investigation and its part beyond it) whose arrays a ``layer_geometry`` asset may hold
#: for a body that opens hidden, named by their place on the record. The asset holds each part's
#: ``SURFACE_ARRAYS`` alone; the part's other fields (its encoding, quantisation, counts, triangles
#: per piece and geometry identity) stay on the record, so the page knows them before it reads the
#: file. Reading the scene puts the arrays back first in their part, where the writer puts them
#: (``scientific_scene.compressed_geometry``), so the record is restored in its own order.
NESTED_GEOMETRY_FIELDS = {"bodies": ("surface.inside", "surface.beyond")}
SURFACE_ARRAYS = ("vertices", "faces")
_BASE64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")
#: Every record field that may hold a scene asset reference, for code that rewrites their paths.
ASSET_FIELDS = tuple(dict.fromkeys(field for _, field, _ in _FIELDS))
#: The attribute of a script element continuing a page's data element: a page cuts the JSON of its
#: scene (and of its drill logs) into parts so its load bar can count them as they arrive, the
#: first in the element of id ``scene``, each later one in an element whose attribute names it,
#: in page order.
CONTINUES = "data-continues"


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
        if kind not in MULTIPART_KINDS or set(asset) != {"kind", "parts"}:
            raise ValueError("only vector rings and point clouds support multipart scene assets")
        parts = asset["parts"]
        if not isinstance(parts, list) or not parts:
            raise ValueError("multipart scene asset requires ordered nonempty parts")
    else:
        if kind == "layer_geometry":
            declared_fields(asset)
        parts = [{key: item for key, item in asset.items() if key not in ("kind", "fields")}]
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"path", "sha256", "payload_sha256"}:
            raise ValueError("scene asset reference requires path and file/payload identities")
        _digest(part["sha256"])
        _digest(part["payload_sha256"])
    return parts


def declared_fields(asset: dict) -> tuple[str, ...]:
    """The record fields a ``layer_geometry`` asset reference says its file holds."""

    fields = asset.get("fields")
    known = _known_geometry_fields()
    if (
        not isinstance(fields, list)
        or not fields
        or len(set(fields)) != len(fields)
        or not all(isinstance(field, str) and field in known for field in fields)
    ):
        raise ValueError("layer geometry asset must name the geometry fields it holds")
    return tuple(fields)


def _known_geometry_fields() -> set[str]:
    return {
        field
        for held in (*GEOMETRY_FIELDS.values(), *NESTED_GEOMETRY_FIELDS.values())
        for field in held
    }


def local_reference(parent, reference, *, absolute: bool = False) -> Path:
    """The file a scene's local reference names: a URL-quoted path relative to ``parent``.

    A reference with a scheme, host, query or fragment is refused: the readers open files, not
    URLs, and would otherwise read another file or drop the rest without a word. An absolute or
    rooted path is refused unless ``absolute`` is set. A portable view loads only files beside
    it; only the native readers on this machine set ``absolute``, because the scene builders
    record each model a body was drawn from by its absolute path in its run (``authoritative_vtu``).
    """

    if not isinstance(reference, str) or not reference.strip():
        raise ValueError("scene asset requires a local file reference")
    portable = reference.replace("\\", "/")
    if Path(reference).is_absolute() or portable.startswith("/"):
        if absolute:
            return Path(reference)
        raise ValueError("scene assets must use relative local file references")
    link = urlsplit(portable)
    if link.scheme or link.netloc or link.query or link.fragment:
        raise ValueError("scene assets must use relative local file references")
    return Path(parent) / unquote(link.path)


def _validate_geometry(value):
    if not isinstance(value, dict) or not value or not set(value) <= _known_geometry_fields():
        raise ValueError("layer geometry asset requires a layer's own geometry fields")
    nested = {field for held in NESTED_GEOMETRY_FIELDS.values() for field in held}
    for key, item in value.items():
        if key in nested:
            if (
                not isinstance(item, dict)
                or tuple(item) != SURFACE_ARRAYS
                or not all(
                    isinstance(array, str) and _BASE64.fullmatch(array) for array in item.values()
                )
            ):
                raise ValueError("a surface part's asset holds its points and triangles alone")
            continue
        # A solid, a part beyond the depth of investigation or a faint whole is a surface of its
        # own: its points and triangles with the origin they are relative to. An empty solid
        # (nothing resolved) keeps empty arrays.
        surface = item if key in _SURFACE_FIELDS else {key: item}
        if not isinstance(surface, dict) or (
            key in _SURFACE_FIELDS and not {"vertices", "faces"} <= set(surface)
        ):
            raise ValueError("layer geometry asset requires each surface's points and triangles")
        for name in ("vertices", "faces", "uv"):
            if name in surface and (
                not isinstance(surface[name], str) or not _BASE64.fullmatch(surface[name])
            ):
                raise ValueError("layer geometry arrays must be base64 text")


def _validate_values(value):
    if not isinstance(value, dict) or set(value) - {"space"} != set(VALUE_GRID_FIELDS):
        raise ValueError("value grid asset requires exactly a value grid's fields")
    if value.get("space", "linear") not in VALUE_GRID_SPACES:
        raise ValueError("value grid asset is cut into steps in an unknown space")
    if value["encoding"] != "deflate_uint16" or not isinstance(value["unit"], str):
        raise ValueError("value grid asset has an unknown encoding or no unit")
    if any(
        isinstance(value[name], bool) or not isinstance(value[name], int) or value[name] < 1
        for name in ("width", "height")
    ):
        raise ValueError("value grid asset requires positive whole cells across and up")
    if any(
        isinstance(value[name], bool)
        or not isinstance(value[name], (int, float))
        or not math.isfinite(value[name])
        for name in ("offset", "step")
    ):
        raise ValueError("value grid asset requires a finite least value and step")
    if not isinstance(value["data"], str) or not _BASE64.fullmatch(value["data"]):
        raise ValueError("value grid steps must be base64 text")


def _validate_model_cells(value):
    if not isinstance(value, dict) or set(value) not in (
        set(MODEL_CELL_FIELDS),
        set(EARLIER_MODEL_CELL_FIELDS),
    ):
        raise ValueError("model cells asset requires exactly a model's cell fields")
    if value["encoding"] != MODEL_CELLS_ENCODING:
        raise ValueError("model cells asset has an unknown encoding")

    def whole(item) -> bool:
        return isinstance(item, int) and not isinstance(item, bool) and item >= 0

    def finite(item) -> bool:
        return isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item)

    if (
        not isinstance(value["origin"], list)
        or len(value["origin"]) != 3
        or not all(finite(item) for item in value["origin"])
        or not finite(value["finest_m"])
        or value["finest_m"] <= 0
        or not isinstance(value["roots"], list)
        or len(value["roots"]) != 3
        or not all(whole(item) and item > 0 for item in value["roots"])
        or not whole(value["depth"])
        or not whole(value["count"])
    ):
        raise ValueError("model cells asset requires a finite octree frame")
    for name in (*_MODEL_CELL_ARRAYS, *(set(value) - set(MODEL_CELL_FIELDS))):
        if not isinstance(value[name], str) or not _BASE64.fullmatch(value[name]):
            raise ValueError("model cell arrays must be base64 text")


def _validate_point_cloud(value):
    if not isinstance(value, dict) or tuple(value) != POINT_CLOUD_FIELDS:
        raise ValueError("point cloud asset requires exactly a part's count, positions and colours")
    count = value["count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("point cloud asset requires a positive whole count of points")
    for name in ("positions", "colours"):
        if not isinstance(value[name], str) or not _BASE64.fullmatch(value[name]):
            raise ValueError("point cloud arrays must be base64 text")


def _validate_payload(value, kind):
    if kind == "point_cloud":
        _validate_point_cloud(value)
        return
    if kind == "layer_geometry":
        _validate_geometry(value)
        return
    if kind == "value_grid":
        _validate_values(value)
        return
    if kind == "model_cells":
        _validate_model_cells(value)
        return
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
    path = local_reference(parent, part["path"]).resolve(strict=True)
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


def _restore_geometry(record: dict, field: str, collection: str, part: dict, parent) -> None:
    """Put a layer's geometry back on its record in place of the asset reference."""

    fields = declared_fields(record.pop(field)["scene_asset"])
    _, loaded = _read_part(part, parent, "layer_geometry")
    own = {*GEOMETRY_FIELDS[collection], *NESTED_GEOMETRY_FIELDS.get(collection, ())}
    if set(loaded) != set(fields) or not set(fields) <= own:
        raise ValueError("layer geometry asset differs from the fields its reference names")
    flat = [name for name in fields if "." not in name]
    if set(flat) & set(record):
        raise ValueError("layer geometry asset repeats a field its record holds inline")
    record.update({name: loaded[name] for name in flat})
    for name in fields:
        if "." not in name:
            continue
        outer, inner = name.split(".")
        held = record.get(outer)
        piece = held.get(inner) if isinstance(held, dict) else None
        if (
            not isinstance(held, dict)
            or not isinstance(piece, dict)
            or set(piece) & set(SURFACE_ARRAYS)
        ):
            raise ValueError("a surface part's asset needs its part on the record, without arrays")
        # A copy: the record shares its parts with the scene it was read from.
        record[outer] = {**held, inner: {**loaded[name], **piece}}


def resolve_scene_assets(scene: dict, parent: Path) -> dict:
    """Restore original field values without retaining transport-only references."""
    result = dict(scene)
    for collection in dict.fromkeys(collection for collection, _, _ in _FIELDS):
        if collection not in scene:
            continue
        records = []
        for source in scene[collection]:
            record = dict(source)
            for own, field, kind in _FIELDS:
                if own != collection:
                    continue
                parts = _parts(record.get(field), kind)
                if not parts:
                    continue
                if kind == "layer_geometry":
                    _restore_geometry(record, field, collection, parts[0], parent)
                    continue
                values = []
                for part in parts:
                    _, loaded = _read_part(part, parent, kind)
                    if kind == "vector_rings":
                        values.extend(loaded)
                    else:
                        values.append(loaded)
                record[field] = values if kind in MULTIPART_KINDS else values[0]
            records.append(record)
        result[collection] = records
    return result


class SceneDocument(HTMLParser):
    """Where a page's scene JSON lies: the text of its ``scene`` script element and of each
    element continuing it (``CONTINUES``), as spans of the page in page order."""

    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        # The parser gives positions as lines counted by "\n" and columns within them.
        self.lines = [0, *(found.end() for found in re.finditer("\n", text))]
        self.spans: list[tuple[int, int]] = []
        self.open: int | None = None
        self.feed(text)
        if not self.spans or self.open is not None:
            raise ValueError("page has no embedded scene JSON")

    @property
    def scene_json(self) -> str:
        """The scene's JSON, its parts joined in page order."""

        return "".join(self.text[start:end] for start, end in self.spans)

    def character_offset(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        attributes = dict(attrs)
        if attributes.get("id") == "scene":
            if self.spans or self.open is not None:
                raise ValueError("multiple scene documents in one page")
        elif attributes.get(CONTINUES) != "scene":
            return
        elif not self.spans:
            raise ValueError("a part of the scene JSON comes before the scene")
        self.open = self.character_offset() + len(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if tag == "script" and self.open is not None:
            self.spans.append((self.open, self.character_offset()))
            self.open = None


def read_scene_payload(path: Path, *, hydrate: bool = True) -> dict:
    """Read HTML or JSON through one strict scene parser and local asset resolver."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.casefold() == ".html":
        text = SceneDocument(text).scene_json
    scene = parse_json(text, label=f"scene {path}")
    if not isinstance(scene, dict):
        raise ValueError("scene input must contain a JSON object")
    return resolve_scene_assets(scene, path.parent) if hydrate else scene
