"""Typed project configuration and input-register loading."""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from mining_pipeline.core.datasets.paths import portable_component as _portable_component
from mining_pipeline.core.processing_standard import lay_standard, processing_standard
from mining_pipeline.strict_json import load_json

CURRENT_CONFIG_SCHEMA_VERSION = "3.0.0"
LOCAL_CONFIG_ENV = "MINING_PIPELINE_LOCAL_CONFIG"
#: Names the licence configuration for a command not given ``--config``. No licence is assumed
#: where neither names one: one engine serves every licence.
CONFIG_ENV = "MINING_PIPELINE_CONFIG"

PROJECT_ROOT_ENV = "MINING_PIPELINE_PROJECT_ROOT"
PIPELINE_WORK_ROOT_ENV = "MINING_PIPELINE_WORK_ROOT"
RAW_ROOT_ENV = "MINING_PIPELINE_RAW_ROOT"
OUTPUT_ROOT_ENV = "MINING_PIPELINE_OUTPUT_ROOT"
WORK_ROOT_ENV = "MINING_PIPELINE_EXACT_WORK_ROOT"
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
    #: Acquired MagArrow inputs and/or delivered processed geophysics consumed by the magnetics and
    #: IP operations; one folder, or a list when the campaign is delivered in several.
    phase11_magnetic_source: Path | list[Path] | None = None
    phase11_ip_source: Path | list[Path] | None = None
    #: Gamma-ray spectrometer recordings consumed by radiometrics.process; one folder or a list.
    phase11_radiometric_source: Path | list[Path] | None = None


class RegisterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The input register: the registered inputs an operation binds by name (boundary,
    #: terrain) and the inputs `validate` checks.
    path: Path


class RawManifestConfig(BaseModel):
    """Optional manifest pinning each raw input to its canonical Drive file ID."""

    model_config = ConfigDict(extra="forbid")

    path: Path


class BoundaryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_no: int = 8
    #: The CRS of the registered boundary where its file reports none. ``None`` leaves a KML or
    #: KMZ boundary in the project's source-geographic CRS and refuses any other without a CRS.
    source_epsg: int | None = None


class EvidenceGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_no: int
    name: str
    count: int

    @field_validator("name")
    @classmethod
    def _archive_component(cls, value: str) -> str:
        return _portable_component(value)


class IpSurveyConfig(BaseModel):
    """Declared IP station references and the project's DC/IP inversion settings.

    ``inversion_settings`` are the base of every 2.5-D section and 3-D volume inversion:
    ``ip.process`` and a magnetic campaign that inverts its IP lines itself both start from
    them rather than from bare defaults. A run may refine them for its own lines (a robust
    misfit for one noisy line), and the settings each section used are recorded with it.
    ``volume_settings`` are the licence's standard for its joint 3-D models over those (a core
    cell, padding, depths of investigation), so each model's invocation declares only its lines
    and their exceptions.
    """

    model_config = ConfigDict(extra="forbid")
    source_crs: str | int | None = None
    elevation_unit: Literal["m", "ft"] = "m"
    vertical_datum: str = "unknown"
    inversion_settings: dict[str, Any] = Field(default_factory=dict)
    volume_settings: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_volume_settings(self) -> Self:
        from mining_pipeline.core.ip.contracts import Settings3D

        if self.volume_settings:
            # The 3-D block is checked on its own: the shared controls may hold 2-D values
            # (sparse norms) that a model's invocation, not the licence, restates for 3-D.
            try:
                Settings3D(**self.volume_settings)
            except TypeError as exc:
                raise ValueError(f"invalid IP volume settings: {exc}") from exc
        return self

    @field_validator("inversion_settings")
    @classmethod
    def _valid_inversion_settings(cls, value):
        from mining_pipeline.core.ip.contracts import section_settings

        try:
            section_settings(value)
        except TypeError as exc:
            raise ValueError(f"invalid IP inversion settings: {exc}") from exc
        return value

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


class ProvisionalDecisionUse(BaseModel):
    """The owner's acceptance of a licence's provisional walking surveys for decision use.

    ``accepted_on`` is the day of the decision (``YYYY-MM-DD``) and ``basis`` what it rests on;
    both are required. ``core.magnetics.decision_acceptance`` holds the rules, which the campaign
    settings and the inversion records apply too, so the declared values are the ones it returns.
    """

    model_config = ConfigDict(extra="forbid")
    accepted_on: str
    basis: str

    @model_validator(mode="before")
    @classmethod
    def _checked(cls, value):
        from mining_pipeline.core.magnetics.decision_acceptance import (
            checked_provisional_decision_use,
        )

        return checked_provisional_decision_use(value)


class FlownDecisionUse(BaseModel):
    """The owner's acceptance of a licence's flown survey for decision use while it fails the
    checks named in ``accepts`` (a drone survey flown without a base station, say), for the
    flights flown on the UTC days ``flights_from`` to ``flights_until``.

    ``accepted_on``, ``accepts``, ``flights_from``, ``flights_until`` (each day ``YYYY-MM-DD``)
    and ``basis`` are required; ``accepts`` names one or more of ``platform_compensation``,
    ``base_diurnal_coverage_complete``, ``tie_line_network_complete`` and
    ``terrain_clearance_resolved``. ``core.magnetics.decision_acceptance`` holds the rules, which
    the campaign settings and the inversion records apply too, so the declared values are the
    ones it returns.
    """

    model_config = ConfigDict(extra="forbid")
    accepted_on: str
    accepts: list[str]
    flights_from: str
    flights_until: str
    basis: str

    @model_validator(mode="before")
    @classmethod
    def _checked(cls, value):
        from mining_pipeline.core.magnetics.decision_acceptance import checked_flown_decision_use

        return checked_flown_decision_use(value)


class Acceptance(BaseModel):
    """The owner's dated declaration behind one of a flown campaign's production checks.

    ``accepted_on`` is the day of the decision (``YYYY-MM-DD``) and ``basis`` the evidence it rests
    on, both required (``core.magnetics.decision_acceptance.checked_acceptance``). The flights it
    covers are those flown on the UTC days ``flights_from`` to ``flights_until``, or every flight
    of the licence where ``licence_wide`` is true; with neither it covers every flight and the run
    names those flown after ``accepted_on``.
    """

    model_config = ConfigDict(extra="forbid")
    accepted_on: str
    basis: str
    flights_from: str | None = None
    flights_until: str | None = None
    licence_wide: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _checked(cls, value):
        from mining_pipeline.core.magnetics.decision_acceptance import checked_acceptance

        return checked_acceptance(value, "an acceptance")


class MeasuredHeadingCompensation(BaseModel):
    """A heading correction a licence measured from its own flown readings, with what it rests on
    and what it does not establish (``core.magnetics.decision_acceptance``)."""

    model_config = ConfigDict(extra="forbid")
    accepted_on: str
    east_west_nt: float
    east_west_standard_error_nt: float
    north_south_nt: float | None = None
    north_south_uncertainty_nt: float
    tolerance_nt: float
    tolerance_basis: str
    valid_from: str
    valid_until: str
    basis: str
    limits: str

    @model_validator(mode="before")
    @classmethod
    def _checked(cls, value):
        from mining_pipeline.core.magnetics.decision_acceptance import (
            checked_measured_heading_compensation,
        )

        return checked_measured_heading_compensation(value)


class NotAcquisition(BaseModel):
    """A file under the licence's magnetic campaign folders that is not acquisition, such as a
    contractor's compilation of readings that differs from the recorded ones.

    ``file`` is its path relative to a campaign root, with ``/`` between its folders, or its bare
    name, which names every file of that name; ``sha256`` is the SHA-256 of the bytes the
    declaration was made on; ``basis`` says how they were found not to be acquisition.
    ``core.magnetics.not_acquisition`` holds the rules, which the campaign settings apply too.
    """

    model_config = ConfigDict(extra="forbid")
    file: str
    sha256: str
    basis: str

    @model_validator(mode="before")
    @classmethod
    def _checked(cls, value):
        from mining_pipeline.core.magnetics.not_acquisition import checked_entry

        return checked_entry(value)


class BaseStation(BaseModel):
    """Where a licence's base magnetometer stood, which sets the diurnal correction's datum.

    ``fixed`` says it stood at one place for the whole survey, so every base record measures the
    same steady field and one datum serves them all: ``datum_nt``, or unset the median of the
    records' own medians. A station moved between records (Nergui Undur's medians span 411 nT)
    is not fixed, and each record is then measured against its own median. ``basis`` says how
    that was established.
    """

    model_config = ConfigDict(extra="forbid")
    fixed: bool
    datum_nt: float | None = None
    basis: str

    @model_validator(mode="after")
    def _stated(self) -> Self:
        if not self.basis.strip():
            raise ValueError("a base_station declaration needs its basis")
        if self.datum_nt is not None and not (self.fixed and 0 < self.datum_nt < 1e6):
            raise ValueError("a base station datum is a positive field in nT, for a fixed station")
        return self


class MagneticSurveyConfig(BaseModel):
    """Facts about a licence's magnetic source records that every magnetic campaign must apply.

    ``base_record_dates`` maps a base record's file name to the ISO day it was recorded on, for a
    GSM-19 record whose header kept the day before; ``base_record_dates_basis`` says how that
    was established. ``delivered_table_columns`` says which columns of the contractor's processed
    tables hold what (``core.magnetics.delivered_columns.ROLES``: the raw and diurnal-corrected
    fields, the position, time and line), for names the diurnal-correction comparison does not
    recognise. ``not_acquisition`` names the files under the campaign folders that are not
    acquisition (``NotAcquisition``), which discovery reads as nothing while each holds the bytes
    it was declared on. They describe the delivered files, not a processing choice.

    ``provisional_decision_use`` is the owner's acceptance of the licence's walking surveys for
    decision use while their campaigns are provisional (``PROVISIONAL_NON_SCORING``). The
    campaigns keep their status; the records of their walked blocks carry the acceptance, and
    those models are then judged on their fit and depth of investigation alone. A flown block's
    record never carries it.

    ``flown_decision_use`` is the owner's acceptance of the licence's flown survey for decision
    use while its campaign is provisional for the failing production checks it names, and its
    tie-line network incomplete where it names that, for the flights of the days it names
    (``FlownDecisionUse``). The campaign keeps its status; the records of its flown blocks carry
    the acceptance beside every production check's result, the network's completeness and the
    days of the campaign's flights, and a model is judged on its fit and depth of investigation
    alone only where every check that failed is one it names and every flight was flown within
    its days. A walked block's record never carries it.

    ``base_station`` says whether the base magnetometer stood at one place for the whole survey
    (``BaseStation``), which decides the datum the diurnal correction measures each base record
    against.

    ``sensor_qaqc_acceptance``, ``vertical_reference_acceptance`` and ``short_line_acceptance``
    are the owner's dated declarations (``Acceptance``) that the flown survey's sensor QA/QC and
    vertical reference were validated, and that its lines shorter than the production rule are
    accepted. ``measured_heading_compensation`` is a heading correction measured from the
    survey's own readings (``MeasuredHeadingCompensation``), which the campaign applies and
    checks against its own lines; it is never taken for vendor-validated compensation.

    Each of those fields is a campaign setting of the same name (``base_station`` gives the
    ``base_station_*`` settings). They belong to the licence, so they are declared once here
    (and reach a survey area through ``extends``) instead of in each invocation, and
    ``magnetics.process`` refuses an invocation that sets any of them itself.

    ``inversion_settings``, ``ground_settings`` and ``airborne_settings`` are the standard of
    the licence's magnetic processing and inversions: campaign settings that every
    ``magnetics.process`` run starts from, the second and third laid over the first for the
    walked and the flown blocks. The processing standard (``processing_standard``) fills them, so
    a licence states only the values it changes, each with its reason under
    ``standard_exceptions``; an invocation may refine the first for its own run with reasons of
    its own (``standard_settings``). None of them may hold a licence fact.
    """

    model_config = ConfigDict(extra="forbid")
    base_record_dates: dict[str, str] = Field(default_factory=dict)
    base_record_dates_basis: str = ""
    delivered_table_columns: dict[str, str | list[str]] = Field(default_factory=dict)
    # Left out of the dump while empty, so the identity of a licence that declares no file is the
    # one it had before the declaration could be made.
    not_acquisition: list[NotAcquisition] = Field(
        default_factory=list, exclude_if=lambda entries: not entries
    )
    provisional_decision_use: ProvisionalDecisionUse | None = None
    flown_decision_use: FlownDecisionUse | None = None
    sensor_qaqc_acceptance: Acceptance | None = None
    vertical_reference_acceptance: Acceptance | None = None
    short_line_acceptance: Acceptance | None = None
    measured_heading_compensation: MeasuredHeadingCompensation | None = None
    base_station: BaseStation | None = None
    inversion_settings: dict[str, Any] = Field(default_factory=dict)
    ground_settings: dict[str, Any] = Field(default_factory=dict)
    airborne_settings: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_declarations(self):
        from mining_pipeline.core.magnetics.delivered_columns import checked_table_columns
        from mining_pipeline.core.magnetics.not_acquisition import checked_not_acquisition
        from mining_pipeline.core.magnetics.record_dates import checked_base_record_dates

        checked_base_record_dates(self.base_record_dates, self.base_record_dates_basis)
        checked_table_columns(self.delivered_table_columns)
        checked_not_acquisition(entry.model_dump() for entry in self.not_acquisition)
        self._valid_standard()
        return self

    def _valid_standard(self) -> None:
        from mining_pipeline.core.magnetics.contracts import (
            NOT_PER_KIND,
            CampaignSettings,
            MagneticCampaignError,
        )

        facts = sorted(set(self.inversion_settings) & NOT_PER_KIND)
        if facts:
            raise ValueError(
                f"magnetic inversion_settings cannot hold licence facts: {', '.join(facts)}"
            )
        for kind in ("ground", "airborne"):
            twice = sorted(set(self.inversion_settings) & set(getattr(self, f"{kind}_settings")))
            if twice:
                raise ValueError(
                    f"{', '.join(twice)} set in both inversion_settings and {kind}_settings; a "
                    "value differs by kind of survey or is common, not both"
                )
        try:
            CampaignSettings(
                target_epsg=3857,
                **self.inversion_settings,
                ground_settings=self.ground_settings,
                airborne_settings=self.airborne_settings,
            )
        except (MagneticCampaignError, TypeError) as exc:
            raise ValueError(f"invalid magnetic settings: {exc}") from exc

    def campaign_settings(self) -> dict[str, object]:
        """The licence's facts and per-kind standard as campaign settings, which every run takes
        as declared; ``inversion_settings`` lie under a run's own settings instead."""

        settings: dict[str, object] = {}
        if self.base_record_dates:
            settings["base_record_dates"] = dict(self.base_record_dates)
            settings["base_record_dates_basis"] = self.base_record_dates_basis
        if self.delivered_table_columns:
            settings["delivered_table_columns"] = dict(self.delivered_table_columns)
        if self.not_acquisition:
            settings["not_acquisition"] = [entry.model_dump() for entry in self.not_acquisition]
        for name in (
            "provisional_decision_use",
            "flown_decision_use",
            "sensor_qaqc_acceptance",
            "vertical_reference_acceptance",
            "short_line_acceptance",
            "measured_heading_compensation",
        ):
            declared = getattr(self, name)
            if declared is not None:
                settings[name] = declared.model_dump()
        if self.base_station is not None:
            settings.update(
                base_station_fixed=self.base_station.fixed,
                base_station_datum_nt=self.base_station.datum_nt,
                base_station_basis=self.base_station.basis,
            )
        if self.ground_settings:
            settings["ground_settings"] = dict(self.ground_settings)
        if self.airborne_settings:
            settings["airborne_settings"] = dict(self.airborne_settings)
        return settings


class ProjectConfig(BaseModel):
    """Fully-validated project configuration.

    ``config_dir`` is the directory the JSON was loaded from; relative paths in the
    config resolve against ``base_dir`` (the repo root, parent of ``config/``).
    """

    model_config = ConfigDict(
        extra="forbid", validate_assignment=True, revalidate_instances="always"
    )

    schema_version: Literal["3.0.0"] = CURRENT_CONFIG_SCHEMA_VERSION
    project: ProjectMeta
    crs: CRSConfig
    paths: PathsConfig
    input_register: RegisterConfig
    raw_manifest: RawManifestConfig | None = None
    boundary: BoundaryConfig
    evidence_groups: list[EvidenceGroup]
    survey_area: SurveyArea | None = None
    ip_survey: IpSurveyConfig = Field(default_factory=IpSurveyConfig)
    magnetic_survey: MagneticSurveyConfig = Field(default_factory=MagneticSurveyConfig)
    #: The values of the processing standard (``processing_standard``) this licence changes, by
    #: dotted path (``ip_survey.inversion_settings.max_iterations``), each with its reason.
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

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
    def cache_root(self) -> Path:
        """Content-addressed caches shared by a licence and every survey area inside it.

        A cache entry is keyed by the content of what it was made from and of the code that made
        it, never by the configuration that asked for it. Under a pipeline work root a survey
        area's runs sit beneath its licence's directory (`storage_path`), so the cache sits beside
        the licence's runs and the licence and all its areas reuse one another's entries. An exact
        work root or project root names one area's workspace alone and keeps the cache beside
        its runs, as does a configured `runs_root`, which the areas inherit from the licence.
        """

        if not os.environ.get(WORK_ROOT_ENV) and not os.environ.get(PROJECT_ROOT_ENV):
            base = os.environ.get(PIPELINE_WORK_ROOT_ENV)
            if base:
                return Path(base).expanduser() / self.project.storage_slug / "work" / "cache"
        return self.runs_root.parent / "cache"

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
    def phase11_radiometric_roots(self) -> tuple[Path, ...]:
        """Every configured gamma-ray spectrometry source folder, in declaration order."""

        configured = self.paths.phase11_radiometric_source
        if configured is None:
            return ()
        items = configured if isinstance(configured, list) else [configured]
        return tuple(Path(item).expanduser() for item in items)

    @property
    def phase11_ip_roots(self) -> tuple[Path, ...]:
        configured = self.paths.phase11_ip_source
        if configured is None:
            return self.phase11_magnetic_roots
        items = configured if isinstance(configured, list) else [configured]
        return tuple(self._resolve(Path(item).expanduser()) for item in items)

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


def apply_processing_standard(
    document: Mapping[str, Any], standard: Mapping[str, Any]
) -> dict[str, Any]:
    """``document`` (a licence or survey-area config) laid over the standard's area sections
    (``core.processing_standard.lay_standard``): each section's settings blocks
    (``ip_survey.inversion_settings`` and the like) start from the standard's, and the licence
    adds what only it can know, changing a standard value only under ``standard_exceptions``
    with its reason."""

    return lay_standard(document, standard, label="config")


def standard_settings(
    declared: Mapping[str, Any],
    invocation: Mapping[str, Any],
    exceptions: Mapping[str, Any],
    *,
    path: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    """A run's settings: its invocation's laid over the licence's ``declared`` standard block,
    whose dotted path is ``path`` (``magnetic_survey.inversion_settings``).

    An invocation may refine the standard for its own run, as a licence may, but only with a
    reason: each value it changes needs ``exceptions`` to name ``<path>.<key>``, and an exception
    naming a value the invocation leaves alone is refused. Values the standard does not hold
    (where a run writes, how many threads it uses) need none. Returns the settings and the
    exceptions they used, which the run records beside them."""

    reasons = {str(key): value for key, value in dict(exceptions or {}).items()}
    used: dict[str, str] = {}
    for key, value in invocation.items():
        name = f"{path}.{key}"
        if key in declared and value != declared[key]:
            reason = reasons.get(name)
            if not (isinstance(reason, str) and reason.strip()):
                raise ValueError(
                    f"{key} is {value!r} where the licence's standard sets {declared[key]!r}; "
                    f"name {name} under the invocation's standard_exceptions with its reason"
                )
            used[name] = reason.strip()
    stale = sorted(set(reasons) - set(used))
    if stale:
        raise ValueError(f"standard_exceptions name values the invocation does not change: {stale}")
    return {**declared, **invocation}, used


def load_config(
    config_path: Path | str,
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
    data = apply_processing_standard(data, processing_standard()["area"])

    data["base_dir"] = _repository_base_dir(config_path)
    config = ProjectConfig.model_validate(data)
    # When the register is present, cross-check its group names/counts against project config so a
    # divergence between the two editable config files fails loudly at load time.
    if config.register_path.exists():
        _validate_register_groups(load_register(config.register_path), config.evidence_groups)
    return config
