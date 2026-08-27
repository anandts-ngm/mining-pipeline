"""Typed project configuration and input-register loading."""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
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

# --------------------------------------------------------------------------- #
# Register model
# --------------------------------------------------------------------------- #


class InputRecord(BaseModel):
    """One of the 79 raw input files."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    no: int = Field(..., ge=1)
    evidence_group: str
    filename: str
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

    @field_validator("primary_phase", mode="before")
    @classmethod
    def _normalise_phase(cls, v: object) -> str:
        # Accept "1" / "01" / 1 and normalise to a two-character phase id.
        s = str(v).strip()
        return s.zfill(2) if s.isdigit() else s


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
    phase05_source: Path | None = None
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
    #: Native MagArrow campaign files available to the final integration phase.
    phase10_magnetic_source: Path | None = None
    #: Acquired MagArrow, base, compensation and navigation files processed by Phase 11.
    phase11_magnetic_source: Path | None = None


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
    buffers_m: list[int] = Field(default_factory=lambda: [500, 1000, 5000, 10000, 20000, 25000])


class EvidenceGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_no: int
    name: str
    count: int


class GpkgLayer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    geometry: str  # "Point" | "LineString" | "Polygon" | "None"

    @property
    def is_spatial(self) -> bool:
        return self.geometry.lower() not in ("none", "")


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


class VersioningConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_version: int = 1
    draft_suffix: str = "_DRAFT"


class ExecutionProfile(StrEnum):
    """Migration profiles; legacy remains the unchanged default."""

    LEGACY = "legacy"
    HYBRID = "hybrid"
    AI_FIRST = "ai-first"


class AIProviderSelection(StrEnum):
    """Configured provider identity, independent from provider construction."""

    DISABLED = "disabled"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class ReasoningEffort(StrEnum):
    """Explicit OpenAI Responses API reasoning effort."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


class ReasoningMode(StrEnum):
    """Explicit OpenAI Responses API reasoning mode."""

    STANDARD = "standard"
    PRO = "pro"


class TextVerbosity(StrEnum):
    """OpenAI Responses API text verbosity."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SourceEgressPolicy(StrEnum):
    """Policy applied before any source preview can leave the local machine."""

    DENY = "deny"
    REQUIRE_EXPLICIT_APPROVAL = "require-explicit-approval"


class _ValidatedAIConfigModel(BaseModel):
    """Revalidate copy operations for security-sensitive AI configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    @classmethod
    def model_construct(
        cls,
        _fields_set: set[str] | None = None,
        **values: object,
    ) -> Self:
        del _fields_set, values
        raise TypeError("model_construct is unsupported for AI configuration")

    @classmethod
    def construct(
        cls,
        _fields_set: set[str] | None = None,
        **values: object,
    ) -> Self:
        del _fields_set, values
        raise TypeError("construct is unsupported for AI configuration")

    def model_copy(
        self,
        *,
        update: Mapping[str, object] | None = None,
        deep: bool = False,
    ) -> Self:
        del deep
        values = {name: object.__getattribute__(self, name) for name in type(self).model_fields}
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
            raise ValueError("copy include/exclude is unsupported for AI configuration")
        return self.model_copy(update=update, deep=deep)


class AIReviewPolicyConfig(_ValidatedAIConfigModel):
    """Default human-review requirements for future AI-enabled profiles."""

    require_named_reviewer: bool = False
    high_risk_requires_geologist: bool = False
    production_geometry_requires_approval: bool = False


class AIPhase03SourceConfig(_ValidatedAIConfigModel):
    """One approved legend/raster pair in a multi-source Phase 03 workflow."""

    source_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    legend_source: str
    feature_source: str

    @field_validator("legend_source", "feature_source")
    @classmethod
    def _portable_snapshot_path(cls, value: str) -> str:
        normalized = value.strip()
        path = Path(normalized)
        if not normalized or path.is_absolute() or "\\" in normalized or ".." in path.parts:
            raise ValueError("AI Phase 03 sources must be portable paths below the snapshot root")
        return path.as_posix()


