"""Verification of portable local deliveries made from exact sealed scientific results.

No command writes such a delivery; ``mining-pipeline inspect --delivery`` re-checks an existing
one (manifest formats 1.0 to 1.2) against its files and the run records frozen inside it.
"""

from __future__ import annotations

import json
import os
import zipfile
from collections.abc import Mapping
from csv import reader as csv_reader
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from xml.etree import ElementTree as ET

from mining_pipeline.core.datasets import registers
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    require_regular_file_under,
    sha256_file,
)
from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.engine.input_snapshot import InputStatus
from mining_pipeline.engine.publication.source_lineage import (
    canonical_artifact_lineage,
    lineage_id,
    phase_input_lineage,
)
from mining_pipeline.engine.storage.run_manifest import RunManifest, load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.products.pdf_map import figure_bundle_dependencies
from mining_pipeline.products.qgis_project import read_qgz_layers
from mining_pipeline.strict_json import load_json


def long_path(path: Path) -> str:
    """A Windows extended-length path when the classic form would exceed MAX_PATH.

    A deep package tree plus the project's long product names can pass 260 characters; the
    extended-length prefix keeps every file operation working regardless of registry
    settings, and non-Windows or short paths pass through untouched.
    """

    text = str(path if path.is_absolute() else path.resolve())
    if len(text) > 240 and not text.startswith("\\\\?\\") and text[1:3] == ":\\":
        return "\\\\?\\" + text
    return text


@dataclass(frozen=True)
class CollectedFile:
    """A delivered file and its location for readability findings."""

    target_folder: str
    path: Path


class DeliverablesError(RuntimeError):
    """A sealed predecessor inventory cannot be collected exactly."""


def readability_findings(files: list[CollectedFile]) -> list[str]:
    """Packaged files that cannot be opened - the corrupt-file check."""

    findings = []
    for item in files:
        path = item.path
        suffix = path.suffix.casefold()
        try:
            if suffix == ".gpkg":
                from mining_pipeline.core.spatial import vector_io

                layers = vector_io.layer_names(long_path(path))
                if not layers:
                    raise OSError("GeoPackage has no layers")
                for layer_name in layers:
                    vector_io.layer_info(long_path(path), layer_name)
            elif suffix == ".xlsx":
                from openpyxl import load_workbook

                workbook = load_workbook(long_path(path), read_only=True, data_only=True)
                if not workbook.sheetnames:
                    raise OSError("workbook has no sheets")
                workbook.close()
            elif suffix == ".docx":
                with zipfile.ZipFile(long_path(path)) as archive:
                    ET.fromstring(archive.read("word/document.xml"))
            elif suffix in {".qgz", ".zip"}:
                with zipfile.ZipFile(long_path(path)) as archive:
                    if archive.testzip() is not None:
                        raise OSError("corrupt member")
                    if suffix == ".qgz":
                        projects = [
                            name for name in archive.namelist() if name.casefold().endswith(".qgs")
                        ]
                        if len(projects) != 1:
                            raise OSError("QGIS archive must contain exactly one project")
                        ET.fromstring(archive.read(projects[0]))
            elif suffix in {".tif", ".tiff", ".vrt"}:
                _open_raster(path)
                if suffix == ".vrt":
                    validate_vrt_sources(path)
            elif suffix == ".pdf":
                from pypdf import PdfReader

                pdf = PdfReader(long_path(path), strict=True)
                if not pdf.pages:
                    raise OSError("PDF has no pages")
                for page in pdf.pages:
                    _ = page.mediabox
            elif suffix == ".parquet":
                import pyarrow.parquet as parquet

                table = parquet.ParquetFile(long_path(path))
                next(table.iter_batches(batch_size=1), None)
            elif suffix in {".vtk", ".vtu"}:
                import pyvista as pv

                mesh = pv.read(long_path(path))
                if mesh.n_cells < 1:
                    raise OSError("VTK model has no cells")
            elif suffix == ".json":
                with open(long_path(path), encoding="utf-8-sig") as handle:
                    json.load(handle)
            elif suffix == ".csv":
                with open(long_path(path), encoding="utf-8-sig", newline="") as handle:
                    rows = csv_reader(handle)
                    next(rows)
            elif suffix in {".txt", ".md"}:
                with open(long_path(path), encoding="utf-8-sig") as handle:
                    if not handle.read(1):
                        raise OSError("zero bytes")
            else:
                if os.stat(long_path(path)).st_size == 0:
                    raise OSError("zero bytes")
        except Exception as exc:  # noqa: BLE001 - record, never mask
            findings.append(f"{item.target_folder}/{path.name}: {exc}")
    return findings


