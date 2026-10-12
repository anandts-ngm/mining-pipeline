"""Adapt scientific operations to the existing sealed phase execution lifecycle."""

from __future__ import annotations

import math
from collections.abc import Mapping
from importlib import import_module
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceOrigin,
    EvidenceRole,
)
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import canonical_relative_path
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.input_snapshot import InputCandidate, InputStatus
from mining_pipeline.engine.phase_registry import ScientificOperation, operation_spec
from mining_pipeline.phases.base import Phase, PhaseResult, RunContext
from mining_pipeline.strict_json import JSON_UNSUPPORTED, dump_json, json_facts, load_json

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    inputs: dict[str, Any] = Field(default_factory=dict)
    parameters: dict[str, Any] = Field(default_factory=dict)
    source_spec: Path | None = None


class _Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _EvidenceRegistration(_Parameters):
    role: EvidenceRole
    phases: tuple[Literal["03", "04"], ...] = Field(min_length=1)
    modes: tuple[EvidenceExecutionMode, ...] = Field(min_length=1)
    target_layer: Text | None = None
    origin: EvidenceOrigin = EvidenceOrigin.HUMAN_DIGITIZED
    evidence_id: Text | None = None
    # The catalogue records the registering actor and reason exactly as given. Neither has a
    # default: the pipeline must never attribute a registration to a person it was not told of.
    actor: Text
    reason: Text
    limitations: tuple[Text, ...] = ()


class _LocalLayerRegistration(_EvidenceRegistration):
    layer: Text | None = None


class _RunLayerRegistration(_EvidenceRegistration):
    source_run: Text
    artifact_path: Text
    layer: Text

    @field_validator("source_run")
    @classmethod
    def _run_id(cls, value: str) -> str:
        from mining_pipeline.core.datasets.run_records import validate_run_id

        return validate_run_id(value)

    @field_validator("artifact_path")
    @classmethod
    def _portable(cls, value: str) -> str:
        return canonical_relative_path(value)


class _GroundControlPoint(_Parameters):
    gcp_id: Text
    source_pixel_x: float = Field(allow_inf_nan=False)
    source_pixel_y: float = Field(allow_inf_nan=False)
    target_x: float = Field(allow_inf_nan=False)
    target_y: float = Field(allow_inf_nan=False)
    residual_x_metres: float = Field(allow_inf_nan=False)
    residual_y_metres: float = Field(allow_inf_nan=False)
    evidence_source: Text


class _GeoreferenceRecording(_Parameters):
    source_id: Text
    proposed_source_crs: Text | None = None
    source_crs_evidence: tuple[Text, ...] = ()
    transformation: Text
    resampling: Text
    gcps: tuple[_GroundControlPoint, ...] = ()
    spatial_distribution_findings: tuple[Text, ...] = Field(min_length=1)
    limitations: tuple[Text, ...] = Field(min_length=1)
    # A scan georeferenced outside the pipeline has no producing run; saying so is truthful,
    # inventing a run identity would not be.
    source_run_id: Text = "not-produced-by-a-pipeline-run"
    actor: Text


_PARAMETER_MODELS: dict[str, type[_Parameters]] = {
    "evidence.import-local-layer": _LocalLayerRegistration,
    "evidence.register-run-layer": _RunLayerRegistration,
    "spatial.georeference-record": _GeoreferenceRecording,
}

#: Top-level keys each native specification's consumers read. A key outside this set would be
#: silently ignored by the domain workflow, so it is rejected before any work starts.
_NATIVE_SPEC_KEYS: dict[str, frozenset[str]] = {
    "drilling.plan": frozenset(
        {
            "boundary",
            "committed_programme",
            "comparison_budgets_m",
            "comparison_designs",
            "comparison_maximum_target_depth_m",
            "comparison_notes",
            "comparison_sources",
            "context_asset_sources",
            "context_rasters",
            "context_tables",
            "context_vectors",
            "dataset_manifest",
            "epsg",
            "equipment",
            "geochemistry",
            "historical",
            "input_path_replacements",
            "integrated_evidence",
            "ip_campaign_manifest",
            "ip_lines",
            "ip_source_roots",
            "limits",
            "magnetic_campaign_manifest",
            "magnetic_campaign_manifests",
            "magnetic_footprints",
            "magnetic_lines",
            "magnetic_scope_column",
            "magnetic_source_files",
            "model_scenes",
            "native_models",
            "planning_boundary",
            "planning_magnetic_blocks",
            "planning_mode",
            "previous_programme",
            "processing_summary",
            "project",
            "pxrf_specs",
            "readiness_gates",
            "scientific_manifest",
            "settings",
            "source_roots",
            "surface_context",
            "surface_scout_assumptions",
            "surface_weights",
            "terrain",
            "terrain_metadata",
            "trenching",
            "validation_observations",
            "volumes",
        }
    ),
    "ip.plan": frozenset(
        {
            "boundary",
            "epsg",
            "focus_to_support_distance_m",
            "gaps",
            "geological_units",
            "include_uncovered_bedrock_anomalies",
            "include_uncovered_magnetic_anomalies",
            "magnetic",
            "metal_elements",
            "notes",
            "output_profile",
            "planning_evidence",
            "project",
            "references",
            "rock_sample_types",
            "samples",
            "settings",
            "structural_trend",
            "targets",
            "terrain",
        }
    ),
    "interpretation.geological-mapping": frozenset(
        {
            "analysis_boundary",
            "boundary",
            "epsg",
            "geological_mapping",
            "minimum_polygon_area_m2",
            "output_profile",
            "project",
            "scenes",
            "spectral_percentile",
        }
    ),
}

#: Inputs that name a completed delivery folder. Inside the runs root they must resolve to a
#: completed sealed phase whose seal still verifies; elsewhere they are external deliveries.
_RUN_FOLDER_INPUTS = frozenset({"campaign", "previous_delivery", "previous", "ip_delivery"})


def _module(name):
    return import_module("mining_pipeline." + name)


def _resolve(value, parent):
    path = Path(value).expanduser()
    return (path if path.is_absolute() else parent / path).resolve()


def _paths(value, parent):
    if value is None:
        return []
    if isinstance(value, Mapping):
        return [path for item in value.values() for path in _paths(item, parent)]
    if isinstance(value, list | tuple):
        return [path for item in value for path in _paths(item, parent)]
    if not isinstance(value, str | Path):
        raise ValueError("operation inputs must declare paths, path lists or named path mappings")
    return [_resolve(value, parent)]


def _resolved_inputs(inputs, parent):
    def resolve(value):
        if value is None:
            return None
        if isinstance(value, Mapping):
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [resolve(item) for item in value]
        return str(_resolve(value, parent))

    return {
        key: [dict(item, path=str(_resolve(item["path"], parent))) for item in value]
        if key == "supporting_records"
        else resolve(value)
        for key, value in inputs.items()
    }


_UNSUPPORTED = JSON_UNSUPPORTED
_facts = json_facts


def _bounded(value):
    if isinstance(value, Mapping):
        return {key: _bounded(item) for key, item in value.items()}
    if isinstance(value, list) and len(value) > 200:
        return {
            "total_rows": len(value),
            "omitted_rows": len(value) - 200,
            "rows": [_bounded(item) for item in value[:200]],
        }
    if isinstance(value, list):
        return [_bounded(item) for item in value]
    return value


