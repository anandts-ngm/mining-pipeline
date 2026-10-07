"""Bind verified producing records and imagery refreshes for final packaging."""

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    RunOutputArtifact,
    reconcile_declared_output_artifacts,
    require_regular_file_under,
    sha256_file,
)
from mining_pipeline.core.datasets.source_traceability import load_phase03_source_traceability
from mining_pipeline.core.execution_policy import (
    ExecutionPolicyBinding,
    validate_execution_policy_binding,
)
from mining_pipeline.engine.input_snapshot import InputSnapshot, InputSnapshotEntry, InputStatus
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.engine.publication.results_view import ResultsViewManifest
from mining_pipeline.engine.storage.results_preservation import drone_package_source
from mining_pipeline.engine.storage.run_storage import (
    RUN_LAYOUT_VERSION,
    RunLayout,
    RunStorageError,
    SourcePhaseBinding,
    resolve_source_phase,
    validate_run_id,
    validate_v3_phase_outcome_record,
    verify_sealed_artifacts,
)
from mining_pipeline.phases.base import PhaseResult, RunContext


def preserved_drone_sources(
    ctx: RunContext,
    root: Path,
    phase_dirs: dict[str, Path],
    phase_artifacts: dict[str, tuple[RunOutputArtifact, ...]],
    result: PhaseResult,
) -> tuple[dict[Path, Path], str]:
    configured = ctx.config.phase99_drone_results_root
    if configured is None:
        return {}, ""
    if "05" not in phase_dirs:
        raise ValueError("preserved drone imagery requires a bound Phase 05 terrain run")
    source_id = ctx.source_phase_run_ids.get("05", ctx.run_id)
    source, artifacts, aliases, view = drone_package_source(
        configured, source_id, phase_dirs["05"], phase_artifacts["05"]
    )
    phase_dirs["05"], phase_artifacts["05"] = source, artifacts
    provenance = root / "09_Final_Report_Package" / "Preserved_Drone_View_v01.json"
    provenance.parent.mkdir(parents=True, exist_ok=True)
    provenance.write_text(view.model_dump_json(indent=2) + "\n", encoding="utf-8")
    result.add_output(provenance)
    return aliases, f"Drone imagery and terrain packaged from verified results view {view.view_id}."


@dataclass
class DeliverySourceLineage:
    phase_id: str
    source_run_id: str
    source_manifest_sha256: str = ""
    source_phase_record_sha256: str = ""
    source_manifest_state: str = "unavailable"
    source_manifest_snapshot_sha256: str = ""
    source_run_started_at: str = ""
    source_run_finished_at: str = ""
    inventory: list[dict[str, Any]] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.phase_id == "99":
            return "package_control"
        refresh = [
            row
            for row in self.records
            if row["record_status"] in {"verified_refresh_archive", "verified_refresh_view"}
        ]
        if refresh:
            return (
                "verified_refresh_archive"
                if all(row["record_status"] == "verified_refresh_archive" for row in refresh)
                else "verified_refresh_view"
            )
        if any(row["record_status"] == "recorded_file_use" for row in self.records):
            return "qualified_recorded_use"
        if any(row["record_status"] == "trace_bound_selected_set" for row in self.records):
            return "source_bound_inventory"
        return "inventory_only" if self.inventory else "unavailable"

    @property
    def summary(self) -> str:
        if self.phase_id == "99":
            return "derived package control from sealed phase products"
        if self.status == "verified_refresh_archive":
            return "verified imagery refresh archive; separate from retained terrain run; raw observation use unavailable"
        if self.status == "verified_refresh_view":
            return "verified imagery refresh view; original archive bytes unavailable; separate from retained terrain run"
        if self.status == "unavailable":
            return "producing source lineage unavailable; no recorded input evidence"
        examples = sorted(
            {
                Path(str(row["resolved_path"] or row["configured_path"])).name
                for row in self.inventory
                if row["disposition"] == "consumed"
            }
        )
        names = ", ".join(examples[:5])
        if len(examples) > 5:
            names += f" (+{len(examples) - 5} more)"
        return (
            f"Phase-level {self.status}: {len(self.inventory)} inventoried inputs"
            + (f"; {names}" if names else "")
            + "; selected/bound inputs do not establish per-product observation use"
        )

    @property
    def identity(self) -> str:
        return sha256_value(
            {
                "phase_id": self.phase_id,
                "source_run_id": self.source_run_id,
                "source_manifest_sha256": self.source_manifest_sha256,
                "source_phase_record_sha256": self.source_phase_record_sha256,
                "source_manifest_state": self.source_manifest_state,
                "source_manifest_snapshot_sha256": self.source_manifest_snapshot_sha256,
                "source_run_started_at": self.source_run_started_at,
                "source_run_finished_at": self.source_run_finished_at,
                "inventory": self.inventory,
                "records": self.records,
                "gaps": self.gaps,
            }
        )


