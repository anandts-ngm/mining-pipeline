"""Final-package collection, verification, and integrity registers."""

from __future__ import annotations

import hashlib
import os
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    import pandas as pd

#: Large products use hard links when possible and stream directly into the archive otherwise.
COPY_LIMIT_BYTES: int = 100 * 1024 * 1024

#: Vague words the naming rule bans outright.
FORBIDDEN_NAME_WORDS: tuple[str, ...] = ("final_final", "new", "copy", "last")

#: Spatial suffixes the CRS check applies to.
SPATIAL_SUFFIXES: frozenset[str] = frozenset({".gpkg", ".tif", ".tiff", ".laz", ".las"})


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
class CollectionRule:
    """One phase's contribution to one package folder."""

    source_phase: str
    target_folder: str
    patterns: tuple[str, ...]
    role: str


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


#: What each phase hands the final package, mapped to the guide's nine folders. Every rule is
#: optional at run time - an unbound phase becomes a completeness finding, not a crash.
COLLECTION_PLAN: tuple[CollectionRule, ...] = (
    CollectionRule("01", "02_GIS_GPKG_QGIS_QField", ("**/*.gpkg", "**/*.qgz"), "master GIS layers"),
    CollectionRule("01", "01_Reports", ("**/*.pdf",), "project index maps"),
    CollectionRule(
        "02",
        "03_Remote_Sensing_Products",
        ("**/*.tif", "**/*.gpkg", "**/*.qgz", "**/*.pdf", "**/*.xlsx"),
        "remote-sensing products",
    ),
    CollectionRule(
        "03", "02_GIS_GPKG_QGIS_QField", ("**/*.gpkg", "**/*.qgz"), "geological evidence"
    ),
    CollectionRule("03", "01_Reports", ("**/*.docx", "**/*.pdf"), "geology reports"),
    CollectionRule("04", "02_GIS_GPKG_QGIS_QField", ("**/*.gpkg", "**/*.qgz"), "prospect layers"),
    CollectionRule("04", "01_Reports", ("**/*.docx", "**/*.pdf", "**/*.xlsx"), "prospect reports"),
    CollectionRule(
        "05",
        "04_Drone_LiDAR_Orthomosaic_PointCloud",
        ("**/*.tif", "**/*.vrt", "**/*.las", "**/*.laz", "**/*.gpkg", "**/*.qgz", "**/*.pdf"),
        "drone and LiDAR products",
    ),
    CollectionRule("05", "01_Reports", ("**/*.docx", "**/*.xlsx"), "drone processing reports"),
    CollectionRule(
        "06",
        "05_Field_Forms_and_pXRF_Registers",
        ("**/*.gpkg", "**/*.qgz", "**/*.xlsx", "**/*.pdf"),
        "field capture and pXRF screening",
    ),
    CollectionRule("06", "01_Reports", ("**/*.docx",), "recon reports"),
    CollectionRule(
        "07",
        "06_Assay_and_QAQC_Tables",
        ("**/*.xlsx",),
        "rock-chip registers, assay import and QA/QC",
    ),
    CollectionRule("07", "02_GIS_GPKG_QGIS_QField", ("**/*.gpkg", "**/*.qgz"), "sampling database"),
    CollectionRule("07", "01_Reports", ("**/*.docx", "**/*.pdf"), "sampling reports"),
    CollectionRule(
        "08",
        "05_Field_Forms_and_pXRF_Registers",
        ("**/*.xlsx",),
        "orientation registers and comparison",
    ),
    CollectionRule(
        "08", "02_GIS_GPKG_QGIS_QField", ("**/*.gpkg", "**/*.qgz"), "orientation points"
    ),
    CollectionRule("08", "01_Reports", ("**/*.docx", "**/*.pdf"), "orientation method reports"),
    CollectionRule(
        "09", "06_Assay_and_QAQC_Tables", ("**/*.xlsx",), "soil assay and QA/QC registers"
    ),
    CollectionRule(
        "09", "02_GIS_GPKG_QGIS_QField", ("**/*.gpkg", "**/*.qgz"), "soil grid and anomalies"
    ),
    CollectionRule("09", "01_Reports", ("**/*.docx", "**/*.pdf"), "soil geochemistry reports"),
    CollectionRule(
        "10",
        "02_GIS_GPKG_QGIS_QField",
        ("01_Integrated_Evidence/**/*.gpkg", "00_QGIS_Master/**/*.qgz"),
        "final integrated GIS environment",
    ),
    CollectionRule(
        "10",
        "07_Target_Ranking_and_Decision_Matrix",
        ("02_Final_Targets/**/*", "04_Decision_Log/**/*"),
        "final targets, ranking and decisions",
    ),
    CollectionRule(
        "10",
        "09_Final_Report_Package",
        ("08_Final_Report/**/*", "07_Final_Maps/**/*"),
        "integrated interpretation report and maps",
    ),
    CollectionRule(
        "10",
        "01_Reports",
        ("03_Target_Sheets/**/*.docx", "06_Analytical_Confidence/**/*"),
        "target sheets and analytical confidence",
    ),
    CollectionRule(
        "11",
        "08_Follow_Up_Work_Plans",
        ("**/*.gpkg", "**/*.qgz", "**/*.xlsx", "**/*.docx", "**/*.pdf"),
        "follow-up execution package",
    ),
)


