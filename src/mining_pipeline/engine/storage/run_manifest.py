"""One verified reader for immutable current and historical scientific runs."""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_json
from mining_pipeline.core.datasets.paths import comparison_key, logical_path
from mining_pipeline.core.datasets.run_artifacts import (
    ArtifactSealError,
    RunOutputArtifact,
    has_symlink_component,
    reconcile_declared_output_artifacts,
    require_regular_file_under,
    sha256_file,
)
from mining_pipeline.core.datasets.run_records import (
    RECORDED_PHASE_IDS,
    RunStorageError,
    SourcePhaseBinding,
)
from mining_pipeline.core.datasets.sealed_records import Sha256, StrictRecord
from mining_pipeline.core.execution_policy import (
    ExecutionAuthorization,
    ExecutionMode,
    ExecutionPolicyBinding,
    ExecutionPolicyError,
    legacy_execution_mode,
    validate_execution_policy_binding,
)
from mining_pipeline.engine.input_snapshot import (
    InputHashCache,
    InputSnapshot,
    InputSnapshotEntry,
)
from mining_pipeline.engine.storage.run_storage import (
    POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS,
    RUN_LAYOUT_VERSION,
    RUN_MANIFEST_FORMAT_VERSION,
    SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS,
    RunLayout,
    validate_v3_phase_outcome_record,
    verify_sealed_artifacts,
)
from mining_pipeline.strict_json import StrictJSONError, dump_json, parse_json


class EvidenceManifestBinding(StrictRecord):
    """An evidence manifest a run bound while the evidence catalogue existed.

    The catalogue and its manifests are retired and new runs bind none, but manifests written
    before then still list their bindings and must stay readable.
    """

    manifest_id: Sha256
    manifest_sha256: Sha256
    catalog_entry_id: Sha256


@dataclass
class PhaseOutcome:
    phase_id: str
    name: str
    mode: str
    execution_mode: ExecutionMode
    status: str
    execution_status: str = "pending"
    evidence_status: str = "data_gap"
    advance_allowed: bool = False
    ingest_failures: list[dict[str, str | None]] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    output_artifacts: list[RunOutputArtifact] = field(default_factory=list)
    sealed_files: list[RunOutputArtifact] = field(default_factory=list)
    #: ``qaqc_passed`` means "no QA/QC item failed" — it is True even when items are
    #: still PENDING human completion. ``qaqc_pending`` is the companion signal: a
    #: consumer that needs true completion must read both (passed AND not pending).
    qaqc_passed: bool = False
    qaqc_pending: bool = False
    pending_human_review_or_qaqc_count: int = 0
    gate_status: str = ""
    gate_reason: str = ""
    gate_overridden: bool = False
    gate_provisional: bool = False
    authorization_ids: list[str] = field(default_factory=list)
    error: str = ""
    facts: dict[str, object] = field(default_factory=dict)
    source_record_sha256: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "phase_id": self.phase_id,
            "name": self.name,
            "mode": self.mode,
            "execution_mode": self.execution_mode.value,
            "status": self.status,
            "execution_status": self.execution_status,
            "evidence_status": self.evidence_status,
            "advance_allowed": self.advance_allowed,
            "ingest_failures": self.ingest_failures,
            "outputs": self.outputs,
            "output_artifacts": [
                artifact.model_dump(mode="json") for artifact in self.output_artifacts
            ],
            "sealed_files": [artifact.model_dump(mode="json") for artifact in self.sealed_files],
            "qaqc_passed": self.qaqc_passed,
            "qaqc_pending": self.qaqc_pending,
            "pending_human_review_or_qaqc_count": self.pending_human_review_or_qaqc_count,
            "gate": {
                "status": self.gate_status,
                "reason": self.gate_reason,
                "overridden": self.gate_overridden,
                "provisional": self.gate_provisional,
            },
            "authorization_ids": self.authorization_ids,
            "error": self.error,
            "facts": self.facts,
        }


