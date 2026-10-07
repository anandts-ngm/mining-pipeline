"""Final-package collection, verification, and integrity registers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from csv import reader as csv_reader
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

from mining_pipeline.core.datasets.run_artifacts import (
    RunOutputArtifact,
    require_regular_file_under,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pandas as pd

#: Large products use hard links when possible and stream directly into the archive otherwise.
COPY_LIMIT_BYTES: int = 100 * 1024 * 1024

#: Vague words the naming rule bans outright.
FORBIDDEN_NAME_WORDS: tuple[str, ...] = ("final_final", "new", "copy", "last")

#: Spatial suffixes the CRS check applies to.
SPATIAL_SUFFIXES: frozenset[str] = frozenset(
    {".gpkg", ".tif", ".tiff", ".vrt", ".laz", ".las", ".parquet", ".vtk", ".vtu"}
)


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
    """One file admitted to the package by copy, hard link, or archive streaming."""

    source_phase: str
    target_folder: str
    source_path: Path
    packaged_path: Path | None
    size_bytes: int
    copied: bool
    role: str
    package_name: str | None = None

    @property
    def name(self) -> str:
        return self.package_name or self.source_path.name

    @property
    def included_as(self) -> str:
        if self.copied:
            return "copy"
        if self.packaged_path is not None:
            return "hardlink (oversize)"
        return "archive stream (oversize)"


_PREDECESSOR_PHASES: tuple[str, ...] = tuple(f"{value:02d}" for value in range(1, 12))


class DeliverablesError(RuntimeError):
    """A sealed predecessor inventory cannot be collected exactly."""


def _collection_route(phase_id: str, relative: PurePosixPath) -> tuple[str, str]:
    """Map one declared phase artifact into the guide's nine-folder package."""

    suffix = relative.suffix.casefold()
    gis = "02_GIS_GPKG_QGIS_QField"
    reports = "01_Reports"
    if phase_id == "02":
        return "03_Remote_Sensing_Products", "remote-sensing products"
    if phase_id in {"01", "03", "04"}:
        return (
            (gis, "phase GIS evidence")
            if suffix in {".gpkg", ".qgz", ".tif", ".tiff", ".vrt"}
            else (reports, "phase reports and registers")
        )
    if phase_id == "05":
        return (
            (reports, "drone processing reports and registers")
            if suffix in {".docx", ".xlsx"}
            else ("04_Drone_LiDAR_Orthomosaic_PointCloud", "drone and LiDAR products")
        )
    if phase_id == "06":
        return (
            (reports, "recon reports")
            if suffix == ".docx"
            else ("05_Field_Forms_and_pXRF_Registers", "field capture and pXRF screening")
        )
    if phase_id in {"07", "09"}:
        if suffix in {".gpkg", ".qgz"}:
            return gis, "sampling and geochemistry GIS"
        if suffix in {".docx", ".pdf"}:
            return reports, "sampling and geochemistry reports"
        return "06_Assay_and_QAQC_Tables", "assay and QA/QC tables"
    if phase_id == "08":
        if suffix in {".gpkg", ".qgz"}:
            return gis, "orientation GIS"
        if suffix in {".docx", ".pdf"}:
            return reports, "orientation method reports"
        return "05_Field_Forms_and_pXRF_Registers", "orientation field registers"
    if phase_id == "10":
        first = relative.parts[0] if relative.parts else ""
        if first.startswith(("00_", "01_")):
            return gis, "final integrated GIS environment"
        if first.startswith(("02_", "04_", "05_")):
            return "07_Target_Ranking_and_Decision_Matrix", "targets and decisions"
        if first.startswith(("03_", "06_")):
            return reports, "target sheets and analytical confidence"
        return "09_Final_Report_Package", "integrated maps, reports and controls"
    if phase_id == "11":
        return "08_Follow_Up_Work_Plans", "follow-up execution package"
    raise DeliverablesError(f"unsupported predecessor phase: {phase_id}")


def _versioned_package_name(name: str) -> str:
    if re.search(r"v\d{2}", name.casefold()):
        return name
    path = Path(name)
    return f"{path.stem}_v01{path.suffix}"


