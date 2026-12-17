"""Run one registered scientific operation through the sealed run lifecycle."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.methodology import (
    MethodologyReads,
    bound_files,
    methodology_resource_path,
    noting_reads,
)
from mining_pipeline.core.processing_standard import (
    EXCEPTIONS,
    operation_standard,
    standard_specification,
)
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.input_snapshot import (
    NATIVE_SOURCE,
    InputCandidate,
    InputSnapshot,
    InputSnapshotError,
    InputStatus,
)
from mining_pipeline.engine.phase_registry import ScientificOperation, operation_spec
from mining_pipeline.engine.run_context import PhaseResult, RunContext
from mining_pipeline.engine.workflows.operation_support import (
    declared_paths,
    input_paths,
    resolve_path,
)
from mining_pipeline.engine.workflows.qualifications import (
    disposition_item,
    domain_qualifications,
    inherited_qualifications,
)
from mining_pipeline.strict_json import (
    JSON_UNSUPPORTED,
    StrictJSONError,
    dump_json,
    json_facts,
    load_json,
    parse_json,
)


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    inputs: dict[str, Any] = Field(default_factory=dict)
    parameters: dict[str, Any] = Field(default_factory=dict)
    source_spec: Path | None = None
    #: A disposition of each qualification the results inherit, keyed ``<run id>/<phase id>``,
    #: for the use this run serves. Given, the run's QA/QC fails until every inherited
    #: qualification has one (``qualifications.disposition_item``); absent, as by default, the
    #: inherited qualifications are recorded and gate nothing. Asking for dispositions is a
    #: decision rule the owner has not adopted (REP-10).
    inherited_dispositions: dict[str, str] | None = None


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

        data = json_facts(read_csv(path))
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
            "summary": json_facts(result),
            "qualified_artifacts": [_artifact_facts(path, output) for path in artifacts],
        }
        if artifacts
        else json_facts(result)
    )


def _sealed_run_folder(value, runs_root: Path, parent: Path) -> tuple[Path, dict | None]:
    """Resolve a delivery input to a verified sealed phase.

    A folder inside the configured runs root, or inside the run folder of another work root, must
    be a completed sealed phase whose seal still verifies against its own run manifest. Any other
    folder is an external delivery and carries no run record.
    """

    from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
    from mining_pipeline.engine.storage.run_inventory import run_holding
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    runs_root = Path(runs_root).absolute()
    path = resolve_path(value, parent)
    if not path.exists():
        try:
            run_id = validate_run_id(str(value))
        except ValueError, RunStorageError:
            run_id = None
        if run_id is not None and (runs_root / run_id / "run_manifest.json").is_file():
            path = (runs_root / run_id).resolve()
    root = runs_root.resolve()
    if not path.is_relative_to(root):
        own = run_holding(path)
        if own is None:
            return path, None
        runs_root, root = own.runs_root, own.runs_root.resolve()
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


class OperationPhase:
    """One invocation of a registered operation, sealed under its owning phase id.

    The invocation and its native specification are each read once, as bytes: the operation
    parses those bytes, binds their digest and copies them into the run, and
    :meth:`check_declarations` refuses a run whose input snapshot hashed other bytes, so what
    the run computed with, what it records and what it seals are one file (the audit of
    13cc647d, REP-07).
    """

    mode = "build"

    def __init__(self, operation: ScientificOperation, spec_path: Path, declared: bytes):
        self.operation = operation
        self.id, self.name = operation.phase_id, operation.name
        self.spec_path = spec_path
        self._declared = {"invocation": (spec_path, declared)}
        invocation = Invocation.model_validate(parse_json(declared, label=f"JSON {spec_path}"))
        self.invocation = invocation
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
        if self.source_spec is not None:
            self._declared["native_spec"] = (self.source_spec, _read_bytes(self.source_spec))
        self._native: dict[str, Any] | None = None
        if operation.native_keys is not None and self.source_spec is not None:
            native = self.native_specification()
            # The exceptions are read by the standard, which refuses any that change nothing.
            unknown = sorted(str(key) for key in set(native) - operation.native_keys - {EXCEPTIONS})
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
            "spec_sha256": hashlib.sha256(declared).hexdigest(),
        }
        # The adapter imports what the operation calls, so the static closure of these two
        # modules is the operation's code.
        self.code_modules = ("mining_pipeline.engine.workflows.operations", operation.module)
        self._completed = False
        self._written: tuple[Path, ...] = ()
        self._cloned: dict[Path, tuple[int, int]] = {}
        self._result_facts: object = None
        self.sealed_run_inputs: dict[str, dict | list[dict | None]] = {}
        self.methodology_reads = MethodologyReads(operation.id)
        self.inherited: list[dict[str, Any]] = []

    def bind_context(self, config, register):
        with noting_reads(self.methodology_reads):
            self._bind_context(config, register)

    def _bind_context(self, config, register):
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
        """The native specification laid over the operation's section of the processing
        standard (``core.processing_standard``), read once; not to be changed by its callers."""

        if self.source_spec is None:
            raise ValueError(f"{self.operation.id} has no native specification")
        if self._native is None:
            native = parse_json(self._declared["native_spec"][1], label=f"JSON {self.source_spec}")
            if not isinstance(native, dict):
                raise ValueError("native scientific specification must contain an object")
            self._native = standard_specification(self.operation.id, cast(dict[str, Any], native))
        return self._native

    def _native_paths(self):
        native_path = self.source_spec
        if native_path is None:
            return []
        spec = self.native_specification()
        if self.operation.native_sources is not None:
            return list(self.operation.native_sources(self, spec, native_path.parent))
        return declared_paths(spec, lambda value: resolve_path(value, native_path.parent))

    def inherit(self, snapshot: InputSnapshot, reader) -> list[dict[str, Any]]:
        """Derive and keep the qualifications this run's results inherit from every run it
        binds or reads a file of (``qualifications.inherited_qualifications``)."""

        self.inherited = inherited_qualifications(
            self.sealed_run_inputs, snapshot.entries, reader=reader
        )
        return self.inherited

    def judge_inheritance(self, report: QAQCReport) -> None:
        """Add the dispositions check to ``report`` where the invocation asks for one."""

        dispositions = self.invocation.inherited_dispositions
        if dispositions is not None:
            report.items.append(disposition_item(self.inherited, dispositions))

    def check_declarations(self, snapshot: InputSnapshot) -> None:
        """Refuse a run whose input snapshot hashed an invocation or native specification other
        than the bytes this operation read: the file changed between the two reads."""

        for role, (path, declared) in self._declared.items():
            entries = [entry for entry in snapshot.entries if role in entry.source_keys]
            read = hashlib.sha256(declared).hexdigest()
            if len(entries) != 1 or entries[0].sha256 != read:
                raise InputSnapshotError(
                    f"the {role.replace('_', ' ')} {path} changed after the operation read it; "
                    "run again on a file that is not being edited"
                )

    def input_candidates(self) -> tuple[InputCandidate, ...]:
        """The run's inputs. Every methodology file the operation has read so far must be among
        them, and while it runs it may read no other (``methodology.MethodologyReads``)."""

        with noting_reads(self.methodology_reads):
            candidates = self._input_candidates()
        self.methodology_reads.bind(
            bound_files(item.path for item in candidates if item.path is not None)
        )
        return candidates

    def _input_candidates(self) -> tuple[InputCandidate, ...]:
        from mining_pipeline.core.datasets.files import dataset_files
        from mining_pipeline.core.spatial.sidecars import find_sidecars

        selected = [("invocation", self.spec_path)]
        if self.source_spec is not None:
            selected.append(("native_spec", self.source_spec))
        selected.extend((NATIVE_SOURCE, path) for path in self._native_paths())
        for key, value in self.inputs.items():
            if key == "input_root":
                continue
            selected.extend((key, path) for path in input_paths(value, self.spec_path.parent))
        if self.operation.extra_inputs is not None:
            selected.extend(self.operation.extra_inputs(self))
        selected.extend(
            ("methodology", methodology_resource_path(name)) for name in self.operation.methodology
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
        output = ctx.phase_dir(self.id) / "scientific"
        # A run resolves its inputs first, so the reads are checked against what it binds; called
        # without them, as a test may call it, the reads are only noted.
        with noting_reads(self.methodology_reads):
            result = self.operation.run(self, ctx, output)
        outputs = sorted(path for path in output.rglob("*") if path.is_file())
        self._written = tuple(path for path in outputs if not self._unchanged_copy(path))
        self._completed = True
        invocation_copy = output / "Operation_Invocation.json"
        atomic_bytes(invocation_copy, self._declared["invocation"][1])
        outputs.append(invocation_copy)
        native = None
        if self.source_spec is not None:
            native_copy = output / "Operation_Native_Spec.json"
            atomic_bytes(native_copy, self._declared["native_spec"][1])
            outputs.append(native_copy)
            native = {
                "path": str(self.source_spec),
                "sha256": sha256_file(native_copy),
                "recorded_path": native_copy.name,
                "resolved_input_base": str(self.source_spec.parent),
                "specification": load_json(native_copy),
            }
            if operation_standard(self.operation.id):
                # The values the operation read: its specification over the processing
                # standard, which the run's methodology identity binds.
                native["read_over_standard"] = self.native_specification()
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
        if facts["result"] is JSON_UNSUPPORTED:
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
        notes = list(dict.fromkeys(domain_qualifications(self._result_facts)))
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


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise StrictJSONError(f"cannot read JSON {path}: {exc}") from exc


def resolve_operation(workflow_id: str, spec_path: Path) -> OperationPhase:
    path = Path(spec_path).expanduser().resolve(strict=True)
    return OperationPhase(operation_spec(workflow_id), path, _read_bytes(path))