def _open_raster(path: Path) -> None:
    import rasterio

    with rasterio.open(long_path(path)) as raster:
        if raster.width < 1 or raster.height < 1 or raster.count < 1:
            raise OSError("raster has no readable cells")
        raster.read(1, window=((0, 1), (0, 1)))
        raster.read(
            1,
            window=((raster.height - 1, raster.height), (raster.width - 1, raster.width)),
        )


def validate_vrt_sources(path: Path) -> None:
    root = ET.parse(long_path(path)).getroot()
    sources = list(root.iter("SourceFilename"))
    if not sources:
        raise OSError("VRT has no source rasters")
    for source in sources:
        value = (source.text or "").strip()
        if not value:
            raise OSError("VRT has an empty source filename")
        candidate = Path(value)
        if source.get("relativeToVRT") == "1" or not candidate.is_absolute():
            candidate = path.parent / candidate
        resolved = candidate.resolve()
        if not resolved.is_file():
            raise OSError(f"VRT source is missing: {value}")


def _references(path: Path) -> tuple[Path, ...]:
    if path.name.endswith("_Scientific_Figures.json"):
        return figure_bundle_dependencies(path)
    if path.suffix.lower() == ".qgz":
        return tuple(
            (path.parent / item["datasource"].partition("|")[0]).resolve()
            for item in read_qgz_layers(path)
        )
    if path.suffix.lower() == ".vrt":
        return tuple(
            (path.parent / (node.text or "")).resolve()
            for node in ET.parse(long_path(path)).getroot().iter("SourceFilename")
        )
    if path.suffix.lower() in {".html", ".json"}:
        if path.suffix.lower() == ".html" and 'id="scene"' not in path.read_text(encoding="utf8"):
            return ()
        if path.suffix.lower() == ".json":
            document = load_json(path)
            if not isinstance(document, dict) or "bodies" not in document or "epsg" not in document:
                return ()
        scene = read_scene_payload(path, hydrate=False)
        return tuple(scene_asset_dependencies(scene, path.parent))
    return ()


def _raw_lineage(sha256: str, origins: Mapping[str, list[dict[str, str]]] | None) -> dict[str, str]:
    """The registered raw original of a delivered file's bytes, or why there is none."""
    lineage = {"original_raw_path": "", "original_raw_sha256": "", "drive_file_id": ""}
    if origins is None:
        return {
            **lineage,
            "original_raw_reason": "No Phase 00 register is bound to the producing runs, so a "
            "raw origin is not established.",
        }
    rows = origins.get(sha256, [])
    # The same original can be listed by several bound Phase 00 runs; only distinct
    # originals make the origin ambiguous.
    originals = {os.path.normcase(os.path.normpath(row["raw_path"])): row for row in rows}
    if not originals:
        return {
            **lineage,
            "original_raw_reason": "Derived or unregistered: these bytes match no Phase 00 "
            "register input, so the file has no single raw origin.",
        }
    if len(originals) > 1:
        numbers = ", ".join(sorted({item["no"] for item in rows}))
        return {
            **lineage,
            "original_raw_reason": f"These bytes match Phase 00 register inputs {numbers}, so "
            "the file has no single raw origin.",
        }
    row = next(iter(originals.values()))
    drive_ids = sorted({item.get("drive_file_id", "") for item in rows} - {""})
    reason = ""
    if not drive_ids:
        reason = f"Phase 00 register input {row['no']} records no Drive file id."
    elif len(drive_ids) > 1:
        reason = f"Bound Phase 00 registers record different Drive file ids for input {row['no']}."
    return {
        "original_raw_path": row["raw_path"],
        "original_raw_sha256": row["checksum_sha256"],
        "drive_file_id": drive_ids[0] if len(drive_ids) == 1 else "",
        "original_raw_reason": reason,
    }


