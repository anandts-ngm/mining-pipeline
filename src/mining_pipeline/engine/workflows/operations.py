"""Adapt scientific operations to the existing sealed phase execution lifecycle."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.input_snapshot import InputCandidate, InputStatus
from mining_pipeline.engine.phase_registry import ScientificOperation, operation_spec
from mining_pipeline.engine.workflows.operation_support import (
    declared_paths,
    input_paths,
    resolve_path,
)
from mining_pipeline.phases.base import Phase, PhaseResult, RunContext
from mining_pipeline.strict_json import JSON_UNSUPPORTED, dump_json, json_facts, load_json


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    inputs: dict[str, Any] = Field(default_factory=dict)
    parameters: dict[str, Any] = Field(default_factory=dict)
    source_spec: Path | None = None


def _resolved_inputs(inputs, parent):
    def resolve(value):
        if value is None:
            return None
        if isinstance(value, Mapping):
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [resolve(item) for item in value]
        return str(resolve_path(value, parent))

    return {key: resolve(value) for key, value in inputs.items()}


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


def _result_facts(operation: ScientificOperation, result, output):
    artifacts = [output / name for name in operation.result_artifacts if (output / name).is_file()]
    return (
        {
            "summary": _facts(result),
            "qualified_artifacts": [_artifact_facts(path, output) for path in artifacts],
        }
        if artifacts
        else _facts(result)
    )


def _own_runs_root(path: Path) -> Path | None:
    """The runs root of the run folder ``path`` lies in, when that is not the configured one.

    A run of another work root is laid out like one of this project's: ``<runs root>/<run
    id>/run_manifest.json`` beside ``phases/``. Only the run folder itself or a path under its
    ``phases`` counts, so a copied delivery that happens to carry a manifest is not taken for a
    run.
    """

    from mining_pipeline.core.datasets.run_records import validate_run_id

    for folder in (path, *path.parents):
        if not (folder / "run_manifest.json").is_file():
            continue
        inside = path.relative_to(folder).parts
        try:
            validate_run_id(folder.name)
        except ValueError:
            return None
        if not (folder / "phases").is_dir() or (inside and inside[0] != "phases"):
            return None
        return folder.parent
    return None


def _sealed_run_folder(value, runs_root: Path, parent: Path) -> tuple[Path, dict | None]:
    """Resolve a delivery input to a verified sealed phase.

    A folder inside the configured runs root, or inside the run folder of another work root, must
    be a completed sealed phase whose seal still verifies against its own run manifest. Any other
    folder is an external delivery and carries no run record.
    """

    from mining_pipeline.core.datasets.run_records import validate_run_id
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    runs_root = Path(runs_root).absolute()
    path = resolve_path(value, parent)
    if not path.exists():
        try:
            run_id = validate_run_id(str(value))
        except ValueError:
            run_id = None
        if run_id is not None and (runs_root / run_id / "run_manifest.json").is_file():
            path = (runs_root / run_id).resolve()
    root = runs_root.resolve()
    if not path.is_relative_to(root):
        own = _own_runs_root(path)
        if own is None:
            return path, None
        runs_root, root = own, own.resolve()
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
        "runs_root": root.as_posix(),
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


class OperationPhase(Phase):
    # Native dependencies come from input_candidates rather than numbered register ownership.
    # The runner checks their snapshots for archive inputs before choosing an integrity baseline.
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
        self.source_spec = (
            resolve_path(invocation.source_spec, spec_path.parent)
            if invocation.source_spec
            else None
        )
        if operation.native_spec and self.source_spec is None:
            raise ValueError(
                f"{operation.id} requires source_spec pointing to its native scientific specification"
            )
        self._native: dict[str, Any] | None = None
        if operation.native_keys is not None and self.source_spec is not None:
            native = self.native_specification()
            unknown = sorted(str(key) for key in set(native) - operation.native_keys)
            if unknown:
                raise ValueError(
                    f"{operation.id} native specification has keys no consumer reads, so they "
                    f"would be silently ignored: {unknown}"
                )
        model = operation.parameter_model
        self.settings = model.model_validate(invocation.parameters) if model is not None else None
        self.binding = {
            "id": operation.id,
            "spec": str(spec_path),
            "spec_sha256": sha256_file(spec_path),
        }
        # The adapter imports what the operation calls, so the static closure of these two
        # modules is the operation's code.
        self.code_modules = ("mining_pipeline.engine.workflows.operations", operation.module)
        self._completed = False
        self._output_count = 0
        self._written: tuple[Path, ...] = ()
        self._cloned: dict[Path, tuple[int, int]] = {}
        self._result_facts: object = None
        self.sealed_run_inputs: dict[str, dict | list[dict | None]] = {}

    def bind_context(self, config, register):
        self.config, self.register = config, register
        for key in sorted(set(self.operation.run_folder_inputs) & set(self.inputs)):
            value = self.inputs[key]
            if value is None:
                continue
            if isinstance(value, list | tuple):
                resolved = [
                    _sealed_run_folder(item, config.runs_root, self.spec_path.parent)
                    for item in value
                ]
                self.inputs[key] = [str(path) for path, _ in resolved]
                if any(record is not None for _, record in resolved):
                    # One record per folder, in the order given; an external delivery's is null.
                    self.sealed_run_inputs[key] = [record for _, record in resolved]
                continue
            path, record = _sealed_run_folder(value, config.runs_root, self.spec_path.parent)
            self.inputs[key] = str(path)
            if record is not None:
                self.sealed_run_inputs[key] = record
        if self.operation.bind is not None:
            self.operation.bind(self, config, register)

    def record_copy(self, path: Path, stamp: tuple[int, int]) -> None:
        """Remember a copied input file by its size and modification time.

        A copy the operation leaves untouched is not one of its own outputs.
        """

        self._cloned[path] = stamp

    def path(self, key, *, optional=False):
        values = input_paths(self.inputs.get(key), self.spec_path.parent)
        if not values and optional:
            return None
        if len(values) != 1:
            raise ValueError(f"{self.operation.id} requires one {key} path")
        return values[0]

    def paths(self, key):
        return input_paths(self.inputs.get(key), self.spec_path.parent)

    def native_specification(self) -> dict[str, Any]:
        """The native specification, read once; not to be changed by its callers."""

        if self.source_spec is None:
            raise ValueError(f"{self.operation.id} has no native specification")
        if self._native is None:
            native = load_json(self.source_spec)
            if not isinstance(native, dict):
                raise ValueError("native scientific specification must contain an object")
            self._native = cast(dict[str, Any], native)
        return self._native

    def _native_paths(self):
        native_path = self.source_spec
        if native_path is None:
            return []
        spec = self.native_specification()
        if self.operation.native_sources is not None:
            return list(self.operation.native_sources(self, spec, native_path.parent))
        return declared_paths(spec, lambda value: resolve_path(value, native_path.parent))

    def input_candidates(self) -> tuple[InputCandidate, ...]:
        from mining_pipeline.core.datasets.files import dataset_files
        from mining_pipeline.core.spatial.sidecars import find_sidecars

        selected = [("invocation", self.spec_path)]
        if self.source_spec is not None:
            selected.append(("native_spec", self.source_spec))
        selected.extend(("native_source", path) for path in self._native_paths())
        for key, value in self.inputs.items():
            if key == "input_root":
                continue
            unbound = {child for name, child in self.operation.unbound_children if name == key}
            if unbound:
                selected.extend(
                    (key, child)
                    for path in input_paths(value, self.spec_path.parent)
                    if path.is_dir()
                    for child in sorted(path.iterdir())
                    if child.name not in unbound
                )
                continue
            selected.extend((key, path) for path in input_paths(value, self.spec_path.parent))
        if self.operation.extra_inputs is not None:
            selected.extend(self.operation.extra_inputs(self))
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
                        from mining_pipeline.products.scene_surfaces import (
                            model_scene_dependencies,
                        )

                        for member in model_scene_dependencies([{"path": path}]):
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
        result = self.operation.run(self, ctx, output)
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
            "result": _result_facts(self.operation, result, output),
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
