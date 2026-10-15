"""Post-flight Phase 05 intake, raster QA and bounded terrain processing.

The acquired campaign is much larger than an ordinary phase workspace.  This module therefore
reads source files in place, records their metadata, and writes only curated derivatives.  It
never copies the raw photo/LiDAR tree into a run directory.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path
from typing import Any, Literal

from shapely.geometry import box

from mining_pipeline.core import toolchain
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.core.spatial import raster_writers, vrt_mosaic
from mining_pipeline.core.terrain import dem

_BLOCK_IN_FILE = re.compile(r"(?:^|[_-])B(\d+)(?:[_-]|\.|$)", re.IGNORECASE)
_IGNORED_NAMES = {"desktop.ini", "thumbs.db"}


class Phase05DataError(RuntimeError):
    """The configured acquired campaign cannot produce a truthful Phase 05 result."""


@dataclass(frozen=True)
class SurveyLayoutSpec:
    """How one project's campaign is laid out. Mirrors ``config.Phase05SurveyConfig``."""

    block_pattern: str = r"^B(\d+)(?:_|$)"
    expected_block_count: int | None = None
    #: Inclusive block numbers this zone owns. See ``config.Phase05SurveyConfig.block_range``.
    block_range: tuple[int, int] | None = None
    original_exports_prefix: str = "01_"
    colour_ortho_prefix: str = "02_"
    processed_ortho_root: Path | None = None
    ortho_preview_sources: tuple[Path, ...] = ()
    final_dem_prefix: str = "03_"

    @property
    def block_regex(self) -> re.Pattern[str]:
        return re.compile(self.block_pattern, re.IGNORECASE)


DEFAULT_SURVEY_LAYOUT = SurveyLayoutSpec()


@dataclass(frozen=True)
class Phase05Layout:
    root: Path
    processed: Path
    original_exports: Path
    colour_orthos: Path | None
    #: ``None`` when the campaign supplies no full-area mosaic; Phase 05 builds one.
    final_dem_directory: Path | None
    control: Path | None
    daily_reports: Path | None


@dataclass(frozen=True)
class RasterMetadata:
    path: Path
    relative_path: str
    size_bytes: int
    epsg: int | None
    width: int
    height: int
    band_count: int
    dtype: str
    nodata: float | int | None
    x_resolution: float
    y_resolution: float
    bounds: tuple[float, float, float, float]
    open_status: Literal["pass", "fail"]
    error: str = ""

    @property
    def geometry(self):
        return box(*self.bounds) if self.open_status == "pass" else None


@dataclass(frozen=True)
class LasMetadata:
    path: Path
    relative_path: str
    size_bytes: int
    version: str | None
    point_format: int | None
    point_count: int | None
    bounds: tuple[float, float, float, float, float, float] | None
    crs_authority: str | None
    open_status: Literal["pass", "fail"]
    error: str = ""
    crs_wkt: str | None = None


@dataclass(frozen=True)
class PdalSummary:
    point_count: int
    bounds: tuple[float, float, float, float, float, float]
    crs_authority: str | None
    version: str


@dataclass(frozen=True)
class DroneBlock:
    block_number: int
    block_id: str
    sensor: Literal["L2", "L3", "unknown"]
    source_directory: Path
    dem: RasterMetadata | None
    dsm: RasterMetadata | None
    dom: RasterMetadata | None
    colour_ortho: RasterMetadata | None
    point_cloud: LasMetadata | None
    quality_report: Path | None

    @property
    def preferred_ortho(self) -> RasterMetadata | None:
        return self.colour_ortho or self.dom

    @property
    def complete_core_products(self) -> bool:
        return all(value is not None for value in (self.dem, self.dsm, self.dom))


@dataclass(frozen=True)
class DroneSurvey:
    layout: Phase05Layout
    blocks: tuple[DroneBlock, ...]
    #: `None` when the campaign supplies no mosaic; the phase builds one before terrain products.
    final_dem: RasterMetadata | None
    control_files: tuple[Path, ...]
    daily_report_files: tuple[Path, ...]
    uses_ortho_previews: bool = False