def _artifact_facts(path, output):
    if path.suffix == ".csv":
        from pandas import read_csv

        data = _facts(read_csv(path))
    else:
        data = _bounded(load_json(path))
    return {
        "path": path.relative_to(output.parent).as_posix(),
        "sha256": sha256_file(path),
        "data": data,
    }


def _result_facts(identifier, result, output):
    artifacts = []
    if identifier == "drilling.plan":
        artifacts = [
            output / name
            for name in (
                "Drill_Programme.json",
                "Drill_Collars.csv",
                "Model_Prognosis.csv",
                "Model_Intersections.csv",
                "Drill_Design_Comparison.csv",
                "Drill_Design_Model_Support.csv",
                "Trench_Schedule.csv",
            )
            if (output / name).is_file()
        ]
    elif identifier == "interpretation.target-table":
        artifacts = [result.document]
    elif identifier == "interpretation.evidence-stack":
        artifacts = [result.summary]
    return (
        {
            "summary": _facts(result),
            "qualified_artifacts": [_artifact_facts(path, output) for path in artifacts],
        }
        if artifacts
        else _facts(result)
    )


def _sealed_run_folder(value, runs_root: Path, parent: Path) -> tuple[Path, dict | None]:
    """Resolve a delivery input; one inside the runs root must be a verified sealed phase."""

    from mining_pipeline.core.datasets.run_records import validate_run_id
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    runs_root = Path(runs_root).absolute()
    path = _resolve(value, parent)
    if not path.exists():
        try:
            run_id = validate_run_id(str(value))
        except ValueError:
            run_id = None
        if run_id is not None and (runs_root / run_id / "run_manifest.json").is_file():
            path = (runs_root / run_id).resolve()
    root = runs_root.resolve()
    if not path.is_relative_to(root):
        return path, None
    parts = path.relative_to(root).parts
    if not parts:
        raise ValueError("a run-folder input must name one run, not the runs root")
    layout = RunLayout(runs_root, validate_run_id(parts[0]))
    manifest = load_run_manifest(layout)
    if manifest.dry_run or not manifest.finished_at:
        raise ValueError(f"run {layout.run_id} is unfinished or a dry run; it supplies no delivery")
    completed = [item for item in manifest.phases if item.status == "ok" and item.qaqc_passed]
    if len(parts) == 1:
        if len(completed) != 1:
            raise ValueError(
                f"run {layout.run_id} has {len(completed)} completed phases; name the sealed "
                "folder as <run>/phases/<NN>/... instead"
            )
        phase = completed[0]
        folder = layout.sealed_phase(phase.phase_id)
        path = folder / "scientific" if (folder / "scientific").is_dir() else folder
    else:
        phase = next(
            (item for item in completed if len(parts) > 2 and item.phase_id == parts[2]), None
        )
        if parts[1] != "phases" or phase is None:
            raise ValueError(f"run-folder input is not inside a completed sealed phase: {path}")
        if not path.exists():
            raise ValueError(f"run-folder input does not exist in its sealed phase: {path}")
    return path, {
        "run_id": layout.run_id,
        "phase_id": phase.phase_id,
        "workflow": (manifest.workflow or {}).get("id"),
        "manifest_sha256": sha256_file(layout.manifest_path),
        "path": path.as_posix(),
    }


def _domain_qualifications(value, key: str = "") -> list[str]:
    """Provisional, diagnostic-only and unqualified-fit states recorded in a domain result."""

    from mining_pipeline.core.model_support import DIAGNOSTIC_ONLY, ModelSupport

    if isinstance(value, Mapping):
        return [
            note
            for name, item in value.items()
            for note in _domain_qualifications(item, f"{key}.{name}".strip("."))
        ]
    if isinstance(value, list | tuple):
        return [
            note
            for index, item in enumerate(value)
            for note in _domain_qualifications(item, f"{key}[{index}]")
        ]
    if not isinstance(value, str):
        return []
    leaf = key.rsplit(".", 1)[-1].split("[", 1)[0]
    in_fit = ".fit_status" in f".{key}" or leaf.endswith("fit_status")
    if leaf in {"status", "evidence_status", "campaign_status"} and (
        "PROVISIONAL" in value.upper() or "NON_SCORING" in value.upper()
    ):
        return [f"{key} = {value}"]
    if leaf == "decision_use" and value == DIAGNOSTIC_ONLY:
        return [f"{key} = {value}"]
    if in_fit:
        # ModelSupport owns which fit statuses contradict decision use; asking it about an
        # otherwise eligible record keeps one definition of an unqualified fit.
        probe = ModelSupport.from_fields(
            {
                "fit_status": value,
                "doi_state": "recorded",
                "decision_use": "eligible",
                "decision_basis": "probe",
            }
        )
        if not probe.eligible:
            return [f"{key} = {value}"]
    return []


def _clone(operation, source: Path, destination: Path, *, exclude: tuple[str, ...] = ()):
    """Copy a completed delivery as an input and remember which copies are unchanged inputs."""

    records = _module("engine.publication.delivery_refresh").clone_delivery(
        source, destination, exclude=exclude
    )
    for row in records:
        copied = (destination / row["path"]).resolve()
        if not copied.is_file():
            # The source delivery manifest is not carried into the copy.
            continue
        status = copied.stat()
        # copy2 keeps the source modification time, so a copy the operation later rewrites
        # always differs from this record in size or modification time.
        operation._cloned[copied] = (status.st_size, status.st_mtime_ns)
    return records