@dataclass(frozen=True)
class _ProducingPhase:
    phase_id: str
    run_id: str
    root: Path
    artifacts: tuple[RunOutputArtifact, ...]
    manifest: dict[str, Any]
    manifest_sha256: str
    phase_sha256: str
    snapshot: InputSnapshot | None
    manifest_state: str
    manifest_snapshot_sha256: str


def _json_identity(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate producing manifest field: {key}")
        result[key] = value
    return result


class _LineageResolver:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.loaded: dict[tuple[str, str], _ProducingPhase | None] = {}
        self.archive_inventories: dict[
            tuple[str, str], tuple[RunOutputArtifact, list[dict[str, Any]]] | None
        ] = {}

    def load(self, phase_id: str, run_id: str) -> _ProducingPhase | None:
        validate_run_id(run_id)
        key = (phase_id, run_id)
        if key in self.loaded:
            return self.loaded[key]
        layout = self.ctx.config.runs_root / run_id
        manifest_path = layout / "run_manifest.json"
        if not manifest_path.exists():
            self.loaded[key] = None
            return None
        try:
            manifest_path = require_regular_file_under(
                layout, manifest_path, description="producing run manifest"
            )
            manifest_bytes = manifest_path.read_bytes()
            manifest_snapshot_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
            data = json.loads(manifest_bytes.decode("utf-8"), object_pairs_hook=_unique_json_object)
            if not isinstance(data, dict) or data.get("run_id") != run_id:
                raise ValueError("producing run identity contradicts source selection")
            if run_id != self.ctx.run_id or data.get("finished_at"):
                resolved = resolve_source_phase(
                    self.ctx.config.runs_root,
                    phase_id,
                    run_id,
                    require_advance=False,
                    require_qaqc_passed=False,
                )
                artifacts = resolved.sealed_files
                root = resolved.phase_dir
                manifest_sha256 = resolved.binding.source_manifest_sha256
                phase_sha256 = resolved.binding.source_phase_sha256
                if manifest_sha256 != manifest_snapshot_sha256:
                    raise RunStorageError(
                        "producing manifest changed while lineage was being verified"
                    )
                manifest_state = "completed"
            else:
                if data.get("finished_at") != "":
                    raise ValueError(
                        "current producing run completion declaration must be an explicit empty string"
                    )
                started = datetime.fromisoformat(data["started_at"])
                if started.tzinfo is None or started.utcoffset() is None:
                    raise ValueError("current producing run chronology must be timezone-aware")
                if (
                    data.get("manifest_format_version") != "3.0.0"
                    or data.get("run_layout_version") != RUN_LAYOUT_VERSION
                    or data.get("dry_run") is not False
                ):
                    raise ValueError("current producing run contract is invalid")
                policy = ExecutionPolicyBinding.model_validate(data.get("execution_policy"))
                validate_execution_policy_binding(policy, data["selected_phases"], dry_run=False)
                if [item.phase_id for item in policy.phase_modes] != data["selected_phases"]:
                    raise ValueError("current producing execution-policy selection is inconsistent")
                selected = [row for row in data["phases"] if row["phase_id"] == phase_id]
                if len(selected) != 1 or selected[0]["status"] != "ok":
                    raise ValueError("current producing phase is not sealed and complete")
                validate_v3_phase_outcome_record(selected[0])
                mode = next(
                    item.execution_mode.value
                    for item in policy.phase_modes
                    if item.phase_id == phase_id
                )
                if selected[0].get("execution_mode") != mode:
                    raise ValueError(
                        "current producing phase execution mode contradicts its policy"
                    )
                artifacts = tuple(
                    RunOutputArtifact.model_validate(row) for row in selected[0]["sealed_files"]
                )
                outputs = reconcile_declared_output_artifacts(
                    selected[0]["outputs"],
                    (
                        RunOutputArtifact.model_validate(row)
                        for row in selected[0]["output_artifacts"]
                    ),
                    artifacts,
                )
                if set(self.ctx.output_artifacts_for(phase_id)) != set(outputs):
                    raise ValueError("current producing artifact identity contradicts context")
                root = layout / "phases" / phase_id
                if root.resolve() != self.ctx.phase_dir(phase_id).resolve():
                    raise ValueError("current producing phase location contradicts context")
                manifest_sha256 = ""
                phase_sha256 = _json_identity(selected[0])
                manifest_state = "in_progress_snapshot"
            snapshots = tuple(
                InputSnapshot.model_validate(row) for row in data.get("input_snapshots", [])
            )
            if data.get("manifest_format_version") == "3.0.0":
                if [item.phase_id for item in snapshots] != data.get("selected_phases"):
                    raise ValueError("producing snapshot selection is inconsistent")
                expected = _json_identity(
                    {item.phase_id: item.snapshot_sha256 for item in snapshots}
                )
                if data["execution_identity"].get("phase_inputs_sha256") != expected:
                    raise ValueError("producing snapshot identity is inconsistent")
                if data["execution_identity"].get("environment_sha256") != _json_identity(
                    data["execution_environment"]
                ):
                    raise ValueError("producing environment identity is inconsistent")
            matches = [item for item in snapshots if item.phase_id == phase_id]
            if len(matches) > 1:
                raise ValueError("producing phase has duplicate input snapshots")
            result = _ProducingPhase(
                phase_id,
                run_id,
                root,
                artifacts,
                data,
                manifest_sha256,
                phase_sha256,
                matches[0] if matches else None,
                manifest_state,
                manifest_snapshot_sha256,
            )
            if manifest_state == "in_progress_snapshot":
                if any(
                    not artifact.path.startswith(f"phases/{phase_id}/") for artifact in artifacts
                ):
                    raise RunStorageError("current producing artifact belongs to a different phase")
                verify_sealed_artifacts(RunLayout(self.ctx.config.runs_root, run_id), artifacts)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RunStorageError(
                f"producing lineage identity is invalid: {run_id}/{phase_id}: {exc}"
            ) from exc
        self.loaded[key] = result
        return result

    def predecessor(self, source: _ProducingPhase, phase_id: str) -> _ProducingPhase | None:
        phases = [row for row in source.manifest.get("phases", []) if row["phase_id"] == phase_id]
        if phases:
            if len(phases) != 1:
                raise RunStorageError("producing predecessor phase is duplicated")
            return self.load(phase_id, source.run_id)
        matches = [
            SourcePhaseBinding.model_validate(row)
            for row in source.manifest.get("source_phases", [])
            if row["phase_id"] == phase_id
        ]
        if not matches:
            return None
        if len(matches) != 1:
            raise RunStorageError("producing predecessor binding is duplicated")
        binding = matches[0]
        parent = self.load(phase_id, binding.source_run_id)
        if parent is not None and (
            parent.manifest_sha256 != binding.source_manifest_sha256
            or parent.phase_sha256 != binding.source_phase_sha256
        ):
            raise RunStorageError("recorded predecessor identity contradicts its producing run")
        return parent

    @staticmethod
    def artifact_path(source: _ProducingPhase, artifact: RunOutputArtifact) -> Path:
        prefix = f"phases/{source.phase_id}/"
        if not artifact.path.startswith(prefix):
            raise RunStorageError("producing artifact belongs to a different phase")
        target = require_regular_file_under(
            source.root,
            source.root / artifact.path[len(prefix) :],
            description="producing source record",
        )
        if target.stat().st_size != artifact.size_bytes or sha256_file(target) != artifact.sha256:
            raise RunStorageError("producing source record bytes contradict their seal")
        return target

    def collect(
        self, source: _ProducingPhase, result: DeliverySourceLineage, visited: set[tuple[str, str]]
    ) -> None:
        key = (source.phase_id, source.run_id)
        if key in visited:
            return
        visited.add(key)
        if source.snapshot is None:
            result.gaps.append(
                {
                    "phase_id": source.phase_id,
                    "source_run_id": source.run_id,
                    "reason": "producing input snapshot unavailable in legacy run",
                }
            )
        else:
            for entry in source.snapshot.entries:
                result.inventory.append(
                    _inventory_row(
                        source,
                        entry,
                        "unrecorded"
                        if entry.status is InputStatus.CONSUMED
                        else entry.status.value,
                    )
                )
        records = [
            item
            for item in source.artifacts
            if source.phase_id == "03"
            and item.path.endswith("_Phase3_Source_Traceability.json")
            or source.phase_id == "10"
            and item.path.endswith("_Evidence_Source_Register.xlsx")
        ]
        if not records:
            result.gaps.append(
                {
                    "phase_id": source.phase_id,
                    "source_run_id": source.run_id,
                    "reason": "persisted actual file-use records unavailable; snapshot is pre-execution inventory",
                }
            )
        for artifact in records:
            path = self.artifact_path(source, artifact)
            if source.phase_id == "03":
                self.trace(source, path, artifact, result, visited)
            else:
                self.source_register(source, path, artifact, result, visited)

    def trace(
        self,
        source: _ProducingPhase,
        path: Path,
        artifact: RunOutputArtifact,
        result: DeliverySourceLineage,
        visited: set[tuple[str, str]],
    ) -> None:
        del visited
        trace = load_phase03_source_traceability(path)
        if trace.phase03_run_id != source.run_id:
            raise RunStorageError("Phase03 source trace contradicts the producing run")
        parent = self.predecessor(source, "00")
        if parent is not None and parent.run_id != trace.phase00_source_run_id:
            raise RunStorageError("Phase03 trace predecessor run identity contradicts its binding")
        if parent is None:
            result.gaps.append(
                {
                    "phase_id": source.phase_id,
                    "source_run_id": source.run_id,
                    "reason": "Phase03 trace has no verified Phase00 predecessor",
                }
            )
            return
        for index, record in enumerate(trace.records, start=1):
            matches = [
                item
                for item in parent.artifacts
                if item.path == f"phases/00/{record.source_relative_path}"
            ]
            if (
                len(matches) != 1
                or matches[0].sha256 != record.source_sha256
                or matches[0].size_bytes != record.source_size_bytes
            ):
                raise RunStorageError("Phase03 trace source identity contradicts Phase00 seal")
            self.artifact_path(parent, matches[0])
            source_record = {
                "phase_id": source.phase_id,
                "source_run_id": source.run_id,
                "source_phase_id": "00",
                "predecessor_run_id": parent.run_id,
                "source_file": record.source_relative_path,
                "role": record.methodology_action,
                "record_status": "trace_bound_selected_set",
                "input_no": record.input_no,
                "source_sha256": record.source_sha256,
                "source_size_bytes": record.source_size_bytes,
                "record_path": artifact.path,
                "record_sha256": artifact.sha256,
                "record_locator": f"records[{index - 1}]",
                "predecessor_manifest_sha256": parent.manifest_sha256,
                "predecessor_phase_record_sha256": parent.phase_sha256,
            }
            result.records.append(source_record)
            inventory = self.archive_inventory(parent)
            if inventory is not None:
                entry = self.original_from_archive_inventory(
                    parent,
                    inventory,
                    record.input_no,
                    record.source_relative_path,
                    source_record,
                    result,
                )
                selected = [entry] if entry is not None else []
            else:
                selected = (
                    []
                    if parent.snapshot is None
                    else [
                        entry
                        for entry in parent.snapshot.entries
                        if (
                            f"raw:{record.input_no:03d}" in entry.source_keys
                            or f"raw-tree:{record.source_relative_path}" in entry.source_keys
                        )
                        and entry.sha256 == record.source_sha256
                        and entry.size_bytes == record.source_size_bytes
                        and entry.status is InputStatus.CONSUMED
                    ]
                )
            if len(selected) != 1:
                result.gaps.append(
                    {
                        "phase_id": "00",
                        "source_run_id": parent.run_id,
                        "reason": f"original input #{record.input_no} snapshot identity unavailable or ambiguous; working copy remains trace-bound",
                    }
                )
                continue
            for entry in selected:
                result.inventory.append(_inventory_row(parent, entry, "trace_bound_selected_set"))

    def archive_inventory(
        self, source: _ProducingPhase
    ) -> tuple[RunOutputArtifact, list[dict[str, Any]]] | None:
        import pandas as pd

        key = (source.phase_id, source.run_id)
        if key not in self.archive_inventories:
            artifacts = [
                item
                for item in source.artifacts
                if item.path.endswith("Input_Master_Inventory.xlsx")
            ]
            if len(artifacts) > 1:
                raise RunStorageError("Phase00 original source inventory is ambiguous")
            if not artifacts:
                self.archive_inventories[key] = None
            else:
                path = self.artifact_path(source, artifacts[0])
                table = pd.read_excel(
                    path, sheet_name="Master Inventory", dtype=str, keep_default_na=False
                )
                if not {"no", "raw_path", "working_copy_path", "checksum_sha256"} <= set(
                    table.columns
                ) or not all(isinstance(column, str) for column in table.columns):
                    raise RunStorageError("Phase00 original source inventory schema is invalid")
                self.archive_inventories[key] = (
                    artifacts[0],
                    cast(list[dict[str, Any]], table.to_dict("records")),
                )
        return self.archive_inventories[key]

    def original_from_archive_inventory(
        self,
        source: _ProducingPhase,
        inventory: tuple[RunOutputArtifact, list[dict[str, Any]]],
        input_no: int,
        working_relative_path: str,
        source_record: dict[str, Any],
        result: DeliverySourceLineage,
    ) -> InputSnapshotEntry | None:
        artifact, rows = inventory
        matches = [
            (index, row) for index, row in enumerate(rows, start=2) if row["no"] == str(input_no)
        ]
        if len(matches) > 1:
            raise RunStorageError("Phase00 original source inventory input identity is duplicated")
        if not matches:
            return None
        index, row = matches[0]
        expected_working = source.root / working_relative_path
        if not row["working_copy_path"] or _path_identity(
            row["working_copy_path"]
        ) != _path_identity(str(expected_working)):
            raise RunStorageError(
                "Phase00 inventory working-copy path contradicts the source trace"
            )
        source_record.update(
            {
                "original_inventory_path": artifact.path,
                "original_inventory_sha256": artifact.sha256,
                "original_inventory_locator": f"Master Inventory!row{index}",
                "original_raw_path": row["raw_path"],
                "original_raw_sha256": row["checksum_sha256"],
                "provider_identity_status": "producer_recorded_not_provider_reauthenticated",
                "provider_identity": json.dumps(
                    {
                        key: row.get(key, "")
                        for key in (
                            "drive_file_id",
                            "drive_theme_folder",
                            "manifest_size_bytes",
                            "manifest_status",
                            "original_filename",
                            "source_note",
                        )
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            }
        )
        if not row["raw_path"] or source.snapshot is None:
            return None
        original_id = _path_identity(row["raw_path"])
        numbered = [
            entry for entry in source.snapshot.entries if f"raw:{input_no:03d}" in entry.source_keys
        ]
        if len(numbered) > 1 or (
            numbered
            and (
                not numbered[0].resolved_path
                or _path_identity(numbered[0].resolved_path) != original_id
            )
        ):
            raise RunStorageError(
                "Phase00 inventory original path contradicts its registered input identity"
            )
        candidates = [
            entry
            for entry in source.snapshot.entries
            if entry.resolved_path and _path_identity(entry.resolved_path) == original_id
        ]
        if len(candidates) > 1:
            raise RunStorageError("Phase00 inventory original path is ambiguous in its snapshot")
        if not candidates:
            return None
        entry = candidates[0]
        if entry.status is not InputStatus.CONSUMED or entry.sha256 != row["checksum_sha256"]:
            raise RunStorageError(
                "Phase00 inventory raw source identity contradicts its input snapshot"
            )
        source_record["original_raw_size_bytes"] = entry.size_bytes
        declared_size = row.get("manifest_size_bytes", "")
        source_record["provider_size_status"] = (
            "producer_recorded_size_matches_snapshot"
            if str(declared_size).isdigit() and int(declared_size) == entry.size_bytes
            else "producer_recorded_size_differs_from_snapshot"
            if str(declared_size).isdigit()
            else "provider_size_unavailable"
        )
        original = paths.accessible_path(Path(row["raw_path"]), resolve=False)
        if original.exists():
            verified = require_regular_file_under(
                original.parent, original, description="original Phase00 source"
            )
            if verified.stat().st_size != entry.size_bytes or sha256_file(verified) != entry.sha256:
                raise RunStorageError(
                    "original Phase00 bytes contradict their recorded snapshot identity"
                )
            source_record["original_raw_verification"] = "verified_current_original_bytes"
        else:
            source_record["original_raw_verification"] = "snapshot_bound_original_bytes_unavailable"
            result.gaps.append(
                {
                    "phase_id": "00",
                    "source_run_id": source.run_id,
                    "reason": f"original current bytes unavailable for input #{input_no}; sealed snapshot and inventory still bind historical identity",
                }
            )
        return entry

    def source_register(
        self,
        source: _ProducingPhase,
        path: Path,
        artifact: RunOutputArtifact,
        result: DeliverySourceLineage,
        visited: set[tuple[str, str]],
    ) -> None:
        import pandas as pd

        table = pd.read_excel(path, sheet_name="sources", dtype=str, keep_default_na=False)
        if not {"source_phase", "source_file", "role"} <= set(table.columns):
            raise RunStorageError("producing source register schema is invalid")
        for index, row in enumerate(table.to_dict("records"), start=2):
            declared_phase = str(row["source_phase"])
            phase_token = declared_phase.strip()
            valid_phase = (
                re.fullmatch(r"[0-9]{1,2}", phase_token) is not None and int(phase_token) < 12
            )
            phase_id = phase_token.zfill(2) if valid_phase else ""
            name = str(row["source_file"])
            record = {
                "phase_id": source.phase_id,
                "source_run_id": source.run_id,
                "source_phase_id": phase_id,
                "declared_source_phase": declared_phase,
                "source_file": name,
                "role": row["role"],
                "record_status": "unresolved",
                "record_path": artifact.path,
                "record_sha256": artifact.sha256,
                "record_locator": f"sources!row{index}",
            }
            result.records.append(record)
            if not valid_phase:
                result.gaps.append(
                    {
                        "phase_id": source.phase_id,
                        "source_run_id": source.run_id,
                        "reason": f"source register phase declaration unavailable or invalid: {declared_phase!r}",
                    }
                )
                continue
            if re.fullmatch(r"\d+ raster\(s\), \d+ GeoPackage\(s\) under .+", name):
                record["record_status"] = "availability_only"
                continue
            parent = self.predecessor(source, phase_id)
            if parent is None:
                continue
            matches = [item for item in parent.artifacts if Path(item.path).name == name]
            if len(matches) != 1:
                result.gaps.append(
                    {
                        "phase_id": source.phase_id,
                        "source_run_id": source.run_id,
                        "reason": f"source register filename unavailable or ambiguous: {phase_id}/{name}",
                    }
                )
                continue
            self.artifact_path(parent, matches[0])
            record.update(
                {
                    "record_status": "recorded_file_use",
                    "predecessor_run_id": parent.run_id,
                    "source_artifact_path": matches[0].path,
                    "source_sha256": matches[0].sha256,
                    "source_size_bytes": matches[0].size_bytes,
                    "predecessor_manifest_sha256": parent.manifest_sha256,
                    "predecessor_phase_record_sha256": parent.phase_sha256,
                }
            )
            self.collect(parent, result, visited)


def _inventory_row(
    source: _ProducingPhase, entry: InputSnapshotEntry, consumption_status: str
) -> dict[str, Any]:
    assert source.snapshot is not None
    return {
        "phase_id": source.phase_id,
        "source_run_id": source.run_id,
        "source_keys": json.dumps(entry.source_keys, ensure_ascii=False),
        "configured_path": entry.configured_path,
        "resolved_path": entry.resolved_path,
        "sha256": entry.sha256,
        "size_bytes": entry.size_bytes,
        "disposition": entry.status.value,
        "consumption_status": consumption_status,
        "reason": entry.reason,
        "snapshot_sha256": source.snapshot.snapshot_sha256,
        "source_manifest_sha256": source.manifest_sha256,
        "source_phase_record_sha256": source.phase_sha256,
    }


def _path_identity(value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        raise RunStorageError("recorded source path must be absolute")
    return os.path.normcase(os.path.normpath(paths.windows_long_path(path, resolve=False)))


def producing_source_lineage(
    ctx: RunContext, phase_ids: set[str]
) -> dict[str, DeliverySourceLineage]:
    """Describe exact producing evidence; never infer use from declared optional edges."""
    resolver = _LineageResolver(ctx)
    result = {}
    for phase_id in sorted(phase_ids):
        run_id = ctx.run_id if phase_id == "99" else ctx.source_run_id_for(phase_id)
        lineage = DeliverySourceLineage(phase_id, run_id)
        result[phase_id] = lineage
        if phase_id == "99":
            continue
        source = resolver.load(phase_id, run_id)
        if source is None:
            lineage.gaps.append(
                {
                    "phase_id": phase_id,
                    "source_run_id": run_id,
                    "reason": "producing manifest and input snapshot unavailable",
                }
            )
            continue
        lineage.source_manifest_sha256 = source.manifest_sha256
        lineage.source_phase_record_sha256 = source.phase_sha256
        lineage.source_manifest_state = source.manifest_state
        lineage.source_manifest_snapshot_sha256 = source.manifest_snapshot_sha256
        lineage.source_run_started_at = source.manifest.get("started_at", "")
        lineage.source_run_finished_at = source.manifest.get("finished_at", "")
        bound = ctx.optional_phase_dir(phase_id)
        if bound is None or bound.resolve() != source.root.resolve():
            raise RunStorageError("producing phase directory contradicts the selected run")
        if not set(ctx.output_artifacts_for(phase_id)) <= set(source.artifacts):
            raise RunStorageError("selected source artifacts contradict the producing seal")
        resolver.collect(source, lineage, set())
    return result


def preserved_file_lineage(
    ctx: RunContext, root: Path
) -> tuple[dict[Path, dict[str, Any]], DeliverySourceLineage | None]:
    """Keep refresh archive bytes separate from the retained terrain execution."""
    configured = ctx.config.phase99_drone_results_root
    if configured is None:
        return {}, None
    provenance = root / "09_Final_Report_Package" / "Preserved_Drone_View_v01.json"
    view = ResultsViewManifest.model_validate_json(provenance.read_text(encoding="utf-8"))
    refresh = DeliverySourceLineage("05", "", source_manifest_state="verified_results_view")
    refresh.gaps.append(
        {
            "phase_id": "05",
            "source_run_id": "",
            "reason": "imagery refresh is not a phase execution; raw observation consumption is not established by the results view",
        }
    )
    inventories = [
        file
        for file in view.files
        if file.phase_id == "05" and file.path.endswith("/Drone_Preview_Refresh.json")
    ]
    if len(inventories) > 1:
        raise RunStorageError("preserved refresh inventory is ambiguous")
    archive_root = None
    if inventories:
        inventory = inventories[0]
        inventory_path = require_regular_file_under(
            configured, configured / inventory.path, description="preserved refresh inventory"
        )
        if (
            sha256_file(inventory_path) != inventory.sha256
            or inventory_path.stat().st_size != inventory.size_bytes
        ):
            raise RunStorageError("preserved refresh inventory contradicts the verified view")
        data = json.loads(
            inventory_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object
        )
        declared_root = data.get("archive_root")
        if declared_root is not None:
            if not isinstance(declared_root, str) or not Path(declared_root).is_absolute():
                raise RunStorageError("preserved refresh archive identity is invalid")
            archive_root = Path(declared_root)
    origins: dict[Path, dict[str, Any]] = {}
    for file in view.files:
        if file.phase_id != "05":
            continue
        path = require_regular_file_under(
            configured, configured / file.path, description="preserved drone source"
        )
        if path.stat().st_size != file.size_bytes or sha256_file(path) != file.sha256:
            raise RunStorageError("preserved drone file contradicts its verified view")
        origin = {
            "source_origin": file.origin,
            "source_artifact_path": file.source_path,
            "source_sha256": file.source_sha256,
            "source_size_bytes": file.source_size_bytes,
            "results_view_id": view.view_id,
            "results_view_manifest_sha256": sha256_file(provenance),
            "source_archive_identity": file.source_path.split("/")[0]
            if file.origin == "imagery-refresh"
            else "",
            "source_run_id": file.source_run_id
            or ("" if file.origin == "imagery-refresh" else ctx.source_run_id_for("05")),
            "packaged_source_sha256": file.sha256,
            "packaged_source_size_bytes": file.size_bytes,
        }
        if file.origin == "imagery-refresh":
            if file.transformation is not None:
                raise RunStorageError(
                    "imagery refresh transformation is not supported by its producing workflow"
                )
            expected_source = file.source_path.split("/")[0] + "/new_files/" + file.path
            if file.source_path != expected_source:
                raise RunStorageError(
                    "preserved refresh source path contradicts its delivered file identity"
                )
            if file.transformation is None and (
                file.source_sha256 != file.sha256 or file.source_size_bytes != file.size_bytes
            ):
                raise RunStorageError(
                    "untransformed refresh source bytes contradict the delivered view"
                )
            status = "verified_refresh_view"
            archive_path = None
            if archive_root is not None:
                parts = Path(file.source_path).parts
                if file.source_path != f"{archive_root.name}/new_files/{file.path}":
                    raise RunStorageError(
                        "preserved refresh source contradicts its archive identity"
                    )
                archive_path = archive_root.joinpath(*parts[1:])
                if archive_path.exists():
                    verified = require_regular_file_under(
                        archive_root, archive_path, description="original refresh archive bytes"
                    )
                    if (
                        verified.stat().st_size != file.source_size_bytes
                        or sha256_file(verified) != file.source_sha256
                    ):
                        raise RunStorageError(
                            "original refresh archive bytes contradict the declared source identity"
                        )
                    status = "verified_refresh_archive"
            origin["source_archive_verification"] = status
            origin["source_archive_path"] = str(archive_path) if archive_path is not None else ""
            refresh.records.append(
                {
                    "phase_id": "05",
                    "source_run_id": "",
                    "source_phase_id": "05",
                    "source_file": file.path,
                    "role": "imagery refresh",
                    "record_status": status,
                    "record_path": str(provenance.relative_to(root)),
                    "record_sha256": sha256_file(provenance),
                    "record_locator": f"files[{view.files.index(file)}]",
                    "source_artifact_path": file.source_path,
                    "source_sha256": file.source_sha256,
                    "source_size_bytes": file.source_size_bytes,
                    "source_archive_identity": origin["source_archive_identity"],
                    "source_archive_path": origin["source_archive_path"],
                }
            )
            if status == "verified_refresh_view":
                refresh.gaps.append(
                    {
                        "phase_id": "05",
                        "source_run_id": "",
                        "reason": f"original refresh archive bytes unavailable for {file.source_path}; delivered view bytes remain verified",
                    }
                )
        origins[path.resolve()] = origin
    return origins, refresh


def lineage_tables(lineages: list[DeliverySourceLineage]) -> dict[str, list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = {
        name: [] for name in ("source_lineage", "input_inventory", "source_records", "lineage_gaps")
    }
    for lineage in {item.identity: item for item in lineages}.values():
        identity = lineage.identity
        tables["source_lineage"].append(
            {
                "source_lineage_id": identity,
                "phase_id": lineage.phase_id,
                "source_run_id": lineage.source_run_id,
                "source_lineage_status": lineage.status,
                "source_manifest_sha256": lineage.source_manifest_sha256,
                "source_phase_record_sha256": lineage.source_phase_record_sha256,
                "source_manifest_state": lineage.source_manifest_state,
                "source_manifest_snapshot_sha256": lineage.source_manifest_snapshot_sha256,
                "source_run_started_at": lineage.source_run_started_at,
                "source_run_finished_at": lineage.source_run_finished_at,
                "qualification": lineage.summary,
            }
        )
        for name, rows in (
            ("input_inventory", lineage.inventory),
            ("source_records", lineage.records),
            ("lineage_gaps", lineage.gaps),
        ):
            unique = {_json_identity(row): row for row in rows}
            tables[name].extend({"source_lineage_id": identity, **row} for row in unique.values())
    return tables


def source_bound_metadata(
    ctx: RunContext, root: Path, files: list[deliverables.CollectedFile]
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Assemble metadata from verified producing sources before workbook rendering."""

    lineages = producing_source_lineage(ctx, {item.source_phase for item in files})
    origins, refresh_lineage = preserved_file_lineage(ctx, root)
    all_lineages = [*lineages.values(), *([refresh_lineage] if refresh_lineage else [])]
    lineage_ids = {id(item): item.identity for item in all_lineages}
    source_hashes: dict[Path, str] = {}
    rows = []
    for index, item in enumerate(files, start=1):
        lineage = lineages[item.source_phase]
        origin = origins.get(item.source_path.resolve(), {})
        if origin.get("source_origin") == "imagery-refresh":
            assert refresh_lineage is not None
            lineage = refresh_lineage
        source_run_id = origin.get("source_run_id", lineage.source_run_id)
        if origin.get("source_origin") == "pipeline-output" and lineage.source_manifest_state in {
            "completed",
            "in_progress_snapshot",
        }:
            matches = [
                artifact
                for artifact in ctx.output_artifacts_for(item.source_phase)
                if f"{source_run_id}/{artifact.path}" == origin["source_artifact_path"]
            ]
            if (
                len(matches) != 1
                or matches[0].sha256 != origin["source_sha256"]
                or matches[0].size_bytes != origin["source_size_bytes"]
            ):
                raise RunStorageError(
                    "preserved source origin contradicts its verified producing artifact"
                )
        source_path = item.source_path.resolve()
        if source_path not in source_hashes:
            source_hashes[source_path] = origin.get(
                "packaged_source_sha256"
            ) or deliverables.sha256_of(item.source_path)
        source_hash = source_hashes[source_path]
        artifact_path = str(item.source_path)
        if not origin and lineage.source_manifest_state in {
            "completed",
            "in_progress_snapshot",
        }:
            artifact_path = item.source_path.relative_to(
                ctx.config.runs_root / lineage.source_run_id
            ).as_posix()
        processor = (
            f"mining-pipeline producing run {source_run_id}"
            if lineage.source_manifest_state in {"completed", "in_progress_snapshot"}
            or item.source_phase == "99"
            else f"declared producing run {source_run_id}; run evidence unavailable"
        )
        if origin.get("source_origin") == "imagery-refresh":
            processor = (
                "verified imagery refresh archive"
                if origin["source_archive_verification"] == "verified_refresh_archive"
                else "verified imagery refresh view; archive bytes unavailable"
            )
        path = item.packaged_path or item.source_path
        assert path is not None
        crs = (
            deliverables.crs_of(path)
            if path.suffix.casefold() in deliverables.SPATIAL_SUFFIXES
            else "not applicable"
        )
        modified = datetime.fromtimestamp(
            os.stat(deliverables.long_path(item.source_path)).st_mtime, tz=UTC
        )
        rows.append(
            {
                "file_id": f"F{index:03d}",
                "folder_name": item.target_folder,
                "file_name": item.name,
                "file_type": path.suffix.casefold().lstrip("."),
                "source_input": lineage.summary,
                "processing_phase": item.source_phase,
                "source_location": str(item.source_path),
                "crs": crs or "unreadable",
                "processing_date": "",
                "source_file_modified_at": modified.isoformat(),
                "source_run_started_at": lineage.source_run_started_at,
                "source_run_finished_at": lineage.source_run_finished_at,
                "processor": processor,
                "source_run_id": source_run_id,
                "packaging_run_id": ctx.run_id,
                "source_lineage_id": lineage_ids[id(lineage)],
                "source_lineage_status": lineage.status,
                "source_manifest_sha256": lineage.source_manifest_sha256,
                "source_phase_record_sha256": lineage.source_phase_record_sha256,
                "source_manifest_state": lineage.source_manifest_state,
                "source_manifest_snapshot_sha256": lineage.source_manifest_snapshot_sha256,
                "source_origin": origin.get(
                    "source_origin",
                    "package-control" if item.source_phase == "99" else "phase-output",
                ),
                "source_artifact_path": origin.get("source_artifact_path", artifact_path),
                "source_sha256": origin.get("source_sha256", source_hash),
                "source_location_sha256": source_hash,
                "source_location_size_bytes": origin.get(
                    "packaged_source_size_bytes", item.size_bytes
                ),
                "source_size_bytes": origin.get("source_size_bytes", item.size_bytes),
                "source_archive_identity": origin.get("source_archive_identity", ""),
                "source_archive_path": origin.get("source_archive_path", ""),
                "source_archive_verification": origin.get("source_archive_verification", ""),
                "results_view_id": origin.get("results_view_id", ""),
                "results_view_manifest_sha256": origin.get("results_view_manifest_sha256", ""),
                "included_as": item.included_as,
                # Pass/Review/Fail is the guide's vocabulary. Review is the only status a
                # computation may assign: Pass and Fail belong to the person who signs, and
                # the reviewer fields stay blank until that person exists.
                "qaqc_status": "Review",
                "limitation_note": item.role,
                "final_decision": "include",
                "reviewer": "",
                "review_date": "",
            }
        )
    return rows, lineage_tables(all_lineages)
