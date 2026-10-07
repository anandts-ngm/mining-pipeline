"""Typed project configuration and input-register loading."""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from mining_pipeline.strict_json import dump_json, load_json

CURRENT_CONFIG_SCHEMA_VERSION = "2.0.0"
LOCAL_CONFIG_ENV = "MINING_PIPELINE_LOCAL_CONFIG"

PROJECT_ROOT_ENV = "MINING_PIPELINE_PROJECT_ROOT"
PIPELINE_WORK_ROOT_ENV = "MINING_PIPELINE_WORK_ROOT"
PIPELINE_OUTPUTS_ROOT_ENV = "MINING_PIPELINE_OUTPUTS_ROOT"
PIPELINE_DRIVE_ROOT_ENV = "MINING_PIPELINE_DRIVE_ROOT"
RAW_ROOT_ENV = "MINING_PIPELINE_RAW_ROOT"
OUTPUT_ROOT_ENV = "MINING_PIPELINE_OUTPUT_ROOT"
WORK_ROOT_ENV = "MINING_PIPELINE_EXACT_WORK_ROOT"
RESULTS_ROOT_ENV = "MINING_PIPELINE_RESULTS_ROOT"
RESULTS_MIRROR_ROOT_ENV = "MINING_PIPELINE_RESULTS_MIRROR_ROOT"
RESULTS_UPLOAD_ROOT_ENV = "MINING_PIPELINE_RESULTS_UPLOAD_ROOT"
PHASE05_SOURCE_ROOT_ENV = "MINING_PIPELINE_PHASE05_SOURCE_ROOT"
PHASE06_SOURCE_ROOT_ENV = "MINING_PIPELINE_PHASE06_SOURCE_ROOT"
PHASE10_MAGNETIC_SOURCE_ROOT_ENV = "MINING_PIPELINE_PHASE10_MAGNETIC_SOURCE_ROOT"
PHASE11_MAGNETIC_SOURCE_ROOT_ENV = "MINING_PIPELINE_PHASE11_MAGNETIC_SOURCE_ROOT"

#: A slug becomes a directory name, so it is restricted to what is safe on every filesystem the
#: pipeline writes to. Underscores are permitted because the licence areas use them: Nergui Undur
#: divides into nine zones - urtiin_gol, kheseg_uul, sant_2, khargant_2 - and a hyphen-only rule
#: would force each of them to be spelled one way on disk and another way everywhere else.
_PROJECT_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?$")


def _portable_component(value: str) -> str:
    reserved = re.fullmatch(
        r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]",
        value.split(".")[0].rstrip(" ").upper(),
    )
    if (
        not value
        or value.rstrip(" .") != value
        or reserved
        or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in value)
    ):
        raise ValueError("must be one safe portable path component")
    return value


# --------------------------------------------------------------------------- #
# Register model
# --------------------------------------------------------------------------- #


class InputRecord(BaseModel):
    """One of the 79 raw input files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    no: int = Field(..., ge=1)
    evidence_group: str
    filename: str
    #: Exact POSIX-style path below ``raw_root`` when the received archive legitimately reuses a
    #: basename. Blank preserves the legacy recursive-basename lookup.
    relative_path: str = ""
    file_type: str
    primary_phase: str
    methodology_action: str = ""
    is_sidecar: bool = False
    parent_file: str = ""
    #: What Phase 02 should do with this raster, when it is one.
    #:
    #: ``file_type`` says "raster" for an elevation model, a hillshade, a multispectral composite
    #: and a basemap alike, so Phase 02 told them apart by input number - sets describing
    #: Buduunkhad's register. A second area whose numbers happened to land in those sets inherited
    #: another licence's routing and per-band tuning by coincidence. Stating the role here is the
    #: register saying what a file is for; blank leaves the legacy numbering in charge.
    processing_role: str = ""
    processing_profile_id: str = ""

    @field_validator("evidence_group", "filename")
    @classmethod
    def _archive_component(cls, value: str) -> str:
        return _portable_component(value)

    @field_validator("parent_file")
    @classmethod
    def _parent_component(cls, value: str) -> str:
        return _portable_component(value) if value else value

    @field_validator("primary_phase", mode="before")
    @classmethod
    def _normalise_phase(cls, v: object) -> str:
        # Accept "1" / "01" / 1 and normalise to a two-character phase id.
        s = str(v).strip()
        return s.zfill(2) if s.isdigit() else s

    @field_validator("relative_path", mode="before")
    @classmethod
    def _portable_relative_path(cls, value: object) -> str:
        text = str(value or "").strip().replace("\\", "/")
        if not text:
            return ""
        path = PurePosixPath(text)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise ValueError("relative_path must be a portable path below raw_root")
        return path.as_posix()

    @model_validator(mode="after")
    def _relative_path_names_this_file(self) -> InputRecord:
        if self.relative_path and PurePosixPath(self.relative_path).name != self.filename:
            raise ValueError("relative_path basename must equal filename")
        return self


# --------------------------------------------------------------------------- #
# Project config models
# --------------------------------------------------------------------------- #


class ProjectMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    project_code: str
    license_code: str
    data_prefix_code: str
    slug: str | None = None

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not _PROJECT_SLUG.fullmatch(normalized):
            raise ValueError(
                "project slug must use 1-64 lowercase ASCII letters, digits, or internal hyphens"
            )
        return normalized

    @property
    def filename_token(self) -> str:
        """The project name as it appears inside a deliverable filename.

        The naming convention has no spaces (``XV023222_Buduunkhad_...``). A single-word area hid
        that assumption; a two-word one such as "Nergui Undur" would otherwise put a space in every
        delivered filename and layer prefix.
        """

        return re.sub(r"\s+", "_", self.name.strip())

    @property
    def storage_slug(self) -> str:
        if self.slug is not None:
            return self.slug
        derived = re.sub(r"[^a-z0-9]+", "-", self.name.strip().lower()).strip("-")
        if not _PROJECT_SLUG.fullmatch(derived):
            raise ValueError("project name cannot form a safe storage slug; configure project.slug")
        return derived


class SurveyArea(BaseModel):
    """A named area flown or worked inside a licence, such as Sant inside Nergui Undur.

    A sub-area is not a licence of its own: it inherits the licence identity, CRS and cadastre of
    its parent, and exists to keep one campaign's products separable from the licence's other
    work. Its only job here is to name itself and supply the directory it occupies.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    slug: str

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str) -> str:
        if not _PROJECT_SLUG.fullmatch(value):
            raise ValueError(
                "survey area slug must use 1-64 lowercase ASCII letters, digits, or internal "
                "hyphens"
            )
        return value


class CRSConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_epsg: int
    target_name: str
    source_geographic_epsg: int = 4326

    @field_validator("source_geographic_epsg")
    @classmethod
    def _geographic_source_crs(cls, value: int) -> int:
        from pyproj import CRS
        from pyproj.exceptions import CRSError

        try:
            source = CRS.from_epsg(value)
        except CRSError as exc:
            raise ValueError("source_geographic_epsg must identify a geographic CRS") from exc
        if not source.is_geographic:
            raise ValueError("source_geographic_epsg must identify a geographic CRS")
        return value

    @property
    def target_authority(self) -> str:
        return f"EPSG:{self.target_epsg}"


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_root: Path
    output_root: Path
    runs_root: Path
    #: Absolute per-project source locations. The shared MINING_PIPELINE_* environment roots are
    #: machine-wide, so once the engine runs more than one exploration area they would point every
    #: project at whichever area was configured last. A project that states its own absolute source
    #: here owns it; a project that says nothing keeps the environment behaviour unchanged.
    raw_archive: Path | None = None
    phase02_geological_deliverables: Path | None = None
    #: Acquired historical/recon GPX or GIS field material used by Phase 03 for source-material
    #: observations, executed routes, and explicitly labelled mineral occurrences.
    phase03_field_source: Path | None = None
    phase05_source: Path | None = None
    phase05_processed_ortho_root: Path | None = None
    phase05_ortho_preview_sources: dict[str, Path] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_ortho_sources(self) -> Self:
        if self.phase05_ortho_preview_sources and self.phase05_processed_ortho_root is not None:
            raise ValueError("select ortho_preview_sources or processed_ortho_root, not both")
        for name in self.phase05_ortho_preview_sources:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
                raise ValueError("ortho preview names must be safe alphanumeric layer identifiers")
        if len({str(p).casefold() for p in self.phase05_ortho_preview_sources.values()}) != len(
            self.phase05_ortho_preview_sources
        ):
            raise ValueError("ortho preview sources must be distinct")
        return self

    #: Deprecated single root for Phase 06. One root cannot serve both halves of the recon
    #: campaign: pointed at the capture folder it hides the pXRF workbooks, and pointed at their
    #: shared parent it sweeps in deleted archives and QField templates as though they were
    #: deliveries. Kept so existing configs load; prefer the two keys below.
    phase06_source: Path | None = None
    #: The QField sync archives, and nothing else.
    phase06_capture_source: Path | None = None
    #: Where pXRF workbooks live. Directories are searched; individual files are taken as given.
    #: A list because the instrument's raw exports and the processed QA/QC workbook are filed
    #: apart, and the QA/QC classification only exists in the latter.
    phase06_pxrf_sources: tuple[Path, ...] = ()
    phase06_pxrf_campaign: Path | None = None
    phase06_pxrf_input_root: Path | None = None
    #: The sampling journal workbook (one file: the project's "all sampling" register).
    phase07_journal_source: Path | None = None
    #: The geochemistry tree - lab submissions and SGS certificates live under it.
    phase07_geochem_source: Path | None = None
    #: Where sample photographs live; filenames are sample identifiers.
    phase07_photo_source: Path | None = None
    #: Additional roots holding rock-chip SGS certificates that were archived outside the
    #: geochemistry tree (the 2026 campaign filed three of its four rock batches with the
    #: drone raw data).
    phase07_lab_sources: tuple[Path, ...] = ()
    #: The sampling journal workbook Phase 08 reads its soil/stream/pan sheets from.
    phase08_journal_source: Path | None = None
    #: The geochemistry tree carrying the laboratory certificates.
    phase08_geochem_source: Path | None = None
    #: The processed pXRF workbook paired against the laboratory.
    phase08_pxrf_source: Path | None = None
    #: The sampling journal workbook Phase 09 reads the systematic-grid soil series from.
    phase09_journal_source: Path | None = None
    #: Where the systematic-grid SGS certificates and the team QA/QC workbook were archived.
    phase09_lab_source: Path | None = None
    #: The geochemistry tree carrying the soil submission, dispatch and comparison workbooks.
    phase09_geochem_source: Path | None = None
    #: Native MagArrow files and/or delivered processed magnetic/IP support available to final
    #: integration. Processed-only exports remain non-scoring until production acceptance passes.
    phase10_magnetic_source: Path | None = None
    #: Acquired MagArrow inputs and/or delivered processed geophysics consumed by Phase 11;
    #: one folder, or a list when the campaign is delivered in several.
    phase11_magnetic_source: Path | list[Path] | None = None
    phase11_ip_source: Path | list[Path] | None = None
    #: The campaign folder `magnetics process` wrote (its ``deliverables``), read by the
    #: `interpret` commands. Absent, they need ``--deliverables`` on the command line.
    phase11_magnetic_deliverables: Path | None = None
    #: Where the `interpret` commands write. Defaults to ``<project root>/interpretation``.
    interpretation_root: Path | None = None
    #: A delivered geochemistry GeoPackage of digitised halos and anomaly points over the
    #: historical drilling, carried into the 3-D drilling package as-is.
    historical_geochemistry_source: Path | None = None
    #: A soil geochemistry GeoPackage for the evidence stack's surface layer.
    soil_geochemistry_source: Path | None = None
    phase99_drone_results_source: Path | None = None


class EvidenceStackConfig(BaseModel):
    """How the evidence stack reads the soil layer named by ``paths.soil_geochemistry_source``."""

    model_config = ConfigDict(extra="forbid")

    #: The assay column stacked as the surface layer, e.g. ``SGS_Cu_value``.
    soil_element_column: str = "SGS_Cu_value"
    #: The layer's name in the stack; defaults to ``soil <column>``.
    soil_label: str | None = None
    soil_easting_column: str = "Easting"
    soil_northing_column: str = "Northing"
    #: The threshold is this percentile of the assayed samples - a property of the survey.
    soil_percentile: float = Field(default=95.0, gt=0, lt=100)
    #: The absolute susceptibility the shipped body shells use; absolute so it travels
    #: between blocks where a percentile of each block's own cells would not.
    susceptibility_si: float = Field(default=0.010, gt=0)


