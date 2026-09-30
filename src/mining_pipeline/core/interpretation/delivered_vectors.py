"""Delivered interpretation vectors found beside a geophysics campaign.

A contractor or an archive digitisation can hand over interpreted geometry as a GeoPackage:
anomaly outlines from a historical contour map, mapped bodies, survey blocks. The pipeline
neither scores nor edits these; it copies every layer into a portable support package in the
campaign folder, keeps the provenance the attributes carry, and shows the outlines on the QGIS
project and in the 3-D scene so the new magnetics can be read against the old interpretation.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.spatial import vector_io

DELIVERED_SUFFIX = "_Phase11_Delivered_Interpretation_v01"
PROVENANCE_LAYER = "source_provenance"
#: Columns that classify features when present (first match with a handful of distinct values).
CLASS_COLUMNS = ("line_style_code", "anomaly_class", "polarity", "class", "anomaly_type")
#: Cartographic line-style codes carry a meaning on contour maps: solid positive, dashed
#: negative, dash-dot the zero contour. Colours follow the diverging convention.
STYLE_COLOURS = {
    "solid": (0.90, 0.20, 0.15),
    "dashed": (0.15, 0.40, 0.90),
    "dashdot": (0.55, 0.55, 0.55),
}
STYLE_MEANING = {"solid": "positive", "dashed": "negative", "dashdot": "zero"}
PALETTE = (
    (0.85, 0.35, 0.10),
    (0.20, 0.55, 0.30),
    (0.55, 0.20, 0.65),
    (0.10, 0.50, 0.75),
    (0.70, 0.55, 0.10),
)
GEOMETRY_TYPES = {
    "Polygon",
    "MultiPolygon",
    "LineString",
    "MultiLineString",
    "Point",
    "MultiPoint",
}
PROVENANCE_PREFIXES = ("src_", "lineage", "citation", "source", "data_date")


@dataclass(frozen=True)
class DeliveredLayer:
    """One delivered layer, reprojected, with the column that classifies its features."""

    name: str
    source_file: str
    source_layer: str
    frame: Any
    class_column: str | None = None

    @property
    def feature_count(self) -> int:
        return int(len(self.frame))

    @property
    def geometry_type(self) -> str:
        types = sorted(set(self.frame.geom_type.dropna()))
        return "/".join(types) if types else "None"

    @property
    def classes(self) -> tuple[str, ...]:
        if self.class_column is None:
            return ()
        values = self.frame[self.class_column].dropna().astype(str).str.strip()
        return tuple(sorted(set(values)))


@dataclass(frozen=True)
class DeliveredVectors:
    layers: tuple[DeliveredLayer, ...]
    geopackage: Path | None = None
    manifest: Path | None = None
    source_files: tuple[Path, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def outputs(self) -> tuple[Path, ...]:
        return tuple(path for path in (self.geopackage, self.manifest) if path is not None)

    @property
    def feature_count(self) -> int:
        return sum(layer.feature_count for layer in self.layers)


# --------------------------------------------------------------------------- discovery


#: A GeoPackage counts as delivered interpretation when it sits near the top of a source
#: folder or inside a geophysics folder; field-mapping packages buried in a raw archive
#: (daily points, routes, QField returns) are not interpretation of the survey.
_INTERPRETATION_PATH_TOKENS = ("geophys", "interpret", "anomal", "magnet", "/ip/")
#: A magnetic sheet carries magnetic interpretation. A licence-wide campaign also picks up
#: the IP, geochemical and targeting packages delivered beside it, and drawing twenty of
#: those over the field buries the field: they belong in the QGIS project, which carries
#: every layer, not on the map whose subject is the magnetic response.
MAGNETIC_LAYER_TOKENS = ("magnet", "isodynam", "tmi", "delta_z", "dz_", "suscept")
#: Working residue and other disciplines, never drawn even when the file name says magnetic.
OFF_TOPIC_LAYER_TOKENS = (
    "removed_row",
    "digitized_vert",
    "vertices",
    "geochem",
    "pxrf",
    "station",
    "candidate",
    "trench",
    "ip_anomaly",
    "eta_anomaly",
    "rho_report",
    "beresite",
    "field_geology",
    "structure_surface",
    "profile_",
)
#: Alteration polygons, geochemistry and field mapping are interpretation of something else;
#: they are context for the licence, not interpretation delivered beside this survey.
_OTHER_DISCIPLINE_TOKENS = ("remote_sensing", "satellite", "aster", "geochem", "sampling")
_INTERPRETATION_MAX_DEPTH = 2


def discover_delivered_vectors(root) -> tuple[Path, ...]:
    """GeoPackages delivered beside the survey that the pipeline did not write itself.

    ``root`` is one folder or several; a package whose bytes repeat across them is read
    once.
    """

    from mining_pipeline.core.drilling import historical_workings
    from mining_pipeline.core.magnetics.acquisition import as_roots

    found: list[Path] = []
    digests: set[str] = set()
    for source_root in as_roots(root):
        if not source_root.is_dir():
            continue
        for path in sorted(source_root.rglob("*.gpkg")):
            if "_Phase11_" in path.name or path.name.startswith("~"):
                continue
            relative = path.relative_to(source_root)
            text = "/" + relative.as_posix().casefold()
            # Matched on folders only: a magnetics package is not remote sensing because
            # its own file name happens to carry a word like sampling.
            folders = "/".join(relative.parts[:-1]).casefold()
            if any(token in folders for token in _OTHER_DISCIPLINE_TOKENS):
                continue
            if len(relative.parts) - 1 > _INTERPRETATION_MAX_DEPTH and not any(
                token in text for token in _INTERPRETATION_PATH_TOKENS
            ):
                continue
            # A package of historical collars is read by the workings module, not drawn
            # as anonymous delivered outlines.
            if historical_workings.is_workings_package(path):
                continue
            digest = _sha256(path)
            if digest in digests:
                continue
            digests.add(digest)
            found.append(path)
    return tuple(found)


def is_magnetic_interpretation(layer) -> bool:
    """Whether this delivered layer belongs on a magnetic sheet or only in the project."""

    text = " ".join(
        str(getattr(layer, field, "")) for field in ("name", "source_layer", "source_file")
    ).casefold()
    if any(token in text for token in OFF_TOPIC_LAYER_TOKENS):
        return False
    return any(token in text for token in MAGNETIC_LAYER_TOKENS)


def _uniquely_named(layer: DeliveredLayer, source: Path, taken: set[str]) -> DeliveredLayer:
    """A layer name no other delivered package has already taken.

    Two packages from one contractor can both hold, say, ``ip_anomaly_segments`` with different
    columns. Writing both under one name appends the second to the first layer's schema and the
    write fails on the first column the first layer lacks, so the later copy takes a tag from
    its own file.
    """

    import dataclasses

    if layer.name not in taken:
        return layer
    tag = sanitize_layer_name(source.stem, source.stem)[:24].strip("_")
    ending = f"_{tag}"
    candidate = f"{layer.name[: 60 - len(ending)]}{ending}"
    suffix = 2
    while candidate in taken:
        ending = f"_{tag}_{suffix}"
        candidate = f"{layer.name[: 60 - len(ending)]}{ending}"
        suffix += 1
    return dataclasses.replace(layer, name=candidate)


def sanitize_layer_name(source_layer: str, source_stem: str) -> str:
    """An ASCII layer name QGIS and the atlas can quote, kept short and unambiguous."""

    text = re.sub(r"[^A-Za-z0-9]+", "_", source_layer).strip("_")
    if not text:
        text = re.sub(r"[^A-Za-z0-9]+", "_", source_stem).strip("_") or "layer"
    return text[:60].rstrip("_")


def read_delivered_layers(path: Path, *, epsg: int) -> list[DeliveredLayer]:
    """Every geometry layer of a GeoPackage in the target CRS; tables and empty layers skipped."""

    import fiona
    import geopandas as gpd

    path = Path(path)
    layers: list[DeliveredLayer] = []
    used: set[str] = set()
    for source_layer in fiona.listlayers(path):
        frame = gpd.read_file(path, layer=source_layer)
        if not hasattr(frame, "geometry") or frame.empty or frame.geometry.isna().all():
            continue
        types = set(frame.geom_type.dropna())
        if not types & GEOMETRY_TYPES:
            continue
        keep = frame.geometry.apply(lambda g: g is not None and not g.is_empty)
        frame = frame[keep.to_numpy(bool)]
        if frame.crs is None:
            frame = frame.set_crs(epsg=epsg)
        elif frame.crs.to_epsg() != epsg:
            frame = frame.to_crs(epsg=epsg)
        name = sanitize_layer_name(source_layer, path.stem)
        if name in used:
            name = f"{name}_{len(used) + 1}"
        used.add(name)
        layers.append(
            DeliveredLayer(
                name=name,
                source_file=path.name,
                source_layer=source_layer,
                frame=frame.reset_index(drop=True),
                class_column=_class_column(frame),
            )
        )
    return layers


def _class_column(frame) -> str | None:
    for column in CLASS_COLUMNS:
        match = next((c for c in frame.columns if str(c).casefold() == column), None)
        if match is None:
            continue
        distinct = frame[match].dropna().astype(str).str.strip().nunique()
        if 1 <= distinct <= 12:
            return str(match)
    return None


# --------------------------------------------------------------------------- products


def build_delivered_vector_support(
    source_root,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
) -> DeliveredVectors | None:
    """Write ``<prefix>_Phase11_Delivered_Interpretation_v01.{gpkg,json}``; None when nothing is delivered."""

    import pandas as pd

    sources = discover_delivered_vectors(source_root)
    if not sources:
        return None
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    layers: list[DeliveredLayer] = []
    provenance: list[dict[str, Any]] = []
    notes: list[str] = []
    taken: set[str] = set()
    for source in sources:
        digest = _sha256(source)
        for layer in read_delivered_layers(source, epsg=target_epsg):
            layer = _uniquely_named(layer, source, taken)
            taken.add(layer.name)
            layers.append(layer)
            bounds = [round(float(v), 1) for v in layer.frame.total_bounds]
            provenance.append(
                {
                    "source_file": source.name,
                    "source_path": str(source),
                    "source_layer": layer.source_layer,
                    "layer": layer.name,
                    "sha256": digest,
                    "features": layer.feature_count,
                    "geometry_type": layer.geometry_type,
                    "class_column": layer.class_column or "",
                    "classes": "; ".join(layer.classes),
                    "bounds_epsg_target": json.dumps(bounds),
                    **_attribute_provenance(layer.frame),
                }
            )
            classes = (
                f"; classes by {layer.class_column}: {', '.join(layer.classes)}"
                if layer.class_column
                else ""
            )
            notes.append(
                f"delivered interpretation {source.name} / {layer.source_layer}: "
                f"{layer.feature_count} {layer.geometry_type} feature(s) as layer "
                f"{layer.name}{classes}."
            )
    if not layers:
        return None
    package = output_dir / f"{data_prefix}{DELIVERED_SUFFIX}.gpkg"
    package.unlink(missing_ok=True)
    for index, layer in enumerate(layers):
        vector_io.write_layer(
            layer.frame, package, layer=layer.name, mode="w" if index == 0 else "a"
        )
    vector_io.write_attribute_table(pd.DataFrame(provenance), package, PROVENANCE_LAYER, mode="a")
    manifest = output_dir / f"{data_prefix}{DELIVERED_SUFFIX}.json"
    manifest.write_text(
        json.dumps(
            {
                "format_version": "1.0.0",
                "geopackage": package.name,
                "layers": provenance,
                "notes": notes,
                "caveat": (
                    "Delivered interpretation, copied and reprojected as received; it is context "
                    "for reading the new magnetics, not evidence the pipeline scored."
                ),
            },
            indent=2,
            ensure_ascii=False,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    return DeliveredVectors(
        layers=tuple(layers),
        geopackage=package,
        manifest=manifest,
        source_files=tuple(sources),
        notes=tuple(notes),
    )


def load_delivered_vectors(directory: Path, prefix: str) -> DeliveredVectors | None:
    """The support written beside a campaign, for the project and the scene; None if absent."""

    import fiona
    import geopandas as gpd

    package = Path(directory) / f"{prefix}{DELIVERED_SUFFIX}.gpkg"
    if not package.is_file():
        return None
    manifest = Path(directory) / f"{prefix}{DELIVERED_SUFFIX}.json"
    described: dict[str, dict[str, Any]] = {}
    notes: tuple[str, ...] = ()
    if manifest.is_file():
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            described = {row["layer"]: row for row in payload.get("layers", ())}
            notes = tuple(payload.get("notes", ()))
        except (OSError, ValueError, KeyError, TypeError):
            described = {}
    layers: list[DeliveredLayer] = []
    for name in fiona.listlayers(package):
        if name == PROVENANCE_LAYER:
            continue
        frame = gpd.read_file(package, layer=name)
        if not hasattr(frame, "geometry") or frame.empty:
            continue
        info = described.get(name, {})
        layers.append(
            DeliveredLayer(
                name=name,
                source_file=str(info.get("source_file", "")),
                source_layer=str(info.get("source_layer", name)),
                frame=frame,
                class_column=str(info.get("class_column") or "") or _class_column(frame),
            )
        )
    if not layers:
        return None
    return DeliveredVectors(
        layers=tuple(layers),
        geopackage=package,
        manifest=manifest if manifest.is_file() else None,
        notes=notes,
    )


# --------------------------------------------------------------------------- scene overlays


def scene_overlays(
    support: DeliveredVectors | None,
    *,
    bounds: tuple[float, float, float, float] | None = None,
    tolerance_m: float = 4.0,
    max_vertices: int = 400,
) -> list[dict[str, Any]]:
    """Outlines for the WebGL scene: rings in projected metres, coloured by class.

    A digitised contour map carries hundreds of thousands of vertices; the scene keeps only what
    falls inside its own frame, simplified to a few metres and capped per ring, so the page stays
    light while the outlines still read against the bodies.
    """

    from shapely.geometry import box

    if support is None:
        return []
    window = None
    if bounds is not None:
        xmin, ymin, xmax, ymax = (float(v) for v in bounds)
        pad = 0.1 * max(xmax - xmin, ymax - ymin)
        window = box(xmin - pad, ymin - pad, xmax + pad, ymax + pad)
    overlays: list[dict[str, Any]] = []
    for index, layer in enumerate(support.layers):
        colours = class_colours(layer, index)
        rings: list[dict[str, Any]] = []
        counts: dict[str, int] = dict.fromkeys(colours, 0)
        for record in layer.frame.to_dict("records"):
            geometry = record["geometry"]
            if geometry is None or geometry.is_empty:
                continue
            if window is not None:
                if not geometry.intersects(window):
                    continue
                geometry = geometry.intersection(window)
            geometry = geometry.simplify(tolerance_m, preserve_topology=True)
            key = _class_key(record, layer.class_column, colours)
            for ring in _rings(geometry):
                if len(ring) < 2:
                    continue
                if len(ring) > max_vertices:
                    picks = np.linspace(0, len(ring) - 1, max_vertices).round().astype(int)
                    ring = [ring[i] for i in picks]
                rings.append({"cls": key, "pts": [[float(x), float(y)] for x, y in ring]})
            counts[key] = counts.get(key, 0) + 1
        if not rings:
            continue
        overlays.append(
            {
                "name": layer.name,
                "title": f"{layer.source_file}: {layer.source_layer}",
                "classes": [
                    {
                        "key": key,
                        "label": class_label(key, layer.class_column),
                        "colour": [round(c, 3) for c in colour],
                        "count": counts.get(key, 0),
                    }
                    for key, colour in colours.items()
                ],
                "rings": rings,
            }
        )
    return overlays


def class_colours(layer: DeliveredLayer, index: int = 0) -> dict[str, tuple[float, float, float]]:
    """A colour per class: the contour convention where the codes are cartographic, else a palette."""

    if not layer.classes:
        return {"all": PALETTE[index % len(PALETTE)]}
    colours: dict[str, tuple[float, float, float]] = {}
    for position, key in enumerate(layer.classes):
        colours[key] = STYLE_COLOURS.get(key.casefold(), PALETTE[(index + position) % len(PALETTE)])
    return colours


def class_label(key: str, class_column: str | None) -> str:
    if key == "all" or class_column is None:
        return "outline"
    meaning = STYLE_MEANING.get(key.casefold())
    return f"{key} ({meaning})" if meaning else key


def _class_key(record: dict[str, Any], class_column: str | None, colours) -> str:
    if class_column is None:
        return "all"
    value = record.get(class_column)
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return next(iter(colours))
    key = str(value).strip()
    return key if key in colours else next(iter(colours))


def _rings(geometry):
    kind = geometry.geom_type
    if kind == "Polygon":
        return [list(geometry.exterior.coords)]
    if kind in {"LineString", "LinearRing"}:
        return [list(geometry.coords)]
    if kind in {"MultiPolygon", "MultiLineString", "GeometryCollection"}:
        rings = []
        for part in geometry.geoms:
            rings.extend(_rings(part))
        return rings
    if kind == "Point":
        x, y = geometry.x, geometry.y
        return [[(x - 5.0, y), (x + 5.0, y)], [(x, y - 5.0), (x, y + 5.0)]]
    if kind == "MultiPoint":
        rings = []
        for part in geometry.geoms:
            rings.extend(_rings(part))
        return rings
    return []


def _attribute_provenance(frame) -> dict[str, str]:
    """The first value of every provenance-like column, so the manifest says where the map came from."""

    result: dict[str, str] = {}
    for column in frame.columns:
        name = str(column)
        if name == "geometry" or not name.casefold().startswith(PROVENANCE_PREFIXES):
            continue
        series = frame[column].dropna()
        if series.empty:
            continue
        result[name] = str(series.iloc[0])[:500]
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
