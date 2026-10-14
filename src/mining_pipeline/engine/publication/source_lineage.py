"""Conservative input ancestry from verified producer records, without inferred dependencies."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mining_pipeline.engine.input_snapshot import InputStatus
from mining_pipeline.engine.storage.run_manifest import RunManifest


def canonical_artifact_lineage(root: Path, files, raw_origins) -> dict[str, Any]:
    """Refine ancestry only where a delivered canonical contract binds the exact payload bytes.

    This records the producer's declared dependencies, not an inferred graph or independent
    proof of contribution. Files without a matching portable contract keep phase-scope lineage.
    """
    from mining_pipeline.core.datasets.run_artifacts import (
        canonical_relative_path,
        require_regular_file_under,
    )
    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract
    from mining_pipeline.strict_json import load_json

    indexed = {
        row["path"]: row
        for row in files
        if row.get("role") in {"scientific_payload", "scientific_figures", "figure"}
    }
    result = {}
    for relative, row in sorted(indexed.items()):
        if not relative.lower().endswith(".json"):
            continue
        path = require_regular_file_under(
            root, root / relative, description="canonical source contract"
        )
        document = load_json(path)
        if (
            not isinstance(document, dict)
            or not {"family", "representation", "provenance"} <= document.keys()
        ):
            continue
        contract = ScientificDatasetContract.model_validate_json(path.read_text(encoding="utf8"))
        inputs = []
        for asset in contract.provenance.source_components:
            matches = list((raw_origins or {}).get(asset.sha256, ()))
            located = [
                item
                for item in matches
                if asset.path
                and os.path.normcase(os.path.normpath(item["raw_path"]))
                == os.path.normcase(os.path.normpath(asset.path))
            ]
            matches = located or matches
            origins = sorted(
                (
                    {
                        "original_raw_path": item["raw_path"],
                        "original_raw_sha256": item["checksum_sha256"],
                        "drive_file_id": item.get("drive_file_id", ""),
                        "register_path": item["register_path"],
                        "register_row": item["no"],
                    }
                    for item in matches
                ),
                key=lambda item: (item["register_path"], item["register_row"]),
            )
            distinct = {
                os.path.normcase(os.path.normpath(item["original_raw_path"])) for item in origins
            }
            drive_ids = {item["drive_file_id"] for item in origins} - {""}
            inputs.append(
                {
                    "name": asset.name,
                    "declared_path": asset.path,
                    "sha256": asset.sha256,
                    "raw_origins": origins,
                    "raw_origin_status": "ambiguous_byte_identity"
                    if len(distinct) > 1
                    else "ambiguous_drive_identity"
                    if len(drive_ids) > 1
                    else "registered_path_and_hash"
                    if located
                    else "registered_byte_identity"
                    if origins
                    else "not_established",
                }
            )
        for payload in contract.provenance.payloads:
            if payload.path is None:
                continue
            try:
                portable = (
                    (path.parent / canonical_relative_path(payload.path))
                    .relative_to(root)
                    .as_posix()
                )
            except ValueError:
                continue
            target = indexed.get(portable)
            if target is None or target.get("phase_id") != row.get("phase_id"):
                continue
            if target["sha256"] != payload.sha256:
                raise ValueError("canonical contract payload differs from the delivered artifact")
            entry = result.setdefault(
                portable,
                {
                    "dependency_precision": "canonical_declared_inputs",
                    "qualification": "Exact payload bytes are bound by the named canonical contracts. Inputs are the producer's declared dependencies; raw identities come only from sealed register matches. This is not independent proof of contribution or an inferred transitive dependency graph.",
                    "contracts": [],
                },
            )
            entry["contracts"].append(
                {
                    "path": relative,
                    "sha256": row["sha256"],
                    "source_id": contract.provenance.source_id,
                    "declared_inputs": inputs,
                }
            )
    return result


def lineage_id(run_id: str, phase_id: str) -> str:
    return f"{run_id}:{phase_id}"


def phase_input_lineage(
    run_id: str,
    phase_id: str,
    manifests: Mapping[str, RunManifest],
    raw_origins: Mapping[str, list[dict[str, str]]] | None,
) -> dict[str, Any]:
    """Describe the recorded input scope, not an exact per-output dependency graph.

    A run binds predecessor phases, not individual output-to-input edges. Those snapshots
    can identify possible contributing inputs but cannot prove that every input contributed
    to this output. Phase 00 inventories establish identity, not scientific consumption.
    """
    ancestors: set[str] = set()

    def collect(identifier: str) -> None:
        if identifier in ancestors:
            return
        ancestors.add(identifier)
        for binding in manifests[identifier].source_phases:
            collect(binding.source_run_id)

    collect(run_id)
    inputs: list[dict[str, Any]] = []
    phases: list[dict[str, str]] = []
    gaps: list[str] = []
    visited: set[tuple[str, str]] = set()

    def visit(identifier: str, phase: str) -> None:
        key = identifier, phase
        if key in visited:
            return
        visited.add(key)
        manifest = manifests[identifier]
        snapshot = next((item for item in manifest.input_snapshots if item.phase_id == phase), None)
        relationship = "producing_phase" if key == (run_id, phase_id) else "bound_predecessor_phase"
        phases.append(
            {
                "run_id": identifier,
                "phase_id": phase,
                "relationship": relationship,
                "record_path": f"provenance/{identifier}/run_manifest.json",
                "snapshot_sha256": snapshot.snapshot_sha256 if snapshot is not None else "",
            }
        )
        if snapshot is None:
            gaps.append(f"{identifier}: Phase {phase} has no recorded input snapshot.")
        else:
            for entry in snapshot.entries:
                if entry.status is not InputStatus.CONSUMED:
                    continue
                matches = [
                    row
                    for row in (raw_origins or {}).get(entry.sha256 or "", [])
                    if row["source_run_id"] in ancestors
                ]
                located = [
                    row
                    for row in matches
                    if os.path.normcase(os.path.normpath(row["raw_path"]))
                    == os.path.normcase(os.path.normpath(entry.resolved_path or ""))
                ]
                matches = located or matches
                origins = sorted(
                    (
                        {
                            "original_raw_path": row["raw_path"],
                            "original_raw_sha256": row["checksum_sha256"],
                            "drive_file_id": row.get("drive_file_id", ""),
                            "register_path": row["register_path"],
                            "register_row": row["no"],
                        }
                        for row in matches
                    ),
                    key=lambda row: (row["register_path"], row["register_row"]),
                )
                distinct = {
                    os.path.normcase(os.path.normpath(row["original_raw_path"])) for row in origins
                }
                inputs.append(
                    {
                        "run_id": identifier,
                        "phase_id": phase,
                        "source_keys": list(entry.source_keys),
                        "configured_path": entry.configured_path,
                        "resolved_path": entry.resolved_path,
                        "sha256": entry.sha256,
                        "size_bytes": entry.size_bytes,
                        "raw_origins": origins,
                        "raw_origin_status": (
                            "ambiguous_byte_identity"
                            if len(distinct) > 1
                            else "registered_byte_identity"
                            if origins
                            else "not_established"
                        ),
                    }
                )
        for binding in sorted(
            manifest.source_phases, key=lambda item: (item.source_run_id, item.phase_id)
        ):
            if binding.phase_id == "00":
                continue
            visit(binding.source_run_id, binding.phase_id)

    visit(run_id, phase_id)
    return {
        "producer_run_id": run_id,
        "producer_phase_id": phase_id,
        "scope": "producer_and_bound_predecessor_phase_inputs",
        "dependency_precision": "phase_scope_only",
        "qualification": (
            "These are consumed inputs of the producing phase and its run's bound predecessor "
            "phases. The records do not establish which subset contributed to this particular "
            "output. Run-wide predecessor bindings may include other consumers' inputs. "
            "Unrecorded same-run dependencies cannot be reconstructed. Phase 00 archive "
            "inventories supply identity matches only; archive membership is not contribution. "
            "An unmatched input remains a recorded file, not a proven original raw observation."
        ),
        "phases": phases,
        "inputs": inputs,
        "gaps": gaps,
    }
