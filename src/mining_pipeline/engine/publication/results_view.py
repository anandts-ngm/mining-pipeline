"""Atomic, human-facing results assembled from a coherent sealed pipeline chain."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    canonical_relative_path,
    has_symlink_component,
    require_regular_file_under,
)
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.core.spatial.vrt_mosaic import VrtMosaicError, copy_vrt_rebased
from mining_pipeline.engine.phase_registry import PHASE_SPECS
from mining_pipeline.engine.storage.run_storage import (
    RUN_LAYOUT_VERSION,
    SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS,
    ResolvedSourcePhase,
    RunStorageError,
    SourcePhaseBinding,
    resolve_source_phase,
    validate_run_id,
)
from mining_pipeline.products.qgis_project import copy_qgz_rebased

RESULTS_VIEW_FORMAT_VERSION = "1.3.0"
RESULTS_SUMMARY_NAME = "run-summary.json"
RESULTS_LATEST_NAME = "latest"
RESULTS_PHASE_DIRS = {
    spec.id: spec.results_dir for spec in PHASE_SPECS if spec.results_dir is not None
}


def _required_results_spine() -> tuple[str, ...]:
    """Derive the mandatory decision spine from the registered Phase 99 dependencies."""

    specs = {spec.id: spec for spec in PHASE_SPECS}
    required = {"99"}
    pending = ["99"]
    while pending:
        phase_id = pending.pop()
        for predecessor in specs[phase_id].required_predecessors:
            if predecessor not in required:
                required.add(predecessor)
                pending.append(predecessor)
    return tuple(spec.id for spec in PHASE_SPECS if spec.id in required)


RESULTS_REQUIRED_SPINE = _required_results_spine()
_DATA_SUFFIXES = frozenset({".gpkg", ".tif", ".vrt"})
_PROJECT_SUFFIXES = frozenset({".qgz"})
_PHASE99_OPERATOR_PATTERNS = (
    "02_GIS_GPKG_QGIS_QField/Master_GeoPackage/*Final_Exploration_Master*.gpkg",
    "02_GIS_GPKG_QGIS_QField/Master_GeoPackage/*Final_Master_Layer_Register*.xlsx",
    "02_GIS_GPKG_QGIS_QField/QGIS_Project/*Final_Exploration_Master*.qgz",
    "04_Drone_LiDAR_Orthomosaic_PointCloud/*Drone_DTM_EPSG*.tif",
    "07_Target_Ranking_and_Decision_Matrix/*Final_Target_Ranking_Table*.xlsx",
    "07_Target_Ranking_and_Decision_Matrix/*Go_NoGo_Decision_Log*.xlsx",
    "08_Follow_Up_Work_Plans/*FollowUp_Work_Plan*.docx",
    "08_Follow_Up_Work_Plans/*Scout_Drilling_Proposal*.docx",
    "09_Final_Report_Package/*Integrated_Interpretation_Report*.docx",
    "09_Final_Report_Package/*Integrated_Geology_Geochemistry_Alteration_Map*.pdf",
    "09_Final_Report_Package/*Final_Package_Summary*.docx",
    "09_Final_Report_Package/*Final_Executive_Summary*.docx",
    "09_Final_Report_Package/*Final_Deliverables_README*.txt",
    "09_Final_Report_Package/*Final_Acceptance_Checklist*.xlsx",
    "09_Final_Report_Package/*Final_QAQC_Log*.xlsx",
    "*Final_Metadata_Register*.xlsx",
    "*Final_File_Inventory*.xlsx",
    "*Final_Deliverables_Checksum_SHA256*.txt",
)

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ResultsViewError(RuntimeError):
    """A curated results view cannot be assembled without losing provenance."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        revalidate_instances="always",
        allow_inf_nan=False,
    )

    @classmethod
    def model_construct(
        cls,
        _fields_set: set[str] | None = None,
        **values: object,
    ) -> Self:
        del _fields_set, values
        raise TypeError("model_construct is unsupported; use validated construction")


