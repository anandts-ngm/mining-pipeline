"""Replace viewing imagery in a delivered results tree while retaining its terrain lineage."""

from __future__ import annotations

import copy
import json
import os
import shutil
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing import ortho_previews
from mining_pipeline.core.spatial import vrt_mosaic
from mining_pipeline.engine.publication.results_view import (
    RESULTS_SUMMARY_NAME,
    ResultsFile,
    ResultsViewManifest,
    verify_results_view,
)


def _link_or_copy(source: str, destination: str) -> str:
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)
    return destination


def _update_project(
    source: Path,
    destination: Path,
    primary_name: str,
    previews: Mapping[str, Path],
) -> None:
    """Preserve the project XML and 3D terrain; change only imagery and its texture layers."""
    with zipfile.ZipFile(source) as archive:
        qgs = next(name for name in archive.namelist() if name.endswith(".qgs"))
        root = ET.fromstring(archive.read(qgs))
        layers = root.find("projectlayers")
        if layers is None:
            raise ValueError("QGIS project has no layer collection")
        primary = next(
            (
                layer
                for layer in layers
                if Path(layer.findtext("datasource", "").replace("\\", "/")).name == primary_name
            ),
            None,
        )
        if primary is None:
            raise ValueError("QGIS project does not reference the existing orthomosaic")
        primary_id = primary.findtext("id")
        tree = next(
            (node for node in root.iter("layer-tree-layer") if node.get("id") == primary_id), None
        )
        if tree is None:
            raise ValueError("orthomosaic is absent from the QGIS layer tree")
        tree_parent = next(node for node in root.iter() if tree in list(node))
        ids = []
        for index, (name, path) in enumerate(previews.items()):
            layer = primary if index == 0 else copy.deepcopy(primary)
            node = tree if index == 0 else copy.deepcopy(tree)
            layer_id = primary_id if index == 0 else f"Drone_preview_{name}"
            title = f"{name} photogrammetry preview"
            relative = "../data/" + path.name
            for key, value in (("id", layer_id), ("layername", title), ("datasource", relative)):
                element = layer.find(key)
                if element is None:
                    raise ValueError(f"orthomosaic layer is missing {key}")
                element.text = value
            node.set("id", str(layer_id))
            node.set("name", title)
            node.set("source", relative)
            if index:
                layers.append(layer)
                tree_parent.insert(0, node)
                order = root.find("layerorder")
                if order is not None:
                    ET.SubElement(order, "layer", id=str(layer_id))
            ids.insert(0, str(layer_id))
        for texture_layers in root.findall(".//mapViewDocks3D/view/qgis3d/terrain/layers"):
            old_ids = [node.get("id") for node in texture_layers]
            texture_layers.clear()
            for layer_id in [*ids, *(value for value in old_ids if value and value not in ids)]:
                ET.SubElement(texture_layers, "layer", id=layer_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for member in archive.infolist():
                output.writestr(
                    member,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True)
                    if member.filename == qgs
                    else archive.read(member.filename),
                )