@dataclass
class RunManifest:
    run_id: str
    started_at: str
    dry_run: bool
    override: bool
    selected_phases: list[str]
    phases: list[PhaseOutcome] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stopped_at: str = ""
    finished_at: str = ""
    #: Set when the run aborts during startup checks (before/at the phase loop) — records the
    #: error so even a failed run leaves a machine-readable manifest.
    error: str = ""
    manifest_format_version: str = RUN_MANIFEST_FORMAT_VERSION
    run_layout_version: str = RUN_LAYOUT_VERSION
    execution_identity: dict[str, str] = field(default_factory=dict)
    execution_environment: dict[str, str] = field(default_factory=dict)
    evidence_manifests: list[EvidenceManifestBinding] = field(default_factory=list)
    source_phases: list[SourcePhaseBinding] = field(default_factory=list)
    input_snapshots: list[InputSnapshot] = field(default_factory=list)
    execution_policy: ExecutionPolicyBinding | None = None
    authorizations: list[ExecutionAuthorization] = field(default_factory=list)
    used_authorization_ids: list[str] = field(default_factory=list)
    workflow: dict[str, object] | None = None

    def as_dict(self) -> dict[str, object]:
        startup_failed = (
            self.manifest_format_version == "4.0.0" and bool(self.error) and not self.phases
        )
        value: dict[str, object] = {
            "manifest_format_version": self.manifest_format_version,
            "run_layout_version": self.run_layout_version,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "dry_run": self.dry_run,
            "override": self.override,
            "selected_phases": self.selected_phases,
            "stopped_at": self.stopped_at,
            "error": self.error,
            "warnings": self.warnings,
            "execution_identity": self.execution_identity,
            "phases": [p.as_dict() for p in self.phases],
        }
        if self.manifest_format_version in {"2.3.0", "3.0.0", "4.0.0"}:
            if not self.execution_environment and not startup_failed:
                raise ValueError("run manifest v2.3 requires an execution-environment record")
            value["execution_environment"] = self.execution_environment
        if self.manifest_format_version != "2.0.0":
            value["evidence_manifests"] = [
                item.model_dump(mode="json") for item in self.evidence_manifests
            ]
            value["source_phases"] = [item.model_dump(mode="json") for item in self.source_phases]
        if self.manifest_format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS:
            if self.execution_policy is None:
                raise ValueError("policy-bound run manifest requires an execution-policy binding")
            value["execution_policy"] = self.execution_policy.model_dump(mode="json")
            value["authorizations"] = [item.model_dump(mode="json") for item in self.authorizations]
            value["used_authorization_ids"] = self.used_authorization_ids
        if self.manifest_format_version in {"3.0.0", "4.0.0"}:
            snapshot_phases_match = tuple(item.phase_id for item in self.input_snapshots) == tuple(
                self.selected_phases
            )
            if not snapshot_phases_match and not startup_failed:
                raise ValueError("run manifest v3 requires one ordered input snapshot per phase")
            value["input_snapshots"] = [
                item.model_dump(mode="json") for item in self.input_snapshots
            ]
        if self.manifest_format_version == "4.0.0":
            value["workflow"] = self.workflow
        return value