class TargetReportsConfig(BaseModel):
    """Which ground belongs to which area, for the drill-target reports.

    A body belongs to the area whose ground its inversion block sits on. That is a fact about
    the licence established from its own coverage polygons and sample footprints, so it is
    declared here and never inferred by drawing boxes - overlapping boxes once claimed the same
    body for two areas and 26 bodies reported as 35.
    """

    model_config = ConfigDict(extra="forbid")

    #: ``[slug, display name]`` pairs in report order.
    areas: list[tuple[str, str]]
    #: Short inversion block id (``B01``) -> area slug that owns its bodies.
    block_area: dict[str, str]
    #: IP line id (``ZN-L6``) -> area slug.
    line_area: dict[str, str] = Field(default_factory=dict)
    #: Coverage block id in the campaign data (``MAG-B01``, ``GROUND-B02``) -> area slug, so a
    #: pick is placed by where it sits rather than by the label it carries.
    coverage_area: dict[str, str] = Field(default_factory=dict)
    #: Area slug -> that area's own campaign folder, relative to the project root when not
    #: absolute. Every pick in such a campaign belongs to that area whatever its block says.
    own_campaigns: dict[str, Path] = Field(default_factory=dict)
    pick_tolerance_m: float = Field(default=300.0, gt=0)

    @field_validator("areas")
    @classmethod
    def _unique_slugs(cls, value: list[tuple[str, str]]) -> list[tuple[str, str]]:
        slugs = [slug for slug, _name in value]
        if len(set(slugs)) != len(slugs):
            raise ValueError("target_reports.areas repeats a slug")
        return value

    @model_validator(mode="after")
    def _areas_known(self) -> TargetReportsConfig:
        known = {slug for slug, _name in self.areas}
        # The first three map ground -> area and carry the slug as the value; own_campaigns
        # maps area -> folder and carries it as the key.
        named = {
            "block_area": set(self.block_area.values()),
            "line_area": set(self.line_area.values()),
            "coverage_area": set(self.coverage_area.values()),
            "own_campaigns": set(self.own_campaigns),
        }
        for field_name, slugs in named.items():
            unknown = slugs - known
            if unknown:
                raise ValueError(
                    f"target_reports.{field_name} names areas not in target_reports.areas: "
                    f"{sorted(unknown)}"
                )
        return self


class LicenceViewArea(BaseModel):
    """What one area contributes to the licence delivery beyond its sealed phase outputs.

    Paths are relative to that area's own ``raw_root`` unless absolute, so the section says
    where a delivered package sits inside the archive rather than where the archive sits on
    this machine. What the phases produced is not declared here: the area's geochemistry view
    is its config's ``output_root`` and its own magnetic campaign is
    ``target_reports.own_campaigns``.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    #: A contractor package carried across as received, for an area whose geochemistry was not
    #: run through the phases.
    delivered: Path | None = None
    #: Geophysics that arrived already interpreted - a profile reconstructed from a figure.
    delivered_geophysics: Path | None = None
    #: Anything else, as ``folder name -> source``: prior exploration, decision studies.
    supporting: dict[str, Path] = Field(default_factory=dict)
    #: Stated in the area's section verbatim: what is outstanding and why.
    gaps: list[str] = Field(default_factory=list)


class LicenceViewConfig(BaseModel):
    """The licence delivery: which areas, in what order, and which licence-wide products."""

    model_config = ConfigDict(extra="forbid")

    #: Area slug -> contribution, in delivery order. Each slug is also expected as a sub-area
    #: config ``<licence>-<slug>.json`` beside the licence config; one that is absent simply
    #: contributes no phase outputs.
    areas: dict[str, LicenceViewArea]
    #: ``folder name -> subfolder of the interpretation root``, in the order they appear in
    #: ``00_Licence``. A subfolder that does not exist yet is skipped, not an error.
    interpretation_products: list[tuple[str, str]] = Field(
        default_factory=lambda: [
            ("drill_target_reports", "target_reports"),
            ("target_geometry", "target_geometry"),
            ("historical_drilling_3d", "historical_drilling"),
            ("evidence_stack", "evidence_stack"),
            ("merged_field", "merged_field"),
        ]
    )
    #: Stated in the report rather than discovered by the reader.
    notes: list[str] = Field(default_factory=list)


class RegisterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path
    #: How a phase decides which registered inputs are its own.
    #:
    #: ``pinned`` uses the numeric ranges each phase declares. Those ranges describe one specific
    #: register - Buduunkhad's - where inputs 9-46 happen to be its satellite and DEM rasters and
    #: 53-72 its geology documents. Phase 03's set is additionally sealed into its
    #: source-traceability contract, so it cannot be recomputed without invalidating records
    #: already sealed under it.
    #:
    #: ``primary_phase`` uses the register's own ``primary_phase`` column instead. A second
    #: exploration area has different inputs in a different order, and binding it by another
    #: area's numbering would hand each phase whatever files happened to land in that range.
    phase_binding: Literal["pinned", "primary_phase"] = "pinned"


class RawManifestConfig(BaseModel):
    """Optional manifest pinning each raw input to its canonical Drive file ID."""

    model_config = ConfigDict(extra="forbid")

    path: Path


class BoundaryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_no: int = 8
    #: Native CRS of the registered boundary when it is already projected. ``None`` falls back to
    #: the project's general source-geographic CRS for legacy KMZ/KML boundaries.
    source_epsg: int | None = None
    buffers_m: list[int] = Field(default_factory=lambda: [500, 1000, 5000, 10000, 20000, 25000])


class DecisionBoundaryConfig(BaseModel):
    """An optional ranking and work-design area within the authoritative licence."""

    model_config = ConfigDict(extra="forbid")

    path: Path
    layer: str | None = Field(default=None, min_length=1)


class EvidenceGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_no: int
    name: str
    count: int

    @field_validator("name")
    @classmethod
    def _archive_component(cls, value: str) -> str:
        return _portable_component(value)


class GpkgLayer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    geometry: str  # "Point" | "LineString" | "Polygon" | "None"

    @property
    def is_spatial(self) -> bool:
        return self.geometry.lower() not in ("none", "")


class GeoreferencedMapConfig(BaseModel):
    """One human-georeferenced map available as deterministic spatial evidence."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    path: Path
    source_scale: int | None = Field(default=None, gt=0)

    @field_validator("source_id")
    @classmethod
    def _portable_source_id(cls, value: str) -> str:
        if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value) is None:
            raise ValueError("georeferenced map source ID must be a lowercase portable slug")
        return value