class ResultsFile(_StrictModel):
    phase_id: str | None
    origin: Literal["pipeline-output", "review-package", "integrated-project", "imagery-refresh"]
    source_run_id: NonEmpty | None = None
    path: str
    sha256: Sha256
    size_bytes: int = Field(ge=0)
    source_path: NonEmpty
    source_sha256: Sha256
    source_size_bytes: int = Field(ge=0)
    transformation: Literal["qgz-rebase-v1", "vrt-rebase-v1"] | None = None

    @field_validator("phase_id")
    @classmethod
    def _known_phase(cls, value: str | None) -> str | None:
        if value is not None and value not in RESULTS_PHASE_DIRS:
            raise ValueError("results file phase is outside the registered workflow")
        return value

    @field_validator("path", "source_path")
    @classmethod
    def _portable_path(cls, value: str) -> str:
        return canonical_relative_path(value)

    @field_validator("source_run_id")
    @classmethod
    def _safe_source_run_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return validate_run_id(value)
        except RunStorageError as exc:
            raise ValueError("results file source run identity is unsafe") from exc

    @model_validator(mode="after")
    def _coherent_origin(self) -> ResultsFile:
        if (self.phase_id is None) != (self.origin == "integrated-project"):
            raise ValueError("only the integrated project may omit a phase identity")
        if self.origin == "imagery-refresh" and self.source_run_id is not None:
            raise ValueError("an imagery refresh must not claim to be a phase execution")
        return self


class ResultsPhase(_StrictModel):
    phase_id: str
    source_run_id: NonEmpty
    execution_mode: ExecutionMode
    gate_status: Literal["go", "no-go", "blocked"]
    gate_provisional: bool
    human_review_or_qaqc_pending: bool
    output_count: int = Field(ge=1)

    @field_validator("phase_id")
    @classmethod
    def _known_phase(cls, value: str) -> str:
        if value not in RESULTS_PHASE_DIRS:
            raise ValueError("results phase is outside the registered workflow")
        return value


class _ResultsViewIdentity(_StrictModel):
    format_version: Literal["1.1.0", "1.2.0", "1.3.0", "1.4.0"] = RESULTS_VIEW_FORMAT_VERSION
    project_name: NonEmpty
    source_run_id: NonEmpty
    source_run_manifest_sha256: Sha256
    source_finished_at: datetime
    phases: tuple[ResultsPhase, ...] = Field(min_length=1)
    files: tuple[ResultsFile, ...] = Field(min_length=1)
    review_project_source_sha256: Sha256 | None = None
    review_package_ids: tuple[Sha256, ...] = ()

    @model_validator(mode="after")
    def _coherent_view(self) -> _ResultsViewIdentity:
        validate_run_id(self.source_run_id)
        if self.source_finished_at.tzinfo is None or self.source_finished_at.utcoffset() is None:
            raise ValueError("results source completion time must be timezone-aware")
        phase_ids = tuple(item.phase_id for item in self.phases)
        if phase_ids != tuple(sorted(set(phase_ids))):
            raise ValueError("results phases must be unique and ordered")
        paths = tuple(item.path for item in self.files)
        if paths != tuple(sorted(set(paths))):
            raise ValueError("results file paths must be unique and ordered")
        counts = {
            phase.phase_id: sum(file.phase_id == phase.phase_id for file in self.files)
            for phase in self.phases
        }
        file_phase_ids = {file.phase_id for file in self.files if file.phase_id is not None}
        if not file_phase_ids <= set(phase_ids):
            raise ValueError("results files reference a phase absent from the phase inventory")
        if any(phase.output_count != counts[phase.phase_id] for phase in self.phases):
            raise ValueError("results phase output count is inconsistent")
        phase_runs = {phase.phase_id: phase.source_run_id for phase in self.phases}
        for file in self.files:
            if file.origin == "imagery-refresh" and self.format_version != "1.4.0":
                raise ValueError("imagery refresh provenance requires results format 1.4.0")
            if (
                self.format_version in {"1.3.0", "1.4.0"}
                and file.source_run_id is None
                and file.origin != "imagery-refresh"
            ):
                raise ValueError("results file source run identity is required")
            if file.source_run_id is None:
                continue
            if PurePosixPath(file.source_path).parts[0] != file.source_run_id:
                raise ValueError("results file source path contradicts its source run")
            if (
                file.origin == "pipeline-output"
                and file.phase_id is not None
                and phase_runs.get(file.phase_id) != file.source_run_id
            ):
                raise ValueError("pipeline result source run contradicts its phase provenance")
        has_review = any(file.phase_id is None for file in self.files)
        if has_review != (self.review_project_source_sha256 is not None):
            raise ValueError("results review-project identity is incomplete")
        if self.review_package_ids != tuple(sorted(set(self.review_package_ids))):
            raise ValueError("results review-package identities must be unique and ordered")
        has_package_files = any(file.origin == "review-package" for file in self.files)
        if has_package_files != bool(self.review_package_ids):
            raise ValueError("results review-package inventory is incomplete")
        return self