def _phase_outcome_from_dict(
    value: dict[str, Any], *, format_version: str, dry_run: bool
) -> PhaseOutcome:
    if not isinstance(value.get("facts", {}), dict):
        raise RunStorageError("phase scientific facts must be an object")
    if format_version in {"3.0.0", "4.0.0"}:
        try:
            validate_v3_phase_outcome_record(value)
        except ValueError as exc:
            raise RunStorageError("run manifest v3 phase state is inconsistent") from exc
    gate = value.get("gate")
    if not isinstance(gate, dict):
        raise RunStorageError("run manifest phase gate is malformed")
    artifacts = value.get("output_artifacts")
    sealed_files = value.get("sealed_files")
    if not isinstance(artifacts, list) or not isinstance(sealed_files, list):
        raise RunStorageError("run manifest phase artifact inventory is malformed")
    outputs = value.get("outputs")
    if not isinstance(outputs, list) or not all(isinstance(item, str) for item in outputs):
        raise RunStorageError("run manifest phase output inventory is malformed")
    raw_authorizations = value.get("authorization_ids", [])
    if not isinstance(raw_authorizations, list) or not all(
        isinstance(item, str) for item in raw_authorizations
    ):
        raise RunStorageError("run manifest phase authorization inventory is malformed")
    raw_ingest_failures = value.get("ingest_failures", [])
    if not isinstance(raw_ingest_failures, list) or not all(
        isinstance(item, dict)
        and all(isinstance(key, str) for key in item)
        and all(field is None or isinstance(field, str) for field in item.values())
        for item in raw_ingest_failures
    ):
        raise RunStorageError("run manifest phase input-failure inventory is malformed")
    if format_version not in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS and (
        raw_authorizations or "execution_mode" in value or "authorization_ids" in value
    ):
        raise RunStorageError("legacy run phase cannot claim execution-policy authorization")
    if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS and tuple(
        sorted(set(cast(list[str], raw_authorizations)))
    ) != tuple(raw_authorizations):
        raise RunStorageError("run manifest phase authorization inventory is inconsistent")
    try:
        phase_id = str(value["phase_id"])
        execution_mode = (
            ExecutionMode(value["execution_mode"])
            if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
            else legacy_execution_mode(phase_id, dry_run=dry_run)
        )
        return PhaseOutcome(
            phase_id=phase_id,
            name=str(value.get("name", f"Phase {phase_id}")),
            mode=str(value.get("mode", "")),
            execution_mode=execution_mode,
            status=str(value["status"]),
            execution_status=str(value.get("execution_status", "complete")),
            evidence_status=str(
                value.get(
                    "evidence_status",
                    "data_gap" if value.get("qaqc_pending") is True else "complete",
                )
            ),
            advance_allowed=value.get("advance_allowed", gate.get("status") == "go") is True,
            ingest_failures=cast(list[dict[str, str | None]], raw_ingest_failures),
            outputs=cast(list[str], outputs),
            output_artifacts=[RunOutputArtifact.model_validate(item) for item in artifacts],
            sealed_files=[RunOutputArtifact.model_validate(item) for item in sealed_files],
            qaqc_passed=value.get("qaqc_passed") is True,
            qaqc_pending=value.get("qaqc_pending") is True,
            pending_human_review_or_qaqc_count=int(
                value.get("pending_human_review_or_qaqc_count", 0)
            ),
            gate_status=str(gate.get("status", "")),
            gate_reason=str(gate.get("reason", "")),
            gate_overridden=gate.get("overridden") is True,
            gate_provisional=gate.get("provisional") is True,
            authorization_ids=cast(list[str], raw_authorizations),
            error=str(value.get("error", "")),
            facts=dict(value.get("facts", {})),
            source_record_sha256=sha256_json(value),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RunStorageError("run manifest phase record is malformed") from exc


def _parse_run_manifest(layout: RunLayout) -> RunManifest:
    try:
        data = parse_json(
            require_regular_file_under(
                layout.run_dir, layout.manifest_path, description="run manifest"
            ).read_bytes(),
            label="run manifest",
        )
    except (ArtifactSealError, OSError, UnicodeError, ValueError) as exc:
        raise RunStorageError(f"run manifest is unreadable: {layout.manifest_path}") from exc
    if not isinstance(data, dict):
        raise RunStorageError("run manifest root must be an object")
    data = cast(dict[str, Any], data)
    format_version = data.get("manifest_format_version")
    if format_version not in SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS:
        raise RunStorageError("run manifest format is unsupported for resume")
    if data.get("run_layout_version") != RUN_LAYOUT_VERSION:
        raise RunStorageError("run manifest layout is unsupported for resume")
    if data.get("run_id") != layout.run_id:
        raise RunStorageError("run manifest identity does not match its directory")
    phases = data.get("phases")
    identity = data.get("execution_identity")
    selected = data.get("selected_phases")
    raw_evidence = data.get("evidence_manifests", [])
    raw_source_phases = data.get("source_phases", [])
    raw_policy = data.get("execution_policy")
    raw_authorizations = data.get("authorizations", [])
    raw_used_authorizations = data.get("used_authorization_ids", [])
    raw_environment = data.get("execution_environment", {})
    raw_input_snapshots = data.get("input_snapshots", [])
    if (
        not isinstance(phases, list)
        or not all(isinstance(value, dict) for value in phases)
        or not isinstance(identity, dict)
        or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in identity.items()
        )
        or not isinstance(selected, list)
        or not all(isinstance(value, str) for value in selected)
        or not isinstance(raw_evidence, list)
        or not isinstance(raw_source_phases, list)
        or not isinstance(raw_authorizations, list)
        or not isinstance(raw_used_authorizations, list)
        or not all(isinstance(value, str) for value in raw_used_authorizations)
        or not isinstance(raw_environment, dict)
        or not isinstance(raw_input_snapshots, list)
        or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in raw_environment.items()
        )
    ):
        raise RunStorageError("run manifest execution identity is malformed")
    startup_failed = format_version == "4.0.0" and bool(data.get("error")) and not phases
    if format_version in {"2.3.0", "3.0.0", "4.0.0"} and not raw_environment and not startup_failed:
        raise RunStorageError("run manifest execution environment is missing")
    if format_version not in {"2.3.0", "3.0.0", "4.0.0"} and raw_environment:
        raise RunStorageError("legacy run manifest cannot claim an execution environment")
    try:
        manifest_evidence = [EvidenceManifestBinding.model_validate(item) for item in raw_evidence]
        source_phases = [SourcePhaseBinding.model_validate(item) for item in raw_source_phases]
        execution_policy = (
            ExecutionPolicyBinding.model_validate(raw_policy)
            if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
            else None
        )
        input_snapshots = [InputSnapshot.model_validate(item) for item in raw_input_snapshots]
    except ValueError as exc:
        raise RunStorageError("run manifest source or evidence binding is malformed") from exc
    try:
        authorizations = (
            [ExecutionAuthorization.model_validate(item) for item in raw_authorizations]
            if format_version in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS
            else []
        )
    except ValueError as exc:
        raise RunStorageError("run manifest records an invalid execution authorization") from exc
    source_ids = [item.phase_id for item in source_phases]
    if source_ids != sorted(set(source_ids)):
        raise RunStorageError("run manifest predecessor phase bindings are duplicated or unordered")
    if format_version == "2.0.0" and (manifest_evidence or source_phases):
        raise RunStorageError("run manifest v2.0 cannot claim source or accepted-evidence bindings")
    if format_version not in POLICY_BOUND_RUN_MANIFEST_FORMAT_VERSIONS and (
        raw_policy is not None or raw_authorizations or raw_used_authorizations
    ):
        raise RunStorageError("legacy run manifest cannot claim execution-policy authorization")
    if format_version in {"3.0.0", "4.0.0"}:
        if (
            tuple(item.phase_id for item in input_snapshots) != tuple(selected)
            and not startup_failed
        ):
            raise RunStorageError("run manifest input snapshots do not match phase selection")
        expected_phase_inputs_identity = sha256_json(
            {item.phase_id: item.snapshot_sha256 for item in input_snapshots}
        )
        if identity.get("phase_inputs_sha256") != expected_phase_inputs_identity and not (
            startup_failed and "phase_inputs_sha256" not in identity
        ):
            raise RunStorageError("run manifest phase-input identity is inconsistent")
    elif input_snapshots:
        raise RunStorageError("legacy run manifest cannot claim phase input snapshots")
    if execution_policy is not None and tuple(
        item.phase_id for item in execution_policy.phase_modes
    ) != tuple(selected):
        raise RunStorageError("run manifest execution-policy phases do not match selection")
    authorization_ids = {item.authorization_id for item in authorizations}
    used_authorization_ids = set(raw_used_authorizations)
    if (
        len(authorization_ids) != len(authorizations)
        or len(used_authorization_ids) != len(raw_used_authorizations)
        or not used_authorization_ids <= authorization_ids
    ):
        raise RunStorageError(
            "run manifest execution authorizations are duplicated or inconsistent"
        )
    dry_run = data.get("dry_run") is True
    parsed_phases = [
        _phase_outcome_from_dict(
            value,
            format_version=cast(str, format_version),
            dry_run=dry_run,
        )
        for value in phases
    ]
    if execution_policy is not None:
        policy_modes = {item.phase_id: item.execution_mode for item in execution_policy.phase_modes}
        authorization_map = {item.authorization_id: item for item in authorizations}
        for phase in parsed_phases:
            if phase.execution_mode is not policy_modes.get(phase.phase_id):
                raise RunStorageError("run phase execution mode contradicts execution policy")
            if not set(phase.authorization_ids) <= used_authorization_ids or any(
                phase.phase_id not in authorization_map[identity].scope_phase_ids
                for identity in phase.authorization_ids
            ):
                raise RunStorageError("run phase authorization inventory is inconsistent")
        if (
            data.get("finished_at")
            and not data.get("error")
            and used_authorization_ids != authorization_ids
        ):
            raise RunStorageError("completed run contains an unused execution authorization")
    return RunManifest(
        run_id=layout.run_id,
        started_at=str(data.get("started_at", "")),
        dry_run=dry_run,
        override=data.get("override") is True,
        selected_phases=cast(list[str], selected),
        phases=parsed_phases,
        warnings=[str(value) for value in data.get("warnings", [])],
        stopped_at=str(data.get("stopped_at", "")),
        finished_at=str(data.get("finished_at", "")),
        error=str(data.get("error", "")),
        manifest_format_version=cast(str, format_version),
        execution_identity=dict(identity),
        execution_environment=cast(dict[str, str], raw_environment),
        evidence_manifests=manifest_evidence,
        source_phases=source_phases,
        input_snapshots=input_snapshots,
        execution_policy=execution_policy,
        authorizations=authorizations,
        used_authorization_ids=cast(list[str], raw_used_authorizations),
        workflow=data.get("workflow"),
    )