class Phase05SurveyConfig(BaseModel):
    """How one project's acquired drone campaign is laid out on disk.

    Exploration areas are flown and exported differently: Buduunkhad delivers B-numbered blocks
    under a numbered ``2. Processed`` tree with a supplied full-area DEM mosaic, while Sant delivers
    N-numbered groups directly under the campaign root with no mosaic. The defaults reproduce the
    Buduunkhad layout so a project that says nothing about Phase 05 behaves exactly as before.
    """

    model_config = ConfigDict(extra="forbid")

    #: Regex matching a block directory name; group 1 must capture the block number.
    block_pattern: str = r"^B(\d+)(?:_|$)"
    #: Blocks the campaign is expected to contain. ``None`` means "however many are present".
    expected_block_count: int | None = None
    #: Inclusive block numbers this zone owns, as ``[first, last]``. ``None`` accepts any.
    #:
    #: Nergui Undur numbers its blocks once across the whole licence and then divides them between
    #: nine zones - 1-9 sant, 10-24 urtiin_gol, 25-31 kheseg_uul, and so on - while each zone keeps
    #: its own directory. Numbering that spans zones and directories that do not means a pattern
    #: alone cannot tell whose block a directory is: ``^N(\d+)$`` matches N10 just as readily under
    #: sant as under urtiin_gol. Stating the range makes a misfiled block a failure rather than a
    #: silently adopted one.
    block_range: tuple[int, int] | None = None

    @field_validator("block_range")
    @classmethod
    def _ordered_range(cls, value: tuple[int, int] | None) -> tuple[int, int] | None:
        if value is not None and value[0] > value[1]:
            raise ValueError(f"block_range must be ascending, got {value}")
        return value

    #: Directory-name prefixes inside the processed tree. ``original_exports`` may be absent when
    #: block directories sit directly in the processed root.
    original_exports_prefix: str = "01_"
    colour_ortho_prefix: str = "02_"
    ortho_compression: Literal["DEFLATE", "ZSTD", "JPEG"] = "DEFLATE"
    ortho_quality: int = Field(default=90, ge=1, le=100)
    terrain_workers: int | None = Field(default=None, ge=1)
    final_dem_prefix: str = "03_"
    #: Resolution of the full-area orthomosaic, in metres. The per-block orthos remain the master
    #: detail source; merging them at the delivered ~1.7 cm would produce an 80 GB raster nobody
    #: opens, so the full-area product is a coarser context layer that records its own resampling.
    ortho_preview_resolution_m: float = 0.10
    #: Resolution of the full-area surface model, in metres. Built on the terrain grid so the two
    #: subtract directly into an object-height model.
    surface_resolution_m: float = 0.50
    #: Cell size for the DTM and DSM gridded from each block's point cloud, in metres. At the
    #: campaign's ~130 points/m2 a 0.5 m cell averages roughly 32 returns, and 0.25 m remains well
    #: supported if finer micro-relief is wanted.
    terrain_grid_resolution_m: float = 0.5
    #: Legacy opt-in mirror for gridded DTM/DSM files. Disabled so configured acquisition sources
    #: remain immutable; sealed run artifacts are the authoritative derived products.
    write_terrain_to_campaign: bool = False
    #: Contour interval for the drone terrain, in metres.
    #:
    #: The temptation is to match the interval to the grid — the DTM resolves 0.5 m, so contour
    #: every metre. That reads the survey's precision as if it were relief worth drawing. Over
    #: this campaign's 559 m of relief a 1 m interval is 558 levels traced through rutting and
    #: scrub, which took over an hour and would have produced roughly ten million vertices: a
    #: layer that is slower to open than to re-derive. 5 m gives about 110 levels, the density a
    #: 1:5,000 sheet is drawn at, and the full-resolution DTM remains in the deliverable for
    #: anything that actually needs 0.5 m.
    contour_interval_m: float = 5.0
    #: Cell size the contours are traced on, in metres. Coarsening the surface first is what makes
    #: the lines smooth rather than merely fewer; flow routing still uses the native grid.
    contour_resolution_m: float = 2.0
    #: Cells that must drain through a pixel before it is called a channel. At 0.5 m this is an
    #: area threshold: 40,000 cells is 1 ha. Phase 02's 1,000 would be 250 m² here and would render
    #: every rill as a stream.
    drainage_threshold_cells: int = 40_000
    #: Smallest watershed retained, in hectares.
    min_basin_area_ha: float = 1.0

    @property
    def block_regex(self) -> re.Pattern[str]:
        return re.compile(self.block_pattern, re.IGNORECASE)


class Phase09SoilGridConfig(BaseModel):
    """How one campaign codes the soil series Phase 09 delineates its grid from.

    Buduunkhad codes its systematic grid ``<area>-NNNS`` and a later orientation batch
    ``...SS``, and the default keeps that reading. Nergui Undur codes its systematic
    100 x 100 m grid ``NU26-1-SS``, so under the default its 387 stations look like an
    orientation batch and Phase 09 reports no grid at all - which is a statement about the
    naming, not about the ground. The pattern selects Phase 09's dataset only; Phase 08
    chooses its own, so declaring one here never takes a survey away from the other phase.
    """

    model_config = ConfigDict(extra="forbid")

    #: Regex matching a systematic-grid sample identifier, anchored at both ends.
    series_pattern: str = r"^[A-Za-z]+\d*-\d+(?:-\d+)?S$"

    @property
    def series_regex(self) -> re.Pattern[str]:
        return re.compile(self.series_pattern)


class VersioningConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_version: int = 1
    draft_suffix: str = "_DRAFT"


class IpSurveyConfig(BaseModel):
    """Declared coordinate reference for station tables without a file CRS."""

    model_config = ConfigDict(extra="forbid")
    source_crs: str | int | None = None
    elevation_unit: Literal["m", "ft"] = "m"
    vertical_datum: str = "unknown"

    def station_options(self) -> dict[str, object]:
        return {
            "station_source_crs": self.source_crs,
            "station_elevation_unit": self.elevation_unit,
            "station_vertical_datum": self.vertical_datum,
        }

    @field_validator("source_crs")
    @classmethod
    def _valid_source_crs(cls, value):
        if value is not None:
            from pyproj import CRS

            CRS.from_user_input(value)
        return value