class ResultsViewManifest(_ResultsViewIdentity):
    view_id: Sha256
    #: Where this area's deliverables sit beneath a storage root, as a relative POSIX path:
    #: ``buduunkhad`` for a licence, ``nergui_undur/sant`` for a survey area inside one.
    #:
    #: Deliberately outside the sealed identity. ``view_id`` answers "is this the same view",
    #: and the same curated bytes delivered to a local mirror and to Drive are the same view -
    #: the destination is not part of what it is. Including it also silently invalidated every
    #: manifest written before nesting existed, because their view_id was computed without it.
    storage_path: NonEmpty | None = None

    @model_validator(mode="after")
    def _sealed_identity(self) -> ResultsViewManifest:
        identity = _ResultsViewIdentity.model_validate(
            self.model_dump(mode="python", exclude={"view_id", "storage_path"})
        )
        if self.view_id != _view_identity_sha256(identity):
            raise ValueError("results view identity is invalid")
        return self

    @classmethod
    def create(cls, **values: object) -> ResultsViewManifest:
        declared = values.pop("storage_path", None)
        storage_path = str(declared) if declared is not None else None
        identity = _ResultsViewIdentity.model_validate(values)
        return cls(
            **identity.model_dump(mode="python"),
            view_id=_view_identity_sha256(identity),
            storage_path=storage_path,
        )


def _view_identity_sha256(identity: _ResultsViewIdentity) -> str:
    payload = identity.model_dump(mode="python")
    if identity.format_version in {"1.1.0", "1.2.0"}:
        payload["files"] = tuple(
            {key: value for key, value in item.items() if key != "source_run_id"}
            for item in cast(tuple[dict[str, object], ...], payload["files"])
        )
    return sha256_value(payload)


class ResultsViewResult(_StrictModel):
    root: Path
    manifest: ResultsViewManifest
    created: bool


@dataclass(frozen=True)
class ResultsRunSelection:
    """The strongest coherent results chain declared by one project run history."""

    run_id: str
    finished_at: datetime
    phase_ids: tuple[str, ...]
    full_chain: bool


def verify_results_view(root: Path) -> ResultsViewManifest:
    """Revalidate one complete curated-results tree and return its sealed identity."""

    resolved = _resolved_root(root, "curated results view")
    manifest = _load_results_manifest(resolved / RESULTS_SUMMARY_NAME)
    _verify_view(resolved, manifest)
    return manifest


@dataclass(frozen=True)
class _PlannedResult:
    source: Path
    destination: Path
    phase_id: str
    source_run_id: str
    source_path: str
    origin: Literal["pipeline-output"]


@dataclass(frozen=True)
class _DeclaredPhaseSource:
    phase_id: str
    source_run_id: str
    expected_binding: SourcePhaseBinding | None
    depth: int


def _declared_results_phase_sources(
    runs_root: Path,
    *,
    run_id: str,
    run_manifest: dict[str, object],
    root_completed: tuple[str, ...] | None = None,
) -> tuple[_DeclaredPhaseSource, ...]:
    """Resolve lineage precedence from manifests without opening sealed artifacts.

    A phase named directly by the terminal run outranks an incidental earlier copy of that phase
    produced alongside one of its predecessors. Conflicting assignments at the same lineage
    depth remain an error because neither has stronger provenance.
    """

    selected: dict[str, _DeclaredPhaseSource] = {}
    expanded_depth: dict[str, int] = {}
    pending: list[tuple[str, dict[str, object], int, tuple[str, ...] | None]] = [
        (run_id, run_manifest, 0, root_completed)
    ]

    def retain(candidate: _DeclaredPhaseSource) -> None:
        previous = selected.get(candidate.phase_id)
        if previous is None or candidate.depth < previous.depth:
            selected[candidate.phase_id] = candidate
            return
        if candidate.depth > previous.depth:
            return
        if candidate.source_run_id != previous.source_run_id:
            raise ResultsViewError(
                f"Phase {candidate.phase_id} has conflicting source runs at the same lineage depth"
            )
        if (
            previous.expected_binding is not None
            and candidate.expected_binding is not None
            and previous.expected_binding != candidate.expected_binding
        ):
            raise ResultsViewError(
                f"Phase {candidate.phase_id} has conflicting source bindings in the declared "
                "results chain"
            )

    while pending:
        current_run_id, current, depth, completed_override = pending.pop(0)
        previous_depth = expanded_depth.get(current_run_id)
        if previous_depth is not None and previous_depth <= depth:
            continue
        expanded_depth[current_run_id] = depth
        completed = (
            completed_override if completed_override is not None else _completed_phase_ids(current)
        )
        for phase_id in completed:
            retain(
                _DeclaredPhaseSource(
                    phase_id=phase_id,
                    source_run_id=current_run_id,
                    expected_binding=None,
                    depth=depth,
                )
            )
        for binding in _source_phase_bindings(current):
            if binding.phase_id not in RESULTS_PHASE_DIRS or binding.phase_id in completed:
                continue
            retain(
                _DeclaredPhaseSource(
                    phase_id=binding.phase_id,
                    source_run_id=binding.source_run_id,
                    expected_binding=binding,
                    depth=depth,
                )
            )
            source = _load_run_manifest(
                runs_root / binding.source_run_id / "run_manifest.json",
                run_id=binding.source_run_id,
            )
            if binding.phase_id not in _completed_phase_ids(source):
                raise ResultsViewError(
                    f"declared source run does not contain Phase {binding.phase_id}"
                )
            pending.append((binding.source_run_id, source, depth + 1, None))
    return tuple(selected[phase_id] for phase_id in RESULTS_PHASE_DIRS if phase_id in selected)