class AIPhase03WorkflowConfig(_ValidatedAIConfigModel):
    """Exact Phase 03 sources and bounded request settings for an AI-first run."""

    legend_source: str | None = None
    feature_source: str | None = None
    sources: tuple[AIPhase03SourceConfig, ...] = ()
    legend_tile_size: int = Field(default=4096, ge=256, le=8192)
    legend_overlap: int = Field(default=256, ge=0)
    feature_tile_size: int = Field(default=1536, ge=256, le=4096)
    feature_overlap: int = Field(default=128, ge=0)
    legend_estimated_cost_usd: Decimal = Field(default=Decimal("2"), gt=0)
    feature_estimated_cost_usd: Decimal = Field(default=Decimal("5"), gt=0)
    critique_estimated_cost_usd: Decimal = Field(default=Decimal("4"), gt=0)

    @field_validator("legend_source", "feature_source")
    @classmethod
    def _portable_snapshot_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        path = Path(normalized)
        if not normalized or path.is_absolute() or "\\" in normalized or ".." in path.parts:
            raise ValueError("AI Phase 03 sources must be portable paths below the snapshot root")
        return path.as_posix()

    @model_validator(mode="after")
    def _valid_tile_overlap(self) -> AIPhase03WorkflowConfig:
        if self.legend_overlap >= self.legend_tile_size:
            raise ValueError("legend tile overlap must be smaller than the tile size")
        if self.feature_overlap >= self.feature_tile_size:
            raise ValueError("feature tile overlap must be smaller than the tile size")
        legacy_pair = self.legend_source is not None and self.feature_source is not None
        partial_legacy_pair = (self.legend_source is None) != (self.feature_source is None)
        if partial_legacy_pair:
            raise ValueError("legacy Phase 03 AI source fields must be supplied together")
        if bool(self.sources) == legacy_pair:
            raise ValueError("configure either one legacy source pair or a non-empty sources list")
        source_ids = tuple(item.source_id for item in self.sources)
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("Phase 03 AI source IDs must be unique")
        return self

    @property
    def configured_sources(self) -> tuple[AIPhase03SourceConfig, ...]:
        if self.sources:
            return self.sources
        assert self.legend_source is not None and self.feature_source is not None
        return (
            AIPhase03SourceConfig(
                source_id="default",
                legend_source=self.legend_source,
                feature_source=self.feature_source,
            ),
        )

    def source(self, source_id: str | None = None) -> AIPhase03SourceConfig:
        sources = self.configured_sources
        if source_id is None:
            if len(sources) != 1:
                raise ValueError("multiple Phase 03 AI sources require an explicit source ID")
            return sources[0]
        for source in sources:
            if source.source_id == source_id:
                return source
        raise ValueError(f"unknown Phase 03 AI source ID: {source_id}")