def verify_delivery(root: Path) -> dict[str, Any]:
    root = Path(root).absolute()
    document = load_json(
        require_regular_file_under(root, root / "manifest.json", description="delivery manifest")
    )
    if (
        not isinstance(document, dict)
        or document.get("format_version") not in {"1.0.0", "1.1.0", "1.2.0"}
        or not isinstance(document.get("files"), list)
    ):
        raise DeliverablesError("unsupported delivery manifest")
    document = cast(dict[str, Any], document)
    expected = {"manifest.json"}
    collected = []
    for row in document["files"]:
        relative = canonical_relative_path(row["path"])
        if relative in expected:
            raise DeliverablesError("delivery inventory has duplicate paths")
        expected.add(relative)
        path = require_regular_file_under(root, root / relative, description="delivery file")
        if sha256_file(path) != row["sha256"] or path.stat().st_size != row["size_bytes"]:
            raise DeliverablesError(f"delivery file changed: {relative}")
        for reference in _references(path):
            require_regular_file_under(root, reference, description="portable delivery reference")
        collected.append(CollectedFile(str(path.parent.relative_to(root)), path))
    observed = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    if any(path.is_symlink() for path in root.rglob("*")):
        raise DeliverablesError("delivery must not contain symlinks")
    if observed != expected:
        raise DeliverablesError("delivery inventory differs from the files on disk")
    _verify_provenance(root, document)
    findings = readability_findings(collected)
    if findings:
        raise DeliverablesError("delivery readability failed: " + "; ".join(findings))
    return document


def _verify_provenance(root: Path, document: Mapping[str, Any]) -> None:
    # The original records are checked without requiring the producer's directories. This
    # keeps the same scientific contract available after a portable package is relocated.
    records: dict[str, tuple[str, RunManifest]] = {}
    try:
        for row in document["files"]:
            if row.get("role") != "execution_record":
                continue
            relative = Path(row["path"])
            if (
                len(relative.parts) != 3
                or relative.parts[0] != "provenance"
                or relative.name != "run_manifest.json"
            ):
                raise ValueError("invalid execution record location")
            run_id = validate_run_id(relative.parts[1])
            if run_id in records:
                raise ValueError("duplicate execution record")
            record = load_run_manifest(RunLayout(root / "provenance", run_id), verify=False)
            records[run_id] = (row["sha256"], record)
        visited: set[str] = set()

        def visit(run_id: str, active: frozenset[str] = frozenset()) -> None:
            if run_id in active:
                raise ValueError("execution record cycle")
            if run_id in visited:
                return
            _, record = records[run_id]
            for binding in record.source_phases:
                digest, predecessor = records[binding.source_run_id]
                outcome = next(
                    (item for item in predecessor.phases if item.phase_id == binding.phase_id),
                    None,
                )
                if (
                    digest != binding.source_manifest_sha256
                    or predecessor.dry_run
                    or not predecessor.finished_at
                    or outcome is None
                    or outcome.status != "ok"
                    or not outcome.qaqc_passed
                    or outcome.source_record_sha256 != binding.source_phase_sha256
                ):
                    raise ValueError("predecessor record identity differs")
                visit(binding.source_run_id, active | {run_id})
            visited.add(run_id)

        phases = {item["phase_id"]: item for item in document["phases"]}
        source_ids: set[str] = set()
        for source in document["source_phases"]:
            digest, record = records[source["run_id"]]
            outcome = next(item for item in record.phases if item.phase_id == source["phase_id"])
            if (
                source["phase_id"] in source_ids
                or source["source_manifest"] != f"provenance/{record.run_id}/run_manifest.json"
                or source["source_manifest_sha256"] != digest
                or source["source_phase_sha256"] != outcome.source_record_sha256
                or source["source_manifest_state"]
                != ("finished" if record.finished_at else "in_progress")
                or source["execution_identity"] != record.execution_identity
                or record.dry_run
                or outcome.status != "ok"
                or not outcome.qaqc_passed
                or phases[source["phase_id"]] != outcome.as_dict()
            ):
                raise ValueError("producer phase claims differ from the frozen record")
            source_ids.add(source["phase_id"])
            visit(record.run_id)
        if not source_ids or visited != set(records):
            raise ValueError("execution records differ from the producer closure")
        if document["format_version"] in {"1.1.0", "1.2.0"} or "input_lineage" in document:
            _verify_input_lineage(root, document, {key: item[1] for key, item in records.items()})
    except (KeyError, StopIteration, TypeError, ValueError, RunStorageError) as exc:
        raise DeliverablesError(f"delivery provenance is inconsistent: {exc}") from exc