def _resolve_results_phase_closure(
    runs_root: Path,
    *,
    run_id: str,
    run_manifest: dict[str, object],
    completed: tuple[str, ...],
) -> tuple[ResolvedSourcePhase, ...]:
    """Resolve completed phases and every transitive predecessor their products reference."""

    resolved: list[ResolvedSourcePhase] = []
    for source in _declared_results_phase_sources(
        runs_root,
        run_id=run_id,
        run_manifest=run_manifest,
        root_completed=completed,
    ):
        phase = resolve_source_phase(
            runs_root,
            source.phase_id,
            source.source_run_id,
            require_advance=False,
            require_qaqc_passed=True,
        )
        if source.expected_binding is not None and phase.binding != source.expected_binding:
            raise ResultsViewError(
                f"source Phase {source.phase_id} binding changed before curation"
            )
        resolved.append(phase)
    return tuple(resolved)


def _declared_results_phase_closure(
    runs_root: Path,
    *,
    run_id: str,
    run_manifest: dict[str, object],
) -> tuple[str, ...]:
    """Read the declared transitive phase graph without opening every sealed artifact."""

    return tuple(
        source.phase_id
        for source in _declared_results_phase_sources(
            runs_root,
            run_id=run_id,
            run_manifest=run_manifest,
        )
    )


def _selection_score(selection: ResultsRunSelection) -> tuple[int, int, int, float]:
    phases = set(selection.phase_ids)
    prefix = 0
    for phase_id in RESULTS_REQUIRED_SPINE:
        if phase_id not in phases:
            break
        prefix += 1
    if selection.full_chain:
        return (1, 0, 0, selection.finished_at.timestamp())
    return (
        0,
        prefix,
        len(selection.phase_ids),
        selection.finished_at.timestamp(),
    )


def select_results_run(
    runs_root: Path,
    *,
    preferred_run_id: str | None = None,
) -> ResultsRunSelection:
    """Select the newest finalized chain, or the strongest partial chain if none exists.

    A just-finished partial rerun must not replace a previously sealed full-chain delivery.
    Candidate discovery reads only manifests; the selected chain is still strictly verified by
    :func:`materialize_results_view` before any existing view is replaced.
    """

    runs = _resolved_root(runs_root, "runs root")
    preferred = validate_run_id(preferred_run_id) if preferred_run_id is not None else None
    candidates: list[ResultsRunSelection] = []
    for directory in runs.iterdir():
        if not directory.is_dir() or directory.is_symlink():
            continue
        try:
            candidate_run_id = validate_run_id(directory.name)
            data = _load_run_manifest(
                directory / "run_manifest.json",
                run_id=candidate_run_id,
            )
            phase_ids = _declared_results_phase_closure(
                runs,
                run_id=candidate_run_id,
                run_manifest=data,
            )
            if not phase_ids:
                continue
            candidates.append(
                ResultsRunSelection(
                    run_id=candidate_run_id,
                    finished_at=_finished_at(data),
                    phase_ids=phase_ids,
                    full_chain=set(RESULTS_REQUIRED_SPINE) <= set(phase_ids),
                )
            )
        except (OSError, ResultsViewError, RunStorageError, ValueError):
            continue
    if preferred is not None and not any(item.run_id == preferred for item in candidates):
        raise ResultsViewError(f"preferred results run is not a complete sealed run: {preferred}")
    if not candidates:
        raise ResultsViewError("no complete sealed run is available for results")
    return max(
        candidates,
        key=lambda item: (_selection_score(item), int(item.run_id == preferred)),
    )