class AIConfig(_ValidatedAIConfigModel):
    """AI execution settings; credentials remain external to persisted configuration."""

    profile: ExecutionProfile = ExecutionProfile.LEGACY
    enabled: bool = False
    provider: AIProviderSelection = AIProviderSelection.DISABLED
    provider_model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    reasoning_mode: ReasoningMode | None = None
    text_verbosity: TextVerbosity | None = None
    store_responses: bool | None = None
    external_data_allowed: bool = False
    request_timeout_seconds: float = Field(default=120.0, gt=0, le=3600)
    max_output_tokens: int = Field(default=4096, ge=1)
    max_requests_per_run: int = Field(default=1, ge=1)
    max_input_images_per_request: int = Field(default=32, ge=1, le=500)
    max_input_bytes_per_request: int = Field(default=100_000_000, ge=1)
    max_cost_per_run_usd: Decimal = Field(default=Decimal("0"), ge=0)
    concurrency: int = Field(default=1, ge=1)
    source_egress_policy: SourceEgressPolicy = SourceEgressPolicy.DENY
    review_policy: AIReviewPolicyConfig = Field(default_factory=AIReviewPolicyConfig)
    phase03_workflow: AIPhase03WorkflowConfig | None = None

    @model_validator(mode="after")
    def _execution_policy(self) -> AIConfig:
        live_provider = self.provider in {
            AIProviderSelection.OPENAI,
            AIProviderSelection.ANTHROPIC,
        }
        if self.profile is ExecutionProfile.LEGACY:
            if self.enabled:
                raise ValueError("legacy execution cannot enable AI")
            if self.provider is not AIProviderSelection.DISABLED:
                raise ValueError("legacy execution requires the disabled provider")
            if self.external_data_allowed:
                raise ValueError("legacy execution cannot allow external data")
        if live_provider and self.profile is ExecutionProfile.LEGACY:
            raise ValueError("live providers require hybrid or ai-first execution")
        if self.enabled:
            if not live_provider:
                raise ValueError("enabled AI requires OpenAI or Anthropic")
            if not self.provider_model or not self.provider_model.strip():
                raise ValueError("enabled AI requires a provider_model")
            if self.provider is AIProviderSelection.OPENAI and self.reasoning_effort is None:
                raise ValueError("enabled OpenAI execution requires an explicit reasoning_effort")
            if not self.external_data_allowed:
                raise ValueError("enabled live AI requires external_data_allowed=true")
            if self.source_egress_policy is not SourceEgressPolicy.REQUIRE_EXPLICIT_APPROVAL:
                raise ValueError("enabled live AI requires explicit source-egress approval")
        elif self.external_data_allowed:
            raise ValueError("external data cannot be allowed while AI is disabled")
        openai_only = (
            self.reasoning_effort,
            self.reasoning_mode,
            self.text_verbosity,
            self.store_responses,
        )
        if (
            any(value is not None for value in openai_only)
            and self.provider is not AIProviderSelection.OPENAI
        ):
            raise ValueError("OpenAI request controls are supported only by the OpenAI provider")
        if self.provider is AIProviderSelection.DISABLED and self.provider_model is not None:
            raise ValueError("disabled provider cannot define provider_model")
        if self.phase03_workflow is not None and self.profile is not ExecutionProfile.AI_FIRST:
            raise ValueError("automatic Phase 03 AI workflow requires the ai-first profile")
        return self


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
    evidence_groups: list[EvidenceGroup]
    master_gpkg_layers: list[GpkgLayer]
    confidence_levels: list[str]
    versioning: VersioningConfig = Field(default_factory=VersioningConfig)
    phase05_survey: Phase05SurveyConfig = Field(default_factory=Phase05SurveyConfig)
    survey_area: SurveyArea | None = None
    ai: AIConfig = Field(default_factory=AIConfig)

    # Filled in by the loader; not part of the JSON document.
    base_dir: Path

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
        del deep
        values = {name: object.__getattribute__(self, name) for name in type(self).model_fields}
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
            data.pop("ai", None)
            # Additive engine capability, like ``ai``: a project that says nothing about its
            # campaign layout or its own source locations gets the previous behaviour, and the
            # legacy serialized shape is unchanged.
            data.pop("phase05_survey", None)
            # Likewise additive: a licence config declares no survey area, so the legacy shape is
            # unchanged for every project that existed before areas could nest.
            data.pop("survey_area", None)
            paths = data.get("paths")
            if isinstance(paths, dict):
                paths.pop("raw_archive", None)
                paths.pop("phase05_source", None)
                paths.pop("phase06_source", None)
                paths.pop("phase06_capture_source", None)
                paths.pop("phase06_pxrf_sources", None)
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
        elif version not in {"ai-v1", "v2"}:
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
    def phase11_magnetic_root(self) -> Path | None:
        if self.paths.phase11_magnetic_source is not None:
            return Path(self.paths.phase11_magnetic_source).expanduser()
        value = os.environ.get(PHASE11_MAGNETIC_SOURCE_ROOT_ENV)
        return Path(value).expanduser() if value else None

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
        for row in reader:
            records.append(
                InputRecord(
                    no=int(row["no"]),
                    evidence_group=row["evidence_group"].strip(),
                    filename=row["filename"].strip(),
                    file_type=row["file_type"].strip(),
                    primary_phase=row["primary_phase"].strip(),
                    methodology_action=row.get("methodology_action", "").strip(),
                    is_sidecar=row.get("is_sidecar", "").strip().lower() in _BOOL_TRUE,
                    parent_file=row.get("parent_file", "").strip(),
                    processing_role=row.get("processing_role", "").strip(),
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


def load_ai_config(config_path: Path | str) -> AIConfig:
    """Load a standalone AI execution profile without accepting project settings or secrets."""

    config_path = Path(config_path)
    if not config_path.exists():
        raise FileNotFoundError(f"AI config not found: {config_path}")
    data = load_json(config_path, label="AI config")
    if not isinstance(data, dict) or set(data) != {"ai"}:
        raise ValueError("standalone AI config must contain exactly one top-level 'ai' mapping")
    mapping = cast(dict[str, object], data)
    return AIConfig.model_validate(mapping["ai"])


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
    ai_config_path: Path | str | None = None,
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
    if ai_config_path is not None:
        config = config.model_copy(update={"ai": load_ai_config(ai_config_path)})
    # When the register is present, cross-check its group names/counts against project config so a
    # divergence between the two editable config files fails loudly at load time.
    if config.register_path.exists():
        _validate_register_groups(load_register(config.register_path), config.evidence_groups)
    return config