def collect(
    phase_dirs: dict[str, Path],
    phase_artifacts: dict[str, tuple[RunOutputArtifact, ...]],
    package_root: Path,
    *,
    copy_limit_bytes: int = COPY_LIMIT_BYTES,
) -> tuple[list[CollectedFile], list[str], list[str]]:
    """Collect the exact sealed artifact inventory from every bound predecessor.

    Returns the admitted files, unavailable predecessor phases, and collision findings.
    Colliding basenames are retained with deterministic phase prefixes.
    """

    import shutil

    collected: list[CollectedFile] = []
    missing_phases: list[str] = []
    duplicates: list[str] = []
    claimed: dict[str, str] = {}
    for phase_id in _PREDECESSOR_PHASES:
        source_dir = phase_dirs.get(phase_id)
        if source_dir is None or not source_dir.is_dir():
            missing_phases.append(phase_id)
            continue
        try:
            artifacts = phase_artifacts[phase_id]
        except KeyError as exc:
            raise DeliverablesError(
                f"phase {phase_id} is bound without an exact output-artifact inventory"
            ) from exc
        prefix = PurePosixPath("phases") / phase_id
        for artifact in sorted(artifacts, key=lambda item: item.path):
            declared = PurePosixPath(artifact.path)
            try:
                relative = declared.relative_to(prefix)
            except ValueError as exc:
                raise DeliverablesError(
                    f"phase {phase_id} declared an artifact outside its phase: {artifact.path}"
                ) from exc
            path = require_regular_file_under(
                source_dir,
                source_dir / Path(*relative.parts),
                description="declared predecessor artifact",
            )
            size = path.stat().st_size
            if size != artifact.size_bytes or sha256_of(path) != artifact.sha256:
                raise DeliverablesError(
                    f"phase {phase_id} artifact bytes differ from the seal: {artifact.path}"
                )
            target_folder, role = _collection_route(phase_id, relative)
            package_name = _versioned_package_name(path.name)
            key = package_name.casefold()
            if key in claimed:
                duplicates.append(
                    f"{path.name}: phase {phase_id} duplicates {claimed[key]}; "
                    "both retained with a phase prefix"
                )
                package_name = f"P{phase_id}_{path.name}"
                key = package_name.casefold()
                suffix = 2
                while key in claimed:
                    package_name = f"P{phase_id}_{suffix}_{path.name}"
                    key = package_name.casefold()
                    suffix += 1
            claimed[key] = str(path)
            destination = package_root / target_folder / package_name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.unlink(missing_ok=True)
            if size <= copy_limit_bytes or path.suffix.casefold() in {".qgz", ".vrt"}:
                shutil.copy2(long_path(path), long_path(destination))
                collected.append(
                    CollectedFile(
                        phase_id,
                        target_folder,
                        path,
                        destination,
                        size,
                        True,
                        role,
                        package_name,
                    )
                )
            else:
                packaged_path: Path | None = None
                try:
                    os.link(long_path(path), long_path(destination))
                    packaged_path = destination
                except OSError:
                    destination.unlink(missing_ok=True)
                collected.append(
                    CollectedFile(
                        phase_id,
                        target_folder,
                        path,
                        packaged_path,
                        size,
                        False,
                        role,
                        package_name,
                    )
                )
    return collected, missing_phases, duplicates