def materialize_results_view(
    *,
    project_name: str,
    storage_path: str | None = None,
    raw_root: Path,
    output_root: Path,
    runs_root: Path,
    results_root: Path,
    run_id: str,
    view_path: str = RESULTS_LATEST_NAME,
    preserved_drone_root: Path | None = None,
) -> ResultsViewResult:
    """Create or verify one results view from the coherent lineage of a sealed run."""

    run_id = validate_run_id(run_id)
    raw = _resolved_root(raw_root, "raw root")
    output = _resolved_root(
        output_root,
        "compatibility output root",
        require_existing=False,
    )
    runs = _resolved_root(runs_root, "runs root")
    results = _resolved_root(results_root, "results root", require_existing=False)
    _reject_overlap(
        ("raw root", raw),
        ("compatibility output root", output),
        ("runs root", runs),
        ("results root", results),
    )
    results.mkdir(parents=True, exist_ok=True)
    try:
        relative_view = canonical_relative_path(view_path)
    except ValueError as exc:
        raise ResultsViewError(f"results view path is unsafe: {view_path!r}") from exc
    manifest_path = runs / run_id / "run_manifest.json"
    data = _load_run_manifest(manifest_path, run_id=run_id)
    completed = _completed_phase_ids(data)
    if not completed:
        raise ResultsViewError("source run has no complete registered phase outputs")

    try:
        resolved = _resolve_results_phase_closure(
            runs,
            run_id=run_id,
            run_manifest=data,
            completed=completed,
        )
    except RunStorageError as exc:
        raise ResultsViewError(f"completed source phase is not strictly resolvable: {exc}") from exc
    latest = results.joinpath(*PurePosixPath(relative_view).parts)
    if has_symlink_component(latest.absolute()):
        raise ResultsViewError(f"results view must not use a symlink: {latest}")
    latest.parent.mkdir(parents=True, exist_ok=True)
    staging = latest.parent / f".{latest.name}-staging-{uuid.uuid4().hex}"
    backup = latest.parent / f".{latest.name}-previous-{uuid.uuid4().hex}"
    staging.mkdir()
    try:
        plans = list(_artifact_targets(resolved, runs_root=runs, staging=staging))
        all_plans = list(plans)
        preserved: tuple[ResultsFile, ...] = ()
        drone_aliases: dict[Path, Path] = {}
        if preserved_drone_root is None and latest.is_dir():
            current = _load_results_manifest(latest / RESULTS_SUMMARY_NAME)
            current_drone = next(
                (phase for phase in current.phases if phase.phase_id == "05"), None
            )
            bound_drone = next(
                (phase for phase in resolved if phase.binding.phase_id == "05"), None
            )
            if (
                current_drone is not None
                and bound_drone is not None
                and current_drone.source_run_id == bound_drone.binding.source_run_id
                and any(file.origin == "imagery-refresh" for file in current.files)
            ):
                preserved_drone_root = latest
        if preserved_drone_root is not None:
            from mining_pipeline.engine.storage.results_preservation import (
                copy_drone_view,
                drone_source_aliases,
                drone_view,
            )

            bound_drone = next(
                (phase for phase in resolved if phase.binding.phase_id == "05"), None
            )
            if bound_drone is None:
                raise ResultsViewError(
                    "preserved drone imagery requires a bound Phase 05 terrain run"
                )
            _, preserved = drone_view(preserved_drone_root, bound_drone.binding.source_run_id)
            original_sources = tuple(plan.source for plan in plans if plan.phase_id == "05")
            aliases = drone_source_aliases(original_sources, preserved_drone_root, preserved)
            drone_aliases = {
                source: staging / target.relative_to(preserved_drone_root.resolve())
                for source, target in aliases.items()
            }
            drone_aliases.update(
                {
                    (preserved_drone_root / file.path).resolve(): staging / file.path
                    for file in preserved
                }
            )
            plans = [plan for plan in plans if plan.phase_id != "05"]
            copy_drone_view(preserved_drone_root, staging, preserved)
        source_targets = _validate_plans(plans, staging=staging)
        source_targets.update(drone_aliases)
        # Rebasing resolves a project's datasources wherever the project points; copying reads only
        # the sealed run copy. The aliases belong to the first and must never widen the second.
        rebase_targets = {
            **source_targets,
            **_compatibility_root_aliases(
                all_plans,
                runs_root=runs,
                output_root=output,
                source_targets=source_targets,
            ),
        }
        files = _copy_artifacts(plans, staging=staging, source_targets=rebase_targets)
        files.extend(preserved)
        phase_records = tuple(
            ResultsPhase(
                phase_id=phase.binding.phase_id,
                source_run_id=phase.binding.source_run_id,
                execution_mode=phase.execution_mode,
                gate_status=cast(
                    Literal["go", "no-go", "blocked"],
                    phase.gate_status,
                ),
                gate_provisional=phase.gate_provisional,
                human_review_or_qaqc_pending=phase.qaqc_pending,
                output_count=sum(item.phase_id == phase.binding.phase_id for item in files),
            )
            for phase in resolved
        )
        manifest = ResultsViewManifest.create(
            format_version="1.4.0" if preserved else "1.3.0",
            project_name=project_name,
            storage_path=storage_path,
            source_run_id=run_id,
            source_run_manifest_sha256=sha256_file(manifest_path),
            source_finished_at=_finished_at(data),
            phases=phase_records,
            files=tuple(sorted(files, key=lambda item: item.path)),
            review_project_source_sha256=None,
            review_package_ids=(),
        )
        (staging / RESULTS_SUMMARY_NAME).write_text(
            manifest.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        _verify_view(staging, manifest)
        if latest.exists():
            existing = _load_results_manifest(latest / RESULTS_SUMMARY_NAME)
            if existing == manifest:
                _verify_view(latest, existing)
                shutil.rmtree(staging)
                return ResultsViewResult(root=latest, manifest=existing, created=False)
            os.replace(latest, backup)
        try:
            os.replace(staging, latest)
        except Exception:
            if backup.exists() and not latest.exists():
                os.replace(backup, latest)
            raise
        if backup.exists():
            shutil.rmtree(backup)
        return ResultsViewResult(root=latest, manifest=manifest, created=True)
    except (ArtifactSealError, OSError, RunStorageError, ValueError, VrtMosaicError) as exc:
        raise ResultsViewError(str(exc)) from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging)
        if backup.exists() and latest.exists():
            shutil.rmtree(backup)