class OperationPhase(Phase):
    consumes_raw_archive = False
    mode = "build"
    required_predecessors = frozenset()
    optional_predecessors = frozenset()

    def __init__(self, operation: ScientificOperation, spec_path: Path, invocation: Invocation):
        self.operation = operation
        self.id, self.name = operation.phase_id, operation.name
        self.spec_path, self.invocation = spec_path, invocation
        self.inputs = dict(invocation.inputs)
        unknown = set(self.inputs) - set(operation.input_keys)
        if unknown:
            raise ValueError(f"unknown inputs for {operation.id}: {sorted(unknown)}")
        if "input_base" in invocation.parameters:
            raise ValueError(
                "native input paths resolve against source_spec, not a parameter override"
            )
        if (
            operation.id == "drilling.plan"
            and invocation.parameters.get("reuse_search")
            and not self.inputs.get("previous_delivery")
        ):
            raise ValueError(
                "reuse_search requires an explicit inputs.previous_delivery cache source"
            )
        self.source_spec = (
            _resolve(invocation.source_spec, spec_path.parent) if invocation.source_spec else None
        )
        if operation.native_spec and self.source_spec is None:
            raise ValueError(
                f"{operation.id} requires source_spec pointing to its native scientific specification"
            )
        if operation.id in _NATIVE_SPEC_KEYS and self.source_spec is not None:
            native = load_json(self.source_spec)
            if not isinstance(native, dict):
                raise ValueError("native scientific specification must contain an object")
            unknown = sorted(str(key) for key in set(native) - _NATIVE_SPEC_KEYS[operation.id])
            if unknown:
                raise ValueError(
                    f"{operation.id} native specification has keys no consumer reads, so they "
                    f"would be silently ignored: {unknown}"
                )
        model = _PARAMETER_MODELS.get(operation.id)
        self.settings = model.model_validate(invocation.parameters) if model is not None else None
        self.binding = {
            "id": operation.id,
            "spec": str(spec_path),
            "spec_sha256": sha256_file(spec_path),
        }
        self.code_modules = (
            "mining_pipeline.engine.workflows.operations",
            "mining_pipeline." + operation.module,
            *(
                ("mining_pipeline.core.magnetics.processing",)
                if operation.id.startswith("magnetics.")
                or operation.id == "interpretation.sample-targets"
                else ()
            ),
            *{
                "ip.process": ("mining_pipeline.products.ip",),
                "ip.report": (
                    "mining_pipeline.core.ip.survey",
                    "mining_pipeline.core.ip.workflow",
                    "mining_pipeline.core.ip.campaign",
                ),
                "pxrf.process": ("mining_pipeline.products.pxrf",),
                "pxrf.refresh": (
                    "mining_pipeline.products.pxrf",
                    "mining_pipeline.products.scene_update",
                    "mining_pipeline.products.qgis_merge",
                    "mining_pipeline.engine.publication.delivery_refresh",
                ),
                "magnetics.bodies": ("mining_pipeline.products.magnetic_scene",),
                "interpretation.scene": ("mining_pipeline.products.magnetic_scene",),
                "evidence.import-local-layer": (
                    "mining_pipeline.engine.storage.evidence_manifest",
                ),
            }.get(operation.id, ()),
        )
        self._completed = False
        self._output_count = 0
        self._written: tuple[Path, ...] = ()
        self._cloned: dict[Path, tuple[int, int]] = {}
        self._result_facts: object = None
        self.sealed_run_inputs: dict[str, dict] = {}
        self.support_limitation: str | None = None
        self.historical_sources = None

    def bind_context(self, config, register):
        self.config, self.register = config, register
        identifier = self.operation.id
        for key in sorted(_RUN_FOLDER_INPUTS & set(self.inputs)):
            if self.inputs[key] is None:
                continue
            path, record = _sealed_run_folder(
                self.inputs[key], config.runs_root, self.spec_path.parent
            )
            self.inputs[key] = str(path)
            if record is not None:
                self.sealed_run_inputs[key] = record
        if identifier in {
            "magnetics.normalize",
            "magnetics.process",
            "magnetics.diagnostic",
            "magnetics.bodies",
            "magnetics.followup",
            "ip.process",
        }:
            roots = (
                config.phase11_ip_roots
                if identifier == "ip.process"
                else config.phase11_magnetic_roots
            )
            if identifier == "magnetics.diagnostic":
                roots = (config.phase10_magnetic_root,) if config.phase10_magnetic_root else roots
            self.inputs.setdefault("source_roots", list(roots))
        if identifier in {
            "magnetics.process",
            "magnetics.diagnostic",
            "magnetics.bodies",
            "magnetics.followup",
            "interpretation.sample-targets",
            "magnetics.inversions",
            "interpretation.scene",
        } and any(
            key in self.operation.input_keys and key not in self.inputs
            for key in ("boundary", "dem")
        ):
            try:
                boundary, dem = _module(
                    "core.magnetics.processing"
                ).resolve_registered_support_paths(config, register)
            except Exception as exc:
                if identifier != "interpretation.scene":
                    raise
                # The scene remains readable without a boundary outline; the omission is
                # recorded in its facts rather than hidden.
                boundary, dem = None, None
                self.support_limitation = f"Registered licence boundary unavailable: {exc}"
            if "boundary" in self.operation.input_keys:
                self.inputs.setdefault("boundary", boundary)
            if "dem" in self.operation.input_keys:
                self.inputs.setdefault("dem", dem)
        if identifier == "terrain.previews":
            self.inputs.setdefault("sources", config.phase05_ortho_preview_sources)
        if identifier in {"magnetics.process", "magnetics.bodies", "magnetics.followup"}:
            self.historical_sources = _module(
                "core.drilling.historical_workings"
            ).configured_historical_sources(config)
        if identifier == "interpretation.target-facts" and config.target_reports is not None:
            self.inputs.setdefault(
                "own_campaigns",
                {
                    key: _resolve(path, config.project_root or config.output_root)
                    for key, path in config.target_reports.own_campaigns.items()
                },
            )
        if identifier == "interpretation.evidence-stack":
            self.inputs.setdefault("soil", config.soil_geochemistry_root)
        if identifier == "interpretation.drilling-3d":
            self.inputs.setdefault("halos", config.historical_geochemistry_root)
        if identifier in {"magnetics.normalize", "magnetics.process", "magnetics.diagnostic"}:
            roots = tuple(self.paths("source_roots"))
            if roots and all(path.is_dir() for path in roots):
                inputs = _module("core.magnetics.acquisition").discover_campaign(roots)
                if any(path.suffix.casefold() == ".magdata" for path in inputs.survey):
                    self.inputs["converter"] = _module(
                        "core.magnetics.processing"
                    ).discover_magarrow_converter(self.path("converter", optional=True))

    def magnetic_context(self):
        return _module("products.magnetic_maps").resolve_atlas_context_for_config(
            self.config, self.register
        )

    def path(self, key, *, optional=False):
        values = _paths(self.inputs.get(key), self.spec_path.parent)
        if not values and optional:
            return None
        if len(values) != 1:
            raise ValueError(f"{self.operation.id} requires one {key} path")
        return values[0]

    def paths(self, key):
        return _paths(self.inputs.get(key), self.spec_path.parent)

    def _native_paths(self):
        native_path = self.source_spec
        if native_path is None:
            return []
        identifier = self.operation.id
        spec = load_json(native_path)
        if not isinstance(spec, dict):
            raise ValueError("native scientific specification must contain an object")
        spec = cast(dict[str, Any], spec)
        if (
            identifier == "drilling.plan"
            and self.inputs.get("previous_delivery")
            and "previous_programme" in spec
        ):
            spec = _module("engine.workflows.drill_programme").planning_spec(
                self.path("previous_delivery"), spec
            )
        campaign = None
        if identifier in {"pxrf.process", "pxrf.refresh"}:
            campaign = _module("core.geochemistry.pxrf_campaign").load_spec(
                native_path, input_root=self.path("input_root", optional=True)
            )
        input_root = self.path("input_root", optional=True) or self.config.raw_root
        work_root = self.path("work_root", optional=True) or self.config.runs_root.parent

        def resolve(value):
            if identifier == "drilling.plan":
                return _module("core.drilling.inputs").resolve_input(
                    value,
                    base=native_path.parent,
                    replacements=spec.get("input_path_replacements", {}),
                )
            if identifier in {"pxrf.process", "pxrf.refresh"}:
                return _module("core.geochemistry.pxrf_campaign.ingest").resolve(
                    campaign, Path(value)
                )
            if identifier == "ip.plan":
                value = str(value).format(input=input_root, work=work_root)
            return _resolve(value, native_path.parent)

        if identifier == "drilling.plan":
            *_, assets = _module("engine.workflows.drill_programme").resolve_context_inputs(
                spec, resolve=resolve
            )
            return [
                Path(row["path"])
                for row in _module("core.drilling.inputs").source_records(
                    dict(spec, context_asset_sources=assets), resolve=resolve
                )
            ]
        path_fields = {
            "path",
            "boundary",
            "analysis_boundary",
            "terrain",
            "scene",
            "valid_mask",
            "reuse_static_evidence",
            "magnetic_grid",
            "metadata_path",
            "scientific_manifest",
            "dataset_manifest",
            "canonical_dataset",
            "magnetic_campaign_manifest",
            "ip_campaign_manifest",
            "campaign_manifest",
        }
        found = []

        def visit(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in path_fields and isinstance(item, str):
                        found.append(resolve(item))
                    elif isinstance(item, dict | list):
                        visit(item)
            elif isinstance(value, list):
                for item in value:
                    visit(item)

        visit(spec)
        if identifier == "ip.plan":
            cached = spec.get("planning_evidence", {}).get("reuse_static_evidence")
            if cached:
                path = resolve(cached)
                record = cast(dict[str, Any], load_json(path))
                found.extend(Path(source["path"]) for source in record["sources"])
                for item in record["files"]:
                    component = (path.parent.parent / item["path"]).resolve()
                    if not component.is_relative_to(path.parent.parent):
                        raise ValueError("static evidence artifact lies outside its delivery")
                    found.append(component)
        return found

    def input_candidates(self) -> tuple[InputCandidate, ...]:
        from mining_pipeline.core.datasets.files import dataset_files
        from mining_pipeline.core.spatial.sidecars import find_sidecars

        selected = [("invocation", self.spec_path)]
        if self.source_spec is not None:
            selected.append(("native_spec", self.source_spec))
        selected.extend(("native_source", path) for path in self._native_paths())
        for key, value in self.inputs.items():
            if key in {"input_root", "work_root"}:
                continue
            if key == "supporting_records":
                value = [record["path"] for record in value]
            if self.operation.id == "ip.report" and key == "previous_delivery":
                # A report rebuild never reads the numerical checkpoints, so they are neither
                # copied nor bound as inputs.
                selected.extend(
                    (key, child)
                    for path in _paths(value, self.spec_path.parent)
                    if path.is_dir()
                    for child in sorted(path.iterdir())
                    if child.name != ".ip_cache"
                )
                continue
            selected.extend((key, path) for path in _paths(value, self.spec_path.parent))
        if self.operation.id == "evidence.register-run-layer":
            settings = cast(_RunLayerRegistration, self.settings)
            run_directory = Path(self.config.runs_root) / settings.source_run
            selected.append(("source_run_manifest", run_directory / "run_manifest.json"))
            selected.append(("source_run_layer", run_directory / settings.artifact_path))
        if self.operation.id == "ip.process":
            selected.extend(
                ("registered_support", path)
                for path in _module("core.magnetics.processing").resolve_registered_support_paths(
                    self.config, self.register
                )
                if path is not None
            )
        if self.operation.id in {"magnetics.process", "magnetics.followup"}:
            selected.extend(
                ("magnetic_context", path)
                for path in _module("products.magnetic_maps").context_dependencies(
                    self.magnetic_context()
                )
            )
        if self.historical_sources is not None:
            selected.extend(("historical_source", path) for path in self.historical_sources.roots)
            selected.extend(
                ("historical_record", Path(record["path"]))
                for record in self.historical_sources.records
                if record.get("path")
            )
        if self.operation.id == "magnetics.inversions":
            campaign = self.path("campaign")
            manifests = list(campaign.glob("*_Magnetic_Campaign_Manifest_v01.json"))
            if len(manifests) != 1:
                raise ValueError("magnetic campaign requires exactly one campaign manifest")
            selected.extend(
                ("magnetic_constraint", path)
                for path in _module("core.magnetics.constraints").discover_constraints(
                    cast(dict[str, Any], load_json(manifests[0])).get("source_roots", ())
                )
            )
        if self.operation.id == "interpretation.sample-targets" and not self.inputs.get(
            "ferric_support"
        ):
            ferric = self.path("ferric_polygons", optional=True)
            if ferric:
                selected.extend(
                    ("ferric_support", path)
                    for path in ferric.parent.glob(
                        f"{ferric.stem.removesuffix('_Anomalies')}_*.tif"
                    )
                )
        candidates = []
        seen = set()

        def add(role, path, *, source_role=None):
            # Reciprocal sidecars share one source role; traversing an edge cannot invent
            # another role and evade the visited-path check. Explicit input roles stay distinct.
            source_role = source_role or role
            key = role, path.resolve()
            if key in seen:
                return
            seen.add(key)
            if path.is_dir():
                for member in sorted(path.rglob("*")):
                    if member.is_file():
                        add(role, member, source_role=source_role)
            elif path.is_file():
                candidates.append(InputCandidate(role, str(path), path))
                for member in (*dataset_files(path), *find_sidecars(path)):
                    if member.resolve() != path.resolve():
                        add(source_role + " component", member, source_role=source_role)
                if "scene" in role and path.suffix.casefold() in {".html", ".json"}:
                    scene = read_scene_payload(path, hydrate=False)
                    for member in scene_asset_dependencies(scene, path.parent):
                        add(source_role + " display asset", member, source_role=source_role)
                    if scene.get("epsg") is not None:
                        for member in _module("products.scene_surfaces").model_scene_dependencies(
                            [{"path": path}]
                        ):
                            if member.resolve() != path.resolve():
                                add(source_role + " native asset", member, source_role=source_role)
                if path.suffix.casefold() == ".vrt":
                    import rasterio

                    with rasterio.open(path) as source:
                        for member in source.files:
                            if Path(member).resolve() != path.resolve():
                                add(
                                    source_role + " raster component",
                                    Path(member),
                                    source_role=source_role,
                                )
            else:
                candidates.append(
                    InputCandidate(
                        role,
                        str(path),
                        status=InputStatus.MISSING,
                        reason="configured scientific input does not exist",
                    )
                )

        for role, path in selected:
            add(role, path)
        return tuple(candidates)

    def run(self, ctx: RunContext) -> PhaseResult:
        if ctx.dry_run:
            return PhaseResult(
                self.id,
                status="dry-run",
                messages=[f"Planned {self.operation.id}; no scientific products created."],
            )
        output = ctx.phase_dir(self.id) / "scientific"
        result = _execute(self, ctx, output)
        outputs = sorted(path for path in output.rglob("*") if path.is_file())
        self._written = tuple(path for path in outputs if not self._unchanged_copy(path))
        self._completed, self._output_count = True, len(self._written)
        invocation_copy = output / "Operation_Invocation.json"
        atomic_bytes(invocation_copy, self.spec_path.read_bytes())
        outputs.append(invocation_copy)
        native = None
        if self.source_spec is not None:
            native_copy = output / "Operation_Native_Spec.json"
            atomic_bytes(native_copy, self.source_spec.read_bytes())
            outputs.append(native_copy)
            native = {
                "path": str(self.source_spec),
                "sha256": sha256_file(native_copy),
                "recorded_path": native_copy.name,
                "resolved_input_base": str(self.source_spec.parent),
                "specification": load_json(native_copy),
            }
        effective = output.parent / "Planning_Spec.json"
        if native is not None and self.operation.id == "drilling.plan" and effective.is_file():
            outputs.append(effective)
            native["effective_specification"] = {
                "recorded_path": "../" + effective.name,
                "sha256": sha256_file(effective),
            }
        specification = output / "Operation_Spec.json"
        atomic_bytes(
            specification,
            dump_json(
                {
                    **self.binding,
                    "resolved_inputs": _resolved_inputs(self.inputs, self.spec_path.parent),
                    "sealed_run_inputs": self.sealed_run_inputs,
                    "parameters": self.invocation.parameters,
                    "native_source": native,
                }
            ).encode("utf8"),
        )
        outputs.append(specification)
        facts = {
            "operation": self.operation.id,
            "invocation": self.binding,
            "parameters": self.invocation.parameters,
            "written_outputs": len(self._written),
            "copied_input_files": len(self._cloned),
            "sealed_run_inputs": self.sealed_run_inputs,
            "result": _result_facts(self.operation.id, result, output),
        }
        if facts["result"] is _UNSUPPORTED:
            facts["result"] = {"output_count": len(self._written)}
        self._result_facts = facts["result"]
        path = output / "Operation_Facts.json"
        atomic_bytes(path, dump_json(facts).encode("utf8"))
        return PhaseResult(self.id, outputs=[*outputs, path], facts=facts)

    def _unchanged_copy(self, path: Path) -> bool:
        recorded = self._cloned.get(path.resolve())
        if recorded is None:
            return False
        status = path.stat()
        return (status.st_size, status.st_mtime_ns) == recorded

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        report = QAQCReport(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Scientific operation completed",
                "The configured domain method completed and produced inspectable scientific artifacts.",
                decision=Decision.NA,
                note="Dry run; no scientific products were created.",
            )
            return report
        report.add(
            "Scientific operation completed",
            "The domain method completed and wrote at least one new artifact; copied input "
            "deliveries do not count.",
            decision=Decision.PASS if self._completed and self._written else Decision.FAIL,
            note=f"{len(self._written)} file(s) written by the operation; "
            f"{len(self._cloned)} copied input file(s) excluded. Scientific validity, "
            "uncertainty and decision eligibility remain as declared by each domain result.",
        )
        output = ctx.phase_dir(self.id) / "scientific"
        written = [PurePosixPath(path.relative_to(output).as_posix()) for path in self._written]
        for pattern in self.operation.required_outputs:
            matches = [path for path in written if path.full_match(pattern)]
            report.add(
                f"Required operation output: {pattern}",
                "The operation itself wrote a file matching this pattern.",
                decision=Decision.PASS if matches else Decision.FAIL,
                note=f"{len(matches)} written file(s) match.",
            )
        notes = list(dict.fromkeys(_domain_qualifications(self._result_facts)))
        if notes:
            shown = "; ".join(notes[:12])
            if len(notes) > 12:
                shown += f"; and {len(notes) - 12} more in Operation_Facts.json"
            report.add(
                "Domain result qualification",
                "Provisional, diagnostic-only or unqualified-fit domain results keep their labels; "
                "the run records a data gap rather than complete evidence.",
                decision=Decision.PENDING,
                note=shown,
            )
        return report


def resolve_operation(workflow_id: str, spec_path: Path) -> OperationPhase:
    path = Path(spec_path).expanduser().resolve(strict=True)
    return OperationPhase(
        operation_spec(workflow_id), path, Invocation.model_validate(load_json(path))
    )


def _boundary(operation):
    config = operation.config
    return (
        _module("core.spatial.vector_io")
        .read_boundary(
            operation.path("boundary"),
            assume_epsg=config.boundary.source_epsg or config.crs.source_geographic_epsg,
        )
        .to_crs(epsg=config.target_epsg)
    )


def _execute(operation, ctx, output):
    identifier, params = operation.operation.id, dict(operation.invocation.parameters)
    cfg, register = ctx.config, ctx.register
    module = _module(operation.operation.module)
    function = getattr(module, operation.operation.function)
    if identifier == "magnetics.normalize":
        acquisition = _module("core.magnetics.acquisition")
        inputs = acquisition.discover_campaign(tuple(operation.paths("source_roots")))
        if not inputs.survey and not inputs.point_survey:
            raise _module("core.magnetics.contracts").MagneticCampaignError(
                "No airborne observations; ground surveys use the ground campaign workflow."
            )
        cache = _resolve(
            params.pop("cache_root", cfg.runs_root.parent / "cache" / "magnetics"),
            operation.spec_path.parent,
        )
        exports = acquisition.build_export_cache(
            inputs,
            cache,
            converter_path=operation.path("converter", optional=True),
            refresh=params.pop("refresh", False),
        )
        normalized = function(inputs, exports, cache_root=cache / "normalized", **params)
        records = []
        for index, (source, record) in enumerate(
            zip(normalized.sources, normalized.records, strict=True)
        ):
            destination = output / "normalized" / f"{index:03}_{record['source_id']}"
            _module("engine.publication.delivery_refresh").clone_delivery(
                source.artifact.parent, destination
            )
            _module("core.datasets.normalized_data").load_dataset(
                destination, family="magnetic_observations"
            )
            records.append(
                dict(
                    record,
                    artifact=(destination / source.artifact.name).relative_to(output).as_posix(),
                )
            )
        manifest = module.NormalizedSurvey(normalized.sources, tuple(records)).write_manifest(
            output / "Normalized_Magnetics.json"
        )
        return {
            "unique_rows": sum(record["new_rows"] for record in records),
            "sources": len(records),
            "manifest": manifest,
            "normalization": records,
        }
    if identifier in {"magnetics.process", "magnetics.diagnostic"}:
        contracts = _module("core.magnetics.contracts")
        processing = _module("core.magnetics.processing")
        settings = dict(params.pop("settings", {}))
        if (
            "inversion_sensitivity_directory" in settings
            and settings["inversion_sensitivity_directory"] is not None
        ):
            settings["inversion_sensitivity_directory"] = _resolve(
                settings["inversion_sensitivity_directory"], operation.spec_path.parent
            )
        settings.setdefault("target_epsg", cfg.target_epsg)
        common = {
            "source_root": tuple(operation.paths("source_roots")),
            "output_dir": output,
            "project_name": cfg.project.name,
            "data_prefix": cfg.data_prefix,
            "target_epsg": cfg.target_epsg,
            "boundary": _boundary(operation),
            "dem_path": operation.path("dem", optional=True),
            "run_id": ctx.run_id,
            "converter_path": operation.path("converter", optional=True),
        }
        if identifier == "magnetics.diagnostic":
            return function(
                **common,
                export_cache=cfg.runs_root.parent / "cache" / "magnetics",
                settings=processing.MagneticTrialSettings(**settings),
                **params,
            )
        targets = operation.path("targets", optional=True)
        if targets:
            common["targets"] = import_module("geopandas").read_file(targets)
        diagnostic = params.pop("diagnostic_settings", None)
        if diagnostic is not None:
            diagnostic = dict(diagnostic)
            diagnostic.setdefault("target_epsg", cfg.target_epsg)
            common["diagnostic_settings"] = processing.MagneticTrialSettings(**diagnostic)
        return function(
            **common,
            atlas_context=operation.magnetic_context(),
            cache_root=cfg.runs_root.parent / "cache" / "magnetics",
            settings=contracts.CampaignSettings(**settings),
            ip_station_options=params.pop("ip_station_options", cfg.ip_survey.station_options()),
            previous_exploration_root=operation.path("historical_source_root", optional=True),
            historical_source_selection=operation.historical_sources,
            ip_delivery=operation.path("ip_delivery", optional=True),
            **params,
        )
    if identifier == "magnetics.inversions":
        _clone(operation, operation.path("campaign"), output)
        return function(
            output,
            previous=operation.path("previous", optional=True),
            dem=operation.path("dem"),
            **params,
        )
    if identifier == "magnetics.coverage":
        return function(operation.path("campaign"), operation.path("source_root"), output, **params)
    if identifier == "magnetics.bodies":
        # The whole campaign is copied so the rebuilt bodies stay a complete campaign that
        # magnetics.followup can consume; only files the rebuild rewrites count as outputs.
        _clone(operation, operation.path("campaign"), output)
        return function(
            output,
            epsg=cfg.target_epsg,
            project_name=cfg.project.name,
            run_id=ctx.run_id,
            boundary=_boundary(operation),
            dem_path=operation.path("dem", optional=True),
            context=operation.magnetic_context(),
            source_roots=tuple(operation.paths("source_roots")) or None,
            historical_source_selection=operation.historical_sources,
            ip_station_options=params.pop("ip_station_options", cfg.ip_survey.station_options()),
            **params,
        )
    if identifier == "magnetics.followup":
        _clone(operation, operation.path("campaign"), output)
        planning = _module("core.interpretation.magnetic_followup")
        settings = dict(params.pop("settings", {}))
        cell = planning.base_cell_m(output)
        if cell:
            settings.setdefault("surface_tolerance_m", cell)
        proposal, _ = function(
            output,
            boundary=_boundary(operation),
            epsg=cfg.target_epsg,
            project_name=cfg.project.name,
            dem_path=operation.path("dem", optional=True),
            context=operation.magnetic_context(),
            settings=planning.ProposalSettings(**settings),
            source_root=tuple(operation.paths("source_roots")) or None,
            previous_exploration_root=operation.path("historical_source_root", optional=True),
            historical_source_selection=operation.historical_sources,
            ip_station_options=params.pop("ip_station_options", cfg.ip_survey.station_options()),
            ip_delivery=operation.path("ip_delivery", optional=True),
            **params,
        )
        return proposal.summary()
    if identifier == "ip.process":
        previous = operation.path("previous_delivery", optional=True)
        if previous is not None:
            # Only numerical checkpoints cross runs; prior interpreted products retain
            # their original source/parameter identity in the previous sealed delivery.
            _clone(operation, previous / ".ip_cache", output / ".ip_cache")
        settings = _module("core.ip.contracts")
        from dataclasses import fields

        shared = dict(params.pop("settings", None) or {})
        common = {item.name for item in fields(settings.InversionSettings)}
        volume_only = sorted(set(shared) - common)
        if volume_only:
            raise ValueError(
                f"shared IP settings must apply to both sections and volume; {volume_only} "
                "belong in volume_settings"
            )
        section = params.pop("section_settings", {})
        volume = params.pop("volume_settings", {})
        # Shared settings are the common inversion controls; a section- or volume-specific
        # value overrides them, and an explicit null still disables that inversion.
        section = None if section is None else {**shared, **section}
        volume = None if volume is None else {**shared, **volume}
        if volume is not None and volume.get("sensitivity_directory") is not None:
            volume["sensitivity_directory"] = _resolve(
                volume["sensitivity_directory"], operation.spec_path.parent
            )
        result = function(
            tuple(operation.paths("source_roots")),
            output,
            cfg=cfg,
            register=register,
            section_settings=settings.InversionSettings(**section) if section is not None else None,
            volume_settings=settings.Settings3D(**volume) if volume is not None else None,
            **params,
        )
        _module("products.ip").write_delivery(
            output,
            prefix=cfg.data_prefix,
            project_name=cfg.project.name,
            epsg=cfg.target_epsg,
            support=result.support,
            sections=result.sections,
            volume=result.volume,
        )
        module.write_run_inventory(
            output,
            cfg.data_prefix,
            roots=tuple(operation.paths("source_roots")),
            dem_path=result.dem_path,
        )
        return {
            "fit_status": result.fit_status,
            "terrain_source": str(result.dem_path)
            if result.dem_path
            else "surveyed station elevations, interpolated",
        }
    if identifier == "ip.report":
        survey = _module("core.ip.survey")
        workflow = _module("core.ip.workflow")
        # A report rebuild renders saved numerical results; the numerical checkpoints stay with
        # the delivery that produced them.
        _clone(operation, operation.path("previous_delivery"), output, exclude=(".ip_cache",))
        support = survey.load_ip_support(output, cfg.data_prefix)
        if support is None:
            raise ValueError("the previous IP delivery holds no located IP line support")
        paths = function(
            output,
            prefix=cfg.data_prefix,
            project_name=cfg.project.name,
            epsg=cfg.target_epsg,
            support=support,
            sections=workflow.load_ip_inversion(output, cfg.data_prefix),
            **params,
        )
        inventory = _module("core.ip.campaign").write_run_inventory(output, cfg.data_prefix)
        return {
            "outputs": paths,
            "run_inventory": inventory,
            "fit_status": cast(dict[str, Any], load_json(inventory)).get("fit_status", {}),
            "qualification": "Rebuilt from saved numerical results without re-inversion; fit "
            "status and depth support are those recorded by the original inversion.",
        }
    if identifier == "pxrf.process":
        spec = module.load_spec(
            operation.source_spec, input_root=operation.path("input_root", optional=True)
        )
        if params:
            raise ValueError("pXRF scientific options belong in its typed native source_spec")
        return _module("products.pxrf").write_delivery(function(spec), output)
    if identifier == "pxrf.refresh":
        if params:
            raise ValueError("pXRF scientific options belong in its typed native source_spec")
        refresh = _module("engine.publication.delivery_refresh")
        products_module = _module("products.pxrf")
        layout = _module("core.geochemistry.pxrf_campaign.contracts").RefreshSpec.model_validate(
            load_json(operation.path("delivery_spec"))
        )
        base = operation.path("previous_delivery")
        for relative in layout.scenes + layout.qgis_projects:
            if not refresh.contained(base, relative).is_file():
                raise ValueError(f"refresh target does not exist: {relative}")
        if refresh.contained(base, layout.product_directory).exists():
            raise ValueError("choose a new product directory for this refresh")
        data = function(
            module.load_spec(
                operation.source_spec, input_root=operation.path("input_root", optional=True)
            )
        )
        if data.spec.epsg != cfg.target_epsg:
            raise ValueError("pXRF campaign and the project must use the same target CRS")
        # The previous delivery is copied and only the copy is updated, so the delivery that
        # earlier decisions were based on is never changed in place.
        copied = _clone(operation, base, output)
        products = refresh.contained(output, layout.product_directory)
        details: dict[str, Any] = {
            "pxrf": products_module.write_delivery(data, products),
            "scenes": {},
            "projects": {},
        }
        update_overlays = _module("products.scene_update").update_overlays
        for relative in layout.scenes:
            details["scenes"][relative.as_posix()] = update_overlays(
                refresh.contained(output, relative),
                products_module.scene_overlays(data),
                epsg=data.spec.epsg,
                replace_prefixes=layout.replace_overlay_prefixes,
            )
        add_group = _module("products.qgis_merge").add_group
        for relative in layout.qgis_projects:
            details["projects"][relative.as_posix()] = add_group(
                refresh.contained(output, relative),
                products / "pXRF_Field_Screening.qgz",
                replace_groups=layout.replace_qgis_groups,
            )
        read_qgz_layers = _module("products.qgis_project").read_qgz_layers
        root = output.resolve()
        for project in output.rglob("*.qgz"):
            for layer in read_qgz_layers(project):
                source = Path(layer["datasource"].split("|")[0])
                resolved = (project.parent / source).resolve()
                if (
                    source.is_absolute()
                    or not resolved.is_relative_to(root)
                    or not resolved.is_file()
                ):
                    raise ValueError(
                        f"QGIS datasource is missing or outside delivery: {project.name}: {source}"
                    )
        details["copied_previous_files"] = len(copied)
        details["previous_delivery"] = str(base)
        return details
    if identifier in {"drilling.plan", "interpretation.geological-mapping"}:
        source_spec = operation.source_spec
        if identifier == "drilling.plan":
            previous = operation.path("previous_delivery", optional=True)
            specification = cast(dict[str, Any], load_json(source_spec))
            if previous is not None and "previous_programme" in specification:
                clone = _module("engine.publication.delivery_refresh")
                cached_programme = clone.contained(previous, specification["previous_programme"])
                specification = module.planning_spec(previous, specification)
                source_spec = output.parent / "Planning_Spec.json"
                atomic_bytes(source_spec, dump_json(specification).encode("utf8"))
                params["input_base"] = operation.source_spec.parent
                previous = cached_programme.parent
            if params.get("reuse_search"):
                _clone(operation, previous, output)
        return function(source_spec, output, **params)
    if identifier == "ip.plan":
        return function(
            operation.source_spec,
            output,
            input_root=operation.path("input_root", optional=True) or cfg.raw_root,
            work_root=operation.path("work_root", optional=True) or cfg.runs_root.parent,
            **params,
        )
    if identifier == "drilling.depth":
        return function(
            operation.path("scene_path"),
            operation.path("dem"),
            output,
            **{
                key: operation.path(key, optional=True)
                for key in ("model_profile", "intersections")
            },
            **params,
        )
    if identifier == "drilling.core-photos":
        return function(
            operation.path("photo_root"),
            output,
            annotations=operation.path("annotations", optional=True),
            source_manifest=operation.path("source_manifest", optional=True),
            **params,
        )
    if identifier == "drilling.log-scene":
        return function(
            operation.path("scene_path"),
            output / "Drill_Logs.html",
            specification=operation.source_spec,
            core_photos=operation.paths("core_photos") or None,
            **params,
        )
    if identifier in {
        "interpretation.target-table",
        "interpretation.evidence-stack",
        "interpretation.drilling-3d",
        "interpretation.merged-field",
    }:
        common = {"data_prefix": cfg.data_prefix}
        if identifier != "interpretation.merged-field":
            common["epsg"] = cfg.target_epsg
        if identifier == "interpretation.evidence-stack":
            soil = operation.path("soil", optional=True)
            settings = cfg.evidence_stack
            params.setdefault("susceptibility_si", settings.susceptibility_si)
            if soil:
                soil_settings = params.pop("soil_settings", {})
                common["soil"] = module.SoilSource(
                    path=soil,
                    **{
                        "element_column": settings.soil_element_column,
                        "easting_column": settings.soil_easting_column,
                        "northing_column": settings.soil_northing_column,
                        "percentile": settings.soil_percentile,
                        "label": settings.soil_label,
                        **soil_settings,
                    },
                )
        if identifier == "interpretation.drilling-3d":
            common["halos"] = operation.path("halos", optional=True)
        return function(operation.path("campaign"), output, **common, **params)
    if identifier == "interpretation.fractionation":
        return function(
            operation.path("lab_root"),
            output,
            data_prefix=cfg.data_prefix,
            samples=operation.path("samples", optional=True),
            **params,
        )
    if identifier == "interpretation.sample-elements":
        return function(
            operation.path("lab_root"),
            output,
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            location_sources=operation.paths("location_sources"),
            **params,
        )
    if identifier == "interpretation.ferric-oxide":
        paths = [
            member
            for path in operation.paths("ortho_paths")
            for member in (sorted(path.rglob("*_ORTHO_MASTER.tif")) if path.is_dir() else [path])
        ]
        return function(
            paths, output, data_prefix=cfg.data_prefix, target_epsg=cfg.target_epsg, **params
        )
    if identifier == "interpretation.sample-targets":
        values = {
            key: operation.path(key, optional=True)
            for key in ("magnetic_raster", "magnetic_bodies", "ferric_polygons", "sample_points")
        }
        ferric = values["ferric_polygons"]
        ferric_support = operation.paths("ferric_support") or (
            sorted(ferric.parent.glob(f"{ferric.stem.removesuffix('_Anomalies')}_*.tif"))
            if ferric
            else []
        )
        return function(
            output,
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            boundary=_boundary(operation),
            ferric_support=ferric_support,
            magnetic_support=operation.paths("magnetic_support"),
            **values,
            **params,
        )
    if identifier == "interpretation.target-facts":
        from mining_pipeline.config import TargetReportsConfig

        if "own_campaigns" in params:
            raise ValueError("own_campaigns are declared inputs, not parameters")
        declared = (
            cfg.target_reports.model_dump(exclude={"own_campaigns"})
            if cfg.target_reports is not None
            else {}
        )
        # Parameters refine the configured area ownership one field at a time; the merged
        # result passes the same validation as the project configuration.
        merged = TargetReportsConfig.model_validate(
            {
                **declared,
                **params,
                "own_campaigns": {
                    key: _resolve(value, operation.spec_path.parent)
                    for key, value in operation.inputs.get("own_campaigns", {}).items()
                },
            }
        )
        path = function(
            operation.path("geometry_document"),
            operation.path("campaign"),
            output,
            facts=module.AreaFacts(
                areas=tuple(tuple(item) for item in merged.areas),
                block_area=dict(merged.block_area),
                line_area=dict(merged.line_area),
                coverage_area=dict(merged.coverage_area),
                own_campaigns=dict(merged.own_campaigns),
                pick_tolerance_m=merged.pick_tolerance_m,
            ),
            data_prefix=cfg.data_prefix,
            project_title=f"{cfg.project.project_code} {cfg.project.name}",
            licence_name=cfg.project.name,
        )
        return load_json(path)
    if identifier == "interpretation.prospect-ranking":
        supporting = []
        for record in operation.inputs.get("supporting_records", []):
            path = _resolve(record["path"], operation.spec_path.parent)
            binding = _module("core.interpretation.deposit_models").load_supporting_record(
                path, kind=record["kind"]
            )
            supporting.append(
                {
                    "path": str(path),
                    "kind": record["kind"],
                    "record_id": binding.record_id,
                    "sha256": binding.file_sha256,
                }
            )
        result = function(
            prospect_path=operation.path("prospect_path"),
            scorecard_path=operation.path("scorecard_path"),
            evidence=tuple(ctx.resolved_evidence),
            target_epsg=cfg.target_epsg,
            supporting_record_ids=tuple(row["record_id"] for row in supporting),
            **params,
        )
        output.mkdir(parents=True, exist_ok=True)
        result.ranked.to_file(
            output / "ranked_prospects.gpkg", layer="reviewed_prospects", driver="GPKG"
        )
        result.measurements.to_csv(output / "prospect_measurements.csv", index=False)
        return {
            "prospects": len(result.ranked),
            "measurements": len(result.measurements),
            "scorecard_id": result.scorecard.scorecard_id,
            "scorecard_source_sha256": sha256_file(operation.path("scorecard_path")),
            "supporting_records": supporting,
            "evidence_manifest_bindings": result.evidence_manifest_bindings,
            "qualification": "Scores retain the criterion methods and attributed source records; they are not calibrated probabilities.",
        }
    if identifier in {"evidence.import-local-layer", "evidence.register-run-layer"}:
        settings = cast(Any, operation.settings)
        common = {
            "runs_root": cfg.runs_root,
            "evidence_root": cfg.evidence_root,
            "target_epsg": cfg.target_epsg,
            "evidence_role": settings.role,
            "origin": settings.origin,
            "eligible_phases": settings.phases,
            "eligible_modes": settings.modes,
            "target_layer_name": settings.target_layer,
            "evidence_id": settings.evidence_id,
            "limitations": settings.limitations,
            "registered_by": settings.actor,
            "registration_reason": settings.reason,
        }
        if identifier == "evidence.import-local-layer":
            manifest = function(
                source_path=operation.path("source"), source_layer=settings.layer, **common
            )
            provenance = {"intake_id": manifest.records[0].source_run_id}
        else:
            manifest = function(
                source_run_id=settings.source_run,
                artifact_path=settings.artifact_path,
                layer_name=settings.layer,
                **common,
            )
            provenance = {"source_run_id": settings.source_run}
        record = {
            "manifest_id": manifest.manifest_id,
            **provenance,
            "evidence_ids": [item.evidence_id for item in manifest.records],
            "registered_by": settings.actor,
            "registration_reason": settings.reason,
            "records": [item.model_dump(mode="json") for item in manifest.records],
            "qualification": "Registration records support-evidence eligibility for the listed "
            "phases; it is not a scientific review or approval.",
            "limitations": list(settings.limitations),
        }
        output.mkdir(parents=True, exist_ok=True)
        atomic_bytes(output / "Evidence_Registration.json", dump_json(record).encode("utf8"))
        return record
    if identifier == "spatial.georeference-record":
        settings = cast(_GeoreferenceRecording, operation.settings)
        source, derivative = operation.path("source"), operation.path("derivative")
        record = function(
            processing_run_id=ctx.run_id,
            source_run_id=settings.source_run_id,
            source_root=source.parent,
            source_path=source,
            derivative_root=derivative.parent,
            derivative_path=derivative,
            proposed_source_crs=settings.proposed_source_crs,
            source_crs_evidence=settings.source_crs_evidence,
            target_epsg=cfg.target_epsg,
            transformation=settings.transformation,
            resampling=settings.resampling,
            gcps=tuple(
                module.GcpMeasurement(
                    **point.model_dump(),
                    residual_metres=math.hypot(point.residual_x_metres, point.residual_y_metres),
                )
                for point in settings.gcps
            ),
            spatial_distribution_findings=settings.spatial_distribution_findings,
            limitations=settings.limitations,
            recorded_by=settings.actor,
        )
        path = module.write_georeference_record(
            record, output / f"{settings.source_id}_Georeference_Record.json"
        )
        return {
            "source_id": settings.source_id,
            "record": path.name,
            "record_id": record.record_id,
            "status": record.status.value,
            "residual_summary": record.residual_summary,
            "recorded_by": record.recorded_by,
            "qualification": "Measured ground-control residuals; the record implies no "
            "acceptance or review of the georeferenced map.",
            "limitations": list(record.limitations),
        }
    if identifier == "interpretation.scene":
        boundary = _boundary(operation) if operation.path("boundary", optional=True) else None
        scene = function(
            output,
            cfg.data_prefix,
            project_name=cfg.project.name,
            run_id=ctx.run_id,
            target_epsg=cfg.target_epsg,
            inversion_dir=operation.path("inversion", optional=True),
            targets=operation.path("targets", optional=True),
            sample_points=operation.path("samples", optional=True),
            ferric_anomalies=operation.path("ferric", optional=True),
            magnetic_bodies=operation.path("magnetic_bodies", optional=True),
            dtm=operation.path("dtm", optional=True),
            dsm=operation.path("dsm", optional=True),
            terrain=operation.path("terrain", optional=True),
            preview_dir=operation.path("previews", optional=True),
            master_dir=operation.path("masters", optional=True),
            boundary=boundary,
            **params,
        )
        limitations = [operation.support_limitation] if operation.support_limitation else []
        if not scene.terrain_sources:
            limitations.append("No terrain source resolved; the page draws a flat sheet.")
        return {
            **cast(dict[str, Any], _facts(scene)),
            "qualification": "Interpreted display: body surfaces keep their recorded model "
            "qualification and the page does not establish geological uniqueness or grade.",
            "limitations": limitations,
        }
    if identifier == "interpretation.qgis":
        project = function(
            output / f"{cfg.data_prefix}_Targeting_Master.qgz",
            title=f"{cfg.project.name} - rock-chip targeting",
            target_epsg=cfg.target_epsg,
            targets=operation.path("targets", optional=True),
            sample_points=operation.path("samples", optional=True),
            ferric_anomalies=operation.path("ferric", optional=True),
            magnetic_bodies=operation.path("magnetic_bodies", optional=True),
            magnetic_bodies_3d=operation.path("magnetic_bodies_3d", optional=True),
            magnetic_voxels_3d=operation.path("magnetic_voxels_3d", optional=True),
            magnetic_amplitude=operation.path("magnetic_amplitude", optional=True),
            residual_tmi=operation.path("residual_tmi", optional=True),
            euler_solutions=operation.path("euler", optional=True),
            terrain=operation.path("terrain", optional=True),
            drone_hillshade=operation.path("hillshade", optional=True),
            orthomosaic=operation.path("ortho", optional=True),
            orthomosaic_detail=operation.path("ortho_detail", optional=True),
            block_coverage=operation.path("coverage", optional=True),
            boundary=operation.path("boundary", optional=True),
            **params,
        )
        return {
            **cast(dict[str, Any], _facts(project)),
            "qualification": "Presentation project: layers reference the declared source "
            "files and carry their own qualifications; nothing was recomputed.",
            "limitations": [f"{name} was not supplied and is absent." for name in project.missing],
        }
    if identifier == "terrain.previews":
        sources = {
            key: _resolve(value, operation.spec_path.parent)
            for key, value in operation.inputs.get("sources", {}).items()
        }
        paths = function(
            sources, output, target_epsg=cfg.target_epsg, prefix=cfg.data_prefix, **params
        )
        return {"sources": list(sources), "outputs": paths}
    raise ValueError(f"operation adapter is missing: {identifier}")