def collect(
    phase_dirs: dict[str, Path], package_root: Path, *, copy_limit_bytes: int = COPY_LIMIT_BYTES
) -> tuple[list[CollectedFile], list[str], list[str]]:
    """Execute the collection plan against the bound predecessor directories.

    Returns the admitted files, the phases the plan wanted but could not reach, and collision
    findings. Colliding basenames are retained with deterministic phase prefixes.
    """

    import shutil

    collected: list[CollectedFile] = []
    missing_phases: list[str] = []
    duplicates: list[str] = []
    claimed: dict[str, str] = {}
    for rule in COLLECTION_PLAN:
        source_dir = phase_dirs.get(rule.source_phase)
        if source_dir is None or not source_dir.is_dir():
            if rule.source_phase not in missing_phases:
                missing_phases.append(rule.source_phase)
            continue
        for pattern in rule.patterns:
            for path in sorted(source_dir.glob(pattern)):
                if not path.is_file() or path.name.startswith("~$"):
                    continue
                package_name = path.name
                key = package_name.casefold()
                if key in claimed:
                    if claimed[key] == str(path):
                        continue
                    duplicates.append(
                        f"{path.name}: phase {rule.source_phase} duplicates {claimed[key]}; "
                        "both retained with a phase prefix"
                    )
                    package_name = f"P{rule.source_phase}_{path.name}"
                    key = package_name.casefold()
                    suffix = 2
                    while key in claimed:
                        package_name = f"P{rule.source_phase}_{suffix}_{path.name}"
                        key = package_name.casefold()
                        suffix += 1
                claimed[key] = str(path)
                size = path.stat().st_size
                destination = package_root / rule.target_folder / package_name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.unlink(missing_ok=True)
                if size <= copy_limit_bytes:
                    shutil.copy2(long_path(path), long_path(destination))
                    collected.append(
                        CollectedFile(
                            rule.source_phase,
                            rule.target_folder,
                            path,
                            destination,
                            size,
                            True,
                            rule.role,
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
                            rule.source_phase,
                            rule.target_folder,
                            path,
                            packaged_path,
                            size,
                            False,
                            rule.role,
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
            with fiona.open(resolved, layer=fiona.listlayers(resolved)[0]) as layer:
                crs = layer.crs
                return f"EPSG:{crs.to_epsg()}" if crs and crs.to_epsg() else str(crs)
        if suffix in {".tif", ".tiff"}:
            import rasterio

            with rasterio.open(long_path(path)) as raster:
                return f"EPSG:{raster.crs.to_epsg()}" if raster.crs else None
    except Exception:  # noqa: BLE001 - unreadable is itself the finding
        return None
    return "not applicable"


def readability_findings(files: list[CollectedFile]) -> list[str]:
    """Packaged files that cannot be opened - the corrupt-file check."""

    findings = []
    for item in files:
        path = item.packaged_path if item.copied else item.source_path
        if path is None:
            continue
        suffix = path.suffix.casefold()
        try:
            if suffix == ".gpkg":
                import fiona

                fiona.listlayers(long_path(path))
            elif suffix in {".xlsx", ".docx", ".qgz"}:
                with zipfile.ZipFile(long_path(path)) as archive:
                    if archive.testzip() is not None:
                        raise OSError("corrupt member")
            else:
                import os

                if os.stat(long_path(path)).st_size == 0:
                    raise OSError("zero bytes")
        except Exception as exc:  # noqa: BLE001 - record, never mask
            findings.append(f"{item.target_folder}/{path.name}: {exc}")
    return findings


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
            "status": "PASS" if not missing_phases else "FAIL",
            "count": len(missing_phases),
            "note": ", ".join(missing_phases) or "all predecessor phases bound",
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

    from mining_pipeline.core import vector_io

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
    return count


def _archive_compression(path: Path) -> int:
    if path.suffix.casefold() in {".zip", ".7z", ".jpg", ".jpeg", ".png", ".laz", ".qgz"}:
        return zipfile.ZIP_STORED
    return zipfile.ZIP_DEFLATED