class ProjectConfig(BaseModel):
    """Fully-validated project configuration.

    ``config_dir`` is the directory the JSON was loaded from; relative paths in the
    config resolve against ``base_dir`` (the repo root, parent of ``config/``).
    """

    model_config = ConfigDict(
        extra="forbid", validate_assignment=True, revalidate_instances="always"
    )

    schema_version: Literal["2.0.0"] = CURRENT_CONFIG_SCHEMA_VERSION
    project: ProjectMeta
    crs: CRSConfig
    paths: PathsConfig
    input_register: RegisterConfig
    raw_manifest: RawManifestConfig | None = None
    boundary: BoundaryConfig
    decision_boundary: DecisionBoundaryConfig | None = None
    evidence_groups: list[EvidenceGroup]
    master_gpkg_layers: list[GpkgLayer]
    confidence_levels: list[str]
    georeferenced_maps: tuple[GeoreferencedMapConfig, ...] = ()
    versioning: VersioningConfig = Field(default_factory=VersioningConfig)
    phase05_survey: Phase05SurveyConfig = Field(default_factory=Phase05SurveyConfig)
    phase09_soil_grid: Phase09SoilGridConfig = Field(default_factory=Phase09SoilGridConfig)
    target_reports: TargetReportsConfig | None = None
    evidence_stack: EvidenceStackConfig = Field(default_factory=EvidenceStackConfig)
    licence_view: LicenceViewConfig | None = None
    survey_area: SurveyArea | None = None
    ip_survey: IpSurveyConfig = Field(default_factory=IpSurveyConfig)

    # Filled in by the loader; not part of the JSON document.
    base_dir: Path

    @model_validator(mode="before")
    @classmethod
    def _relocate_legacy_ortho_paths(cls, value: object) -> object:
        if not isinstance(value, dict) or not isinstance(value.get("phase05_survey"), dict):
            return value
        document = dict(value)
        survey = dict(document["phase05_survey"])
        paths = document.get("paths", {})
        if not isinstance(paths, dict):
            return value
        paths = dict(paths)
        for old in ("processed_ortho_root", "ortho_preview_sources"):
            if old in survey:
                new = f"phase05_{old}"
                if new in paths and paths[new] != survey[old]:
                    raise ValueError(f"conflicting imagery source paths: {new}")
                paths[new] = survey.pop(old)
        document["paths"] = paths
        document["phase05_survey"] = survey
        return document

    @property
    def storage_path(self) -> PurePosixPath:
        """Where this area's work and deliverables live, relative to a storage root.

        A licence occupies one directory. A survey area flown inside a licence — Sant inside
        Nergui Undur — nests beneath it, so a sub-area's outputs sit with the licence they belong
        to instead of appearing as a sibling licence of their own.
        """

        base = PurePosixPath(self.project.storage_slug)
        return base / self.survey_area.slug if self.survey_area is not None else base

    @classmethod
    def model_construct(
        cls,
        _fields_set: set[str] | None = None,
        **values: object,
    ) -> Self:
        del _fields_set, values
        raise TypeError("model_construct is unsupported for project configuration")

    @classmethod
    def construct(
        cls,
        _fields_set: set[str] | None = None,
        **values: object,
    ) -> Self:
        del _fields_set, values
        raise TypeError("construct is unsupported for project configuration")

    def model_copy(
        self,
        *,
        update: Mapping[str, object] | None = None,
        deep: bool = False,
    ) -> Self:
        values = {name: object.__getattribute__(self, name) for name in type(self).model_fields}
        if deep:
            values = deepcopy(values)
        if update:
            for key, value in update.items():
                if key not in type(self).model_fields:
                    raise ValueError(f"unknown update field: {key}")
                values[key] = value
        return type(self).model_validate(values)

    def copy(
        self,
        *,
        include: object = None,
        exclude: object = None,
        update: Mapping[str, object] | None = None,
        deep: bool = False,
    ) -> Self:
        if include is not None or exclude is not None:
            raise ValueError("copy include/exclude is unsupported for project configuration")
        return self.model_copy(update=update, deep=deep)

    @model_serializer(mode="wrap")
    def _versioned_serialization(
        self,
        handler: SerializerFunctionWrapHandler,
        info: SerializationInfo,
    ) -> dict[str, object]:
        """Keep the original serialized shape unless callers request a versioned shape."""
        data = handler(self)
        project = data.get("project")
        if isinstance(project, dict):
            project.pop("slug", None)
        context = info.context or {}
        version = context.get("config_serialization_version", "legacy")
        if version == "legacy":
            data.pop("schema_version", None)
            # Additive engine capability: a project that says nothing about its
            # campaign layout or its own source locations gets the previous behaviour, and the
            # legacy serialized shape is unchanged.
            data.pop("phase05_survey", None)
            data.pop("phase09_soil_grid", None)
            data.pop("georeferenced_maps", None)
            # Likewise additive: a licence config declares no survey area, so the legacy shape is
            # unchanged for every project that existed before areas could nest.
            data.pop("survey_area", None)
            if self.decision_boundary is None:
                data.pop("decision_boundary", None)
            if self.ip_survey == IpSurveyConfig():
                data.pop("ip_survey", None)
            paths = data.get("paths")
            if isinstance(paths, dict):
                paths.pop("raw_archive", None)
                paths.pop("phase03_field_source", None)
                paths.pop("phase05_source", None)
                paths.pop("phase05_processed_ortho_root", None)
                paths.pop("phase05_ortho_preview_sources", None)
                paths.pop("phase06_source", None)
                paths.pop("phase06_capture_source", None)
                paths.pop("phase06_pxrf_sources", None)
                paths.pop("phase06_pxrf_campaign", None)
                paths.pop("phase06_pxrf_input_root", None)
                paths.pop("phase07_journal_source", None)
                paths.pop("phase07_geochem_source", None)
                paths.pop("phase07_photo_source", None)
                paths.pop("phase07_lab_sources", None)
                paths.pop("phase08_journal_source", None)
                paths.pop("phase08_geochem_source", None)
                paths.pop("phase08_pxrf_source", None)
                paths.pop("phase09_journal_source", None)
                paths.pop("phase09_lab_source", None)
                paths.pop("phase09_geochem_source", None)
                paths.pop("phase10_magnetic_source", None)
                paths.pop("phase11_magnetic_source", None)
                paths.pop("phase11_ip_source", None)
                paths.pop("phase11_magnetic_deliverables", None)
                paths.pop("interpretation_root", None)
                paths.pop("historical_geochemistry_source", None)
                paths.pop("soil_geochemistry_source", None)
                paths.pop("phase99_drone_results_source", None)
            boundary = data.get("boundary")
            if isinstance(boundary, dict):
                boundary.pop("source_epsg", None)
        elif version != "v2":
            raise ValueError(f"unsupported config serialization version: {version!r}")
        return data

    # ---- convenience accessors ------------------------------------------- #

    @property
    def raw_root(self) -> Path:
        if self.paths.raw_archive is not None:
            return Path(self.paths.raw_archive).expanduser()
        override = os.environ.get(RAW_ROOT_ENV)
        if override:
            return Path(override).expanduser()
        project_root = self._environment_project_root
        return project_root / "raw" if project_root else self._resolve(self.paths.raw_root)

    @property
    def output_root(self) -> Path:
        override = os.environ.get(OUTPUT_ROOT_ENV)
        if override:
            return Path(override).expanduser()
        project_root = self._environment_project_root
        return project_root / "current" if project_root else self._resolve(self.paths.output_root)

    @property
    def runs_root(self) -> Path:
        work_root = os.environ.get(WORK_ROOT_ENV)
        if work_root:
            return Path(work_root).expanduser() / "runs"
        project_root = self._environment_project_root
        if project_root:
            return project_root / "work" / "runs"
        return self._resolve(self.paths.runs_root)

    @property
    def evidence_root(self) -> Path:
        """Immutable accepted-evidence manifests, separate from mutable execution paths."""

        work_root = os.environ.get(WORK_ROOT_ENV)
        if work_root:
            return Path(work_root).expanduser() / "evidence-authority"
        project_root = self._environment_project_root
        if project_root:
            return project_root / "work" / "evidence-authority"
        return self.runs_root.parent / "evidence-authority"

    @property
    def results_root(self) -> Path:
        """Operator-facing curated results, separate from execution and publication."""

        override = os.environ.get(RESULTS_ROOT_ENV)
        if override:
            return Path(override).expanduser()
        project_root = self._environment_project_root
        if project_root:
            return project_root / "results"
        work_root = os.environ.get(WORK_ROOT_ENV)
        if work_root:
            return Path(work_root).expanduser().parent / "results"
        return self.output_root.parent / "results"

    @property
    def results_mirror_root(self) -> Path | None:
        """Optional local base containing one verified directory per exploration area."""

        value = os.environ.get(RESULTS_MIRROR_ROOT_ENV) or os.environ.get(PIPELINE_OUTPUTS_ROOT_ENV)
        return Path(value).expanduser() if value else None

    @property
    def results_upload_root(self) -> Path | None:
        """Explicit external destination for automatic curated-results upload."""

        value = os.environ.get(RESULTS_UPLOAD_ROOT_ENV) or os.environ.get(PIPELINE_DRIVE_ROOT_ENV)
        return Path(value).expanduser() if value else None

    @property
    def phase05_source_root(self) -> Path | None:
        """Read-only acquired drone/LiDAR campaign selected for Phase 05."""

        if self.paths.phase05_source is not None:
            return Path(self.paths.phase05_source).expanduser()
        value = os.environ.get(PHASE05_SOURCE_ROOT_ENV)
        return Path(value).expanduser() if value else None

    @property
    def phase03_field_root(self) -> Path | None:
        if self.paths.phase03_field_source is None:
            return None
        return Path(self.paths.phase03_field_source).expanduser()

    @property
    def phase06_source_root(self) -> Path | None:
        """Read-only recon field capture set selected for Phase 06."""

        if self.paths.phase06_source is not None:
            return Path(self.paths.phase06_source).expanduser()
        value = os.environ.get(PHASE06_SOURCE_ROOT_ENV)
        return Path(value).expanduser() if value else None

    @property
    def phase06_capture_root(self) -> Path | None:
        """The QField archive set, falling back to the deprecated single root."""

        if self.paths.phase06_capture_source is not None:
            return Path(self.paths.phase06_capture_source).expanduser()
        return self.phase06_source_root

    @property
    def phase07_journal_root(self) -> Path | None:
        if self.paths.phase07_journal_source is None:
            return None
        return Path(self.paths.phase07_journal_source).expanduser()

    @property
    def phase07_geochem_root(self) -> Path | None:
        if self.paths.phase07_geochem_source is None:
            return None
        return Path(self.paths.phase07_geochem_source).expanduser()

    @property
    def phase07_photo_root(self) -> Path | None:
        if self.paths.phase07_photo_source is None:
            return None
        return Path(self.paths.phase07_photo_source).expanduser()

    @property
    def phase07_lab_roots(self) -> tuple[Path, ...]:
        return tuple(Path(value).expanduser() for value in self.paths.phase07_lab_sources)

    @property
    def phase05_processed_ortho_root(self) -> Path | None:
        path = self.paths.phase05_processed_ortho_root
        return self._resolve(path.expanduser()) if path is not None else None

    @property
    def phase99_drone_results_root(self) -> Path | None:
        path = self.paths.phase99_drone_results_source
        return self._resolve(path.expanduser()) if path is not None else None

    @property
    def phase05_ortho_preview_sources(self) -> dict[str, Path]:
        return {
            name: self._resolve(path.expanduser())
            for name, path in self.paths.phase05_ortho_preview_sources.items()
        }

    @property
    def phase08_journal_root(self) -> Path | None:
        if self.paths.phase08_journal_source is None:
            return None
        return Path(self.paths.phase08_journal_source).expanduser()

    @property
    def phase08_geochem_root(self) -> Path | None:
        if self.paths.phase08_geochem_source is None:
            return None
        return Path(self.paths.phase08_geochem_source).expanduser()

    @property
    def phase08_pxrf_root(self) -> Path | None:
        if self.paths.phase08_pxrf_source is None:
            return None
        return Path(self.paths.phase08_pxrf_source).expanduser()

    @property
    def phase09_journal_root(self) -> Path | None:
        if self.paths.phase09_journal_source is None:
            return None
        return Path(self.paths.phase09_journal_source).expanduser()

    @property
    def phase09_lab_root(self) -> Path | None:
        if self.paths.phase09_lab_source is None:
            return None
        return Path(self.paths.phase09_lab_source).expanduser()

    @property
    def phase09_geochem_root(self) -> Path | None:
        if self.paths.phase09_geochem_source is None:
            return None
        return Path(self.paths.phase09_geochem_source).expanduser()

    @property
    def phase10_magnetic_root(self) -> Path | None:
        if self.paths.phase10_magnetic_source is not None:
            return Path(self.paths.phase10_magnetic_source).expanduser()
        value = os.environ.get(PHASE10_MAGNETIC_SOURCE_ROOT_ENV)
        return Path(value).expanduser() if value else None

    @property
    def phase11_magnetic_roots(self) -> tuple[Path, ...]:
        """Every configured Phase 11 magnetic source folder, in declaration order."""

        configured = self.paths.phase11_magnetic_source
        if configured is not None:
            items = configured if isinstance(configured, list) else [configured]
            return tuple(Path(item).expanduser() for item in items)
        value = os.environ.get(PHASE11_MAGNETIC_SOURCE_ROOT_ENV)
        return (Path(value).expanduser(),) if value else ()

    @property
    def phase11_ip_roots(self) -> tuple[Path, ...]:
        configured = self.paths.phase11_ip_source
        if configured is None:
            return self.phase11_magnetic_roots
        items = configured if isinstance(configured, list) else [configured]
        return tuple(self._resolve(Path(item).expanduser()) for item in items)

    @property
    def phase11_magnetic_deliverables_root(self) -> Path | None:
        """The campaign folder `magnetics process` wrote, if the project names one."""

        path = self.paths.phase11_magnetic_deliverables
        return self._resolve(path.expanduser()) if path is not None else None

    @property
    def phase02_geological_deliverables_root(self) -> Path | None:
        path = self.paths.phase02_geological_deliverables
        return self._resolve(path.expanduser()) if path is not None else None

    @property
    def historical_geochemistry_root(self) -> Path | None:
        path = self.paths.historical_geochemistry_source
        return self._resolve(path.expanduser()) if path is not None else None

    @property
    def soil_geochemistry_root(self) -> Path | None:
        path = self.paths.soil_geochemistry_source
        return self._resolve(path.expanduser()) if path is not None else None

    @property
    def interpretation_root(self) -> Path:
        """Where the `interpret` commands write: configured, else ``<project root>/interpretation``."""

        path = self.paths.interpretation_root
        if path is not None:
            return self._resolve(path.expanduser())
        return (self.project_root or self.output_root) / "interpretation"

    @property
    def phase11_magnetic_root(self) -> Path | None:
        """The first Phase 11 magnetic source folder (see ``phase11_magnetic_roots``)."""

        roots = self.phase11_magnetic_roots
        return roots[0] if roots else None

    @property
    def phase06_pxrf_roots(self) -> tuple[Path, ...]:
        """Every place a pXRF workbook may be found, in declaration order."""

        if self.paths.phase06_pxrf_sources:
            return tuple(Path(value).expanduser() for value in self.paths.phase06_pxrf_sources)
        root = self.phase06_source_root
        return (root,) if root is not None else ()

    @property
    def project_root(self) -> Path | None:
        """Resolve the project-specific workspace selected by legacy or generic settings."""

        value = os.environ.get(PROJECT_ROOT_ENV)
        if value:
            return Path(value).expanduser()
        base = os.environ.get(PIPELINE_WORK_ROOT_ENV)
        return Path(base).expanduser() / self.storage_path if base else None

    @property
    def _environment_project_root(self) -> Path | None:
        return self.project_root

    @property
    def register_path(self) -> Path:
        return self._resolve(self.input_register.path)

    @property
    def manifest_path(self) -> Path | None:
        """Resolved path to the raw manifest, or ``None`` if not configured."""
        return self._resolve(self.raw_manifest.path) if self.raw_manifest else None

    @property
    def target_epsg(self) -> int:
        return self.crs.target_epsg

    @property
    def data_prefix(self) -> str:
        """Prefix for GIS data layers, e.g. ``XV023222_Buduunkhad``."""
        return f"{self.project.data_prefix_code}_{self.project.filename_token}"

    @property
    def register_prefix(self) -> str:
        """Prefix for admin registers/logs, e.g. ``XV-023222_Buduunkhad``."""
        return f"{self.project.project_code}_{self.project.filename_token}"

    def _resolve(self, p: Path) -> Path:
        return p if p.is_absolute() else (self.base_dir / p)

    @property
    def decision_boundary_path(self) -> Path | None:
        return (
            self._resolve(self.decision_boundary.path.expanduser())
            if self.decision_boundary is not None
            else None
        )

    @field_validator("evidence_groups")
    @classmethod
    def _check_group_total(cls, v: list[EvidenceGroup]) -> list[EvidenceGroup]:
        # How many inputs an area registers is a property of that area, not of the engine: this
        # once pinned Buduunkhad's 79 and rejected every other exploration area. The real invariant
        # is that the declared groups agree with the register, which _validate_register_groups
        # checks name by name and count by count on load.
        numbers = [g.group_no for g in v]
        if len(set(numbers)) != len(numbers):
            raise ValueError("evidence_groups contain duplicate group numbers")
        negative = [g.name for g in v if g.count < 0]
        if negative:
            raise ValueError(f"evidence_groups declare a negative count: {sorted(negative)}")
        return v

    @field_validator("georeferenced_maps")
    @classmethod
    def _unique_georeferenced_maps(
        cls, value: tuple[GeoreferencedMapConfig, ...]
    ) -> tuple[GeoreferencedMapConfig, ...]:
        source_ids = tuple(item.source_id for item in value)
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("georeferenced map source IDs must be unique")
        paths = tuple(item.path for item in value)
        if len(paths) != len(set(paths)):
            raise ValueError("georeferenced map paths must be unique")
        return value


