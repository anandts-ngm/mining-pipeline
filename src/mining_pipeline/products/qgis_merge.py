"""Add a generated layer group without rebuilding the rest of a QGIS project."""

import copy
import xml.etree.ElementTree as ET
from pathlib import Path

from mining_pipeline.products import qgis_project


def add_group(
    project: Path,
    source: Path,
    *,
    replace_groups: tuple[str, ...] = (),
    replace_source_prefixes: tuple[str, ...] = (),
) -> dict:
    name, members, root = qgis_project._read_qgz(project)
    _, _, additions = qgis_project._read_qgz(source)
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
    qgis_project._remove_layer_references(root, removed)
    existing = {layer.findtext("id") for layer in target_layers}
    added = {layer.findtext("id") for layer in source_layers}
    if existing & added:
        raise ValueError(
            "QGIS layer IDs collide; explicitly replace the previously generated group"
        )

    for layer in source_layers:
        layer = copy.deepcopy(layer)
        node = layer.find("datasource")
        node.text = qgis_project._rebase_source(node.text, source, project)
        target_layers.append(layer)
    for group in reversed(list(source_tree)):
        if group.tag not in {"layer-tree-group", "layer-tree-layer"}:
            continue
        group = copy.deepcopy(group)
        for entry in group.iter("layer-tree-layer"):
            entry.set("source", qgis_project._rebase_source(entry.get("source"), source, project))
        target_tree.insert(0, group)
    members[name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    qgis_project._write_qgz(project, members)
    rows = qgis_project.read_qgz_layers(project)
    if not added <= {r["id"] for r in rows}:
        raise ValueError("QGIS layer merge verification failed")
    return {"layers_added": len(added), "layers_replaced": len(removed), "layers": len(rows)}
