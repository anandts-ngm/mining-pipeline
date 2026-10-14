"""Verified portable local delivery from exact sealed scientific results."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from csv import reader as csv_reader
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from xml.etree import ElementTree as ET

from mining_pipeline.config import ProjectConfig
from mining_pipeline.core.datasets import paths, registers
from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.run_artifacts import (
    RunOutputArtifact,
    canonical_relative_path,
    has_symlink_component,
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
from mining_pipeline.products.qgis_project import copy_qgz_rebased, read_qgz_layers
from mining_pipeline.products.scientific_report import write_run_report
from mining_pipeline.strict_json import dump_json, load_json, parse_json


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


def crs_of(path: Path) -> str | None:
    """The EPSG authority string of a spatial file, or None when unreadable."""

    suffix = path.suffix.casefold()
    try:
        if suffix == ".gpkg":
            import fiona

            resolved = long_path(path)
            authorities: set[str] = set()
            for layer_name in fiona.listlayers(resolved):
                with fiona.open(resolved, layer=layer_name) as layer:
                    geometry_type = str(layer.schema.get("geometry") or "").casefold()
                    if geometry_type in {"", "none", "unknown"}:
                        continue
                    crs = layer.crs
                    if not crs:
                        return None
                    epsg = _horizontal_epsg(crs)
                    authorities.add(f"EPSG:{epsg}" if epsg else str(crs))
            if not authorities:
                return "not applicable"
            return (
                next(iter(authorities)) if len(authorities) == 1 else ", ".join(sorted(authorities))
            )
        if suffix in {".tif", ".tiff", ".vrt"}:
            import rasterio

            with rasterio.open(long_path(path)) as raster:
                if not raster.crs:
                    return None
                epsg = _horizontal_epsg(raster.crs)
                return f"EPSG:{epsg}" if epsg else str(raster.crs)
        if suffix in {".las", ".laz"}:
            from mining_pipeline.core.terrain import drone_survey

            try:
                import laspy

                with laspy.open(long_path(path)) as reader:
                    crs = reader.header.parse_crs()
                if crs is not None:
                    epsg = _horizontal_epsg(crs)
                    if epsg:
                        return f"EPSG:{epsg}"
                    authority = crs.to_authority()
                    return f"{authority[0]}:{authority[1]}" if authority else str(crs)
            except ImportError:
                pass
            metadata = drone_survey.inspect_las(path, path.parent)
            if metadata.open_status != "pass":
                return None
            return metadata.crs_authority
        if suffix == ".parquet":
            import geopandas as gpd

            frame = gpd.read_parquet(long_path(path))
            if frame.crs is None:
                return "not applicable"
            epsg = _horizontal_epsg(frame.crs)
            return f"EPSG:{epsg}" if epsg else str(frame.crs)
        if suffix in {".vtk", ".vtu"}:
            import pyvista as pv

            mesh = pv.read(long_path(path))
            value = mesh.field_data.get("crs_epsg")
            return f"EPSG:{int(value[0])}" if value is not None and len(value) else None
    except Exception:  # noqa: BLE001 - unreadable is itself the finding
        return None
    return "not applicable"


def _horizontal_epsg(crs: Any) -> int | None:
    epsg = crs.to_epsg()
    if epsg is not None:
        return epsg
    try:
        from pyproj import CRS

        return CRS.from_wkt(crs.to_wkt()).to_2d().to_epsg()
    except (AttributeError, TypeError, ValueError):
        return None


def readability_findings(files: list[CollectedFile]) -> list[str]:
    """Packaged files that cannot be opened - the corrupt-file check."""

    findings = []
    for item in files:
        path = item.path
        suffix = path.suffix.casefold()
        try:
            if suffix == ".gpkg":
                import fiona

                layers = fiona.listlayers(long_path(path))
                if not layers:
                    raise OSError("GeoPackage has no layers")
                for layer_name in layers:
                    with fiona.open(long_path(path), layer=layer_name):
                        pass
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
            elif suffix in {".las", ".laz"}:
                from mining_pipeline.core.terrain import drone_survey

                metadata = drone_survey.inspect_las(path, path.parent)
                if metadata.open_status != "pass":
                    raise OSError(metadata.error or "point-cloud header is unreadable")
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


def validate_vrt_sources(path: Path, *, required_root: Path | None = None) -> None:
    root = ET.parse(long_path(path)).getroot()
    sources = list(root.iter("SourceFilename"))
    if not sources:
        raise OSError("VRT has no source rasters")
    package_root = required_root.resolve() if required_root is not None else None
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
        if package_root is not None and not resolved.is_relative_to(package_root):
            raise OSError(f"VRT source is outside the package: {value}")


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


def run_gaps(manifest: RunManifest) -> list[str]:
    """Gaps a run record states: failed or unexecuted phases and inputs that were not consumed."""

    gaps = list(manifest.warnings)
    if manifest.error:
        gaps.append(f"Run error: {manifest.error}")
    recorded = {item.phase_id: item for item in manifest.phases}
    for phase_id in manifest.selected_phases:
        outcome = recorded.get(phase_id)
        if outcome is None:
            gaps.append(f"Phase {phase_id} was selected but not executed; it supplies no evidence.")
        elif outcome.status not in {"ok", "dry-run"}:
            gaps.append(
                f"Phase {phase_id} {outcome.status}: "
                f"{outcome.error or 'failure reason unrecorded'}; it supplies no evidence."
            )
    for snapshot in manifest.input_snapshots:
        for entry in snapshot.entries:
            if entry.status in {InputStatus.MISSING, InputStatus.FAILED}:
                gaps.append(
                    f"Phase {snapshot.phase_id} input {entry.status.value}: "
                    f"{entry.configured_path}: {entry.reason or 'reason unrecorded'}"
                )
    return gaps


def _registered_raw_origins(
    runs: Iterable[tuple[RunLayout, RunManifest]],
    register_files: dict[Path, tuple[str, RunOutputArtifact]],
) -> dict[str, list[dict[str, str]]] | None:
    """Phase 00 register rows keyed by raw checksum, from every bound Phase 00 run.

    ``None`` means no completed Phase 00 run in the producing closure sealed a register, which
    is different from a register that lists no matching input.
    """
    origins: dict[str, list[dict[str, str]]] | None = None
    for layout, manifest in runs:
        outcome = next((item for item in manifest.phases if item.phase_id == "00"), None)
        if outcome is None or outcome.status != "ok" or manifest.dry_run:
            continue
        for artifact in outcome.sealed_files:
            if not artifact.path.endswith(registers.INVENTORY_FILENAME_SUFFIX):
                continue
            path = require_regular_file_under(
                layout.run_dir, layout.run_dir / artifact.path, description="Phase 00 register"
            )
            if path.stat().st_size != artifact.size_bytes or sha256_file(path) != artifact.sha256:
                raise DeliverablesError(f"sealed Phase 00 register changed: {artifact.path}")
            register_files[path] = (manifest.run_id, artifact)
            origins = {} if origins is None else origins
            for row in registers.read_inventory_xlsx(path):
                if row["raw_path"] and row["checksum_sha256"]:
                    origins.setdefault(row["checksum_sha256"], []).append(
                        {
                            **row,
                            "source_run_id": manifest.run_id,
                            "register_path": f"provenance/{manifest.run_id}/{artifact.path}",
                        }
                    )
    return origins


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


def assemble_delivery(
    destination: Path,
    *,
    config: ProjectConfig,
    run_id: str,
    phase_sources: Mapping[str, tuple[Path, tuple[RunOutputArtifact, ...]]],
    phases: Sequence[Mapping[str, object]] = (),
    gaps: Sequence[str] = (),
    manifests: Mapping[str, RunManifest] | None = None,
) -> tuple[Path, ...]:
    """Collect only declared results and their verified native reference closure.

    Native payloads keep their phase-relative layout so scene asset identities survive copying.
    QGIS and VRT reference rebasing changes presentation paths only; their source and delivered
    hashes are both recorded. Unsealed files cannot enter through a project reference.
    ``manifests`` holds run records the caller already verified, keyed by run ID, so they are
    not verified again here; every copied payload is still checked against its seal.
    """
    run_id = validate_run_id(run_id)
    destination = Path(destination).absolute()
    if has_symlink_component(destination):
        raise DeliverablesError("delivery must not use a symlink")
    if destination.exists() and any(item.is_file() for item in destination.rglob("*")):
        raise DeliverablesError("delivery destination already contains files")
    destination.mkdir(parents=True, exist_ok=True)
    admitted: dict[Path, tuple[RunOutputArtifact, str, Path]] = {}
    selected: set[Path] = set()
    provenance: list[dict[str, object]] = []
    manifest_snapshots: dict[str, bytes] = {}
    phase_records = {str(item.get("phase_id")): dict(item) for item in phases}
    loaded = dict(manifests or {})
    record_locations: dict[str, str] = {}
    retired_reports: list[str] = []
    closure: dict[str, tuple[RunLayout, RunManifest]] = {}

    def verified_manifest(layout: RunLayout) -> RunManifest:
        if layout.run_id not in loaded:
            loaded[layout.run_id] = load_run_manifest(layout)
        return loaded[layout.run_id]

    def capture_manifest(layout: RunLayout, expected_sha256: str | None = None) -> tuple[str, str]:
        relative = f"provenance/{layout.run_id}/run_manifest.json"
        if relative not in manifest_snapshots:
            snapshot = layout.manifest_path.read_bytes()
            if expected_sha256 is not None and hashlib.sha256(snapshot).hexdigest() != (
                expected_sha256
            ):
                raise DeliverablesError(f"bound predecessor manifest changed: {layout.run_id}")
            # A predecessor's record is bound by its manifest hash; the package's provenance
            # check re-verifies the whole closure from these frozen bytes.
            source_manifest = loaded.get(layout.run_id) or load_run_manifest(layout, verify=False)
            manifest_snapshots[relative] = snapshot
            closure[layout.run_id] = (layout, source_manifest)
            for binding in source_manifest.source_phases:
                capture_manifest(
                    RunLayout(layout.runs_root, binding.source_run_id),
                    binding.source_manifest_sha256,
                )
        return relative, hashlib.sha256(manifest_snapshots[relative]).hexdigest()

    all_gaps = list(gaps)
    for phase_id, (directory, artifacts) in sorted(phase_sources.items()):
        directory = Path(directory).resolve(strict=True)
        if directory.name != phase_id or directory.parent.name != "phases":
            raise DeliverablesError("phase sources must be exact sealed run directories")
        layout = RunLayout(directory.parent.parent.parent, directory.parent.parent.name)
        manifest = verified_manifest(layout)
        outcome = next((item for item in manifest.phases if item.phase_id == phase_id), None)
        if outcome is None or outcome.status != "ok" or not outcome.qaqc_passed or manifest.dry_run:
            raise DeliverablesError(
                f"Phase {phase_id} does not supply completed scientific evidence"
            )
        if tuple(outcome.output_artifacts) != artifacts:
            raise DeliverablesError(f"Phase {phase_id} artifact selection differs from its seal")
        phase_records[phase_id] = outcome.as_dict()
        source_inventory = {item.path: item for item in outcome.sealed_files}
        for artifact in outcome.sealed_files:
            source = require_regular_file_under(
                layout.run_dir, layout.run_dir / artifact.path, description="delivery source"
            )
            relative = source.relative_to(directory)
            admitted[source] = (artifact, phase_id, Path("data") / phase_id / relative)
        for artifact in artifacts:
            if artifact.path not in source_inventory:
                raise DeliverablesError("declared artifact lacks a seal")
            # Historical generated reports are retired; canonical facts remain attributed.
            if Path(artifact.path).suffix.lower() not in {".pdf", ".docx"}:
                selected.add((layout.run_dir / artifact.path).resolve())
            else:
                retired_reports.append(artifact.path)
        for snapshot in manifest.input_snapshots:
            for entry in snapshot.entries:
                if (
                    entry.status is InputStatus.CONSUMED
                    and entry.resolved_path
                    and entry.sha256 is not None
                    and entry.size_bytes is not None
                ):
                    path = paths.logical_path(Path(entry.resolved_path))
                    identity = RunOutputArtifact(
                        path=f"sources/{entry.sha256}/{path.name}",
                        sha256=entry.sha256,
                        size_bytes=entry.size_bytes,
                    )
                    admitted.setdefault(path, (identity, phase_id, Path(identity.path)))
        snapshot_path, snapshot_hash = capture_manifest(layout)
        record_locations[phase_id] = f"{snapshot_path} (Phase {phase_id} facts)"
        provenance.append(
            {
                "phase_id": phase_id,
                "run_id": manifest.run_id,
                "source_manifest": snapshot_path,
                "source_manifest_state": "finished" if manifest.finished_at else "in_progress",
                "source_manifest_sha256": snapshot_hash,
                "source_phase_sha256": outcome.source_record_sha256,
                "execution_identity": manifest.execution_identity,
            }
        )
        if outcome.evidence_status != "complete":
            all_gaps.append(
                f"Phase {phase_id}: {outcome.evidence_status}; recorded qualifications apply."
            )
    if retired_reports:
        all_gaps.append(
            "Retired generated reports were sealed but are not delivered; report.pdf replaces "
            "them and their facts stay attributed: " + ", ".join(sorted(retired_reports))
        )
    all_gaps.extend(f"Known gap: {gap}" for gap in config.known_gaps)
    if not selected:
        raise DeliverablesError("no verified scientific artifacts are available for delivery")
    pending = list(selected)
    while pending:
        for reference in _references(pending.pop()):
            if reference not in admitted:
                raise DeliverablesError(
                    f"referenced payload has no sealed or snapshot identity: {reference}"
                )
            if reference not in selected:
                selected.add(reference)
                pending.append(reference)
    copied = {source: destination / admitted[source][2] for source in selected}
    register_files: dict[Path, tuple[str, RunOutputArtifact]] = {}
    raw_origins = _registered_raw_origins(closure.values(), register_files)
    lineage = {
        lineage_id(str(item["run_id"]), str(item["phase_id"])): phase_input_lineage(
            str(item["run_id"]),
            str(item["phase_id"]),
            {identifier: manifest for identifier, (_, manifest) in closure.items()},
            raw_origins,
        )
        for item in provenance
    }
    phase_lineage = {
        str(item["phase_id"]): lineage_id(str(item["run_id"]), str(item["phase_id"]))
        for item in provenance
    }
    records: list[dict[str, Any]] = []
    for relative, snapshot in sorted(manifest_snapshots.items()):
        atomic_bytes(destination / relative, snapshot)
        records.append(
            {
                "path": relative,
                "sha256": hashlib.sha256(snapshot).hexdigest(),
                "size_bytes": len(snapshot),
                "role": "execution_record",
            }
        )
    for source, (source_run_id, artifact) in sorted(register_files.items()):
        relative = f"provenance/{source_run_id}/{artifact.path}"
        payload = source.read_bytes()
        if (
            len(payload) != artifact.size_bytes
            or hashlib.sha256(payload).hexdigest() != artifact.sha256
        ):
            raise DeliverablesError(f"sealed Phase 00 register changed: {artifact.path}")
        atomic_bytes(destination / relative, payload)
        records.append(
            {
                "path": relative,
                "sha256": artifact.sha256,
                "size_bytes": artifact.size_bytes,
                "role": "raw_source_register",
                "source_run_id": source_run_id,
                "source_path": artifact.path,
            }
        )
    for source, target in sorted(copied.items(), key=lambda item: item[1].as_posix()):
        artifact, phase_id, relative = admitted[source]
        require_regular_file_under(source.parent, source, description="delivery payload")
        if source.stat().st_size != artifact.size_bytes or sha256_file(source) != artifact.sha256:
            raise DeliverablesError(f"source payload changed: {source}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix.lower() == ".qgz":
            copy_qgz_rebased(source, target, copied_sources=copied, require_mapped_sources=True)
        elif source.suffix.lower() == ".vrt":
            root = ET.parse(long_path(source)).getroot()
            for node in root.iter("SourceFilename"):
                reference = (source.parent / (node.text or "")).resolve()
                node.text = os.path.relpath(copied[reference], target.parent).replace("\\", "/")
                node.set("relativeToVRT", "1")
            atomic_bytes(target, ET.tostring(root, encoding="utf8", xml_declaration=True))
        else:
            shutil.copy2(long_path(source), long_path(target))
            if sha256_file(target) != artifact.sha256:
                raise DeliverablesError(f"copied payload differs from source: {source}")
        if sha256_file(source) != artifact.sha256:
            raise DeliverablesError(f"source payload changed during copying: {source}")
        role = (
            "scientific_figures"
            if target.name.endswith("_Scientific_Figures.json")
            else "figure"
            if target.suffix.lower() in {".png", ".jpg", ".jpeg"}
            and "thumbnail" not in relative.as_posix().lower()
            else "scientific_payload"
        )
        records.append(
            {
                "path": relative.as_posix(),
                "sha256": sha256_file(target),
                "size_bytes": target.stat().st_size,
                "phase_id": phase_id,
                "role": role,
                "source_path": artifact.path,
                "source_sha256": artifact.sha256,
                **_raw_lineage(artifact.sha256, raw_origins),
                "input_lineage_id": phase_lineage[phase_id],
                "crs": crs_of(target),
            }
        )
    phases = tuple(phase_records[key] for key in sorted(phase_records))
    facts = [
        {
            "title": f"Phase {item.get('phase_id', '')}: {item.get('name', '')}",
            "record_location": record_locations.get(
                str(item.get("phase_id")), "the producing run manifest"
            ),
            **dict(cast(Mapping[str, object], item["facts"])),
        }
        for item in phases
        if isinstance(item.get("facts"), Mapping)
    ]
    report_path = write_run_report(
        destination / "report.pdf",
        project_name=config.project.name,
        run_id=run_id,
        epsg=config.target_epsg,
        phases=phases,
        artifacts=records,
        facts=facts,
        gaps=tuple(dict.fromkeys(all_gaps)),
    )
    records.append(
        {
            "path": "report.pdf",
            "sha256": sha256_file(report_path),
            "size_bytes": report_path.stat().st_size,
            "role": "run_report",
        }
    )
    document = {
        "format_version": "1.2.0",
        "run_id": run_id,
        "project": config.project.name,
        "source_phases": provenance,
        "input_lineage": lineage,
        "artifact_source_lineage": canonical_artifact_lineage(destination, records, raw_origins),
        "phases": list(phases),
        "gaps": list(dict.fromkeys(all_gaps)),
        "files": records,
        "live_ai_provider_used": False,
        "external_delivery_used": False,
    }
    atomic_bytes(destination / "manifest.json", dump_json(document).encode("utf8"))
    verify_delivery(destination)
    return tuple([destination / item["path"] for item in records] + [destination / "manifest.json"])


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


def _write_export_profile(staged: Path, profile_path: Path) -> None:
    from mining_pipeline.products.qgis_profile import ProjectProfile, write_project_profile

    specification_path = require_regular_file_under(
        profile_path.parent, profile_path, description="QGIS profile specification"
    )
    payload = specification_path.read_bytes()
    specification = parse_json(payload, label="QGIS export profile")
    if not isinstance(specification, dict) or set(specification) != {"project", "profile"}:
        raise DeliverablesError("QGIS export profile requires project and profile fields")
    specification = cast(dict[str, object], specification)
    project_value = specification["project"]
    if not isinstance(project_value, str):
        raise DeliverablesError("QGIS export profile project must be a string")
    project = Path(canonical_relative_path(project_value))
    if (
        len(project.parts) < 3
        or project.parts[0] != "phases"
        or len(project.parts[1]) != 2
        or not project.parts[1].isdigit()
        or project.suffix.lower() != ".qgz"
    ):
        raise DeliverablesError("profile project must name phases/NN/path.qgz")
    source_relative = Path("data", *project.parts[1:]).as_posix()
    document = cast(dict[str, Any], load_json(staged / "manifest.json"))
    if not any(item["path"] == source_relative for item in document["files"]):
        raise DeliverablesError("profile project is absent from the verified delivery")
    source = require_regular_file_under(
        staged, staged / source_relative, description="profile source project"
    )
    target = staged / "profile.qgz"
    metadata = write_project_profile(
        source, target, ProjectProfile.model_validate(specification["profile"])
    )
    recorded_specification = staged / "profile_specification.json"
    atomic_bytes(recorded_specification, payload)
    for path, role in (
        (target, "native_project_profile"),
        (recorded_specification, "presentation_specification"),
    ):
        document["files"].append(
            {
                "path": path.relative_to(staged).as_posix(),
                "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
                "role": role,
            }
        )
    document["profile"] = {
        "project": project.as_posix(),
        "source_project": source_relative,
        "output": target.name,
        "specification_path": recorded_specification.name,
        "specification_sha256": hashlib.sha256(payload).hexdigest(),
        "writer_metadata": metadata,
    }
    atomic_bytes(staged / "manifest.json", dump_json(document).encode("utf8"))


def export_run(
    config: ProjectConfig,
    run_id: str,
    destination: Path,
    *,
    profile_path: Path | None = None,
) -> Path:
    """Atomically publish a local copy; sealed run bytes are never edited."""
    layout = RunLayout(config.runs_root, validate_run_id(run_id))
    manifest = load_run_manifest(layout)
    manifest_sha256 = sha256_file(layout.manifest_path)
    if manifest.dry_run or not manifest.finished_at:
        raise DeliverablesError("export requires a completed execution record")
    sources = {
        item.phase_id: (layout.sealed_phase(item.phase_id), tuple(item.output_artifacts))
        for item in manifest.phases
        if item.status == "ok" and item.phase_id not in {"00", "99"}
    }
    phase_records = {item.phase_id: item.as_dict() for item in manifest.phases}
    verified = {manifest.run_id: manifest}
    for binding in manifest.source_phases:
        source_layout = RunLayout(config.runs_root, binding.source_run_id)
        if sha256_file(source_layout.manifest_path) != binding.source_manifest_sha256:
            raise DeliverablesError("bound predecessor manifest changed")
        # Loading the exported run already checked this binding; the predecessor's payloads are
        # verified against their seals as they are copied, so the record is not re-hashed here.
        source_manifest = verified.get(binding.source_run_id) or load_run_manifest(
            source_layout, verify=False
        )
        verified[binding.source_run_id] = source_manifest
        outcome = next(item for item in source_manifest.phases if item.phase_id == binding.phase_id)
        if binding.phase_id not in sources and binding.phase_id not in {"00", "99"}:
            sources[binding.phase_id] = (
                source_layout.sealed_phase(binding.phase_id),
                tuple(outcome.output_artifacts),
            )
            phase_records.setdefault(binding.phase_id, outcome.as_dict())
    destination = Path(destination).absolute()
    if has_symlink_component(destination) or destination.exists():
        raise DeliverablesError("export destination must be a new local directory without symlinks")
    for protected in (config.raw_root, config.runs_root):
        resolved = protected.resolve()
        if destination.resolve().is_relative_to(resolved) or resolved.is_relative_to(
            destination.resolve()
        ):
            raise DeliverablesError("export destination overlaps source or execution storage")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".delivery-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "package"
        assemble_delivery(
            staged,
            config=config,
            run_id=run_id,
            phase_sources=sources,
            phases=tuple(phase_records.values()),
            gaps=tuple(run_gaps(manifest)),
            manifests=verified,
        )
        if profile_path is not None:
            _write_export_profile(staged, Path(profile_path))
            verify_delivery(staged)
        if sha256_file(layout.manifest_path) != manifest_sha256:
            raise DeliverablesError("the exported run record changed during export")
        staged.replace(destination)
    verify_delivery(destination)
    return destination