def load_run_manifest(
    layout: RunLayout,
    *,
    for_resume: bool = False,
    verify: bool = True,
    cache: InputHashCache | None = None,
) -> RunManifest:
    """Read one run; seals remain authoritative even if a later phase failed.

    Historical runs are read-only. Their attributed decisions are preserved exactly; reading a
    record cannot create an approval or promote a provisional result into validated evidence.

    ``verify`` hashes this run's own seals. A bound predecessor is checked by the exact manifest
    bytes and phase record it was bound to, not by re-hashing its files and its own lineage:
    the predecessor's seal was verified when it was bound, and repeating that recursively made
    every read cost the whole ancestry.
    """
    try:
        manifest_path = require_regular_file_under(
            layout.run_dir, layout.manifest_path, description="run manifest"
        )
        before = sha256_file(manifest_path)
    except (ArtifactSealError, OSError) as exc:
        raise RunStorageError(f"run manifest is unreadable: {layout.manifest_path}") from exc
    manifest = _parse_run_manifest(layout)
    if for_resume and manifest.manifest_format_version != RUN_MANIFEST_FORMAT_VERSION:
        raise RunStorageError("historical manifests are read-only; start a new run to execute")
    try:
        started = datetime.fromisoformat(manifest.started_at)
        finished = datetime.fromisoformat(manifest.finished_at) if manifest.finished_at else None
        if started.tzinfo is None or (
            finished is not None and (finished.tzinfo is None or finished < started)
        ):
            raise ValueError("timestamps must be ordered and timezone-aware")
    except ValueError as exc:
        raise RunStorageError("run manifest timestamps are invalid") from exc
    selected = manifest.selected_phases
    if any(item not in RECORDED_PHASE_IDS for item in selected):
        raise RunStorageError("run manifest contains an unknown phase")
    if not selected or selected != sorted(set(selected), key=RECORDED_PHASE_IDS.index):
        raise RunStorageError("run manifest selection must be unique and in workflow order")
    if [item.phase_id for item in manifest.phases] != selected[: len(manifest.phases)]:
        raise RunStorageError("run manifest phases are not an ordered prefix of its selection")
    startup_failed = (
        manifest.manifest_format_version == "4.0.0" and bool(manifest.error) and not manifest.phases
    )
    if (
        manifest.execution_environment
        and manifest.execution_identity.get("environment_sha256")
        != sha256_json(manifest.execution_environment)
        and not (startup_failed and "environment_sha256" not in manifest.execution_identity)
    ):
        raise RunStorageError("run execution-environment identity is inconsistent")
    if manifest.execution_policy is not None:
        try:
            validate_execution_policy_binding(
                manifest.execution_policy, selected, dry_run=manifest.dry_run
            )
        except ExecutionPolicyError as exc:
            raise RunStorageError(f"run execution-policy binding is unauthorized: {exc}") from exc
    if (
        manifest.manifest_format_version == "4.0.0"
        and manifest.workflow is not None
        and not startup_failed
    ):
        if not isinstance(manifest.workflow, dict) or set(manifest.workflow) != {
            "id",
            "spec",
            "spec_sha256",
        }:
            raise RunStorageError("run workflow binding is malformed")
        specification = manifest.workflow.get("spec")
        if not isinstance(specification, str) or not any(
            entry.sha256 == manifest.workflow["spec_sha256"]
            and entry.resolved_path is not None
            and logical_path(Path(entry.resolved_path)) == logical_path(Path(specification))
            for snapshot in manifest.input_snapshots
            for entry in snapshot.entries
        ):
            raise RunStorageError("run workflow spec identity is inconsistent")
    for phase in manifest.phases:
        if phase.status not in {"ok", "dry-run"}:
            if phase.output_artifacts or phase.sealed_files or phase.outputs:
                raise RunStorageError("failed execution cannot declare a completed seal")
            continue
        if phase.qaqc_pending != (phase.pending_human_review_or_qaqc_count > 0):
            raise RunStorageError("phase QA/QC pending count is inconsistent")
        if manifest.dry_run:
            if phase.output_artifacts:
                raise RunStorageError("dry runs cannot supply scientific products")
        else:
            try:
                phase.output_artifacts = list(
                    reconcile_declared_output_artifacts(
                        phase.outputs, phase.output_artifacts, phase.sealed_files
                    )
                )
            except (ArtifactSealError, ValueError) as exc:
                raise RunStorageError("phase artifact inventory is inconsistent") from exc
        if any(
            tuple(Path(item.path).parts[:2]) != ("phases", phase.phase_id)
            for item in phase.sealed_files
        ):
            raise RunStorageError("phase seal contains a foreign phase artifact")
        if verify:
            verify_sealed_artifacts(layout, phase.sealed_files, cache=cache)
    if verify:
        for binding in manifest.source_phases:
            source_layout = RunLayout(layout.runs_root, binding.source_run_id)
            try:
                bound_manifest_sha256 = sha256_file(source_layout.manifest_path)
            except OSError as exc:
                raise RunStorageError("bound predecessor manifest is unreadable") from exc
            if bound_manifest_sha256 != binding.source_manifest_sha256:
                raise RunStorageError("bound predecessor identity changed")
            source = load_run_manifest(source_layout, verify=False)
            phase = next(
                (item for item in source.phases if item.phase_id == binding.phase_id), None
            )
            if (
                source.dry_run
                or not source.finished_at
                or phase is None
                or phase.status != "ok"
                or not phase.qaqc_passed
            ):
                raise RunStorageError("bound predecessor is not completed scientific evidence")
            if (
                sha256_file(source_layout.manifest_path) != binding.source_manifest_sha256
                or phase.source_record_sha256 != binding.source_phase_sha256
            ):
                raise RunStorageError("bound predecessor identity changed")
    if sha256_file(layout.manifest_path) != before:
        raise RunStorageError("run manifest changed during verification")
    return manifest