def resolve_layout(root: Path, *, survey: SurveyLayoutSpec | None = None) -> Phase05Layout:
    """Resolve the existing campaign tree without depending on exact spacing.

    Exports may sit in a prefixed subdirectory or directly in the processed root, and the full-area
    DEM mosaic may be absent — a campaign delivered as per-block exports has none, and Phase 05
    builds it. Only the block directories themselves are non-negotiable.
    """

    spec = survey or DEFAULT_SURVEY_LAYOUT
    root = Path(root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise Phase05DataError(f"Phase 05 source root is not a directory: {root}")
    processed = _numbered_child(root, 2) or root
    original = _prefix_child(processed, spec.original_exports_prefix)
    if original is None and _block_directories(processed, spec.block_regex):
        original = processed
    if original is None:
        raise Phase05DataError(
            f"Phase 05 processed data contains no {spec.original_exports_prefix}* export directory "
            f"and no block directory matching {spec.block_pattern!r}: {processed}"
        )
    return Phase05Layout(
        root=root,
        processed=processed,
        original_exports=original,
        colour_orthos=_prefix_child(processed, spec.colour_ortho_prefix),
        final_dem_directory=_prefix_child(processed, spec.final_dem_prefix),
        control=_numbered_child(root, 4),
        daily_reports=_numbered_child(root, 5),
    )


def _block_directories(root: Path, block_regex: re.Pattern[str]) -> dict[int, Path]:
    """Map block number to directory for every child whose name matches the block pattern."""

    found: dict[int, Path] = {}
    for path in sorted(root.iterdir()):
        if not path.is_dir():
            continue
        match = block_regex.match(path.name)
        if match is None:
            continue
        number = int(match.group(1))
        if number in found:
            raise Phase05DataError(f"duplicate processed block {path.name}: {path}")
        found[number] = path
    return found


def processed_ortho_files(root: Path) -> tuple[Path, ...]:
    """Select processed masters and their metadata without walking preview products."""
    import os

    found = []
    for directory, subdirs, names in os.walk(root.expanduser()):
        subdirs[:] = [
            name for name in subdirs if name.casefold() not in {"derived", "previews", "logs"}
        ]
        found.extend(
            Path(directory) / name
            for name in names
            if name.casefold().endswith("_ortho_master.tif")
            or Path(name).suffix.casefold() == ".json"
        )
    return tuple(sorted(found, key=lambda path: path.as_posix().casefold()))


def source_tree_identity(root: Path, *, survey: SurveyLayoutSpec | None = None) -> str:
    """Hash the campaign's path/size/mtime inventory without streaming hundreds of GB."""

    layout = resolve_layout(root, survey=survey)
    roots = [layout.processed, layout.control, layout.daily_reports]
    if survey is not None and survey.processed_ortho_root is not None:
        roots.append(survey.processed_ortho_root)
    if survey is not None:
        roots.extend(survey.ortho_preview_sources)
    records: list[dict[str, object]] = []
    for root_index, selected in enumerate(roots):
        if selected is None:
            continue
        selected = selected.expanduser().resolve(strict=True)
        files = (
            processed_ortho_files(selected)
            if root_index == 3 and survey is not None and survey.processed_ortho_root is not None
            else [selected]
            if selected.is_file()
            else selected.rglob("*")
        )
        for path in sorted(files, key=lambda item: item.as_posix().casefold()):
            if not path.is_file() or path.name.casefold() in _IGNORED_NAMES:
                continue
            if (
                survey is not None
                and survey.ortho_preview_sources
                and path not in survey.ortho_preview_sources
                and is_campaign_ortho(path)
            ):
                continue
            stat = path.stat()
            records.append(
                {
                    "root": root_index,
                    "path": path.relative_to(selected).as_posix() if selected.is_dir() else ".",
                    "size_bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
    payload = json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def is_campaign_ortho(path: Path) -> bool:
    return (
        path.name.casefold() == "dom.tif"
        or path.name.upper().endswith("_ORTHO_MASTER.TIF")
        or any(parent.name.startswith("02_") for parent in path.parents)
    )


def validate_source_separation(root: Path, *writable_roots: Path) -> None:
    """Ensure the read-only campaign cannot be nested inside a pipeline write root."""

    source = Path(root).expanduser().resolve(strict=True)
    for value in writable_roots:
        writable = Path(value).expanduser().resolve(strict=False)
        if source == writable or source in writable.parents or writable in source.parents:
            raise Phase05DataError(
                f"Phase 05 source and writable root must not overlap: {source} ; {writable}"
            )


def inspect_survey(
    root: Path, *, target_epsg: int, survey: SurveyLayoutSpec | None = None
) -> DroneSurvey:
    """Inspect every processed block and the final DEM using header-only reads."""

    spec = survey or DEFAULT_SURVEY_LAYOUT
    layout = resolve_layout(root, survey=spec)
    colour = _colour_ortho_index(None if spec.ortho_preview_sources else layout.colour_orthos)
    block_dirs = _block_directories(layout.original_exports, spec.block_regex)
    masters: dict[int, Path] = {}
    if spec.processed_ortho_root is not None:
        processed_root = spec.processed_ortho_root.expanduser().resolve(strict=True)
        for path in processed_ortho_files(processed_root):
            if not path.name.casefold().endswith("_ortho_master.tif"):
                continue
            match = spec.block_regex.match(path.name)
            if match is None:
                raise Phase05DataError(f"processed orthomosaic has no block identity: {path}")
            number = int(match.group(1))
            if number in masters:
                raise Phase05DataError(f"multiple processed orthomosaic masters for block {number}")
            masters[number] = path
        if set(masters) != set(block_dirs):
            raise Phase05DataError(
                f"processed orthomosaic blocks differ from campaign: "
                f"missing={sorted(set(block_dirs) - set(masters))}, "
                f"extra={sorted(set(masters) - set(block_dirs))}"
            )
    if not block_dirs:
        raise Phase05DataError(
            f"Phase 05 processed export contains no block directory matching "
            f"{spec.block_pattern!r}: {layout.original_exports}"
        )

    if spec.block_range is not None:
        low, high = spec.block_range
        stray = sorted(n for n in block_dirs if not low <= n <= high)
        if stray:
            raise Phase05DataError(
                f"blocks {stray} are outside this area's range {low}-{high}: "
                f"{layout.original_exports}. The licence numbers blocks once across all zones, so "
                "a directory here holding another zone's number is misfiled, not extra."
            )

    blocks: list[DroneBlock] = []
    for number, directory in sorted(block_dirs.items()):
        files = tuple(
            item
            for item in directory.rglob("*")
            if item.is_file() and item.name.casefold() not in _IGNORED_NAMES
        )
        report = _one_optional(
            files, lambda path: path.suffix.casefold() == ".pdf", "report", number
        )
        # Resolved after the point cloud is located, because the cloud is the fallback source.
        sensor: Literal["L2", "L3", "unknown"] = _sensor_from_report(report)
        # ``dtm.tif`` first: that is the bare-earth model gridded from this block's own point
        # cloud, and it is the one to trust where both exist. ``dem.tif`` is what DJI Terra
        # delivers, and a campaign that still holds delivered rasters must keep working.
        #
        # Both names are read because the terrain regridding writes ``dtm.tif`` beside the cloud
        # while the inspector only knew ``dem.tif``. Every block then reported no terrain until
        # regridding replaced it mid-run - harmless for the run itself, but it left the campaign
        # directory unable to describe itself to anything that read it afterwards.
        dem_path = _one_optional(
            files, lambda path: path.name.casefold() == "dtm.tif", "DTM", number
        ) or _one_optional(files, lambda path: path.name.casefold() == "dem.tif", "DEM", number)
        dsm_path = _one_optional(
            files, lambda path: path.name.casefold() == "dsm.tif", "DSM", number
        )
        dom_path = (
            None
            if spec.ortho_preview_sources
            else _one_optional(files, lambda path: path.name.casefold() == "dom.tif", "DOM", number)
        )
        dom_path = masters.get(number, dom_path)
        if number in masters:
            colour.pop(number, None)
        las_path = _one_optional(
            files,
            lambda path: path.suffix.casefold() in {".las", ".laz"},
            "point cloud",
            number,
        )
        if sensor == "unknown":
            sensor = _sensor_from_scan_angle(las_path)
        blocks.append(
            DroneBlock(
                block_number=number,
                # The directory name is the block's real identity. Deriving it from a fixed "B"
                # prefix renamed Sant's N-numbered groups to B-numbered ones in every deliverable.
                block_id=directory.name,
                sensor=sensor,
                source_directory=directory,
                dem=inspect_raster(dem_path, layout.root) if dem_path else None,
                dsm=inspect_raster(dsm_path, layout.root) if dsm_path else None,
                dom=inspect_raster(dom_path, processed_root if number in masters else layout.root)
                if dom_path
                else None,
                colour_ortho=(
                    inspect_raster(colour[number], layout.root) if number in colour else None
                ),
                point_cloud=inspect_las(las_path, layout.root) if las_path else None,
                quality_report=report,
            )
        )

    final_dem: RasterMetadata | None = None
    if layout.final_dem_directory is not None:
        final_candidates = sorted(layout.final_dem_directory.rglob("*.tif"))
        if len(final_candidates) != 1:
            raise Phase05DataError(
                "Phase 05 final DEM directory must contain exactly one GeoTIFF "
                f"(found {len(final_candidates)})"
            )
        final_dem = inspect_raster(final_candidates[0], layout.root)
        if final_dem.open_status != "pass" or final_dem.epsg != target_epsg:
            raise Phase05DataError(
                f"Phase 05 final DEM must open in EPSG:{target_epsg}: "
                f"{final_dem.error or final_dem.epsg}"
            )
    return DroneSurvey(
        layout=layout,
        blocks=tuple(blocks),
        final_dem=final_dem,
        control_files=_files_below(layout.control),
        daily_report_files=_files_below(layout.daily_reports),
        uses_ortho_previews=bool(spec.ortho_preview_sources),
    )


def inspect_raster(path: Path, root: Path) -> RasterMetadata:
    import rasterio

    path = Path(path)
    relative = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
    size = path.stat().st_size
    try:
        with rasterio.open(path) as dataset:
            bounds = dataset.bounds
            nodata = dataset.nodata
            return RasterMetadata(
                path=path,
                relative_path=relative,
                size_bytes=size,
                epsg=_horizontal_epsg(dataset.crs),
                width=dataset.width,
                height=dataset.height,
                band_count=dataset.count,
                dtype=dataset.dtypes[0],
                nodata=nodata if nodata is None or math.isfinite(float(nodata)) else None,
                x_resolution=abs(float(dataset.res[0])),
                y_resolution=abs(float(dataset.res[1])),
                bounds=(
                    float(bounds.left),
                    float(bounds.bottom),
                    float(bounds.right),
                    float(bounds.top),
                ),
                open_status="pass",
            )
    except Exception as exc:  # noqa: BLE001 - the failure is retained in the survey register
        return RasterMetadata(
            path=path,
            relative_path=relative,
            size_bytes=size,
            epsg=None,
            width=0,
            height=0,
            band_count=0,
            dtype="",
            nodata=None,
            x_resolution=0,
            y_resolution=0,
            bounds=(0, 0, 0, 0),
            open_status="fail",
            error=f"{type(exc).__name__}: {exc}",
        )


def _horizontal_epsg(crs: Any | None) -> int | None:
    if crs is None:
        return None
    epsg = crs.to_epsg()
    if epsg is not None:
        return epsg
    try:
        from pyproj import CRS

        return CRS.from_wkt(crs.to_wkt()).to_2d().to_epsg()
    except (AttributeError, TypeError, ValueError):
        return None


def inspect_las(path: Path, root: Path) -> LasMetadata:
    """Read LAS/LAZ metadata, including WKT and GeoTIFF CRS records."""
    import laspy

    path = Path(path)
    relative = path.relative_to(root).as_posix()
    size = path.stat().st_size
    try:
        with laspy.open(path) as reader:
            header = reader.header
            crs = header.parse_crs()
            authority = crs.to_authority() if crs is not None else None
            return LasMetadata(
                path=path,
                relative_path=relative,
                size_bytes=size,
                version=str(header.version),
                point_format=header.point_format.id,
                point_count=header.point_count,
                bounds=(
                    float(header.mins[0]),
                    float(header.mins[1]),
                    float(header.mins[2]),
                    float(header.maxs[0]),
                    float(header.maxs[1]),
                    float(header.maxs[2]),
                ),
                crs_authority=f"{authority[0]}:{authority[1]}" if authority else None,
                open_status="pass",
                crs_wkt=crs.to_wkt() if crs is not None else None,
            )
    except Exception as exc:  # noqa: BLE001 - the failure is retained in the survey register
        return LasMetadata(
            path=path,
            relative_path=relative,
            size_bytes=size,
            version=None,
            point_format=None,
            point_count=None,
            bounds=None,
            crs_authority=None,
            open_status="fail",
            error=f"{type(exc).__name__}: {exc}",
        )


def inspect_las_with_pdal(path: Path, *, executable: Path | None = None) -> PdalSummary:
    """Read a cloud header through PDAL as an independent LAS/LAZ verification."""

    executable = executable or toolchain.find_pdal()
    if executable is None:
        raise Phase05DataError("PDAL is not installed")
    completed = subprocess.run(
        toolchain.command(executable, ("info", "--summary", str(Path(path)))),
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
        env=toolchain.subprocess_environment(executable),
    )
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout).strip()[:500]
        raise Phase05DataError(f"PDAL could not inspect {Path(path).name}: {message}")
    try:
        payload = json.loads(completed.stdout)
        summary = payload["summary"]
        bounds = summary["bounds"]
        metadata = summary["metadata"]
        horizontal_wkt = summary.get("srs", {}).get("horizontal", "")
        authority = None
        if horizontal_wkt:
            from pyproj import CRS

            resolved = CRS.from_wkt(horizontal_wkt).to_authority()
            if resolved is not None:
                authority = f"{resolved[0]}:{resolved[1]}"
        return PdalSummary(
            point_count=int(summary["num_points"]),
            bounds=(
                float(bounds["minx"]),
                float(bounds["miny"]),
                float(bounds["minz"]),
                float(bounds["maxx"]),
                float(bounds["maxy"]),
                float(bounds["maxz"]),
            ),
            crs_authority=authority,
            version=str(payload.get("pdal_version") or metadata.get("pdal_version") or "unknown"),
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise Phase05DataError(f"PDAL returned an invalid summary for {Path(path).name}") from exc


def pdal_discrepancies(header: LasMetadata, summary: PdalSummary) -> tuple[str, ...]:
    discrepancies: list[str] = []
    if header.point_count != summary.point_count:
        discrepancies.append(
            f"point count differs: LAS header {header.point_count}, PDAL {summary.point_count}"
        )
    if header.bounds is None or any(
        not math.isclose(left, right, rel_tol=0.0, abs_tol=0.001)
        for left, right in zip(header.bounds, summary.bounds, strict=True)
    ):
        discrepancies.append("bounds differ between LAS header and PDAL")
    if (
        header.crs_authority is not None
        and summary.crs_authority is not None
        and header.crs_authority != summary.crs_authority
    ):
        discrepancies.append(
            f"CRS differs: LAS header {header.crs_authority}, PDAL {summary.crs_authority}"
        )
    return tuple(discrepancies)


def audit_point_clouds_with_pdal(survey: DroneSurvey) -> dict[str, tuple[str, str, str]]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    executable = toolchain.find_pdal()
    audit: dict[str, tuple[str, str, str]] = {}
    pending = []
    for block in survey.blocks:
        cloud = block.point_cloud
        if cloud is None:
            audit[block.block_id] = ("not_applicable", "No point cloud", "")
        elif executable is None:
            audit[block.block_id] = ("unavailable", "PDAL is not installed", "")
        elif cloud.open_status == "fail":
            audit[block.block_id] = ("fail", cloud.error, "")
        else:
            pending.append(block)
    if executable is None or not pending:
        return audit
    with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
        futures = {
            pool.submit(inspect_las_with_pdal, block.point_cloud.path, executable=executable): block
            for block in pending
            if block.point_cloud is not None
        }
        for future in as_completed(futures):
            block = futures[future]
            assert block.point_cloud is not None
            try:
                summary = future.result()
                discrepancies = pdal_discrepancies(block.point_cloud, summary)
                audit[block.block_id] = (
                    "fail" if discrepancies else "pass",
                    "; ".join(discrepancies) or "Point count, bounds and CRS agree",
                    summary.version,
                )
            except Phase05DataError as exc:
                audit[block.block_id] = ("fail", str(exc), "")
    return audit


def pdal_audit_decision(
    survey: DroneSurvey, audit: dict[str, tuple[str, str, str]]
) -> tuple[Decision, str]:
    rows = [audit[block.block_id] for block in survey.blocks if block.point_cloud is not None]
    available = any(status != "unavailable" for status, _message, _version in rows)
    failures = sum(status == "fail" for status, _message, _version in rows)
    if not available:
        return Decision.NA, "PDAL is unavailable; direct LAS-header checks remain active."
    return (
        Decision.FAIL if failures else Decision.PASS,
        f"{len(rows) - failures}/{len(rows)} cloud(s) verified",
    )


def interpretation_decisions(layer_counts: dict[str, int]) -> dict[str, Decision]:
    structures = layer_counts.get("structure_interpretation_line", 0)
    outcrops = layer_counts.get("outcrop_interpretation_polygon", 0)
    field = layer_counts.get("field_observation_point", 0)
    samples = layer_counts.get("sample_planning_point", 0)
    field_ready = structures >= 2
    sample_ready = bool(structures and outcrops)
    return {
        "terrain": Decision.PASS if structures and outcrops else Decision.FAIL,
        "field": Decision.PASS
        if field_ready and field
        else Decision.FAIL
        if field_ready
        else Decision.NA,
        "sample": (
            Decision.PASS
            if sample_ready and samples
            else Decision.FAIL
            if sample_ready
            else Decision.NA
        ),
    }


def block_rows(survey: DroneSurvey, *, target_epsg: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for block in survey.blocks:
        raster_values = (block.dem, block.dsm, block.dom, block.colour_ortho)
        raster_failures = tuple(
            value.relative_path
            for value in raster_values
            if value is not None and value.open_status == "fail"
        )
        wrong_crs = tuple(
            value.relative_path
            for value in raster_values
            if value is not None and value.open_status == "pass" and value.epsg != target_epsg
        )
        gaps = []
        core_complete = block.complete_core_products
        if survey.uses_ortho_previews:
            core_complete = block.dem is not None and block.dsm is not None
            if not core_complete:
                gaps.append("missing DEM/DSM")
        elif not core_complete:
            gaps.append("missing DEM/DSM/DOM")
        if block.point_cloud is None:
            gaps.append("missing point cloud")
        elif block.point_cloud.open_status == "fail":
            gaps.append("invalid point cloud header")
        if block.quality_report is None:
            gaps.append("missing quality report")
        if raster_failures:
            gaps.append("raster open failure")
        if wrong_crs:
            gaps.append("raster CRS mismatch")
        cloud_crs, cloud_gap = resolved_point_cloud_crs(block, target_epsg=target_epsg)
        if cloud_gap and cloud_gap not in gaps:
            gaps.append(cloud_gap)
        preferred = block.preferred_ortho
        rows.append(
            {
                "block_id": block.block_id,
                "block_number": block.block_number,
                "sensor": block.sensor,
                "dem_path": block.dem.relative_path if block.dem else "",
                "dsm_path": block.dsm.relative_path if block.dsm else "",
                "dom_path": block.dom.relative_path if block.dom else "",
                "preferred_ortho_path": preferred.relative_path if preferred else "",
                "colour_corrected_ortho": block.colour_ortho is not None,
                "point_cloud_path": block.point_cloud.relative_path if block.point_cloud else "",
                "point_count": block.point_cloud.point_count if block.point_cloud else "",
                "point_cloud_crs": cloud_crs,
                "quality_report_path": (
                    block.quality_report.relative_to(survey.layout.root).as_posix()
                    if block.quality_report
                    else ""
                ),
                "core_products_complete": core_complete,
                "ortho_selection": "campaign preview; see preview coverage inventory"
                if survey.uses_ortho_previews
                else "block orthophoto",
                "raster_failures": "; ".join(raster_failures),
                "crs_mismatches": "; ".join(wrong_crs),
                "data_gaps": "; ".join(gaps),
                "status": "pass" if not gaps else "data-gap",
            }
        )
    return rows


def _apply_tiling(profile: dict[str, Any], width: int, height: int, *, size: int = 512) -> None:
    """Tile a raster profile only where GDAL will accept it.

    GDAL requires tile dimensions to be multiples of 16, so a fixed tile size fails outright on a
    raster smaller than one tile. Survey mosaics are far larger than this and always tile; the
    small synthetic rasters the tests build do not.
    """

    if width >= size and height >= size:
        profile.update(tiled=True, blockxsize=size, blockysize=size)
        return
    profile.update(tiled=False)
    profile.pop("blockxsize", None)
    profile.pop("blockysize", None)


def resolved_point_cloud_crs(block: DroneBlock, *, target_epsg: int) -> tuple[str, str]:
    """The CRS a block's point cloud is read in, and any gap that reading leaves.

    A cloud that declares its own CRS is taken at its word. One that declares none is read as the
    project CRS only when its own coordinates land inside the block's raster footprint — which is
    evidence, not an assumption, and is recorded as inherited so nobody later mistakes it for a
    declaration the file actually carries.
    """

    cloud = block.point_cloud
    if cloud is None:
        return "", "missing point cloud"
    if cloud.crs_authority:
        return cloud.crs_authority, ""
    if cloud.crs_wkt:
        return cloud.crs_wkt, ""
    footprint = block.dem or block.dsm or block.dom
    if cloud.bounds is None or footprint is None or footprint.open_status != "pass":
        return "", "point cloud declares no CRS and no footprint could confirm one"
    minx, miny, _minz, maxx, maxy, _maxz = cloud.bounds
    left, bottom, right, top = footprint.bounds
    inside = left <= minx and miny >= bottom and maxx <= right and maxy <= top
    if not inside or footprint.epsg != target_epsg:
        return "", "point cloud declares no CRS and does not sit inside its own block footprint"
    return f"EPSG:{target_epsg} (inherited)", "point cloud declares no CRS"


def point_cloud_grid_jobs(blocks, target, *, resolution, target_epsg):
    from pyproj import Transformer

    pending, retained, notes = [], [], []
    for block in blocks:
        cloud = block.point_cloud
        if cloud is None or cloud.open_status == "fail" or cloud.bounds is None:
            notes.append(f"{block.block_id}: no readable point cloud; delivered rasters kept")
            retained.append(block)
            continue
        crs, gap = resolved_point_cloud_crs(block, target_epsg=target_epsg)
        if not crs:
            notes.append(f"{block.block_id}: {gap}; delivered rasters kept")
            retained.append(block)
            continue
        if gap:
            notes.append(f"{block.block_id}: {gap}; using {crs}")
        crs = crs.removesuffix(" (inherited)")
        xmin, ymin, _, xmax, ymax, _ = cloud.bounds
        left, bottom, right, top = Transformer.from_crs(
            crs, target_epsg, always_xy=True
        ).transform_bounds(xmin, ymin, xmax, ymax, densify_pts=101, errcheck=True)
        cells = (math.ceil((right - left) / resolution) + 2) * (
            math.ceil((top - bottom) / resolution) + 2
        )
        estimate = cells * 48 + min(cloud.point_count or 4_000_000, 4_000_000) * 120 + 256 * 1024**2
        pending.append(
            (
                block,
                target / f"{block.block_id}_DTM_{resolution:g}m.tif",
                target / f"{block.block_id}_DSM_{resolution:g}m.tif",
                crs,
                estimate,
            )
        )
    return pending, retained, notes


def coverage_geodataframe(survey: DroneSurvey, *, target_epsg: int):
    import geopandas as gpd

    rows: list[dict[str, Any]] = []
    for block in survey.blocks:
        usable = next(
            (
                (footprint, label)
                for footprint, label in (
                    (block.colour_ortho, "colour-corrected orthomosaic"),
                    (block.dom, "DJI Terra DOM"),
                    (block.dsm, "point-cloud DSM footprint"),
                    (block.dem, "point-cloud DTM footprint"),
                )
                if footprint is not None
                and footprint.open_status == "pass"
                and footprint.epsg == target_epsg
            ),
            None,
        )
        if usable is None:
            continue
        footprint, source = usable
        gaps = []
        if block.point_cloud is None:
            gaps.append("missing point cloud")
        if source.endswith("footprint"):
            gaps.append("orthomosaic CRS is not usable for coverage")
        rows.append(
            {
                "block_id": block.block_id,
                "sensor": block.sensor,
                "ortho_src": source,
                "point_cloud": block.point_cloud is not None,
                "data_gap": "; ".join(gaps),
                "geometry": footprint.geometry,
            }
        )
    if not rows:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "block_id": [],
                "sensor": [],
                "ortho_src": [],
                "point_cloud": [],
                "data_gap": [],
                "geometry": [],
            },
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs=f"EPSG:{target_epsg}"
    )


@dataclass(frozen=True)
class MosaicResult:
    """A merged full-area raster and the honest description of how it was made."""

    raster: RasterMetadata
    source_count: int
    source_resolution_m: float
    output_resolution_m: float
    resampled: bool

    @property
    def provenance(self) -> dict[str, object]:
        return {
            "source_block_count": self.source_count,
            "source_resolution_m": round(self.source_resolution_m, 4),
            "output_resolution_m": round(self.output_resolution_m, 4),
            "resampled": self.resampled,
            "is_master_data": not self.resampled,
        }


def build_mosaic(
    sources: tuple[RasterMetadata, ...],
    destination: Path,
    *,
    target_epsg: int,
    resolution: float | None = None,
    resampling: str = "nearest",
    label: str = "raster",
    bounds: tuple[float, float, float, float] | None = None,
    reuse: Path | None = None,
    compress: str = "DEFLATE",
    quality: int | None = None,
) -> MosaicResult:
    """Merge per-block rasters into one full-area product.

    ``resolution`` coarser than the source makes this a preview, not master data: an orthomosaic at
    the delivered 1.7 cm would be 81 GB over this campaign, which is not a deliverable anyone opens.
    The per-block exports remain the master; the returned provenance says so, so a coarser product
    can never be presented as a finer survey.
    """

    import rasterio
    from rasterio.enums import Resampling

    usable = [item for item in sources if item.open_status == "pass"]
    if not usable:
        raise Phase05DataError(f"no block {label} could be opened; no mosaic can be built")
    mismatched = tuple(item.relative_path for item in usable if item.epsg != target_epsg)
    if mismatched:
        raise Phase05DataError(
            f"every block {label} must be EPSG:{target_epsg} to merge; "
            f"{len(mismatched)} differ, first: {mismatched[0]}"
        )
    native = min(item.x_resolution for item in usable)
    output_res = float(resolution) if resolution else native
    destination.parent.mkdir(parents=True, exist_ok=True)
    if reuse is not None and reuse.is_file():
        existing = inspect_raster(reuse, reuse.parent)
        if existing.open_status == "pass" and abs(existing.x_resolution - output_res) < 1e-6:
            # Merging orthos means decompressing every source pixel because the deliveries carry no
            # overviews. Rebuilding that from unchanged inputs costs tens of minutes and can only
            # produce the same bytes, so an identical prior product is adopted instead.
            import shutil

            if reuse.resolve() != destination.resolve():
                shutil.copy2(reuse, destination)
            return MosaicResult(
                raster=inspect_raster(destination, destination.parent),
                source_count=len(usable),
                source_resolution_m=native,
                output_resolution_m=existing.x_resolution,
                resampled=existing.x_resolution > native * 1.001,
            )
    from contextlib import ExitStack

    with tempfile.TemporaryDirectory(prefix="p05-mosaic-") as temp, ExitStack() as stack:
        plain = Path(temp) / "mosaic.tif"
        datasets = [stack.enter_context(rasterio.open(item.path)) for item in usable]
        try:
            output_options: dict[str, object] = {"compress": "DEFLATE", "BIGTIFF": "YES"}
            if compress == "JPEG":
                if any(
                    set(dataset.dtypes) != {"uint8"} or dataset.count not in (3, 4)
                    for dataset in datasets
                ):
                    raise Phase05DataError("JPEG viewing mosaics require RGB or RGBA byte imagery")
                if len({dataset.count for dataset in datasets}) != 1:
                    raise Phase05DataError("JPEG viewing mosaics require consistent band counts")
                output_options["photometric"] = "RGB"
                if datasets[0].count == 4:
                    output_options["alpha"] = "YES"
            raster_writers.merge_rasters(
                datasets,
                plain,
                res=(output_res, output_res) if resolution else None,
                # Passing the terrain grid's own extent makes surface and terrain products share a
                # pixel lattice, so a height model is a straight subtraction with no resampling.
                bounds=bounds,
                resampling=Resampling[resampling],
                # See raster_writers.write_cog: past 4 GB a classic TIFF fails mid-write.
                dst_kwds=output_options,
            )
        finally:
            for dataset in datasets:
                dataset.close()
        raster_writers.write_cog(
            plain, destination, compress=compress, quality=quality, overview_resampling="AVERAGE"
        )
    merged = inspect_raster(destination, destination.parent)
    if merged.open_status != "pass" or merged.epsg != target_epsg:
        raise Phase05DataError(
            f"built {label} mosaic is unusable: {merged.error or f'EPSG:{merged.epsg}'}"
        )
    return MosaicResult(
        raster=merged,
        source_count=len(usable),
        source_resolution_m=native,
        output_resolution_m=merged.x_resolution,
        resampled=merged.x_resolution > native * 1.001,
    )


def write_plain_copy(source: Path, destination: Path) -> Path:
    """Copy a raster without compression predictors, for tools that cannot read them.

    WhiteboxTools' GeoTIFF reader rejects PREDICTOR=3 — and reports success while writing nothing,
    so the failure surfaces as a missing output rather than an error. Delivered rasters keep the
    predictor because it compresses elevation well; consumers that cannot read it get this instead.
    """

    import rasterio

    destination.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(source) as reader:
        profile = dict(reader.profile, driver="GTiff", compress="DEFLATE")
        profile.pop("predictor", None)
        _apply_tiling(profile, reader.width, reader.height)
        with rasterio.open(destination, "w", **profile) as writer:
            raster_writers.copy_metadata(reader, writer)
            for _block, window in reader.block_windows(1):
                raster_writers.write_masked(
                    writer,
                    reader.read(masked=True, window=window),
                    window=window,
                    dataset_mask=raster_writers.uses_dataset_mask(reader),
                )
    return destination


def display_range(
    path: Path,
    *,
    lower: float = 2.0,
    upper: float = 98.0,
    bands: tuple[int, ...] = (1,),
) -> tuple[float, float]:
    """Percentile bounds for displaying a raster, read from its coarsest overview.

    A min/max stretch is at the mercy of a single interpolation spike, which is exactly what a
    mosaic of independently-processed blocks produces at its seams; the result is a layer whose
    whole real range sits in one or two shades. Percentiles clip the tails instead.

    The coarsest overview is enough for this — it is a decimated average of the same surface, and
    reading it costs a few megabytes rather than the whole raster.
    """

    import numpy as np
    import rasterio

    if not bands:
        raise ValueError("display range needs at least one raster band")
    with rasterio.open(path) as reader:
        if any(index < 1 or index > reader.count for index in bands):
            raise ValueError(f"display-range bands {bands} exceed raster band count {reader.count}")
        overviews = reader.overviews(bands[0])
        factor = overviews[-1] if overviews else 1
        data = raster_writers.read_physical(
            reader,
            list(bands),
            out_shape=(
                len(bands),
                max(1, reader.height // factor),
                max(1, reader.width // factor),
            ),
        )
    values = np.ma.compressed(data.astype("float64"))
    values = values[np.isfinite(values)]
    if values.size == 0:
        return 0.0, 1.0
    low = float(np.percentile(values, lower))
    high = float(np.percentile(values, upper))
    if high <= low:
        # A constant or near-constant band still has to produce a valid stretch.
        high = low + max(abs(low) * 1e-6, 1e-6)
    return low, high


def write_object_height(surface: Path, terrain: Path, destination: Path) -> Path:
    """Surface minus terrain: the height of vegetation, structures and standing objects.

    Both inputs must share a grid, which is why the surface mosaic is built on the terrain's own
    extent and resolution. Negative values are clamped away rather than reported: a surface below
    the bare earth is a artefact of independent interpolation, not an object of negative height.
    """

    import numpy as np
    import rasterio

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="p05-dz-") as temp:
        plain = Path(temp) / "height.tif"
        with rasterio.open(surface) as top, rasterio.open(terrain) as base:
            if (top.width, top.height, top.crs, top.transform) != (
                base.width,
                base.height,
                base.crs,
                base.transform,
            ):
                raise Phase05DataError(
                    "object height needs a shared grid: surface "
                    f"{top.width}x{top.height} vs terrain {base.width}x{base.height}"
                )
            profile = dict(
                base.profile,
                driver="GTiff",
                count=1,
                dtype="float32",
                nodata=-9999.0,
                compress="DEFLATE",
                predictor=3,
            )
            # GDAL requires tile dimensions to be multiples of 16 and at least as large as the
            # raster, so a fixed tile size fails on anything small. Tile only where it helps.
            _apply_tiling(profile, base.width, base.height)
            with rasterio.open(plain, "w", **profile) as target:
                target.set_band_unit(1, "m")
                target.set_band_description(1, "surface minus terrain height")
                target.update_tags(
                    source_surface_contract=raster_writers.source_contract(top),
                    source_terrain_contract=raster_writers.source_contract(base),
                )
                for _index, window in base.block_windows(1):
                    a = raster_writers.read_elevation(top, window=window)
                    b = raster_writers.read_elevation(base, window=window)
                    height = np.ma.filled(a - b, np.nan)
                    invalid = ~np.isfinite(height)
                    target.write(
                        np.where(invalid, -9999.0, np.clip(height, 0.0, None)).astype("float32"),
                        1,
                        window=window,
                    )
        raster_writers.write_cog(
            plain, destination, compress="DEFLATE", predictor="3", overview_resampling="AVERAGE"
        )
    return destination


def build_full_area_dem(
    blocks: tuple[DroneBlock, ...], destination: Path, *, target_epsg: int
) -> RasterMetadata:
    """Merge the delivered per-block bare-earth DEMs into the full-area mosaic.

    A campaign exported per block supplies no mosaic, yet every terrain product is derived from
    one. Merging the delivered DEMs is the truthful way to obtain it: the blocks already share a
    grid, so nothing is resampled and no elevation is invented in the gaps between them.
    """

    import rasterio

    usable = [
        block.dem for block in blocks if block.dem is not None and block.dem.open_status == "pass"
    ]
    if not usable:
        raise Phase05DataError("no block DEM could be opened; a full-area mosaic cannot be built")
    mismatched = tuple(item.relative_path for item in usable if item.epsg != target_epsg)
    if mismatched:
        raise Phase05DataError(
            f"every block DEM must be EPSG:{target_epsg} to merge; "
            f"{len(mismatched)} differ, first: {mismatched[0]}"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="p05-mosaic-") as temp:
        plain = Path(temp) / "mosaic.tif"
        datasets = [rasterio.open(item.path) for item in usable]
        try:
            predictor = raster_writers.predictor_for(datasets[0].dtypes[0])
            raster_writers.merge_rasters(
                datasets,
                plain,
                dst_kwds={"compress": "DEFLATE", **({"predictor": predictor} if predictor else {})},
            )
        finally:
            for dataset in datasets:
                dataset.close()
        raster_writers.write_cog(
            plain,
            destination,
            compress="DEFLATE",
            predictor=predictor,
            overview_resampling="AVERAGE",
        )
    merged = inspect_raster(destination, destination.parent)
    if merged.open_status != "pass" or merged.epsg != target_epsg:
        raise Phase05DataError(
            f"built full-area DEM is unusable: {merged.error or f'EPSG:{merged.epsg}'}"
        )
    return merged


#: Illumination directions for the multi-azimuth hillshade set. A single azimuth hides every
#: lineament running parallel to it, which is exactly the structure the survey is flown to find.
#:
#: These four are chosen to be four *independent* looks. Azimuths 180 degrees apart light the same
#: slope break from opposite sides and are one look between them, so the previous
#: 045/135/225/315 set spent four rasters to buy two axes: 045 with 225, and 135 with 315. Every
#: azimuth here folds to a distinct axis modulo 180, which doubles the corroborating evidence
#: available to lineament extraction at exactly the same cost.
#:
#: 315 is kept deliberately rather than replaced by 135. Illumination from the north-west is the
#: cartographic convention, and relief lit from the south-east reads inside-out to most people —
#: so the conventional view is retained and the redundancy is spent elsewhere.
TERRAIN_AZIMUTHS: tuple[float, ...] = (0.0, 45.0, 90.0, 315.0)
#: Local-relief windows in metres. Different structural features express at different scales.
LRM_RADII_M: tuple[float, ...] = (10.0, 25.0, 50.0)
#: Topographic position index window in metres.
TPI_RADIUS_M: float = 5.0


def terrain_stack_keys(
    *,
    azimuths: tuple[float, ...] = TERRAIN_AZIMUTHS,
    lrm_radii_m: tuple[float, ...] = LRM_RADII_M,
) -> tuple[str, ...]:
    """Product keys ``write_terrain_stack`` emits, in a stable order."""

    return (
        *(f"hillshade_{int(a):03d}" for a in azimuths),
        "slope",
        "aspect",
        "curvature_profile",
        "curvature_plan",
        "tpi",
        *(f"lrm_{int(r):02d}m" for r in lrm_radii_m),
        "tri",
        "roughness",
    )


def terrain_stack_halo_cells(
    keys,
    cell: float,
    *,
    lrm_radii_m: tuple[float, ...] = LRM_RADII_M,
    tpi_radius_m: float = TPI_RADIUS_M,
) -> int:
    """Cells of surrounding terrain the widest requested product reads, plus one."""

    radii = [max(1, int(round(r / cell))) for r in lrm_radii_m if f"lrm_{int(r):02d}m" in keys]
    tpi = max(1, int(round(tpi_radius_m / cell)))
    return max([*radii, tpi if "tpi" in keys else 1]) + 1


def _grid_offset(source: Any, target: Any) -> tuple[int, int]:
    """Column and row of ``target``'s origin in ``source``; both grids must share one lattice."""

    from pyproj import CRS

    if (
        CRS(source.crs) != CRS(target.crs)
        or not all(math.isclose(a, b) for a, b in zip(source.res, target.res, strict=True))
        or source.transform.b
        or source.transform.d
        or target.transform.b
        or target.transform.d
    ):
        raise Phase05DataError("terrain context must share the delivered grid's CRS and cells")
    column = (target.transform.c - source.transform.c) / source.res[0]
    row = (source.transform.f - target.transform.f) / source.res[1]
    if not all(math.isclose(value, round(value), abs_tol=1e-6) for value in (column, row)):
        raise Phase05DataError("terrain context cells are not aligned with the delivered grid")
    return int(round(column)), int(round(row))


#: Set in each worker process by ``_open_terrain_source``. A window is 0.25 s of work and the
#: source is a COG, so reopening it 2,856 times would spend real time re-reading headers.
_TERRAIN_SOURCE: Any = None


def _open_terrain_source(path: str) -> None:
    import atexit

    import rasterio

    global _TERRAIN_SOURCE
    _TERRAIN_SOURCE = rasterio.open(path)
    # Left to the interpreter's own teardown, closing this dataset raises inside a half-torn-down
    # worker and every process prints a bodiless "Error in sys.excepthook" into the run log.
    atexit.register(_TERRAIN_SOURCE.close)


def _terrain_window_arrays(
    source: Any,
    bounds: tuple[int, int, int, int],
    halo: int,
    xres: float,
    yres: float,
    azimuths: tuple[float, ...],
    lrm_px: tuple[tuple[int, int], ...],
    tpi_px: int,
    keys: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Every terrain product for one window, masked and cast as it will be stored.

    Values retain their stored dtype across the process boundary. Separate masks preserve
    support, including observed zero illumination, without returning float64 intermediates.
    """

    from rasterio.windows import Window

    col_off, row_off, width, height = bounds
    padded = Window(
        col_off - halo,  # ty: ignore[too-many-positional-arguments]
        row_off - halo,
        width + 2 * halo,
        height + 2 * halo,
    )
    values = raster_writers.read_physical(
        source, window=padded, boundless=True
    ) * raster_writers.elevation_unit_factor(source)
    inner = (slice(halo, -halo), slice(halo, -halo))

    computed: dict[str, Any] = {}
    wanted = (
        set(keys)
        if keys is not None
        else set(
            terrain_stack_keys(azimuths=azimuths, lrm_radii_m=tuple(radius for radius, _ in lrm_px))
        )
    )
    for azimuth in azimuths:
        key = f"hillshade_{int(azimuth):03d}"
        if key in wanted:
            computed[key] = dem.hillshade(values, xres, yres, azimuth=azimuth)[inner]
    if "slope" in wanted:
        computed["slope"] = dem.slope_degrees(values, xres, yres)[inner]
    if "aspect" in wanted:
        computed["aspect"] = dem.aspect_degrees(values, xres, yres)[inner]
    if wanted & {"curvature_profile", "curvature_plan"}:
        profile_curvature, plan_curvature = dem.curvature(values, xres, yres)
        if "curvature_profile" in wanted:
            computed["curvature_profile"] = profile_curvature[inner]
        if "curvature_plan" in wanted:
            computed["curvature_plan"] = plan_curvature[inner]
    if "tpi" in wanted:
        computed["tpi"] = dem.local_relief(values, tpi_px)[inner]
    for radius, pixels in lrm_px:
        key = f"lrm_{int(radius):02d}m"
        if key in wanted:
            computed[key] = dem.local_relief(values, pixels)[inner]
    if "tri" in wanted:
        computed["tri"] = dem.terrain_ruggedness_index(values)[inner]
    if "roughness" in wanted:
        computed["roughness"] = dem.roughness(values)[inner]

    return computed


def _terrain_window_job(job: tuple[Any, ...]) -> tuple[tuple[int, int, int, int], dict[str, Any]]:
    """One window computed against this worker's own open source handle."""

    return job[0], _terrain_window_arrays(_TERRAIN_SOURCE, *job)


def write_terrain_stack(
    source_dem: Path,
    destinations: dict[str, Path],
    *,
    azimuths: tuple[float, ...] = TERRAIN_AZIMUTHS,
    lrm_radii_m: tuple[float, ...] = LRM_RADII_M,
    tpi_radius_m: float = TPI_RADIUS_M,
    workers: int | None = None,
    grid: Path | None = None,
) -> tuple[Path, ...]:
    """Derive the structural terrain stack from one DEM in a single bounded-memory pass.

    With ``grid``, the products are written on that elevation raster's cells and keep only its
    valid cells, while every neighbourhood is read from ``source_dem``, a wider surface on the same
    cell lattice. Cells near the edge of a delivered area then see the real terrain beyond it
    instead of losing every product whose window crosses the edge.

    Every product is computed per block from a halo-padded read, so peak memory follows the block
    size rather than the mosaic: the Buduunkhad DEM is 208 Mpx, which no whole-array derivation
    would survive. The halo is sized to the widest analysis window so a cell near a block edge sees
    the same neighbourhood it would in a whole-array computation.

    The windows are independent, so they are computed across processes and written by this one.
    Three things had to change together for that to be a gain rather than a rearrangement, and on
    the 732 Mpx Nergui Undur mosaic the pass fell from 19.3 minutes to a few:

    * **Submission is bounded.** ``Executor.map`` queues every task and holds each result until it
      is consumed; at 11 MB a window and a writer slower than sixteen workers, that is the whole
      raster in memory.
    * **The intermediates are ZSTD, not DEFLATE.** Compressing fourteen products per window was
      itself most of a single-threaded window's cost, so parallel compute alone would only have
      moved the bottleneck onto the writer. These files are deleted at the end of this function;
      the delivered COGs are DEFLATE as before.
    * **The COG conversions run in parallel too.** They are fourteen independent files and took
      16.5 minutes one after another.
    """

    from contextlib import nullcontext

    import numpy as np
    import rasterio
    from rasterio.windows import Window

    source_dem = Path(source_dem)
    with (
        rasterio.open(source_dem) as source,
        rasterio.open(grid) if grid is not None else nullcontext() as delivered,
        tempfile.TemporaryDirectory(prefix="p05-terrain-stack-") as temp,
    ):
        from mining_pipeline.core.terrain.global_dem import validate_terrain_source

        # Verify the parent once, rather than rehashing its entire payload for each window.
        validate_terrain_source(source)
        target = source if delivered is None else delivered
        column0, row0 = (0, 0) if delivered is None else _grid_offset(source, delivered)
        xres, yres = abs(float(source.res[0])), abs(float(source.res[1]))
        cell = (xres + yres) / 2.0
        lrm_px = {r: max(1, int(round(r / cell))) for r in lrm_radii_m}
        tpi_px = max(1, int(round(tpi_radius_m / cell)))
        allowed = terrain_stack_keys(azimuths=azimuths, lrm_radii_m=lrm_radii_m)
        unknown = sorted(set(destinations) - set(allowed))
        if unknown:
            raise Phase05DataError(f"unknown terrain derivatives: {unknown}")
        keys = tuple(key for key in allowed if key in destinations)
        if not keys:
            return ()
        halo = terrain_stack_halo_cells(
            keys, cell, lrm_radii_m=lrm_radii_m, tpi_radius_m=tpi_radius_m
        )

        profile = target.profile.copy()
        profile.update(driver="GTiff", count=1)
        _apply_tiling(profile, target.width, target.height)
        # ZSTD at its fastest level, because these are scratch: they are read once by the COG
        # conversion below and deleted with the temporary directory. DEFLATE here cost more time
        # than the derivation it was storing.
        scratch = {"compress": "ZSTD", "zstd_level": 1}
        float_profile = dict(profile, dtype="float32", nodata=-9999.0, predictor=3, **scratch)
        shade_profile = dict(profile, dtype="uint8", nodata=0, **scratch)

        windows = [window for _index, window in target.block_windows(1)]
        lrm_items = tuple(lrm_px.items())
        shared = (halo, xres, yres, tuple(azimuths), lrm_items, tpi_px, keys)
        # Each job reads the window's place in the source; the writer maps it back to the grid.
        jobs = [
            ((w.col_off + column0, w.row_off + row0, w.width, w.height), *shared) for w in windows
        ]
        pool_size = min(vrt_mosaic.worker_count(workers), max(1, len(jobs)))
        from mining_pipeline.core.resource_budget import memory_limited_workers

        largest = max((int(w.width) + 2 * halo) * (int(w.height) + 2 * halo) for w in windows)
        pool_size = memory_limited_workers(pool_size, largest * 96 + 256 * 1024**2)

        plain = {key: Path(temp) / f"{key}.tif" for key in keys}
        handles = {
            key: rasterio.open(
                path,
                "w",
                **(shade_profile if key.startswith("hillshade_") else float_profile),
            )
            for key, path in plain.items()
        }
        valid_counts = dict.fromkeys(keys, 0)
        support_radii = {f"lrm_{int(radius):02d}m": pixels for radius, pixels in lrm_px.items()}
        support_radii["tpi"] = tpi_px
        try:
            for key, handle in handles.items():
                handle.update_tags(
                    source_raster_contract=raster_writers.source_contract(target),
                    terrain_support="complete_neighborhood"
                    if delivered is None
                    else "complete_neighborhood_including_terrain_beyond_the_delivered_cells",
                    support_radius_pixels=support_radii.get(key, 1),
                )
                unit = (
                    "degree"
                    if key in ("slope", "aspect")
                    else "1/m"
                    if key.startswith("curvature_")
                    else "m"
                    if key in ("tpi", "tri", "roughness") or key.startswith("lrm_")
                    else None
                )
                if unit:
                    handle.set_band_unit(1, unit)
            for bounds, arrays in _terrain_windows(source, source_dem, jobs, pool_size):
                column, row, width, height = bounds
                window = Window(column - column0, row - row0, width, height)  # ty: ignore[too-many-positional-arguments]
                outside = None if delivered is None else delivered.read_masks(1, window=window) == 0
                for key, array in arrays.items():
                    if outside is not None:
                        array = np.ma.array(array, mask=np.ma.getmaskarray(array) | outside)
                    raster_writers.write_masked(handles[key], array, window=window)
                    valid_counts[key] += int(array.count())
            for key, handle in handles.items():
                handle.update_tags(valid_output_cells=valid_counts[key])
        finally:
            for handle in handles.values():
                handle.close()

        written = _write_terrain_cogs(keys, plain, destinations, pool_size)
    return written


def _terrain_windows(
    source: Any, source_dem: Path, jobs: list[tuple[Any, ...]], pool_size: int
) -> Iterator[tuple[tuple[int, int, int, int], dict[str, Any]]]:
    """Each window's products, computed in ``pool_size`` processes and yielded for writing.

    At most ``2 * pool_size`` windows are in flight. Without that ceiling the pool outruns the
    writer - compressing fourteen products is slower than deriving them across sixteen cores -
    and every finished result waits in memory until the writer reaches it.
    """

    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

    if pool_size <= 1:
        for job in jobs:
            yield job[0], _terrain_window_arrays(source, *job)
        return

    pending: set[Any] = set()
    queue = iter(jobs)
    # Forking after GDAL has opened datasets can inherit locked native mutexes.
    with ProcessPoolExecutor(
        max_workers=pool_size,
        mp_context=get_context("spawn"),
        initializer=_open_terrain_source,
        initargs=(str(source_dem),),
    ) as pool:
        while True:
            while len(pending) < pool_size * 2:
                job = next(queue, None)
                if job is None:
                    break
                pending.add(pool.submit(_terrain_window_job, job))
            if not pending:
                return
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()


def _write_terrain_cogs(
    keys: tuple[str, ...], plain: dict[str, Path], destinations: dict[str, Path], pool_size: int
) -> tuple[Path, ...]:
    """Convert each scratch raster to its delivered COG, all of them at once."""

    from concurrent.futures import ThreadPoolExecutor

    for key in keys:
        destinations[key].parent.mkdir(parents=True, exist_ok=True)
    # Two GDAL threads per file rather than ALL_CPUS: fourteen conversions are already running,
    # and letting each of them claim every core turns the gain into contention.
    calls = [
        (
            plain[key],
            destinations[key],
            None if key.startswith("hillshade_") else "3",
            "2",
        )
        for key in keys
    ]
    if pool_size <= 1 or len(calls) == 1:
        for call in calls:
            _write_terrain_cog(call)
    else:
        # Each call opens distinct files; GDAL releases the GIL. Threads avoid another
        # process pool and its shutdown queue while keeping dataset handles separate.
        with ThreadPoolExecutor(max_workers=min(pool_size, len(calls))) as pool:
            for _ in pool.map(_write_terrain_cog, calls):
                pass
    return tuple(destinations[key] for key in keys)


def _write_terrain_cog(call: tuple[Path, Path, str | None, str]) -> Path:
    source, destination, predictor, num_threads = call
    return raster_writers.write_cog(
        source,
        destination,
        compress="DEFLATE",
        predictor=predictor,
        overview_resampling="AVERAGE",
        num_threads=num_threads,
    )


def _numbered_child(root: Path, number: int) -> Path | None:
    prefix = f"{number}."
    matches = sorted(
        path for path in root.iterdir() if path.is_dir() and path.name.casefold().startswith(prefix)
    )
    if len(matches) > 1:
        raise Phase05DataError(f"multiple Phase 05 directories start with {prefix!r}")
    return matches[0] if matches else None


def _prefix_child(root: Path, prefix: str) -> Path | None:
    matches = sorted(
        path
        for path in root.iterdir()
        if path.is_dir() and path.name.casefold().startswith(prefix.casefold())
    )
    if len(matches) > 1:
        raise Phase05DataError(f"multiple Phase 05 directories start with {prefix!r}")
    return matches[0] if matches else None


def _colour_ortho_index(root: Path | None) -> dict[int, Path]:
    if root is None:
        return {}
    result: dict[int, Path] = {}
    for path in sorted(root.rglob("*.tif")):
        match = _BLOCK_IN_FILE.search(path.name)
        if match is None:
            continue
        number = int(match.group(1))
        if number in result:
            raise Phase05DataError(f"multiple colour-corrected orthos claim B{number}")
        result[number] = path
    return result


def _one_optional(
    files: tuple[Path, ...],
    predicate,
    label: str,
    block_number: int,
) -> Path | None:
    matches = tuple(path for path in files if predicate(path))
    if len(matches) > 1:
        raise Phase05DataError(f"block B{block_number} has multiple {label} files")
    return matches[0] if matches else None


def _sensor_from_report(report: Path | None) -> Literal["L2", "L3", "unknown"]:
    if report is None:
        return "unknown"
    name = report.name.casefold()
    if "l3" in name:
        return "L3"
    if "l2" in name:
        return "L2"
    return "unknown"


#: Half-FOV in whole degrees, as it appears in ``scan_angle_rank``. The Zenmuse L3 sweeps 80
#: degrees and the L2 about 72, so the extreme scan angle a cloud contains names the payload that
#: recorded it.
_SENSOR_BY_HALF_FOV: dict[int, Literal["L2", "L3"]] = {40: "L3", 36: "L2"}


def _sensor_from_scan_angle(cloud: Path | None) -> Literal["L2", "L3", "unknown"]:
    """Identify the payload from the beam geometry the cloud itself records.

    Buduunkhad ships no quality reports across 79 blocks, so the report-name route returns
    "unknown" for the whole campaign - and the campaign is not one payload: the flight log shows
    191 L2 flights against 28 L3. Treating a mixed campaign as homogeneous matters most for
    intensity, which is not comparable between two different sensors.

    The scan angle is decisive where a filename is absent. It also settles a case the flight log
    could not: B9 was flown by both payloads, and the delivered cloud reaches 36 degrees, so it is
    the L2 pass. Evidence from the file beats a tally of what flew overhead.
    """

    if cloud is None:
        return "unknown"
    try:
        import laspy
        import numpy as np

        with laspy.open(cloud) as reader:
            chunk = next(reader.chunk_iterator(1_000_000))
            extreme = int(np.abs(np.asarray(chunk.scan_angle_rank).astype("int32")).max())
    except Exception:  # noqa: BLE001 - an unreadable cloud is reported by the survey register
        return "unknown"
    return _SENSOR_BY_HALF_FOV.get(extreme, "unknown")


def _files_below(root: Path | None) -> tuple[Path, ...]:
    if root is None:
        return ()
    return tuple(
        path
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name.casefold() not in _IGNORED_NAMES
    )


#: Thresholds for drafting candidate bedrock exposure from the terrain stack. Absolute rather
#: than percentile-based, deliberately: a percentile always flags some fixed share of the survey
#: whether or not any rock is exposed, which manufactures a result. With absolute limits, terrain
#: carrying no steep, rough, uncovered ground yields nothing — which is the honest answer.
OUTCROP_MIN_SLOPE_DEG: float = 30.0
OUTCROP_MIN_ROUGHNESS_M: float = 0.15
OUTCROP_MAX_OBJECT_HEIGHT_M: float = 0.5
#: Smallest patch worth recording, in square metres. Below roughly this a "candidate outcrop" is
#: a boulder or a processing artefact, not an exposure a geologist would walk to.
OUTCROP_MIN_AREA_M2: float = 50.0


def _windowed_patch(values, polygon, transform, features):
    """``values`` inside ``polygon``, read from the polygon's bounding box.

    Returns a masked array covering only the polygon's own window, or ``None`` when the polygon
    falls outside the grid. Keeping the read local is what makes a per-candidate statistic cost
    the candidate rather than the campaign.
    """

    import numpy as np
    from affine import Affine
    from rasterio import windows

    height, width = values.shape
    bounds = windows.from_bounds(*polygon.bounds, transform=transform)
    row_off = max(0, int(np.floor(bounds.row_off)))
    col_off = max(0, int(np.floor(bounds.col_off)))
    row_end = min(height, int(np.ceil(bounds.row_off + bounds.height)) + 1)
    col_end = min(width, int(np.ceil(bounds.col_off + bounds.width)) + 1)
    if row_end <= row_off or col_end <= col_off:
        return None

    local = values[row_off:row_end, col_off:col_end]
    # What ``rasterio.windows.transform`` does, without building a Window: shifting the origin by
    # the window's offset is the whole of it.
    local_transform = transform * Affine.translation(col_off, row_off)
    inside = features.geometry_mask(
        [polygon], out_shape=local.shape, transform=local_transform, invert=True
    )
    return np.ma.masked_array(local, mask=~inside | np.ma.getmaskarray(local))


def draft_outcrop_candidates(
    slope: Path,
    roughness: Path,
    object_height: Path,
    *,
    target_epsg: int,
    min_slope_deg: float = OUTCROP_MIN_SLOPE_DEG,
    min_roughness_m: float = OUTCROP_MIN_ROUGHNESS_M,
    max_object_height_m: float = OUTCROP_MAX_OBJECT_HEIGHT_M,
    min_area_m2: float = OUTCROP_MIN_AREA_M2,
):
    """Candidate bedrock exposure, drafted from terrain form rather than from colour.

    Exposed rock on this kind of terrain is steep, rough at the sub-metre scale, and carries
    nothing above the ground surface. Each of the three signals alone is common — a steep grass
    slope, a rough ploughed flat, bare soil — but their intersection is a reasonable first pass
    at where bedrock reaches the surface, and all three come from products the survey already
    produces.

    It is a *candidate* layer and cannot be otherwise: this reads shape, not composition, so a
    quarry face, a road cut, a scree apron and a rubble pile all satisfy it. Confirming an
    exposure and identifying its lithology is field geology.
    """

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio import features
    from shapely.geometry import shape

    with rasterio.open(slope) as slope_reader:
        slope_values = raster_writers.read_physical(slope_reader)
        transform = slope_reader.transform
    with rasterio.open(roughness) as roughness_reader:
        roughness_values = raster_writers.read_physical(roughness_reader)
    with rasterio.open(object_height) as height_reader:
        height_values = raster_writers.read_physical(height_reader)

    shapes = {slope_values.shape, roughness_values.shape, height_values.shape}
    if len(shapes) != 1:
        raise Phase05DataError(f"outcrop inputs are on different grids: {sorted(shapes)}")

    candidate = (
        (slope_values >= min_slope_deg)
        & (roughness_values >= min_roughness_m)
        & (height_values <= max_object_height_m)
    )
    mask = np.ma.filled(candidate, False).astype("uint8")
    if not mask.any():
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                name: []
                for name in (
                    "feature_id",
                    "area_m2",
                    "mean_slope_deg",
                    "interpretation",
                    "criteria",
                    "validation_status",
                    "limitation",
                    "geometry",
                )
            },
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        )

    criteria = (
        f"slope >= {min_slope_deg:g} deg AND roughness >= {min_roughness_m:g} m "
        f"AND object height <= {max_object_height_m:g} m"
    )
    records: list[dict[str, object]] = []
    geometries = []
    for geometry, value in features.shapes(mask, mask=mask.astype(bool), transform=transform):
        if not value:
            continue
        polygon = shape(geometry)
        if polygon.area < min_area_m2:
            continue
        # Rasterise the candidate against its own bounding box, not the whole grid. Masking the
        # full array once per candidate is invisible on a 12.5 m regional raster and quadratic on
        # a 0.5 m drone one - at 223 megapixels and a few thousand candidates it becomes the
        # dominant cost of the phase. The mean slope of a patch only needs the patch.
        patch = _windowed_patch(slope_values, polygon, transform, features)
        if patch is None:
            continue
        records.append(
            {
                "area_m2": round(polygon.area, 1),
                "mean_slope_deg": round(float(patch.mean()), 1) if patch.count() else 0.0,
                "interpretation": "candidate",
                "criteria": criteria,
                "validation_status": "Machine draft — requires geologist review",
                "limitation": (
                    "Derived from terrain form only; a quarry face, road cut, scree apron or "
                    "rubble pile satisfies the same criteria. Lithology requires field work."
                ),
                "geometry": polygon,
            }
        )
        geometries.append(polygon)
    records.sort(key=lambda item: -float(str(item["area_m2"])))
    for order, record in enumerate(records, start=1):
        record["feature_id"] = f"OUT-{order:04d}"
    return gpd.GeoDataFrame(records, geometry="geometry", crs=f"EPSG:{target_epsg}")  # ty: ignore[no-matching-overload]