def _verify_input_lineage(
    root: Path, document: Mapping[str, Any], manifests: Mapping[str, RunManifest]
) -> None:
    expected_registers = {
        f"provenance/{run_id}/{artifact.path}": (run_id, artifact)
        for run_id, manifest in manifests.items()
        for outcome in manifest.phases
        if outcome.phase_id == "00" and outcome.status == "ok" and not manifest.dry_run
        for artifact in outcome.sealed_files
        if artifact.path.endswith(registers.INVENTORY_FILENAME_SUFFIX)
    }
    found_registers = {
        row["path"]: row for row in document["files"] if row.get("role") == "raw_source_register"
    }
    if set(found_registers) != set(expected_registers):
        raise ValueError("raw-origin registers differ from the producer closure")
    origins: dict[str, list[dict[str, str]]] | None = {} if found_registers else None
    for relative, (run_id, artifact) in expected_registers.items():
        row = found_registers[relative]
        if (
            row["source_run_id"] != run_id
            or row["source_path"] != artifact.path
            or row["sha256"] != artifact.sha256
            or row["size_bytes"] != artifact.size_bytes
        ):
            raise ValueError("raw-origin register identity differs from the frozen seal")
        assert origins is not None
        for registered in registers.read_inventory_xlsx(root / relative):
            if registered["raw_path"] and registered["checksum_sha256"]:
                origins.setdefault(registered["checksum_sha256"], []).append(
                    {**registered, "source_run_id": run_id, "register_path": relative}
                )
    expected = {
        lineage_id(source["run_id"], source["phase_id"]): phase_input_lineage(
            source["run_id"], source["phase_id"], manifests, origins
        )
        for source in document["source_phases"]
    }
    if document.get("input_lineage") != expected:
        raise ValueError("input ancestry differs from the frozen producer snapshots")
    phase_lineage = {
        source["phase_id"]: lineage_id(source["run_id"], source["phase_id"])
        for source in document["source_phases"]
    }
    producers = {
        source["phase_id"]: manifests[source["run_id"]] for source in document["source_phases"]
    }
    for row in document["files"]:
        if row.get("role") not in {"scientific_payload", "scientific_figures", "figure"}:
            continue
        if row.get("input_lineage_id") != phase_lineage[row["phase_id"]]:
            raise ValueError("artifact input ancestry does not identify its producing phase")
        producer = producers[row["phase_id"]]
        outcome = next(item for item in producer.phases if item.phase_id == row["phase_id"])
        sealed = next(
            (item for item in outcome.sealed_files if item.path == row["source_path"]), None
        )
        if sealed is not None:
            identity_matches = sealed.sha256 == row["source_sha256"]
        else:
            identity_matches = any(
                entry.status is InputStatus.CONSUMED
                and row["source_sha256"] == entry.sha256
                and row["source_path"]
                == f"sources/{entry.sha256}/{Path(entry.resolved_path or '').name}"
                for snapshot in producer.input_snapshots
                for entry in snapshot.entries
            )
        if not identity_matches:
            raise ValueError("artifact source identity differs from its sealed producer")
        raw = _raw_lineage(row["source_sha256"], origins)
        if any(row.get(key) != value for key, value in raw.items()):
            raise ValueError("artifact raw identity differs from the sealed registers")
    if (
        document["format_version"] == "1.2.0" or "artifact_source_lineage" in document
    ) and document.get("artifact_source_lineage") != canonical_artifact_lineage(
        root, document["files"], origins
    ):
        raise ValueError(
            "artifact source ancestry differs from the canonical contracts and sealed registers"
        )