def naming_findings(names: list[str]) -> list[str]:
    """Names that break the guide's rules: spaces, vague words, or no version tag."""

    findings = []
    for name in names:
        problems = []
        if " " in name:
            problems.append("contains spaces")
        lowered = name.casefold()
        for word in FORBIDDEN_NAME_WORDS:
            if re.search(rf"(?:^|[_\-.]){re.escape(word)}(?:[_\-.]|$)", lowered):
                problems.append(f"vague word '{word}'")
        if not re.search(r"v\d{2}", lowered):
            problems.append("no version tag (vNN)")
        if problems:
            findings.append(f"{name}: {', '.join(problems)}")
    return findings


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
        path = item.packaged_path or item.source_path
        if path is None:
            continue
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
                from docx import Document

                Document(long_path(path))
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
                if table.metadata.num_rows < 1:
                    raise OSError("Parquet file has no rows")
                next(table.iter_batches(batch_size=1))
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


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(long_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def checksum_rows(
    files: list[CollectedFile], *, extra_paths: tuple[tuple[Path, str], ...] = ()
) -> list[dict[str, str]]:
    rows = []
    for item in files:
        source = item.packaged_path or item.source_path
        rows.append(
            {
                "file_path": f"{item.target_folder}/{item.name}",
                "algorithm": "sha256",
                "hash": sha256_of(source),
            }
        )
    rows.extend(
        {"file_path": relative, "algorithm": "sha256", "hash": sha256_of(path)}
        for path, relative in extra_paths
    )
    return rows


def build_inventory(files: list[CollectedFile]) -> pd.DataFrame:
    from datetime import datetime

    import pandas as pd

    rows = []
    for item in files:
        path = item.packaged_path or item.source_path
        assert path is not None
        import os

        stat = os.stat(long_path(path))
        rows.append(
            {
                "folder_path": item.target_folder,
                "file_name": item.name,
                "file_extension": path.suffix.casefold().lstrip("."),
                "file_size_bytes": stat.st_size,
                "date_modified": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(
                    timespec="seconds"
                ),
                "included_as": item.included_as,
                "source_location": str(item.source_path),
                "status": "final",
                "include_decision": "include",
                "remarks": item.role,
            }
        )
    return pd.DataFrame(rows)


def write_metadata_register(
    path: Path,
    *,
    metadata_rows: list[dict[str, Any]],
    lineage_rows: dict[str, list[dict[str, Any]]],
) -> Path:
    """Render source-bound metadata and lineage rows with stable workbook columns."""

    import pandas as pd

    columns = {
        "source_lineage": (
            "source_lineage_id",
            "phase_id",
            "source_run_id",
            "source_lineage_status",
            "source_manifest_sha256",
            "source_phase_record_sha256",
            "source_manifest_state",
            "source_manifest_snapshot_sha256",
            "source_run_started_at",
            "source_run_finished_at",
            "qualification",
        ),
        "input_inventory": (
            "source_lineage_id",
            "phase_id",
            "source_run_id",
            "source_keys",
            "configured_path",
            "resolved_path",
            "sha256",
            "size_bytes",
            "disposition",
            "consumption_status",
            "reason",
            "snapshot_sha256",
            "source_manifest_sha256",
            "source_phase_record_sha256",
        ),
        "source_records": (
            "source_lineage_id",
            "phase_id",
            "source_run_id",
            "source_phase_id",
            "declared_source_phase",
            "predecessor_run_id",
            "source_file",
            "role",
            "record_status",
            "input_no",
            "source_artifact_path",
            "source_sha256",
            "source_size_bytes",
            "original_inventory_path",
            "original_inventory_sha256",
            "original_inventory_locator",
            "original_raw_path",
            "original_raw_sha256",
            "original_raw_size_bytes",
            "original_raw_verification",
            "provider_identity_status",
            "provider_size_status",
            "provider_identity",
            "source_archive_identity",
            "source_archive_path",
            "record_path",
            "record_sha256",
            "record_locator",
            "predecessor_manifest_sha256",
            "predecessor_phase_record_sha256",
        ),
        "lineage_gaps": ("source_lineage_id", "phase_id", "source_run_id", "reason"),
    }
    with pd.ExcelWriter(path) as workbook:
        pd.DataFrame(metadata_rows).to_excel(workbook, sheet_name="metadata_register", index=False)
        for name, entries in lineage_rows.items():
            pd.DataFrame(entries, columns=columns[name]).to_excel(
                workbook, sheet_name=name, index=False
            )
    return path


def write_final_qaqc_log(
    path: Path,
    *,
    target_epsg: int,
    qgis_available: bool,
    qgis_checks: int,
    qgis_invalid: int,
    naming: list[str],
    crs_findings: list[str],
    unreadable: list[str],
    duplicates: list[str],
    missing_phases: list[str],
) -> Path:
    import pandas as pd

    summary = [
        {
            "check": "Predecessor completeness",
            "status": "PASS" if not missing_phases else "FINDING",
            "count": len(missing_phases),
            "note": (
                "named conditional absence(s): " + ", ".join(missing_phases)
                if missing_phases
                else "all predecessor phases bound"
            ),
        },
        {
            "check": "Readability",
            "status": "PASS" if not unreadable else "FAIL",
            "count": len(unreadable),
            "note": "; ".join(unreadable[:5]) or "all collected products open",
        },
        {
            "check": "CRS consistency",
            "status": "PASS" if not crs_findings else "FAIL",
            "count": len(crs_findings),
            "note": "; ".join(crs_findings[:5]) or f"EPSG:{target_epsg}",
        },
        {
            "check": "QGIS geometry validation",
            "status": (
                "PASS"
                if qgis_available and qgis_checks and not qgis_invalid
                else "FAIL"
                if qgis_available
                else "NA"
            ),
            "count": qgis_invalid,
            "note": f"{qgis_checks} priority layer(s) checked",
        },
        {
            "check": "Naming",
            "status": "PASS" if not naming else "FINDING",
            "count": len(naming),
            "note": "; ".join(naming[:5]) or "all names conform",
        },
        {
            "check": "Name collisions",
            "status": "PASS" if not duplicates else "FINDING",
            "count": len(duplicates),
            "note": "; ".join(duplicates[:5]) or "none",
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path) as workbook:
        pd.DataFrame(summary).to_excel(workbook, sheet_name="summary", index=False)
        for sheet, values in (
            ("naming_findings", naming),
            ("crs_findings", crs_findings),
            ("unreadable_files", unreadable),
            ("name_collisions", duplicates),
            ("missing_phases", missing_phases),
        ):
            pd.DataFrame({"finding": values}).to_excel(workbook, sheet_name=sheet, index=False)
    return path


def write_master_geopackage(
    files: list[CollectedFile], destination: Path, *, target_epsg: int
) -> list[dict[str, str]]:
    """Consolidate every non-empty packaged GeoPackage layer into one traced database."""

    import fiona

    from mining_pipeline.core.spatial import vector_io

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    used: set[str] = set()
    sources: list[dict[str, str]] = []
    wrote = False
    for item in files:
        path = item.packaged_path or item.source_path
        if path.suffix.casefold() != ".gpkg":
            continue
        for source_layer in fiona.listlayers(long_path(path)):
            with fiona.open(long_path(path), layer=source_layer) as source:
                geometry_type = source.schema.get("geometry")
            frame = vector_io.read_layer(path, source_layer)
            if frame.empty:
                continue
            spatial = geometry_type not in {None, "", "None", "Unknown"}
            if spatial:
                if frame.crs is None:
                    raise ValueError(f"{path.name}/{source_layer} has no CRS")
                if frame.crs.to_epsg() != target_epsg:
                    frame = frame.to_crs(epsg=target_epsg)
            frame = frame.copy()
            frame["_package_phase"] = item.source_phase
            frame["_package_file"] = item.name
            frame["_package_layer"] = source_layer
            layer = _unique_layer_name(f"p{item.source_phase}_{source_layer}", used)
            if spatial:
                vector_io.write_layer(frame, destination, layer=layer, mode="a" if wrote else "w")
            else:
                vector_io.write_attribute_table(frame, destination, layer=layer)
            wrote = True
            sources.append(
                {
                    "master_layer": layer,
                    "source_phase": item.source_phase,
                    "source_file": item.name,
                    "source_layer": source_layer,
                }
            )
    if not wrote:
        raise ValueError("no non-empty GeoPackage layer was available for the final master")
    return sources


def _unique_layer_name(value: str, used: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_")[:58] or "layer"
    candidate = base
    number = 2
    while candidate.casefold() in used:
        suffix = f"_{number}"
        candidate = f"{base[: 63 - len(suffix)]}{suffix}"
        number += 1
    used.add(candidate.casefold())
    return candidate


def write_archive(
    package_root: Path, archive_path: Path, *, files: tuple[CollectedFile, ...] = ()
) -> int:
    """Write a self-contained ZIP64 archive, streaming fallback oversize sources in place."""

    count = 0
    names: set[str] = set()
    with zipfile.ZipFile(
        archive_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=6
    ) as archive:
        for path in sorted(package_root.rglob("*")):
            if path.is_file() and path != archive_path:
                name = path.relative_to(package_root).as_posix()
                archive.write(long_path(path), name, compress_type=_archive_compression(path))
                names.add(name.casefold())
                count += 1
        for item in files:
            name = f"{item.target_folder}/{item.name}"
            if name.casefold() in names:
                continue
            archive.write(
                long_path(item.source_path),
                name,
                compress_type=_archive_compression(item.source_path),
            )
            names.add(name.casefold())
            count += 1
    with zipfile.ZipFile(archive_path) as archive:
        corrupt = archive.testzip()
        if corrupt is not None:
            raise OSError(f"final archive has a corrupt member: {corrupt}")
    return count


def _archive_compression(path: Path) -> int:
    if path.suffix.casefold() in {".zip", ".7z", ".jpg", ".jpeg", ".png", ".laz", ".qgz"}:
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED
