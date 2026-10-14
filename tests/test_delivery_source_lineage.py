"""Portable delivery retains exact producer records and transitive source identity."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact, sha256_file
from mining_pipeline.core.execution_policy import resolve_execution_policy
from mining_pipeline.engine.input_snapshot import (
    InputSnapshot,
    InputSnapshotEntry,
    InputStatus,
    snapshot_digest,
)
from mining_pipeline.engine.publication.deliverables import (
    DeliverablesError,
    assemble_delivery,
    verify_delivery,
)
from mining_pipeline.engine.storage.run_storage import RunStorageError, SourcePhaseBinding
from mining_pipeline.pipeline import PhaseOutcome, RunManifest


def _json_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _producer(
    config,
    run_id,
    phase_id,
    *,
    snapshot_entries=(),
    source_bindings=(),
    sources=None,
    duplicate=False,
    legacy=False,
    extra_files=None,
):
    root = config.runs_root / run_id / "phases" / phase_id
    root.mkdir(parents=True)
    product = root / "Products" / "Evidence_v01.gpkg"
    product.parent.mkdir()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"feature_id": [run_id]},
        geometry=[Point(500000, 5000000)],
        crs=config.target_epsg,
    ).to_file(product, layer="evidence", driver="GPKG")
    if duplicate:
        other = root / "Alternate" / product.name
        other.parent.mkdir()
        other.write_bytes(product.read_bytes())
    for relative, payload in (extra_files or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    if sources is not None:
        record = (
            root
            / "01_Integrated_Evidence"
            / f"{config.register_prefix}_Evidence_Source_Register.xlsx"
        )
        record.parent.mkdir()
        pd.DataFrame(
            sources, columns=["source_phase", "source_file", "role", "support_kind"]
        ).to_excel(
            record,
            sheet_name="sources",
            index=False,
        )
    artifacts = tuple(
        RunOutputArtifact(
            path=f"phases/{phase_id}/{path.relative_to(root).as_posix()}",
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    )
    moment = "2026-10-07T00:00:00+00:00"
    policy = resolve_execution_policy([phase_id], dry_run=False)
    outcome = PhaseOutcome(
        phase_id=phase_id,
        name="source fixture",
        mode="build",
        execution_mode=policy.phase_modes[0].execution_mode,
        status="ok",
        execution_status="complete",
        evidence_status="complete",
        advance_allowed=True,
        outputs=[item.path for item in artifacts],
        output_artifacts=list(artifacts),
        sealed_files=list(artifacts),
        qaqc_passed=True,
        gate_status="go",
    )
    entries = tuple(snapshot_entries)
    snapshot = InputSnapshot(
        phase_id=phase_id, entries=entries, snapshot_sha256=snapshot_digest(phase_id, entries)
    )
    environment = {"python": "test-fixture"}
    manifest = cast(
        dict[str, Any],
        RunManifest(
            run_id=run_id,
            started_at=moment,
            finished_at=moment,
            dry_run=False,
            override=False,
            selected_phases=[phase_id],
            phases=[outcome],
            execution_policy=policy,
            source_phases=list(source_bindings),
            input_snapshots=[snapshot],
            execution_environment=environment,
            execution_identity={
                "environment_sha256": _json_hash(environment),
                "phase_inputs_sha256": _json_hash({phase_id: snapshot.snapshot_sha256}),
            },
        ).as_dict(),
    )
    if legacy:
        manifest["manifest_format_version"] = "2.1.0"
        for key in (
            "execution_environment",
            "execution_policy",
            "authorizations",
            "used_authorization_ids",
            "input_snapshots",
        ):
            manifest.pop(key)
        for key in ("execution_mode", "authorization_ids"):
            manifest["phases"][0].pop(key)
    path = config.runs_root / run_id / "run_manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    binding = SourcePhaseBinding(
        phase_id=phase_id,
        source_run_id=run_id,
        source_manifest_sha256=sha256_file(path),
        source_phase_sha256=_json_hash(manifest["phases"][0]),
    )
    return root, artifacts, path, binding


def _campaign_entry(path: Path, key: str, *, excluded=False):
    path.write_text(key, encoding="utf8")
    return InputSnapshotEntry(
        source_keys=(key,),
        configured_path=str(path),
        resolved_path=str(path),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        status=InputStatus.EXCLUDED if excluded else InputStatus.CONSUMED,
        reason="not selected by this consumer" if excluded else "",
    )


def test_delivery_records_exact_transitive_input_identity_without_new_observations(project):
    config, _register, work = project
    selected = _campaign_entry(work / "original.csv", "source|selected")
    excluded = _campaign_entry(work / "excluded.csv", "source", excluded=True)
    _, _, raw_manifest, raw_binding = _producer(
        config, "raw-run", "00", snapshot_entries=(selected, excluded)
    )
    _, _, field_manifest, field_binding = _producer(
        config, "field-run", "03", source_bindings=(raw_binding,)
    )
    root, artifacts, integrated_manifest, _ = _producer(
        config, "integrated-run", "10", source_bindings=(field_binding,)
    )
    original = {
        path: path.read_bytes() for path in (raw_manifest, field_manifest, integrated_manifest)
    }
    destination = work / "portable"
    assemble_delivery(
        destination,
        config=config,
        run_id="delivery",
        phase_sources={"10": (root, artifacts)},
        phases=({"phase_id": "10", "facts": {"invented_observations": 99}},),
    )
    document = verify_delivery(destination)
    assert "invented_observations" not in document["phases"][0]["facts"]
    assert {row["path"] for row in document["files"] if row["role"] == "execution_record"} == {
        "provenance/raw-run/run_manifest.json",
        "provenance/field-run/run_manifest.json",
        "provenance/integrated-run/run_manifest.json",
    }
    for run_id, path in (
        ("raw-run", raw_manifest),
        ("field-run", field_manifest),
        ("integrated-run", integrated_manifest),
    ):
        assert (destination / f"provenance/{run_id}/run_manifest.json").read_bytes() == original[
            path
        ]
        assert path.read_bytes() == original[path]
    raw = json.loads((destination / "provenance/raw-run/run_manifest.json").read_text())
    assert raw["input_snapshots"][0]["entries"] == [
        selected.model_dump(mode="json"),
        excluded.model_dump(mode="json"),
    ]
    provenance = document["source_phases"][0]
    assert provenance["run_id"] == "integrated-run"
    assert provenance["source_manifest_state"] == "finished"
    assert provenance["source_manifest_sha256"] == sha256_file(integrated_manifest)
    assert provenance["source_phase_sha256"] == _json_hash(
        json.loads(integrated_manifest.read_text())["phases"][0]
    )
    assert document["files"][0]["role"] == "execution_record"


def test_delivered_files_name_their_registered_raw_original_or_why_there_is_none(project):
    from mining_pipeline.core.datasets.registers import (
        INVENTORY_FILENAME_SUFFIX,
        write_inventory_xlsx,
    )

    config, _register, work = project
    raw = work / "raw"
    raw.mkdir()
    assay, notes = raw / "rock_assay.csv", raw / "field_notes.txt"
    assay.write_bytes(b"sample_id,cu_ppm\nR1,120\n")
    notes.write_bytes(b"Trench T3 logged by the field geologist.\n")
    inventory = work / f"Test_2{INVENTORY_FILENAME_SUFFIX}"
    write_inventory_xlsx(
        [
            {
                "no": 7,
                "raw_path": str(assay),
                "checksum_sha256": sha256_file(assay),
                "drive_file_id": "drive-007",
            },
            {"no": 8, "raw_path": str(notes), "checksum_sha256": sha256_file(notes)},
        ],
        inventory,
    )
    _, _, _, raw_binding = _producer(
        config,
        "raw-run",
        "00",
        extra_files={
            inventory.name: inventory.read_bytes(),
            f"07_Geochem/{assay.name}": assay.read_bytes(),
        },
    )
    payloads = {f"Products/{path.name}": path.read_bytes() for path in (assay, notes)}
    root, artifacts, _, _ = _producer(
        config, "integrated-run", "10", source_bindings=(raw_binding,), extra_files=payloads
    )
    destination = work / "portable"
    assemble_delivery(
        destination,
        config=config,
        run_id="delivery",
        phase_sources={"10": (root, artifacts)},
    )
    rows = {row["path"]: row for row in verify_delivery(destination)["files"]}

    traced = rows["data/10/Products/rock_assay.csv"]
    assert traced["original_raw_path"] == str(assay)
    assert traced["original_raw_sha256"] == sha256_file(assay) == traced["source_sha256"]
    assert traced["drive_file_id"] == "drive-007"
    assert traced["original_raw_reason"] == ""

    unpinned = rows["data/10/Products/field_notes.txt"]
    assert unpinned["original_raw_path"] == str(notes)
    assert unpinned["drive_file_id"] == ""
    assert "input 8 records no Drive file id" in unpinned["original_raw_reason"]

    derived = rows["data/10/Products/Evidence_v01.gpkg"]
    assert derived["original_raw_path"] == derived["original_raw_sha256"] == ""
    assert derived["drive_file_id"] == ""
    assert "no single raw origin" in derived["original_raw_reason"]

    unbound_root, unbound_artifacts, _, _ = _producer(
        config, "unbound-run", "10", extra_files=payloads
    )
    assemble_delivery(
        work / "unbound",
        config=config,
        run_id="unbound",
        phase_sources={"10": (unbound_root, unbound_artifacts)},
    )
    unbound = {row["path"]: row for row in verify_delivery(work / "unbound")["files"]}
    row = unbound["data/10/Products/rock_assay.csv"]
    assert row["original_raw_path"] == row["drive_file_id"] == ""
    assert "No Phase 00 register is bound" in row["original_raw_reason"]


def _inventory(work, entries):
    from mining_pipeline.core.datasets.registers import (
        INVENTORY_FILENAME_SUFFIX,
        write_inventory_xlsx,
    )

    inventory = work / f"Test_2{INVENTORY_FILENAME_SUFFIX}"
    write_inventory_xlsx(
        [
            {
                "no": number,
                "raw_path": entry.resolved_path,
                "checksum_sha256": entry.sha256,
                "drive_file_id": f"drive-{number}",
            }
            for number, entry in enumerate(entries, 1)
        ],
        inventory,
    )
    return {inventory.name: inventory.read_bytes()}


def test_derived_artifact_has_portable_multi_input_ancestry_without_archive_overclaim(project):
    config, _, work = project
    first = _campaign_entry(work / "first.csv", "first")
    second = _campaign_entry(work / "second.csv", "second")
    unrelated = _campaign_entry(work / "unrelated.csv", "unrelated")
    excluded = _campaign_entry(work / "excluded.csv", "excluded", excluded=True)
    _, _, _, baseline = _producer(
        config,
        "baseline",
        "00",
        snapshot_entries=(first, second, unrelated, excluded),
        extra_files=_inventory(work, (first, second, unrelated, excluded)),
    )
    _, _, _, intermediate = _producer(
        config,
        "intermediate",
        "03",
        snapshot_entries=(first, excluded),
        source_bindings=(baseline,),
    )
    phase, artifacts, _, _ = _producer(
        config, "calculation", "10", snapshot_entries=(second,), source_bindings=(intermediate,)
    )
    destination = work / "portable"
    assemble_delivery(
        destination, config=config, run_id="delivery", phase_sources={"10": (phase, artifacts)}
    )
    document = verify_delivery(destination)
    artifact = next(row for row in document["files"] if row.get("role") == "scientific_payload")
    lineage = document["input_lineage"][artifact["input_lineage_id"]]
    assert lineage["dependency_precision"] == "phase_scope_only"
    assert "subset contributed" in lineage["qualification"]
    inputs = {row["resolved_path"]: row for row in lineage["inputs"]}
    assert set(inputs) == {first.resolved_path, second.resolved_path}
    assert inputs[first.resolved_path]["sha256"] == first.sha256
    assert inputs[second.resolved_path]["sha256"] == second.sha256
    assert inputs[first.resolved_path]["raw_origins"][0]["drive_file_id"] == "drive-1"
    assert inputs[second.resolved_path]["raw_origins"][0]["drive_file_id"] == "drive-2"
    assert inputs[first.resolved_path]["raw_origins"][0]["original_raw_path"] == first.resolved_path
    assert inputs[first.resolved_path]["raw_origins"][0]["original_raw_sha256"] == first.sha256
    assert artifact["original_raw_path"] == artifact["original_raw_sha256"] == ""
    assert len([row for row in document["files"] if row.get("role") == "raw_source_register"]) == 1

    config.runs_root.rename(work / "producer-runs-moved")
    Path(first.resolved_path).write_text("source changed after the completed run")
    assert verify_delivery(destination)["input_lineage"] == document["input_lineage"]


def _canonical_product(entries):
    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        ScientificDatasetContract,
        ScientificProvenance,
    )

    payload = b"sample_id,combined_ppm\nA,12.5\n"
    contract = ScientificDatasetContract(
        family="assay_combination",
        representation="table",
        evidence_kind="derived",
        provenance=ScientificProvenance(
            source_id=_json_hash({entry.resolved_path: entry.sha256 for entry in entries}),
            source_components=tuple(
                HashedAsset(name=f"input-{index}", path=entry.resolved_path, sha256=entry.sha256)
                for index, entry in enumerate(entries)
            ),
            payloads=(
                HashedAsset(
                    name="combined", path="Combined.csv", sha256=hashlib.sha256(payload).hexdigest()
                ),
            ),
        ),
    )
    return {
        "Products/Combined.csv": payload,
        "Products/Combined.contract.json": contract.model_dump_json().encode("utf8"),
    }


def _canonical_delivery(project):
    config, _, work = project
    first = _campaign_entry(work / "first.csv", "first")
    second = _campaign_entry(work / "second.csv", "second")
    unrelated = _campaign_entry(work / "unrelated.csv", "unrelated")
    entries = (first, second, unrelated)
    _, _, _, baseline = _producer(config, "baseline", "00", extra_files=_inventory(work, entries))
    phase, artifacts, _, _ = _producer(
        config,
        "calculation",
        "10",
        snapshot_entries=entries,
        source_bindings=(baseline,),
        extra_files=_canonical_product((first, second)),
    )
    destination = work / "portable"
    assemble_delivery(
        destination, config=config, run_id="delivery", phase_sources={"10": (phase, artifacts)}
    )
    return destination, entries


def test_canonical_payload_gets_only_its_declared_raw_inputs_and_survives_relocation(project):
    import shutil

    destination, entries = _canonical_delivery(project)
    document = verify_delivery(destination)
    assert document["format_version"] == "1.2.0"
    lineage = document["artifact_source_lineage"]["data/10/Products/Combined.csv"]
    assert lineage["dependency_precision"] == "canonical_declared_inputs"
    assert len(lineage["contracts"]) == 1
    contract = lineage["contracts"][0]
    assert contract["path"] == "data/10/Products/Combined.contract.json"
    assert {row["sha256"] for row in contract["declared_inputs"]} == {
        entries[0].sha256,
        entries[1].sha256,
    }
    assert all(
        row["raw_origin_status"] == "registered_path_and_hash"
        for row in contract["declared_inputs"]
    )
    assert {
        origin["drive_file_id"]
        for row in contract["declared_inputs"]
        for origin in row["raw_origins"]
    } == {"drive-1", "drive-2"}
    assert "data/10/Products/Evidence_v01.gpkg" not in document["artifact_source_lineage"]
    assert document["input_lineage"]["calculation:10"]["dependency_precision"] == "phase_scope_only"
    moved = destination.parent / "moved-delivery"
    shutil.move(destination, moved)
    project[0].runs_root.rename(destination.parent / "moved-runs")
    for entry in entries:
        Path(entry.resolved_path).unlink()
    assert verify_delivery(moved)["artifact_source_lineage"] == document["artifact_source_lineage"]


@pytest.mark.parametrize("field", ["source_hash", "drive_id", "precision", "removed"])
def test_canonical_artifact_ancestry_cannot_be_forged_or_omitted(project, field):
    destination, _entries = _canonical_delivery(project)
    path = destination / "manifest.json"
    document = json.loads(path.read_text())
    lineage = document["artifact_source_lineage"]["data/10/Products/Combined.csv"]
    source = lineage["contracts"][0]["declared_inputs"][0]
    if field == "source_hash":
        source["sha256"] = "f" * 64
    elif field == "drive_id":
        source["raw_origins"][0]["drive_file_id"] = "forged"
    elif field == "precision":
        lineage["dependency_precision"] = "independently_proven"
    else:
        del document["artifact_source_lineage"]
    path.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(DeliverablesError, match="artifact source ancestry"):
        verify_delivery(destination)


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_older_delivery_formats_remain_readable_without_canonical_artifact_lineage(
    project, version
):
    config, _, work = project
    phase, artifacts, _, _ = _producer(config, "older", "03")
    destination = work / "portable"
    assemble_delivery(
        destination, config=config, run_id="delivery", phase_sources={"03": (phase, artifacts)}
    )
    path = destination / "manifest.json"
    document = json.loads(path.read_text())
    document["format_version"] = version
    document.pop("artifact_source_lineage")
    if version == "1.0.0":
        document.pop("input_lineage")
    path.write_text(json.dumps(document), encoding="utf8")
    assert verify_delivery(destination)["format_version"] == version


@pytest.mark.parametrize(
    "field", ["sha256", "drive_file_id", "scope", "artifact_ref", "flat_raw", "artifact_hash"]
)
def test_portable_delivery_rejects_forged_input_ancestry(project, field):
    config, _, work = project
    entry = _campaign_entry(work / "input.csv", "raw")
    _, _, _, baseline = _producer(config, "baseline", "00", extra_files=_inventory(work, (entry,)))
    phase, artifacts, _, _ = _producer(
        config, "calculation", "10", snapshot_entries=(entry,), source_bindings=(baseline,)
    )
    destination = work / "portable"
    assemble_delivery(
        destination, config=config, run_id="delivery", phase_sources={"10": (phase, artifacts)}
    )
    path = destination / "manifest.json"
    document = json.loads(path.read_text())
    lineage = document["input_lineage"]["calculation:10"]
    artifact = next(row for row in document["files"] if row.get("role") == "scientific_payload")
    if field == "sha256":
        lineage["inputs"][0]["sha256"] = "f" * 64
    elif field == "drive_file_id":
        lineage["inputs"][0]["raw_origins"][0]["drive_file_id"] = "forged-drive-id"
    elif field == "scope":
        lineage["dependency_precision"] = "exact_artifact_dependencies"
    elif field == "artifact_ref":
        artifact["input_lineage_id"] = "baseline:00"
    elif field == "flat_raw":
        artifact["original_raw_path"] = entry.resolved_path
    else:
        artifact["source_sha256"] = entry.sha256
        artifact.update(
            original_raw_path=entry.resolved_path,
            original_raw_sha256=entry.sha256,
            drive_file_id="drive-1",
            original_raw_reason="",
        )
    path.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(DeliverablesError, match="ancestry|identity"):
        verify_delivery(destination)


def test_identical_registered_bytes_keep_ambiguous_origins_without_picking_one(project):
    config, _, work = project
    first = _campaign_entry(work / "first.csv", "same")
    second = _campaign_entry(work / "second.csv", "same")
    copied = _campaign_entry(work / "working-copy.csv", "same")
    _, _, _, baseline = _producer(
        config, "baseline", "00", extra_files=_inventory(work, (first, second))
    )
    phase, artifacts, _, _ = _producer(
        config, "calculation", "10", snapshot_entries=(copied,), source_bindings=(baseline,)
    )
    destination = work / "portable"
    assemble_delivery(
        destination, config=config, run_id="delivery", phase_sources={"10": (phase, artifacts)}
    )
    document = verify_delivery(destination)
    actual = document["input_lineage"]["calculation:10"]["inputs"][0]
    assert actual["raw_origin_status"] == "ambiguous_byte_identity"
    assert {row["original_raw_path"] for row in actual["raw_origins"]} == {
        first.resolved_path,
        second.resolved_path,
    }


def test_legacy_phase_without_snapshot_does_not_invent_raw_contributions(project):
    config, _, work = project
    phase, artifacts, _, _ = _producer(config, "legacy", "03", legacy=True)
    destination = work / "portable"
    assemble_delivery(
        destination, config=config, run_id="delivery", phase_sources={"03": (phase, artifacts)}
    )
    lineage = verify_delivery(destination)["input_lineage"]["legacy:03"]
    assert lineage["inputs"] == []
    assert lineage["gaps"] == ["legacy: Phase 03 has no recorded input snapshot."]


@pytest.mark.parametrize("tamper", ["snapshot", "predecessor", "seal", "extra"])
def test_delivery_rejects_corrupt_producer_authority(project, tamper):
    config, _register, work = project
    selected = _campaign_entry(work / "original.csv", "original")
    _, _, _raw_manifest, binding = _producer(config, "raw-run", "00", snapshot_entries=(selected,))
    root, artifacts, path, _ = _producer(config, "field-run", "03", source_bindings=(binding,))
    document = json.loads(path.read_text())
    if tamper == "snapshot":
        document["input_snapshots"][0]["snapshot_sha256"] = "f" * 64
        path.write_text(json.dumps(document), encoding="utf8")
    elif tamper == "predecessor":
        document["source_phases"][0]["source_phase_sha256"] = "f" * 64
        path.write_text(json.dumps(document), encoding="utf8")
    elif tamper == "seal":
        (root / "Products/Evidence_v01.gpkg").write_bytes(b"changed")
    else:
        (root / "unrecorded.csv").write_text("unrecorded", encoding="utf8")
    with pytest.raises(RunStorageError):
        assemble_delivery(
            work / "delivery",
            config=config,
            run_id="delivery",
            phase_sources={"03": (root, artifacts)},
        )


def test_historical_producer_is_read_only_and_cannot_resume(project):
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    config, _register, _work = project
    _root, _artifacts, path, _binding = _producer(config, "historical", "03", legacy=True)
    original = path.read_bytes()
    layout = RunLayout(config.runs_root, "historical")
    record = load_run_manifest(layout)
    assert record.manifest_format_version == "2.1.0"
    with pytest.raises(RunStorageError, match="historical manifests are read-only"):
        load_run_manifest(layout, for_resume=True)
    assert path.read_bytes() == original


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_run_reader_rejects_nonfinite_scientific_facts(project, legacy, number):
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    config, _register, _work = project
    _, _, path, _ = _producer(config, "producer", "03", legacy=legacy)
    document = json.loads(path.read_text())
    document["phases"][0]["facts"] = {"screening_ppm": number}
    path.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(RunStorageError, match="unreadable"):
        load_run_manifest(RunLayout(config.runs_root, "producer"))


@pytest.mark.parametrize(
    "tamper", ["manifest_hash", "phase_hash", "state", "identity", "facts", "predecessor"]
)
def test_portable_delivery_checks_claims_against_frozen_producer_records(project, tamper):
    config, _register, work = project
    _, _, _, binding = _producer(config, "raw-run", "00")
    root, artifacts, _, _ = _producer(config, "field-run", "03", source_bindings=(binding,))
    destination = work / "portable"
    assemble_delivery(
        destination,
        config=config,
        run_id="delivery",
        phase_sources={"03": (root, artifacts)},
    )
    path = destination / "manifest.json"
    document = json.loads(path.read_text())
    provenance = document["source_phases"][0]
    if tamper == "manifest_hash":
        provenance["source_manifest_sha256"] = "f" * 64
    elif tamper == "phase_hash":
        provenance["source_phase_sha256"] = "f" * 64
    elif tamper == "state":
        provenance["source_manifest_state"] = "in_progress"
    elif tamper == "identity":
        provenance["execution_identity"] = {"invented": "f" * 64}
    elif tamper == "facts":
        document["phases"][0]["facts"] = {"invented_observations": 99}
    else:
        source_path = destination / provenance["source_manifest"]
        source = json.loads(source_path.read_text())
        source["source_phases"][0]["source_phase_sha256"] = "f" * 64
        source_path.write_text(json.dumps(source), encoding="utf8")
        provenance["source_manifest_sha256"] = sha256_file(source_path)
        row = next(row for row in document["files"] if row["path"] == provenance["source_manifest"])
        row.update(sha256=sha256_file(source_path), size_bytes=source_path.stat().st_size)
    path.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(DeliverablesError, match="provenance"):
        verify_delivery(destination)


def test_phase99_captures_in_progress_manifest_without_claiming_final_identity(
    project, monkeypatch
):
    from mining_pipeline.core.qaqc import Decision, new_report
    from mining_pipeline.phases.base import Phase, PhaseResult
    from mining_pipeline.phases.phase99_deliverables import Phase99Deliverables
    from mining_pipeline.pipeline import run_pipeline

    config, register, _ = project

    class Producer(Phase):
        id = "06"
        name = "Qualified measurements"
        mode = "build"
        consumes_raw_archive = False
        custom_subfolders = []

        def run(self, ctx):
            output = ctx.phase_dir(self.id) / "evidence.csv"
            output.write_text("source_record,screening_ppm\n7,0.123456789\n", encoding="utf8")
            return PhaseResult(self.id, outputs=[output], facts={"qualification": "screening only"})

        def qaqc(self, ctx):
            report = new_report(self.id, self.name)
            report.add(
                "Observed support", "source measurement is preserved", decision=Decision.PASS
            )
            return report

    monkeypatch.setattr(
        "mining_pipeline.pipeline.build_registry",
        lambda selected: [Producer(), Phase99Deliverables()],
    )
    result = run_pipeline(config, register, only=["06", "99"], dry_run=False)
    assert not result.error, result.error
    delivery = config.runs_root / result.run_id / "phases/99"
    document = verify_delivery(delivery)
    provenance = document["source_phases"][0]
    assert provenance["source_manifest_state"] == "in_progress"
    snapshot = delivery / provenance["source_manifest"]
    assert sha256_file(snapshot) == provenance["source_manifest_sha256"]
    assert json.loads(snapshot.read_text())["finished_at"] == ""
    assert provenance["source_manifest_sha256"] != sha256_file(
        config.runs_root / result.run_id / "run_manifest.json"
    )
    assert any(row["role"] == "delivery_qaqc" for row in document["files"])
    assert document["gaps"]
