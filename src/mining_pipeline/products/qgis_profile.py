"""Explicit, reproducible layer selections from completed QGIS projects."""

from __future__ import annotations

import copy
import hashlib
import os
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.products import qgis_project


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


def _rebase_source(value, source, target, *, copied_sources=None, require_mapped_sources=False):
    path_part, separator, layer_part = value.partition("|")
    if not path_part:
        raise ValueError("QGIS project contains an empty datasource")
    resolved = (source.parent / path_part).resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"QGIS datasource is not a regular file: {resolved}")
    mappings = copied_sources or {}
    if require_mapped_sources and resolved not in mappings:
        raise ValueError(f"QGIS datasource has no curated copy: {resolved}")
    destination = mappings.get(resolved, resolved)
    relative = os.path.relpath(destination, target.parent.resolve()).replace("\\", "/")
    return f"{relative}{separator}{layer_part}"


def _remove_layer_references(root, removed):
    # Only QGIS layer-reference fields are retired; scientific text may contain an identical ID.
    attributes = ("id", "layerid", "layerId", "layer", "referencingLayer", "referencedLayer")
    for parent in list(root.iter()):
        for child in list(parent):
            if (
                child.tag == "maplayer"
                and child.findtext("id") in removed
                or any(child.get(key) in removed for key in attributes)
                or child.tag in {"item", "layer"}
                and child.text in removed
            ):
                parent.remove(child)


def merge_projects(
    sections: Sequence[tuple[str, Path]],
    target: Path,
    *,
    title: str,
    epsg: int,
    initial_extent: qgis_project.QgzExtent | None = None,
) -> dict:
    """One project holding every layer of several finished projects, each under its own heading.

    Layers keep their renderers, tree group and visibility. Their sources are rebased so they
    resolve from ``target``, and their groups gain the section heading, so equally named groups
    from different projects stay apart. Generated layer ids derive from layer names and can
    repeat between projects, so each section's ids get their own prefix.
    """
    target = Path(target).resolve()
    if target.exists():
        raise ValueError(f"merged project already exists: {target}")
    resolved = [(heading, Path(path).resolve(strict=True)) for heading, path in sections]
    if not resolved:
        raise ValueError("a merged project needs at least one source project")
    if len({heading for heading, _ in resolved}) != len(resolved):
        raise ValueError("merged project section headings must be unique")
    if any(path == target for _, path in resolved):
        raise ValueError("a merged project cannot overwrite one of its sources")
    qgis_project.write_layered_qgz(
        target, epsg=epsg, title=title, layers=[], initial_extent=initial_extent
    )
    member, members, root = qgis_project._read_qgz(target)
    registry = root.find("projectlayers")
    if registry is None:
        registry = ET.SubElement(root, "projectlayers")
    tree = root.find("layer-tree-group")
    if tree is None:
        tree = ET.SubElement(root, "layer-tree-group")
    order = root.find("layerorder")
    if order is None:
        order = ET.SubElement(root, "layerorder")
    summary = []
    for index, (heading, source) in enumerate(resolved):
        _, source_members, source_root = qgis_project._read_qgz(source)
        del source_members
        layers = {layer.findtext("id"): layer for layer in source_root.iter("maplayer")}
        source_tree = source_root.find("layer-tree-group")
        placed = []
        for group_names, entry in _tree_layers(source_tree, ()):
            old = entry.get("id") or ""
            if old not in layers:
                raise ValueError(f"{source.name}: layer tree names an unregistered layer {old!r}")
            layer = copy.deepcopy(layers[old])
            new = f"s{index:02d}_{old}"
            for node in layer.iter():
                for key, value in node.attrib.items():
                    if value == old:
                        node.set(key, new)
                if node.text == old:
                    node.text = new
            datasource = layer.findtext("datasource") or ""
            if layer.findtext("provider") in {"ogr", "gdal"}:
                datasource = _rebase_source(datasource, source, target)
                layer.find("datasource").text = datasource
            registry.append(layer)
            group_name = " / ".join((heading, *group_names))
            group = next(
                (
                    node
                    for node in tree.findall("layer-tree-group")
                    if node.get("name") == group_name
                ),
                None,
            )
            if group is None:
                group = ET.SubElement(
                    tree,
                    "layer-tree-group",
                    {"name": group_name, "checked": "Qt::Checked", "expanded": "0"},
                )
            ET.SubElement(
                group,
                "layer-tree-layer",
                {
                    "id": new,
                    "name": layer.findtext("layername") or "",
                    "source": datasource,
                    "providerKey": layer.findtext("provider") or "ogr",
                    "checked": entry.get("checked") or "Qt::Unchecked",
                    "expanded": "0",
                },
            )
            ET.SubElement(order, "layer", {"id": new})
            placed.append(layer.findtext("layername") or "")
        summary.append(
            {
                "heading": heading,
                "source_project": str(source),
                "source_project_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "layers": placed,
            }
        )
    members[member] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    payload = qgis_project._write_qgz(target, members)
    return {
        "project": str(target),
        "project_sha256": hashlib.sha256(payload).hexdigest(),
        "layer_count": sum(len(section["layers"]) for section in summary),
        "sections": summary,
    }


def _tree_layers(node, names):
    """Layer-tree entries in display order, each with the names of the groups that hold it."""
    for child in list(node) if node is not None else ():
        if child.tag == "layer-tree-group":
            yield from _tree_layers(child, (*names, child.get("name") or ""))
        elif child.tag == "layer-tree-layer":
            yield names, child


def write_project_profile(source: Path, target: Path, profile: ProjectProfile) -> dict:
    source = Path(source).resolve(strict=True)
    target = Path(target).resolve()
    if source == target:
        raise ValueError("profile output must differ from the full project")
    member, members, root = qgis_project._read_qgz(source)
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
            datasource = _rebase_source(datasource, source, target)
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

    _remove_layer_references(root, all_ids - selected_ids)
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
    payload = qgis_project._write_qgz(target, members)
    return {
        "source_project_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "profile_project_sha256": hashlib.sha256(payload).hexdigest(),
        "specification": profile.model_dump(mode="json"),
        "source_layers": len(originals),
        "profile_layers": len(selections),
        "layers": [spec.name for _, spec in selections],
        "themes": list(profile.themes),
    }
