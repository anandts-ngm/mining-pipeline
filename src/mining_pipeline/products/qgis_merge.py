"""Add a generated layer group without rebuilding the rest of a QGIS project."""

import copy
import io
import os
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products.qgis_project import read_qgz_layers


def _read(path):
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.endswith(".qgs")]
        if len(names) != 1:
            raise ValueError(f"expected one project document: {path}")
        members = {n: archive.read(n) for n in archive.namelist()}
    return names[0], members, ET.fromstring(members[names[0]])


def add_group(
    project: Path,
    source: Path,
    *,
    replace_groups: tuple[str, ...] = (),
    replace_source_prefixes: tuple[str, ...] = (),
) -> dict:
    name, members, root = _read(project)
    _, _, additions = _read(source)
    target_tree, target_layers = root.find("layer-tree-group"), root.find("projectlayers")
    source_tree, source_layers = additions.find("layer-tree-group"), additions.find("projectlayers")
    if any(node is None for node in (target_tree, target_layers, source_tree, source_layers)):
        raise ValueError("QGIS project has no layer tree or layer registry")
    removed = set()
    for layer in target_layers:
        datasource = (layer.findtext("datasource") or "").replace("\\", "/").removeprefix("./")
        if any(
            datasource.startswith(prefix.rstrip("/") + "/") for prefix in replace_source_prefixes
        ):
            removed.add(layer.findtext("id"))
    for parent in list(target_tree.iter()):
        for group in list(parent):
            if group.tag == "layer-tree-group" and group.get("name") in replace_groups:
                removed.update(n.get("id") for n in group.iter("layer-tree-layer"))
                parent.remove(group)
    for parent in list(target_tree.iter()):
        for child in list(parent):
            if child.tag == "layer-tree-layer" and child.get("id") in removed:
                parent.remove(child)
    for layer in list(target_layers):
        if layer.findtext("id") in removed:
            target_layers.remove(layer)
    for parent in list(root.iter()):
        for child in list(parent):
            if (
                child.tag == "layer"
                and child.get("id") in removed
                or child.tag == "item"
                and child.text in removed
            ):
                parent.remove(child)
    existing = {layer.findtext("id") for layer in target_layers}
    added = {layer.findtext("id") for layer in source_layers}
    if existing & added:
        raise ValueError(
            "QGIS layer IDs collide; explicitly replace the previously generated group"
        )

    def rebase(value):
        file, separator, options = value.partition("|")
        path = (source.parent / file).resolve(strict=True)
        return os.path.relpath(path, project.parent).replace("\\", "/") + separator + options

    for layer in source_layers:
        layer = copy.deepcopy(layer)
        node = layer.find("datasource")
        node.text = rebase(node.text)
        target_layers.append(layer)
    for group in reversed(list(source_tree)):
        if group.tag not in {"layer-tree-group", "layer-tree-layer"}:
            continue
        group = copy.deepcopy(group)
        for entry in group.iter("layer-tree-layer"):
            entry.set("source", rebase(entry.get("source")))
        target_tree.insert(0, group)
    members[name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for member, content in members.items():
            archive.writestr(member, content)
    atomic_bytes(project, stream.getvalue())
    rows = read_qgz_layers(project)
    if not added <= {r["id"] for r in rows}:
        raise ValueError("QGIS layer merge verification failed")
    return {"layers_added": len(added), "layers_replaced": len(removed), "layers": len(rows)}