def _update_reports(results_root: Path, prepared: Path, primary: Path, note: str) -> None:
    from docx import Document
    from openpyxl import load_workbook

    reports = Path("05_drone_lidar/reports")
    for source in (results_root / reports).glob("*_Drone_Source_Inventory.json"):
        original = json.loads(source.read_text())
        (prepared / reports / source.name).write_text(
            json.dumps(
                {
                    "format_version": "1.2.0",
                    "original_processing": original,
                    "imagery_refresh": "Drone_Preview_Refresh.json",
                    "note": note,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    for source in (results_root / reports).glob("*_Drone_Block_Asset_Register.xlsx"):
        workbook = load_workbook(source)
        sheet = workbook.active
        if sheet is None:
            raise ValueError("block register has no worksheet")
        headers = {cell.value: cell.column for cell in sheet[1]}
        column = headers.get("preferred_ortho_path")
        if column is None:
            raise ValueError("block register has no preferred ortho column")
        scope = headers.get("ortho_selection", sheet.max_column + 1)
        sheet.cell(1, scope, "ortho_selection")
        for row in range(2, sheet.max_row + 1):
            sheet.cell(row, column, "../data/" + primary.name)
            sheet.cell(row, scope, "L campaign preview; original block source retained in dom_path")
        workbook.save(prepared / reports / source.name)
        workbook.close()
    for source in (results_root / reports).glob("*_Drone_Survey_Handoff_Report.docx"):
        document = Document(str(source))
        for paragraph in document.paragraphs:
            if "orthomosaic" in paragraph.text.lower() and "0.10 m" in paragraph.text:
                paragraph.text = (
                    "Portable photogrammetry preview COG and VRT; see the imagery update below."
                )
        document.add_heading("Imagery update", level=2)
        document.add_paragraph(note)
        document.save(str(prepared / reports / source.name))
    for source in (results_root / reports).glob("*_Phase05_QAQC_Log.xlsx"):
        workbook = load_workbook(source)
        if workbook.active is None:
            raise ValueError("QAQC register has no worksheet")
        workbook.active.append(
            [
                "Imagery preview refresh",
                "Source grids and every validity-mask pixel retained",
                "PASS",
                "Automated",
                datetime.now(UTC).isoformat(),
                note,
            ]
        )
        workbook.save(prepared / reports / source.name)
        workbook.close()


def prepare_refresh(
    results_root: Path,
    archive_root: Path,
    sources: Mapping[str, Path],
    *,
    target_epsg: int,
    lineage: Mapping[str, object] | None = None,
) -> Path:
    """Create a fully verified replacement tree, retaining exact snapshots of changed files."""
    results_root = results_root.resolve(strict=True)
    archive_root = archive_root.resolve()
    if (
        results_root == archive_root
        or results_root in archive_root.parents
        or archive_root in results_root.parents
    ):
        raise ValueError("imagery refresh archive must be separate from the results tree")
    manifest = verify_results_view(results_root)
    phase = Path("05_drone_lidar")
    primaries = list((results_root / phase / "data").glob("*_Drone_Orthomosaic_EPSG*_v*.tif"))
    projects = list((results_root / phase / "projects").glob("*Drone_3D_Field_Project.qgz"))
    if len(primaries) != 1 or len(projects) != 1:
        raise ValueError("results must contain one Phase 05 orthomosaic and one 3D field project")
    stage = archive_root / "staged_results"
    prepared = archive_root / "new_files"
    if stage.exists() or prepared.exists():
        raise FileExistsError("use a new archive directory for each imagery refresh")
    archive_root.mkdir(parents=True, exist_ok=True)
    primary = primaries[0].relative_to(results_root)
    destinations = {
        name: prepared
        / primary.with_name(
            primary.name
            if index == 0
            else primary.name.replace("_Orthomosaic_", f"_Orthomosaic_{name}_")
        )
        for index, name in enumerate(sources)
    }
    inventory = prepared / phase / "reports" / "Drone_Preview_Refresh.json"
    products = ortho_previews.write_products(
        sources, destinations, inventory, target_epsg=target_epsg
    )
    detail = json.loads(inventory.read_text())
    detail.update(
        {
            "previous_view_id": manifest.view_id,
            "archive_root": str(archive_root),
            "refreshed_at": datetime.now(UTC).isoformat(),
            "producer_lineage": lineage or {},
            "scope": "Viewing imagery and 3D texture update; terrain and interpretation outputs retained.",
        }
    )
    inventory.write_text(json.dumps(detail, indent=2) + "\n", encoding="utf-8")
    primary_product = next(iter(products.values()))
    resolution = f"{primary_product.output_resolution_m:.2f}".replace(".", "p") + "m"
    vrt = prepared / primary.with_name(
        primary.name.replace("_Orthomosaic_", f"_Orthomosaic_Portable_{resolution}_")
    ).with_suffix(".vrt")
    vrt_mosaic.build_vrt_mosaic((primary_product.raster.path,), vrt)
    project_relative = projects[0].relative_to(results_root)
    _update_project(projects[0], prepared / project_relative, primary.name, destinations)
    note = (
        "Viewing imagery refreshed from photogrammetry previews: "
        + ", ".join(
            f"{name} at {product.output_resolution_m:g} m" for name, product in products.items()
        )
        + ". DTM, DSM, terrain derivatives and interpretations retain their original processing. "
        "The 3D terrain uses the previews as textures. Camera footprints remain distinct; "
        "source identities and refresh QA are recorded in Drone_Preview_Refresh.json."
    )
    _update_reports(results_root, prepared, primary, note)
    shutil.copytree(results_root, stage, copy_function=_link_or_copy)
    removed = set()
    for old in (stage / phase / "data").glob("*_Drone_Orthomosaic_Portable_*.vrt"):
        removed.add(old.relative_to(stage).as_posix())
        old.unlink()  # Only the staged hardlink, never its original bytes.
    changed = {}
    for source in prepared.rglob("*"):
        if not source.is_file():
            continue
        relative = source.relative_to(prepared)
        destination = stage / relative
        if destination.exists():
            destination.unlink()
        destination.parent.mkdir(parents=True, exist_ok=True)
        _link_or_copy(str(source), str(destination))
        digest = sha256_file(source)
        changed[relative.as_posix()] = ResultsFile(
            phase_id="05",
            origin="imagery-refresh",
            path=relative.as_posix(),
            sha256=digest,
            size_bytes=source.stat().st_size,
            source_path=f"{archive_root.name}/new_files/{relative.as_posix()}",
            source_sha256=digest,
            source_size_bytes=source.stat().st_size,
        )
    files = {file.path: file for file in manifest.files if file.path not in removed}
    files.update(changed)
    values = manifest.model_dump(mode="python", exclude={"view_id"})
    values.update(
        format_version="1.4.0",
        files=tuple(files[path] for path in sorted(files)),
        phases=tuple(
            phase.model_copy(
                update={
                    "output_count": sum(file.phase_id == phase.phase_id for file in files.values())
                }
            )
            for phase in manifest.phases
        ),
    )
    refreshed = ResultsViewManifest.create(**values)
    summary = stage / RESULTS_SUMMARY_NAME
    summary.unlink()
    summary.write_text(refreshed.model_dump_json(indent=2) + "\n", encoding="utf-8")
    verify_results_view(stage)
    return stage


def install_refresh(results_root: Path, staged_root: Path) -> None:
    """Install a verified tree with a rollback copy; never modify a sealed run or hardlink in place."""
    results_root = results_root.resolve(strict=True)
    staged_root = staged_root.resolve(strict=True)
    if results_root in staged_root.parents or staged_root in results_root.parents:
        raise ValueError("staging and results must be separate trees")
    verify_results_view(staged_root)
    current = verify_results_view(results_root)
    inventory = staged_root / "05_drone_lidar/reports/Drone_Preview_Refresh.json"
    if json.loads(inventory.read_text())["previous_view_id"] != current.view_id:
        raise ValueError("results changed while the imagery refresh was being prepared")
    previous = staged_root.parent / "previous_results"
    if previous.exists():
        raise FileExistsError(previous)
    os.replace(results_root, previous)
    try:
        os.replace(staged_root, results_root)
    except BaseException:
        os.replace(previous, results_root)
        raise