# --------------------------------------------------------------------------- #
# Loaders
# --------------------------------------------------------------------------- #

_BOOL_TRUE = {"true", "1", "yes", "y"}


def load_register(path: Path) -> list[InputRecord]:
    """Load and validate ``input_register.csv``."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Input register not found: {path}")
    records: list[InputRecord] = []
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        required = {"no", "evidence_group", "filename", "file_type", "primary_phase"}
        header = reader.fieldnames or []
        if not required.issubset(header) or len(header) != len(set(header)):
            raise ValueError(f"Input register has an invalid or missing header: {path}")
        for row in reader:
            records.append(
                InputRecord(
                    no=int(row["no"]),
                    evidence_group=row["evidence_group"].strip(),
                    filename=row["filename"].strip(),
                    relative_path=row.get("relative_path", "").strip(),
                    file_type=row["file_type"].strip(),
                    primary_phase=row["primary_phase"].strip(),
                    methodology_action=row.get("methodology_action", "").strip(),
                    is_sidecar=row.get("is_sidecar", "").strip().lower() in _BOOL_TRUE,
                    parent_file=row.get("parent_file", "").strip(),
                    processing_role=row.get("processing_role", "").strip(),
                    processing_profile_id=row.get("processing_profile_id", "").strip(),
                )
            )
    _validate_register(records)
    return records


def _validate_register(records: list[InputRecord]) -> None:
    if not records:
        # A header-only register is a truthful statement that an exploration area has registered
        # no raw inputs yet, which is the state of any area whose campaign arrives before its
        # archive. A file that is missing or has no header still fails in load_register.
        return
    # Numbering must be contiguous from 1 (count is whatever the register holds:
    # 78 methodology inputs + the reconciled SAS hand-interpreted scan = 79).
    n = len(records)
    numbers = sorted(r.no for r in records)
    if numbers != list(range(1, n + 1)):
        missing = sorted(set(range(1, n + 1)) - set(numbers))
        dupes = sorted({x for x in numbers if numbers.count(x) > 1})
        raise ValueError(f"Register numbering broken (missing={missing}, duplicates={dupes})")
    filenames = [r.filename for r in records]
    dup_names = sorted({f for f in filenames if filenames.count(f) > 1})
    if dup_names:
        # All raw resolution is basename-keyed, so a duplicate filename would silently alias two
        # registered inputs to one physical file.
        raise ValueError(f"Register has duplicate filename(s): {dup_names}")
    names = set(filenames)
    for r in records:
        if r.is_sidecar and r.parent_file and r.parent_file not in names:
            raise ValueError(
                f"Input #{r.no} sidecar '{r.filename}' references missing parent '{r.parent_file}'"
            )


def _validate_register_groups(records: list[InputRecord], groups: list[EvidenceGroup]) -> None:
    """Cross-check the register's evidence-group names and counts against project config.

    ``evidence_group`` is load-bearing (archive folder, working-copy resolution, support-vs-decision
    role), so a typo'd or miscounted group must fail loudly rather than silently mis-classify.
    """
    from collections import Counter

    counts = Counter(r.evidence_group for r in records)
    declared = {g.name: g.count for g in groups}
    reg_names, dec_names = set(counts), set(declared)
    if reg_names != dec_names:
        raise ValueError(
            "Register evidence_group names do not match project config "
            f"(only-in-register={sorted(reg_names - dec_names)}, "
            f"only-in-config={sorted(dec_names - reg_names)})"
        )
    for name, cnt in declared.items():
        if counts[name] != cnt:
            raise ValueError(
                f"evidence_group '{name}' count mismatch: register has {counts[name]}, "
                f"project config declares {cnt}"
            )


#: Maximum depth of ``extends`` chaining. One level covers licence -> survey area, which is the
#: only relationship the cadastre expresses; a deeper chain would be a sign the config is being
#: used to model something it should not.
_MAX_EXTENDS_DEPTH = 4


@dataclass(frozen=True)
class ConfigMigrationResult:
    """One deterministic project-config migration."""

    source: Path
    destination: Path
    source_schema_version: str
    target_schema_version: str
    changed: bool


def _read_json_mapping(path: Path) -> dict[str, object]:
    loaded = load_json(path, label="project config")
    if not isinstance(loaded, dict) or any(not isinstance(key, str) for key in loaded):
        raise ValueError(f"project config must be a JSON object with string keys: {path}")
    return cast(dict[str, object], loaded)


def _repository_base_dir(config_path: Path) -> Path:
    """The repository root, against which relative config paths resolve.

    Area configs live at ``config/areas/<area>.json`` but older ones sat directly in ``config/``,
    so the root is found by walking up to the directory containing ``config/`` rather than by
    counting parents. Counting is what made the location load-bearing in the first place.
    """

    resolved = config_path.resolve()
    for parent in resolved.parents:
        if parent.name == "config":
            return parent.parent
    return resolved.parent.parent


def _merge_area_documents(
    base: dict[str, object], override: Mapping[str, object]
) -> dict[str, object]:
    """Overlay a survey area's document onto the licence it extends.

    Merges one level deep per mapping so an area can override a single path — its own Phase 05
    source, say — without restating the licence's whole ``paths`` block.
    """

    merged = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = _merge_area_documents(
                cast(dict[str, object], existing), cast(dict[str, object], value)
            )
        else:
            merged[key] = value
    return merged


def _load_area_document(config_path: Path, *, depth: int = 0) -> dict[str, object]:
    """Read one area config, resolving ``extends`` against its sibling licence config."""

    if depth > _MAX_EXTENDS_DEPTH:
        raise ValueError(f"area config extends chain is too deep: {config_path}")
    data = _read_json_mapping(config_path)
    parent_name = data.pop("extends", None)
    if parent_name is None:
        return data
    parent_path = config_path.parent / f"{parent_name}.json"
    if not parent_path.exists():
        raise FileNotFoundError(
            f"{config_path.name} extends {parent_name!r}, which is not beside it: {parent_path}"
        )
    if parent_path.resolve() == config_path.resolve():
        raise ValueError(f"area config extends itself: {config_path}")
    parent = _load_area_document(parent_path, depth=depth + 1)
    return _merge_area_documents(parent, data)


def _local_overlay_path(config_path: Path, explicit: Path | str | None) -> Path | None:
    configured = explicit
    if configured is None:
        configured = os.environ.get(LOCAL_CONFIG_ENV) or None
    if configured is not None:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = config_path.parent / path
        if not path.is_file():
            raise FileNotFoundError(f"Local config overlay not found: {path}")
        return path

    candidate = config_path.with_name(f"{config_path.stem}.local{config_path.suffix}")
    return candidate if candidate.is_file() else None


def _load_local_overlay(path: Path) -> dict[str, object]:
    """Load machine paths without allowing an overlay to change project identity."""

    overlay = _read_json_mapping(path)
    unexpected = set(overlay) - {"paths"}
    if unexpected:
        names = ", ".join(sorted(unexpected))
        raise ValueError(f"local config overlay may contain only 'paths'; found: {names}")
    paths = overlay.get("paths")
    if paths is not None and not isinstance(paths, dict):
        raise ValueError(f"local config overlay 'paths' must be a mapping: {path}")
    return overlay


def migrate_config_document(document: Mapping[str, object]) -> dict[str, object]:
    """Return the canonical current-schema form of a legacy config document."""

    if any(not isinstance(key, str) for key in document):
        raise ValueError("project config keys must be strings")
    source_version = document.get("schema_version")
    if source_version not in {None, CURRENT_CONFIG_SCHEMA_VERSION}:
        raise ValueError(f"unsupported project config schema version: {source_version!r}")
    return {
        "schema_version": CURRENT_CONFIG_SCHEMA_VERSION,
        **{key: value for key, value in document.items() if key != "schema_version"},
    }


def _dump_config_document(document: Mapping[str, object]) -> str:
    return dump_json(dict(document))


def _write_migrated_config(path: Path, content: str, *, overwrite: bool) -> None:
    if not overwrite:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        return

    temporary_name: str | None = None
    try:
        with NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    finally:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)


def migrate_config_file(
    source: Path | str,
    destination: Path | str | None = None,
    *,
    overwrite: bool = False,
) -> ConfigMigrationResult:
    """Write a validated, deterministic v2 config without implicit replacement.

    The default destination is ``<source>.v2.json`` beside the source. In-place migration
    therefore requires callers to pass the source as ``destination`` and set ``overwrite=True``.
    """

    source_path = Path(source)
    if not source_path.is_file():
        raise FileNotFoundError(f"Project config not found: {source_path}")
    destination_path = (
        Path(destination)
        if destination is not None
        else source_path.with_name(f"{source_path.stem}.v2{source_path.suffix}")
    )
    if destination_path.parent.resolve() != source_path.parent.resolve():
        raise ValueError(
            "migrated configs must stay beside their source so relative paths remain stable"
        )
    if destination_path.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing config: {destination_path}")

    load_config(source_path)
    source_bytes = source_path.read_bytes()
    source_document = _read_json_mapping(source_path)
    source_version = str(source_document.get("schema_version") or "legacy")
    content = _dump_config_document(migrate_config_document(source_document))
    _write_migrated_config(destination_path, content, overwrite=overwrite)
    return ConfigMigrationResult(
        source=source_path,
        destination=destination_path,
        source_schema_version=source_version,
        target_schema_version=CURRENT_CONFIG_SCHEMA_VERSION,
        changed=source_bytes != content.encode("utf-8"),
    )


def load_config(
    config_path: Path | str = "config/areas/buduunkhad.json",
    *,
    local_config_path: Path | str | None = None,
) -> ProjectConfig:
    """Load a project JSON document into a validated :class:`ProjectConfig`.

    ``base_dir`` is the parent of the ``config/`` directory (i.e. the repo root),
    against which relative paths resolve.
    """
    config_path = Path(config_path)
    if not config_path.exists():
        raise FileNotFoundError(f"Project config not found: {config_path}")
    data = _load_area_document(config_path)
    overlay_path = _local_overlay_path(config_path, local_config_path)
    if overlay_path is not None:
        data = _merge_area_documents(data, _load_local_overlay(overlay_path))

    base_dir = _repository_base_dir(config_path)
    data["base_dir"] = base_dir
    config = ProjectConfig.model_validate(data)
    # When the register is present, cross-check its group names/counts against project config so a
    # divergence between the two editable config files fails loudly at load time.
    if config.register_path.exists():
        _validate_register_groups(load_register(config.register_path), config.evidence_groups)
    return config