def _run_folder_records(inputs: object) -> Iterator[dict[str, Any]]:
    """Each run record of an operation's ``sealed_run_inputs``; an external delivery has none."""

    for value in inputs.values() if isinstance(inputs, dict) else ():
        for record in value if isinstance(value, list) else (value,):
            if isinstance(record, dict):
                yield cast(dict[str, Any], record)


def bound_run_folders(phases: object) -> Iterator[tuple[object, object]]:
    """(run id, runs root) of each sealed run folder an operation's phase facts record."""

    for phase in phases if isinstance(phases, list) else ():
        facts = phase.get("facts") if isinstance(phase, dict) else None
        inputs = facts.get("sealed_run_inputs") if isinstance(facts, dict) else None
        for record in _run_folder_records(inputs):
            yield record.get("run_id"), record.get("runs_root")


def record_consumer(
    consumer: RunLayout,
    sealed_run_inputs: Mapping[str, object],
    snapshot: InputSnapshot | None = None,
) -> None:
    """Leave a note in each run that ``consumer`` binds or reads a file of, naming ``consumer``.

    ``run_consumers`` reads the manifests of one runs root only, so without the note a run bound
    from another work root could not know it is bound. That holds for a run folder the operation
    binds and equally for a file in another run that a configuration or native specification
    names by its path alone, which the input ``snapshot`` lists: `runs prune` of one work root
    would otherwise delete a run another work root reads. The consumer writes its notes before
    it executes and then checks that each bound manifest still has the bytes it bound: a bound run
    in another work root is resumed under that root's lock, not the consumer's, and could have
    been rewritten between the binding and the note.
    """

    identity = {"run_id": consumer.run_id, "runs_root": consumer.runs_root.resolve().as_posix()}
    note, name = dump_json(identity).encode("utf-8"), f"{sha256_json(identity)}.json"

    def leave_note(bound: RunLayout) -> None:
        folder = bound.consumers_dir
        if has_symlink_component(folder):
            raise RunStorageError(f"run consumer notes must not use a symlink: {folder}")
        try:
            atomic_bytes(folder / name, note)
        except OSError as exc:
            raise RunStorageError(
                f"cannot note in bound run {bound.run_dir} that run {consumer.run_id} binds it"
            ) from exc

    for record in _run_folder_records(dict(sealed_run_inputs)):
        bound = RunLayout(Path(str(record["runs_root"])), str(record["run_id"]))
        leave_note(bound)
        if sha256_file(bound.manifest_path) != record["manifest_sha256"]:
            raise RunStorageError(f"bound run {bound.run_dir} changed after it was bound")
    for bound in runs_read_by_path(snapshot.entries if snapshot is not None else ()):
        if logical_path(bound.run_dir) != logical_path(consumer.run_dir):
            leave_note(bound)


def runs_read_by_path(entries: Iterable[InputSnapshotEntry]) -> list[RunLayout]:
    """The runs, in any runs root, holding a file an input snapshot lists (``run_holding``).

    Only a folder that is a runs root (``is_runs_root``) holds runs, so a delivery's copied run
    records, laid out like runs, are not taken for runs.
    """

    from mining_pipeline.engine.storage.run_inventory import is_runs_root, run_holding

    by_folder: dict[str, RunLayout | None] = {}
    found: dict[str, RunLayout] = {}
    for entry in entries:
        text = entry.resolved_path or entry.configured_path
        if not text or comparison_key(text) is None:
            continue
        folder = os.path.dirname(os.path.abspath(text))
        key = cast(str, comparison_key(folder))
        if key not in by_folder:
            run = run_holding(Path(text))
            by_folder[key] = run.layout if run is not None and is_runs_root(run.runs_root) else None
        bound = by_folder[key]
        if bound is not None:
            found.setdefault(cast(str, comparison_key(str(bound.run_dir))), bound)
    return list(found.values())


def _reads_by_path(manifest: dict[str, Any], run_dir: Path) -> bool:
    """Whether a run's recorded input snapshots list a file in the sealed phases of ``run_dir``."""

    prefix = cast(str, comparison_key(str(Path(os.path.abspath(run_dir)) / "phases"))) + os.sep
    for snapshot in manifest.get("input_snapshots") or ():
        for entry in snapshot.get("entries") or () if isinstance(snapshot, dict) else ():
            for text in (entry.get("resolved_path"), entry.get("configured_path")):
                key = comparison_key(text) if isinstance(text, str) else None
                if key is not None and key.startswith(prefix):
                    return True
    return False