def _artifact_targets(
    phases: tuple[ResolvedSourcePhase, ...],
    *,
    runs_root: Path,
    staging: Path,
) -> tuple[_PlannedResult, ...]:
    plans: list[_PlannedResult] = []
    for phase in phases:
        phase_id = phase.binding.phase_id
        run_directory = runs_root / phase.binding.source_run_id
        for artifact in phase.output_artifacts:
            relative = PurePosixPath(artifact.path).relative_to("phases", phase_id).as_posix()
            if not _include_pipeline_result(phase_id, relative):
                continue
            source = require_regular_file_under(
                run_directory,
                run_directory / Path(artifact.path),
                description="curated results source",
            )
            category = _category(source)
            destination = staging / RESULTS_PHASE_DIRS[phase_id] / category / source.name
            plans.append(
                _PlannedResult(
                    source=source,
                    destination=destination,
                    phase_id=phase_id,
                    source_run_id=phase.binding.source_run_id,
                    source_path=source.relative_to(runs_root).as_posix(),
                    origin="pipeline-output",
                )
            )
    return tuple(plans)


def _include_pipeline_result(phase_id: str, relative: str) -> bool:
    if phase_id != "99":
        return True
    path = PurePosixPath(relative)
    return any(path.match(pattern) for pattern in _PHASE99_OPERATOR_PATTERNS)


