"""Explicit, reproducible layer selections from completed QGIS projects."""

from __future__ import annotations

import copy
import hashlib
import io
import os
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products.qgis_merge import _read


class LayerSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(min_length=1)
    source_name: str | None = None
    name: str = Field(min_length=1)
    group: str = Field(min_length=1)
    visible: bool = False
    subset: str | None = None


class ProjectProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1)
    layers: list[LayerSelection] = Field(min_length=1)
    themes: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_names(self):
        names = [layer.name for layer in self.layers]
        if len(set(names)) != len(names):
            raise ValueError("profile layer names must be unique")
        for theme, entries in self.themes.items():
            if not theme or not set(entries) <= set(names):
                raise ValueError("theme references an unknown profile layer")
        return self


def _source(value):
    return value.replace("\\", "/").removeprefix("./")


def write_project_profile(source: Path, target: Path, profile: ProjectProfile) -> dict:
    source = Path(source).resolve(strict=True)
    target = Path(target).resolve()
    if source == target:
        raise ValueError("profile output must differ from the full project")
    member, members, root = _read(source)
    registry = root.find("projectlayers")
    tree = root.find("layer-tree-group")
    if registry is None or tree is None:
        raise ValueError("project has no layer registry or tree")
    originals = list(registry)
    all_ids = {layer.findtext("id") for layer in originals}
    selections = []
    selected_ids = set()
    for spec in profile.layers:
        matches = [
            layer
            for layer in originals
            if _source(layer.findtext("datasource") or "") == _source(spec.source)
            and (spec.source_name is None or layer.findtext("layername") == spec.source_name)
        ]
        if len(matches) != 1:
            raise ValueError(f"{spec.name}: expected one source layer, found {len(matches)}")
        layer = copy.deepcopy(matches[0])
        lid = layer.findtext("id")
        if lid in selected_ids:
            raise ValueError(f"source layer selected more than once: {spec.name}")
        selected_ids.add(lid)
        selections.append((layer, spec))

    # The terrain is an actual datasource dependency even when it is not drawn in 2D.
    terrain_ids = {
        e.get("layer")
        for e in root.iter()
        if e.tag in {"terrain", "terrainProvider", "raster", "dem"} and e.get("layer")
    }
    for lid in terrain_ids - selected_ids:
        layer = next((entry for entry in originals if entry.findtext("id") == lid), None)
        if layer is None:
            raise ValueError("project references an unregistered terrain layer")
        spec = LayerSelection(
            source=layer.findtext("datasource"),
            name="3D terrain source",
            group="Terrain",
            visible=False,
        )
        selections.append((copy.deepcopy(layer), spec))
        selected_ids.add(lid)

    tree.clear()
    registry.clear()
    groups = {}
    names = {}
    for layer, spec in selections:
        lid = layer.findtext("id")
        layer.find("layername").text = spec.name
        datasource = layer.findtext("datasource") or ""
        if spec.subset is not None:
            datasource = datasource.partition("|subset=")[0]
            subset = layer.find("subsetString")
            if subset is None:
                subset = ET.SubElement(layer, "subsetString")
            subset.text = spec.subset
            if spec.subset:
                datasource += "|subset=" + spec.subset
        if layer.findtext("provider") in {"ogr", "gdal"}:
            file, separator, options = datasource.partition("|")
            path = (source.parent / file).resolve(strict=True)
            if not path.is_file():
                raise ValueError(f"datasource is not a file: {path}")
            datasource = (
                os.path.relpath(path, target.parent).replace("\\", "/") + separator + options
            )
        layer.find("datasource").text = datasource
        registry.append(layer)
        if spec.group not in groups:
            groups[spec.group] = ET.SubElement(
                tree,
                "layer-tree-group",
                {"name": spec.group, "checked": "Qt::Checked", "expanded": "0"},
            )
        ET.SubElement(
            groups[spec.group],
            "layer-tree-layer",
            {
                "id": lid,
                "name": spec.name,
                "source": datasource,
                "providerKey": layer.findtext("provider") or "ogr",
                "checked": "Qt::Checked" if spec.visible else "Qt::Unchecked",
                "expanded": "0",
            },
        )
        names[spec.name] = lid
        for node in root.iter():
            if node.get("layer") == lid:
                if "layerSource" in node.attrib:
                    node.set("layerSource", datasource)
                if "layerName" in node.attrib:
                    node.set("layerName", spec.name)

    removed = all_ids - selected_ids
    for parent in list(root.iter()):
        for child in list(parent):
            references = [
                child.get(k)
                for k in (
                    "id",
                    "layerid",
                    "layerId",
                    "layer",
                    "referencingLayer",
                    "referencedLayer",
                )
            ]
            if any(ref in removed for ref in references) or (
                child.tag in {"item", "layer"} and child.text in removed
            ):
                parent.remove(child)
    for tag in ("layerorder", "legend", "visibility-presets"):
        for node in root.findall(tag):
            root.remove(node)
    order = ET.SubElement(root, "layerorder")
    for layer, _ in selections:
        ET.SubElement(order, "layer", {"id": layer.findtext("id")})
    themes = ET.SubElement(root, "visibility-presets")
    for title, entries in profile.themes.items():
        theme = ET.SubElement(
            themes, "visibility-preset", {"name": title, "has-expanded-info": "1"}
        )
        for label in entries:
            ET.SubElement(theme, "layer", {"id": names[label], "visible": "1", "expanded": "0"})
    title = root.find("title")
    if title is None:
        title = ET.SubElement(root, "title")
    title.text = profile.title
    root.set("projectname", profile.title)
    members[member] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    atomic_bytes(target, stream.getvalue())
    return {
        "source_project_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "profile_project_sha256": hashlib.sha256(stream.getvalue()).hexdigest(),
        "specification": profile.model_dump(mode="json"),
        "source_layers": len(originals),
        "profile_layers": len(selections),
        "layers": [spec.name for _, spec in selections],
        "themes": list(profile.themes),
    }