def _noted_consumer(note: Path, run_id: str, resolved_root: str) -> str | None:
    """The consumer a note names, while it may still bind this run; None once it cannot.

    A consumer that has not finished may yet record the binding, so it counts until it finishes
    or its run folder is removed. A note that cannot be read counts as itself.
    """

    try:
        data = parse_json(note.read_bytes(), label="run consumer note")
        if not isinstance(data, dict):
            raise ValueError("run consumer note must be an object")
        named = cast(dict[str, object], data)
        consumer = RunLayout(Path(str(named["runs_root"])), str(named["run_id"]))
    except KeyError, OSError, RunStorageError, ValueError:
        return note.as_posix()
    if not consumer.run_dir.is_dir():
        return None
    name = (
        consumer.run_id
        if consumer.runs_root.resolve().as_posix() == resolved_root
        else consumer.run_dir.resolve().as_posix()
    )
    try:
        manifest = parse_json(consumer.manifest_path.read_bytes(), label="run manifest")
    except OSError, StrictJSONError:
        return name
    if not isinstance(manifest, dict) or not manifest.get("finished_at"):
        return name
    data = cast(dict[str, Any], manifest)
    bound = (run_id, resolved_root) in set(bound_run_folders(data.get("phases"))) or (
        _reads_by_path(data, Path(resolved_root) / run_id)
    )
    return name if bound else None