def _compatibility_root_aliases(
    plans: list[_PlannedResult],
    *,
    runs_root: Path,
    output_root: Path,
    source_targets: dict[Path, Path],
) -> dict[Path, Path]:
    """Also key each curated artifact by the compatibility output-root path of the same product.

    A phase project may reference an earlier phase's deliverable - Phase 02's workspace opens on
    the Phase 01 licence boundary, and the Phase 03 and 04 projects carry Phase 02 support layers.
    Those references are written relative to the output root, because that is where the phase ran.
    Curation keys the same products by their run-directory path, so the rebase found the file,
    failed to find it in the mapping, and reported "no curated copy" - which fails the entire
    results view rather than one layer.

    The two locations are the same product by construction: ``runs/<id>/phases/NN/<rest>`` is the
    sealed copy of ``<output_root>/<phase dir>/<rest>``. The alias records that correspondence so
    the reference rebases onto the curated copy. It deliberately does not compare bytes: the
    curated copy is the artifact being delivered, so a reference to that product must resolve to
    it even if a later write left the compatibility tree stale.
    """

    aliases: dict[Path, Path] = {}
    for plan in plans:
        try:
            relative = plan.source.relative_to(runs_root)
        except ValueError:
            continue
        parts = relative.parts
        if len(parts) < 4 or parts[1] != "phases":
            continue
        phase_directory = paths.PHASE_DIRS.get(parts[2])
        if phase_directory is None:
            continue
        twin = output_root.joinpath(phase_directory, *parts[3:])
        if not twin.is_file():
            continue
        resolved = twin.resolve()
        if resolved not in source_targets:
            aliases[resolved] = plan.destination
    return aliases


def _validate_plans(
    plans: list[_PlannedResult],
    *,
    staging: Path,
) -> dict[Path, Path]:
    sources: dict[Path, Path] = {}
    destinations: set[str] = set()
    for plan in plans:
        relative = canonical_relative_path(plan.destination.relative_to(staging).as_posix())
        if relative in destinations:
            raise ResultsViewError(f"curated results destination collision: {relative}")
        if plan.source in sources:
            raise ResultsViewError(f"curated results source selected more than once: {plan.source}")
        destinations.add(relative)
        sources[plan.source] = plan.destination
    return sources


def _copy_artifacts(
    plans: list[_PlannedResult],
    *,
    staging: Path,
    source_targets: dict[Path, Path],
) -> list[ResultsFile]:
    copied: list[ResultsFile] = []
    for plan in sorted(
        plans,
        key=lambda item: item.destination.as_posix(),
    ):
        source = plan.source
        destination = plan.destination
        source_sha = sha256_file(source)
        source_size = source.stat().st_size
        destination.parent.mkdir(parents=True, exist_ok=True)
        transformation: Literal["qgz-rebase-v1", "vrt-rebase-v1"] | None = None
        if source.suffix.casefold() == ".qgz":
            copy_qgz_rebased(
                source,
                destination,
                copied_sources=source_targets,
                require_mapped_sources=True,
            )
            transformation = "qgz-rebase-v1"
        elif source.suffix.casefold() == ".vrt":
            copy_vrt_rebased(
                source,
                destination,
                copied_sources=source_targets,
                require_mapped_sources=True,
            )
            transformation = "vrt-rebase-v1"
        else:
            shutil.copy2(source, destination)
        if sha256_file(source) != source_sha or source.stat().st_size != source_size:
            raise ResultsViewError(f"source changed while creating results: {source}")
        if transformation is None and (
            sha256_file(destination) != source_sha or destination.stat().st_size != source_size
        ):
            raise ResultsViewError(f"curated result differs from source: {source}")
        copied.append(
            ResultsFile(
                phase_id=plan.phase_id,
                origin=plan.origin,
                source_run_id=plan.source_run_id,
                path=destination.relative_to(staging).as_posix(),
                sha256=sha256_file(destination),
                size_bytes=destination.stat().st_size,
                source_path=plan.source_path,
                source_sha256=source_sha,
                source_size_bytes=source_size,
                transformation=transformation,
            )
        )
    return copied


def _verify_view(root: Path, manifest: ResultsViewManifest) -> None:
    expected = {item.path for item in manifest.files} | {RESULTS_SUMMARY_NAME}
    observed: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ResultsViewError(f"results view contains a symlink: {path}")
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            if relative not in expected and is_results_reader_artifact(path):
                continue
            observed.add(relative)
    if observed != expected:
        raise ResultsViewError(
            "results view file inventory changed "
            f"(added={sorted(observed - expected)}, missing={sorted(expected - observed)})"
        )
    for record in manifest.files:
        path = require_regular_file_under(
            root,
            root / Path(record.path),
            description="curated result",
        )
        if path.stat().st_size != record.size_bytes or sha256_file(path) != record.sha256:
            raise ResultsViewError(f"curated result changed: {record.path}")


def is_results_reader_artifact(path: Path) -> bool:
    """Return whether a file is a disposable sidecar written by a results viewer."""

    name = path.name.casefold()
    return name == "desktop.ini" or name.endswith(".aux.xml")


def _load_run_manifest(path: Path, *, run_id: str) -> dict[str, object]:
    try:
        safe = require_regular_file_under(path.parent, path, description="source run manifest")
        data = json.loads(
            safe.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
        )
    except (ArtifactSealError, OSError, UnicodeError, ValueError) as exc:
        raise ResultsViewError("source run manifest is invalid") from exc
    if not isinstance(data, dict):
        raise ResultsViewError("source run manifest root must be an object")
    manifest_version = data.get("manifest_format_version")
    run_error = data.get("error")
    if (
        manifest_version not in SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS
        or data.get("run_layout_version") != RUN_LAYOUT_VERSION
        or data.get("run_id") != run_id
        or data.get("dry_run") is not False
        or not isinstance(run_error, str)
        or (manifest_version != "3.0.0" and run_error != "")
    ):
        raise ResultsViewError("source run is not a complete run-isolated execution")
    _finished_at(data)
    return data


def _completed_phase_ids(data: dict[str, object]) -> tuple[str, ...]:
    raw = data.get("phases")
    if not isinstance(raw, list):
        raise ResultsViewError("source run phase records are invalid")
    result: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ResultsViewError("source run phase record is invalid")
        phase_id = item.get("phase_id")
        if phase_id in RESULTS_PHASE_DIRS and item.get("status") == "ok":
            output_artifacts = item.get("output_artifacts")
            if not isinstance(output_artifacts, list):
                raise ResultsViewError("source run output artifact inventory is invalid")
            if output_artifacts:
                result.append(str(phase_id))
    if tuple(result) != tuple(sorted(set(result))):
        raise ResultsViewError("source run completed phases are duplicated or unordered")
    return tuple(result)


def _source_phase_bindings(data: dict[str, object]) -> tuple[SourcePhaseBinding, ...]:
    raw = data.get("source_phases", [])
    if not isinstance(raw, list):
        raise ResultsViewError("source run predecessor bindings are invalid")
    try:
        bindings = tuple(SourcePhaseBinding.model_validate(item) for item in raw)
    except ValueError as exc:
        raise ResultsViewError("source run predecessor binding is invalid") from exc
    phase_ids = tuple(binding.phase_id for binding in bindings)
    if len(set(phase_ids)) != len(phase_ids):
        raise ResultsViewError("source run predecessor phases are duplicated")
    return bindings


def _phase_pending(data: dict[str, object], phase_id: str) -> bool:
    phases = data.get("phases")
    assert isinstance(phases, list)
    phase = next(
        item for item in phases if isinstance(item, dict) and item.get("phase_id") == phase_id
    )
    value = phase.get("qaqc_pending")
    if not isinstance(value, bool):
        raise ResultsViewError("source phase pending state is invalid")
    return value


def _finished_at(data: dict[str, object]) -> datetime:
    value = data.get("finished_at")
    if not isinstance(value, str) or not value:
        raise ResultsViewError("source run completion time is missing")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ResultsViewError("source run completion time is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ResultsViewError("source run completion time must be timezone-aware")
    return parsed


def _category(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix in _DATA_SUFFIXES:
        return "data"
    if suffix in _PROJECT_SUFFIXES:
        return "projects"
    return "reports"


def _load_results_manifest(path: Path) -> ResultsViewManifest:
    try:
        data = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
        )
        return ResultsViewManifest.model_validate(data)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ResultsViewError("existing results summary is invalid") from exc


def _resolved_root(
    path: Path,
    description: str,
    *,
    require_existing: bool = True,
) -> Path:
    candidate = Path(path).absolute()
    if has_symlink_component(candidate):
        raise ResultsViewError(f"{description} must not use a symlink: {candidate}")
    try:
        resolved = candidate.resolve(strict=require_existing)
    except OSError as exc:
        raise ResultsViewError(f"{description} does not exist: {candidate}") from exc
    if require_existing and not resolved.is_dir():
        raise ResultsViewError(f"{description} is not a directory: {resolved}")
    if not require_existing and resolved.exists() and not resolved.is_dir():
        raise ResultsViewError(f"{description} is not a directory: {resolved}")
    return resolved


def _reject_overlap(*roots: tuple[str, Path]) -> None:
    for index, (left_name, left) in enumerate(roots):
        for right_name, right in roots[index + 1 :]:
            if left == right or left in right.parents or right in left.parents:
                raise ResultsViewError(
                    f"{left_name} and {right_name} must not overlap: {left} ; {right}"
                )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result