def run_consumers(runs_root: Path, run_id: str) -> tuple[str, ...]:
    """Runs that bind ``run_id``: as a recorded predecessor or as an operation's run folder.

    Either binding pins the source manifest's exact bytes, so rewriting a bound run invalidates
    every consumer. Runs recorded predecessor phases (``source_phases``) until the numbered phases
    were retired; an operation records each run folder it reads in its facts, and leaves a note
    in that run (``record_consumer``). A consumer in this runs root is named by its run id, one in
    another work root by its run folder.

    The manifests of this runs root are read directly rather than through the verifying reader: a
    consumer whose own seal has drifted still names this run, and must still protect it. A
    consumer in another work root is found only by its note, so a binding made from another work
    root before operations left notes is not found.
    """

    root = Path(runs_root)
    if not root.is_dir():
        return ()
    resolved_root = root.resolve().as_posix()
    consumers: list[str] = []
    for manifest_path in sorted(root.glob("*/run_manifest.json")):
        if manifest_path.parent.name == run_id:
            continue
        try:
            data = parse_json(manifest_path.read_bytes(), label="run manifest")
        except OSError, StrictJSONError:
            continue
        if not isinstance(data, dict):
            continue
        bindings = data.get("source_phases")
        predecessor = isinstance(bindings, list) and any(
            isinstance(item, dict) and item.get("source_run_id") == run_id for item in bindings
        )
        folder = (run_id, resolved_root) in set(bound_run_folders(data.get("phases")))
        if predecessor or folder:
            consumers.append(manifest_path.parent.name)
    consumers.extend(noted_consumers(root, run_id))
    return tuple(dict.fromkeys(consumers))


def noted_consumers(runs_root: Path, run_id: str) -> tuple[str, ...]:
    """The consumers that left a note in run ``run_id`` and may still bind it.

    Named as ``run_consumers`` names them; a note that cannot be read is named by its own path.
    """

    root = Path(runs_root)
    if not root.is_dir():
        return ()
    resolved_root = root.resolve().as_posix()
    consumers = (
        _noted_consumer(note, run_id, resolved_root)
        for note in sorted(RunLayout(root, run_id).consumers_dir.glob("*.json"))
    )
    return tuple(dict.fromkeys(item for item in consumers if item is not None))
