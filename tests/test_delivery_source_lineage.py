"""Final metadata must identify recorded producing inputs, not registry possibilities."""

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
from mining_pipeline.engine.storage.run_storage import RunStorageError, SourcePhaseBinding
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase99_deliverables import Phase99Deliverables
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


def _package(config, register, phase_dirs, artifacts, run_ids, monkeypatch):
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", "")
    ctx = RunContext(
        config=config,
        register=register,
        run_id="packaging-run",
        run_isolated=True,
        active_phase_id="99",
        source_phase_dirs=phase_dirs,
        source_phase_run_ids=run_ids,
        source_phase_output_artifacts=artifacts,
    )
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    result = phase.run(ctx)
    metadata = next(path for path in result.outputs if "Final_Metadata_Register" in path.name)
    return pd.read_excel(metadata, sheet_name=None), metadata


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


def test_phase99_reused_producer_and_dynamic_inventory_are_not_packaging_claims(
    project, monkeypatch
):
    config, register, work = project
    dynamic = _campaign_entry(work / "Provider_ID_New_Campaign.csv", "phase10_campaign:provider-ID")
    unused = _campaign_entry(
        work / "Excluded_Campaign.csv", "phase10_campaign:excluded", excluded=True
    )
    root, artifacts, manifest, _ = _producer(
        config, "producing-run", "10", snapshot_entries=(dynamic, unused)
    )
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "producing-run"}, monkeypatch
    )
    row = sheets["metadata_register"].query("processing_phase == 10").iloc[0]
    assert row.processor == "mining-pipeline producing run producing-run"
    assert row.source_run_id == "producing-run"
    assert row.packaging_run_id == "packaging-run"
    assert row.source_manifest_sha256 == sha256_file(manifest)
    assert row.source_lineage_status == "inventory_only"
    inventory = sheets["input_inventory"]
    selected = inventory.loc[inventory.source_keys.str.contains("provider-ID")].iloc[0]
    assert selected.resolved_path == str(work / "Provider_ID_New_Campaign.csv")
    assert selected.sha256 == dynamic.sha256
    assert selected.consumption_status == "unrecorded"
    assert (
        inventory.loc[inventory.source_keys.str.contains("excluded"), "consumption_status"]
        .eq("excluded")
        .all()
    )


def test_phase99_does_not_attribute_unused_optional_producer(project, monkeypatch):
    config, register, work = project
    optional = _campaign_entry(work / "Unused_Optional.csv", "phase09_lab:optional-marker")
    _, _, _, binding = _producer(config, "optional-run", "09", snapshot_entries=(optional,))
    dynamic = _campaign_entry(work / "Actually_Inventoried.csv", "phase10_campaign:actual")
    root, artifacts, _, _ = _producer(
        config,
        "producing-run",
        "10",
        snapshot_entries=(dynamic,),
        source_bindings=(binding,),
        sources=[],
    )
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "producing-run"}, monkeypatch
    )
    assert not sheets["input_inventory"].source_keys.str.contains("optional-marker").any()
    assert "optional-run" not in sheets["source_lineage"].to_string()
    assert "09" not in sheets["source_records"].source_phase_id.astype(str).tolist()


def test_phase99_legacy_without_recorded_lineage_is_unavailable(project, monkeypatch):
    config, register, _ = project
    root, artifacts, _, _ = _producer(config, "legacy-run", "03", legacy=True)
    sheets, _ = _package(
        config, register, {"03": root}, {"03": artifacts}, {"03": "legacy-run"}, monkeypatch
    )
    row = sheets["metadata_register"].query("processing_phase == 3").iloc[0]
    assert "unavailable" in row.source_input.lower()
    assert not row.source_input.startswith("raw inputs ")
    assert row.source_lineage_status == "unavailable"
    assert row.processor == "mining-pipeline producing run legacy-run"
    assert sheets["lineage_gaps"].reason.str.contains("snapshot").any()


def test_phase99_missing_manifest_keeps_selected_run_as_declared_only(project, monkeypatch):
    config, register, _ = project
    root, artifacts, manifest, _ = _producer(config, "unverified-producer", "10")
    manifest.unlink()
    sheets, _ = _package(
        config,
        register,
        {"10": root},
        {"10": artifacts},
        {"10": "unverified-producer"},
        monkeypatch,
    )
    row = sheets["metadata_register"].query("processing_phase == 10").iloc[0]
    assert row.source_run_id == "unverified-producer"
    assert row.processor == "declared producing run unverified-producer; run evidence unavailable"
    assert row.source_manifest_state == "unavailable"
    assert pd.isna(row.source_manifest_sha256)


@pytest.mark.parametrize("finished_at", [None, "absent"])
def test_phase99_rejects_missing_or_null_current_completion_declaration(
    project, monkeypatch, finished_at
):
    config, register, _ = project
    root, artifacts, manifest, _ = _producer(config, "packaging-run", "10")
    data = json.loads(manifest.read_text(encoding="utf8"))
    if finished_at == "absent":
        data.pop("finished_at")
    else:
        data["finished_at"] = finished_at
    manifest.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(RunStorageError, match="completion|chronology"):
        _package(
            config, register, {"10": root}, {"10": artifacts}, {"10": "packaging-run"}, monkeypatch
        )


def test_phase99_preserved_drone_paths_do_not_claim_to_live_inside_the_terrain_run(
    project, monkeypatch
):
    from datetime import datetime

    from mining_pipeline.engine.publication import results_imagery
    from mining_pipeline.engine.publication.results_view import (
        RESULTS_SUMMARY_NAME,
        ResultsFile,
        ResultsPhase,
        ResultsViewManifest,
    )
    from tests.test_results_imagery import RUN, _fixture, _image

    config, register, work = project
    original = work / "original-view"
    view = _fixture(original)
    extra = {
        path.relative_to(original / "05_drone_lidar").as_posix(): path.read_bytes()
        for path in (original / "05_drone_lidar").rglob("*")
        if path.is_file()
    }
    root, artifacts, manifest, _ = _producer(config, RUN, "05", extra_files=extra)
    product = root / "Products/Evidence_v01.gpkg"
    view_product = original / "05_drone_lidar/Products/Evidence_v01.gpkg"
    view_product.parent.mkdir()
    view_product.write_bytes(product.read_bytes())
    retained = tuple(
        ResultsFile.model_validate(
            {
                **file.model_dump(),
                "source_path": f"{RUN}/phases/05/{Path(file.path).relative_to('05_drone_lidar').as_posix()}",
            }
        )
        for file in view.files
    )
    files = tuple(
        sorted(
            (
                *retained,
                ResultsFile(
                    phase_id="05",
                    origin="pipeline-output",
                    source_run_id=RUN,
                    path="05_drone_lidar/Products/Evidence_v01.gpkg",
                    sha256=sha256_file(product),
                    size_bytes=product.stat().st_size,
                    source_path=f"{RUN}/phases/05/Products/Evidence_v01.gpkg",
                    source_sha256=sha256_file(product),
                    source_size_bytes=product.stat().st_size,
                ),
            ),
            key=lambda file: file.path,
        )
    )
    values = view.model_dump(mode="python", exclude={"view_id"})
    values.update(
        files=files,
        source_run_manifest_sha256=sha256_file(manifest),
        source_finished_at=datetime.fromisoformat("2026-10-07T00:00:00+00:00"),
        phases=(
            ResultsPhase.model_validate(
                {**view.phases[0].model_dump(), "output_count": len(files)}
            ),
        ),
    )
    (original / RESULTS_SUMMARY_NAME).write_text(
        ResultsViewManifest.create(**values).model_dump_json(), encoding="utf8"
    )
    refreshed = results_imagery.prepare_refresh(
        original,
        work / "refresh-archive",
        {"L": _image(work / "preview.tif", resolution=0.5)},
        target_epsg=32647,
    )
    config.paths.phase99_drone_results_source = refreshed
    sheets, _ = _package(
        config, register, {"05": root}, {"05": artifacts}, {"05": RUN}, monkeypatch
    )
    rows = sheets["metadata_register"]
    dtm = rows.loc[rows.source_location.str.endswith("DTM.tif")].iloc[0]
    assert not Path(dtm.source_location).is_relative_to(config.runs_root / RUN)
    assert dtm.source_run_id == RUN
    assert dtm.source_manifest_sha256 == sha256_file(manifest)
    assert dtm.source_artifact_path == f"{RUN}/phases/05/data/DTM.tif"
    assert dtm.processor == f"mining-pipeline producing run {RUN}"
    refresh_rows = rows.loc[rows.source_origin.eq("imagery-refresh")]
    assert refresh_rows.source_run_id.isna().all()


@pytest.mark.parametrize("contradiction", ["suffix", "source-hash", "unsupported-transform"])
def test_phase99_rejects_contradictory_refresh_origin(project, monkeypatch, contradiction):
    from mining_pipeline.engine.publication import results_imagery
    from mining_pipeline.engine.publication.results_view import (
        RESULTS_SUMMARY_NAME,
        ResultsFile,
        ResultsViewManifest,
        verify_results_view,
    )
    from tests.test_results_imagery import RUN, _fixture, _image

    config, register, work = project
    original = work / "original"
    _fixture(original)
    refreshed = results_imagery.prepare_refresh(
        original,
        work / "archive",
        {"L": _image(work / "preview.tif", resolution=0.5)},
        target_epsg=32647,
    )
    view = verify_results_view(refreshed)
    files = list(view.files)
    index = next(
        index
        for index, file in enumerate(files)
        if file.origin == "imagery-refresh" and file.path.endswith(".tif")
    )
    values = files[index].model_dump()
    if contradiction == "suffix":
        values["source_path"] = "archive/new_files/wrong/Orthomosaic.tif"
    elif contradiction == "source-hash":
        values["source_sha256"] = "f" * 64
    else:
        values["transformation"] = "qgz-rebase-v1"
    files[index] = ResultsFile.model_validate(values)
    view_values = view.model_dump(mode="python", exclude={"view_id"})
    view_values["files"] = tuple(files)
    changed = ResultsViewManifest.create(**view_values)
    (refreshed / RESULTS_SUMMARY_NAME).write_text(changed.model_dump_json(), encoding="utf8")
    config.paths.phase99_drone_results_source = refreshed
    artifacts = tuple(
        RunOutputArtifact(
            path="phases/05/" + path.relative_to(original / "05_drone_lidar").as_posix(),
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
        )
        for path in sorted((original / "05_drone_lidar").rglob("*"))
        if path.is_file()
    )
    geological_root, geological_artifacts, _, _ = _producer(config, "geological-producer", "03")
    with pytest.raises(RuntimeError, match="refresh|transform|source"):
        _package(
            config,
            register,
            {"05": original / "05_drone_lidar", "03": geological_root},
            {"05": artifacts, "03": geological_artifacts},
            {"05": RUN, "03": "geological-producer"},
            monkeypatch,
        )


def test_phase99_does_not_treat_preserved_mtime_as_a_processing_date(project, monkeypatch):
    import os

    config, register, _ = project
    root, artifacts, _, _ = _producer(config, "producer", "10")
    product = root / "Products/Evidence_v01.gpkg"
    os.utime(product, (946684800, 946684800))
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "producer"}, monkeypatch
    )
    row = sheets["metadata_register"].query("processing_phase == 10").iloc[0]
    assert pd.isna(row.processing_date)
    assert row.source_file_modified_at == "2000-01-01T00:00:00+00:00"
    assert row.source_run_started_at == "2026-10-07T00:00:00+00:00"
    assert row.source_run_finished_at == "2026-10-07T00:00:00+00:00"


@pytest.mark.parametrize(
    "availability", [False, True], ids=["ambiguous-filename", "availability-only"]
)
def test_phase99_unverified_source_register_rows_do_not_become_consumption(
    project, monkeypatch, availability
):
    config, register, work = project
    entry = _campaign_entry(work / "Predecessor_Raw.csv", "phase03_field:must-not-promote")
    _, _, _, binding = _producer(
        config, "predecessor-run", "03", snapshot_entries=(entry,), duplicate=not availability
    )
    source_file = "2 raster(s), 0 GeoPackage(s) under 03" if availability else "Evidence_v01.gpkg"
    root, artifacts, _, _ = _producer(
        config,
        "producing-run",
        "10",
        source_bindings=(binding,),
        sources=[
            {
                "source_phase": "03",
                "source_file": source_file,
                "role": "availability support" if availability else "geology",
                "support_kind": "global",
            }
        ],
    )
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "producing-run"}, monkeypatch
    )
    expected = "availability_only" if availability else "unresolved"
    assert sheets["source_records"].record_status.eq(expected).any()
    assert not sheets["input_inventory"].source_keys.str.contains("must-not-promote").any()
    assert not sheets["source_records"].record_status.eq("recorded_file_use").any()


def test_phase99_rejects_corrupt_declared_snapshot_identity(project, monkeypatch):
    config, register, work = project
    entry = _campaign_entry(work / "Campaign.csv", "phase10_campaign:actual")
    root, artifacts, manifest, _ = _producer(
        config, "producing-run", "10", snapshot_entries=(entry,)
    )
    data = json.loads(manifest.read_text(encoding="utf8"))
    data["input_snapshots"][0]["snapshot_sha256"] = "f" * 64
    manifest.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(RunStorageError, match="snapshot|identity"):
        _package(
            config, register, {"10": root}, {"10": artifacts}, {"10": "producing-run"}, monkeypatch
        )


def test_phase99_exact_recorded_chain_preserves_original_input_identity(project, monkeypatch):
    from mining_pipeline.core.datasets.source_traceability import (
        Phase03SourceBinding,
        Phase03SourceTraceability,
    )

    config, register, work = project
    selected = _campaign_entry(work / "Original_Provider_90.csv", "raw:090")
    identical = work / "Different_Provider_91.csv"
    identical.write_bytes(Path(selected.resolved_path).read_bytes())
    other = InputSnapshotEntry(
        source_keys=("raw-tree:provider; semicolon.csv", "raw:091"),
        configured_path=str(identical),
        resolved_path=str(identical),
        status=InputStatus.CONSUMED,
        sha256=selected.sha256,
        size_bytes=selected.size_bytes,
    )
    _, _, _, raw_binding = _producer(
        config,
        "original-raw-run",
        "00",
        snapshot_entries=(selected, other),
        extra_files={"Provider/Selected.csv": Path(selected.resolved_path).read_bytes()},
    )
    trace = Phase03SourceTraceability.create(
        phase03_run_id="field-run",
        phase00_source_run_id="original-raw-run",
        component="testarea.phase03.source-traceability-v1",
        records=(
            Phase03SourceBinding(
                input_no=90,
                evidence_group="Provider",
                filename="Selected.csv",
                file_type="csv",
                methodology_action="field working copy",
                source_run_id="original-raw-run",
                source_relative_path="Provider/Selected.csv",
                source_sha256=selected.sha256,
                source_size_bytes=selected.size_bytes,
            ),
        ),
    )
    _, _, _, field_binding = _producer(
        config,
        "field-run",
        "03",
        source_bindings=(raw_binding,),
        extra_files={
            "12_Phase3_QAQC_and_Handover/Test_Phase3_Source_Traceability.json": trace.model_dump_json().encode()
        },
    )
    root, artifacts, _, _ = _producer(
        config,
        "integrating-run",
        "10",
        source_bindings=(field_binding,),
        sources=[
            {
                "source_phase": "03",
                "source_file": "Evidence_v01.gpkg",
                "role": "geology",
                "support_kind": "global",
            }
        ],
    )
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "integrating-run"}, monkeypatch
    )
    inventory = sheets["input_inventory"]
    original = inventory.loc[inventory.source_run_id.eq("original-raw-run")]
    assert list(original.resolved_path) == [selected.resolved_path]
    assert json.loads(original.iloc[0].source_keys) == ["raw:090"]
    assert original.iloc[0].sha256 == selected.sha256
    assert original.iloc[0].consumption_status == "trace_bound_selected_set"
    assert not inventory.resolved_path.eq(str(identical)).any()
    records = sheets["source_records"]
    assert records.record_status.eq("recorded_file_use").any()
    trace_row = records.loc[records.record_status.eq("trace_bound_selected_set")].iloc[0]
    assert trace_row.predecessor_run_id == "original-raw-run"
    assert trace_row.source_sha256 == selected.sha256
    assert trace_row.predecessor_manifest_sha256 == raw_binding.source_manifest_sha256


@pytest.mark.parametrize(
    "contradiction",
    ["none", "transformed", "duplicate-no", "working-path", "raw-path", "raw-checksum"],
)
def test_phase99_master_inventory_binds_original_identity_and_separate_working_bytes(
    project, monkeypatch, contradiction
):
    from io import BytesIO

    from mining_pipeline.core.datasets.source_traceability import (
        Phase03SourceBinding,
        Phase03SourceTraceability,
    )

    config, register, work = project
    original = work / "nested_original.csv"
    original.write_text("raw observations\n", encoding="utf8")
    duplicate = work / "distinct_original.csv"
    duplicate.write_bytes(original.read_bytes())

    def entry(path, key):
        return InputSnapshotEntry(
            source_keys=(key,),
            configured_path=str(path),
            resolved_path=str(path),
            status=InputStatus.CONSUMED,
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
        )

    raw = entry(original, "raw:090")
    other = entry(duplicate, "raw:091")
    # The real archive initially had raw-tree-only snapshots. Both representations must recover
    # the exact recorded original, while a present numbered identity must never be bypassed.
    if contradiction in {"none", "transformed"}:
        raw = entry(original, "raw-tree:Nested/Original.csv")
    raw_root = config.runs_root / "raw-producer" / "phases/00"
    working = (
        b"converted working representation\n"
        if contradiction == "transformed"
        else original.read_bytes()
    )
    working_hash = hashlib.sha256(working).hexdigest()
    row = {
        "no": 90,
        "raw_path": str(original),
        "working_copy_path": str(raw_root / "Provider/Selected.csv"),
        "checksum_sha256": raw.sha256,
        "file_size_mb": 0.0,
        "drive_file_id": "recorded-provider-ID",
        "drive_theme_folder": "provider-folder",
        "manifest_size_bytes": raw.size_bytes,
        "manifest_status": "matched",
    }
    if contradiction == "working-path":
        row["working_copy_path"] = str(raw_root / "Different/Selected.csv")
    if contradiction == "raw-path":
        row["raw_path"] = str(duplicate)
    if contradiction == "raw-checksum":
        row["checksum_sha256"] = "f" * 64
    table = BytesIO()
    pd.DataFrame([row, row] if contradiction == "duplicate-no" else [row]).to_excel(
        table, sheet_name="Master Inventory", index=False
    )
    _, _, _, binding = _producer(
        config,
        "raw-producer",
        "00",
        snapshot_entries=(raw, other),
        extra_files={
            "Provider/Selected.csv": working,
            "Test_2Input_Master_Inventory.xlsx": table.getvalue(),
        },
    )
    trace = Phase03SourceTraceability.create(
        component="testarea.phase03.source-traceability-v1",
        phase03_run_id="field-producer",
        phase00_source_run_id="raw-producer",
        records=(
            Phase03SourceBinding(
                input_no=90,
                evidence_group="Provider",
                filename="Selected.csv",
                file_type="csv",
                methodology_action="bound field working copy",
                source_run_id="raw-producer",
                source_relative_path="Provider/Selected.csv",
                source_sha256=working_hash,
                source_size_bytes=len(working),
            ),
        ),
    )
    root, artifacts, _, _ = _producer(
        config,
        "field-producer",
        "03",
        source_bindings=(binding,),
        extra_files={"QAQC/Test_Phase3_Source_Traceability.json": trace.model_dump_json().encode()},
    )
    args = (
        config,
        register,
        {"03": root},
        {"03": artifacts},
        {"03": "field-producer"},
        monkeypatch,
    )
    if contradiction not in {"none", "transformed"}:
        with pytest.raises(RunStorageError, match="inventory"):
            _package(*args)
        return
    sheets, _ = _package(*args)
    inventory = sheets["input_inventory"]
    assert list(inventory.resolved_path) == [str(original)]
    assert inventory.iloc[0].sha256 == raw.sha256
    record = sheets["source_records"].iloc[0]
    assert record.source_sha256 == working_hash
    assert record.source_size_bytes == len(working)
    assert record.original_raw_sha256 == raw.sha256
    assert record.original_raw_size_bytes == raw.size_bytes
    assert record.original_raw_verification == "verified_current_original_bytes"
    assert record.original_inventory_locator == "Master Inventory!row2"
    assert record.provider_identity_status == "producer_recorded_not_provider_reauthenticated"
    assert json.loads(record.provider_identity)["drive_file_id"] == "recorded-provider-ID"
    assert record.provider_size_status == "producer_recorded_size_matches_snapshot"


def test_phase99_snapshot_keys_round_trip_without_delimiter_aliasing(project, monkeypatch):
    config, register, work = project
    path = work / "provider; unusual.csv"
    path.write_text("observed", encoding="utf8")
    keys = ("raw-tree:a; b.csv", "raw-tree:c.csv")
    entry = InputSnapshotEntry(
        source_keys=keys,
        configured_path=str(path),
        resolved_path=str(path),
        status=InputStatus.CONSUMED,
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
    )
    root, artifacts, _, _ = _producer(config, "producer", "10", snapshot_entries=(entry,))
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "producer"}, monkeypatch
    )
    assert json.loads(sheets["input_inventory"].iloc[0].source_keys) == list(keys)


def test_phase99_rejects_contradictory_predecessor_identity(project, monkeypatch):
    config, register, _ = project
    _, _, _, binding = _producer(config, "predecessor", "03")
    wrong = SourcePhaseBinding(
        phase_id="03",
        source_run_id="predecessor",
        source_manifest_sha256="f" * 64,
        source_phase_sha256=binding.source_phase_sha256,
    )
    root, artifacts, _, _ = _producer(
        config,
        "producer",
        "10",
        source_bindings=(wrong,),
        sources=[{"source_phase": "03", "source_file": "Evidence_v01.gpkg", "role": "geology"}],
    )
    with pytest.raises(RunStorageError, match="predecessor identity"):
        _package(config, register, {"10": root}, {"10": artifacts}, {"10": "producer"}, monkeypatch)


def test_phase99_missing_source_phase_does_not_invent_a_phase00_use(project, monkeypatch):
    config, register, work = project
    raw = _campaign_entry(work / "Original.csv", "raw:001")
    _, _, _, binding = _producer(config, "raw-run", "00", snapshot_entries=(raw,))
    root, artifacts, _, _ = _producer(
        config,
        "producer",
        "10",
        source_bindings=(binding,),
        sources=[
            {
                "source_phase": "",
                "source_file": "Evidence_v01.gpkg",
                "role": "unidentified evidence",
            }
        ],
    )
    sheets, _ = _package(
        config, register, {"10": root}, {"10": artifacts}, {"10": "producer"}, monkeypatch
    )
    record = sheets["source_records"].iloc[0]
    assert record.record_status == "unresolved"
    assert pd.isna(record.source_phase_id)
    assert pd.isna(record.declared_source_phase)
    assert sheets["input_inventory"].empty
    assert sheets["lineage_gaps"].reason.str.contains("phase declaration").any()


def test_phase99_uses_already_sealed_phases_inside_the_running_pipeline(project, monkeypatch):
    from mining_pipeline.core.qaqc import Decision, new_report
    from mining_pipeline.phases.base import Phase, PhaseResult
    from mining_pipeline.pipeline import run_pipeline

    config, register, _ = project
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", "")

    class Producer(Phase):
        name = "bounded scientific evidence fixture"
        mode = "build"
        consumes_raw_archive = False
        input_numbers = []

        def __init__(self, phase_id):
            self.id = phase_id

        def run(self, ctx):
            output = ctx.phase_dir(self.id) / "Evidence_v01.gpkg"
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                {"observed_id": [self.id]},
                geometry=[Point(500000, 5000000)],
                crs=ctx.config.target_epsg,
            ).to_file(output, layer="evidence", driver="GPKG")
            return PhaseResult(self.id, outputs=[output])

        def qaqc(self, ctx):
            report = new_report(self.id, self.name)
            report.add("bounded source fixture", "valid geometry", decision=Decision.PASS)
            return report

    class Packaging(Phase99Deliverables):
        def run(self, ctx):
            manifest = json.loads((ctx.run_dir / "run_manifest.json").read_text())
            assert manifest["finished_at"] == ""
            assert len(manifest["phases"]) == 12
            return super().run(ctx)

    ids = [f"{number:02d}" for number in range(12)] + ["99"]
    monkeypatch.setattr(
        "mining_pipeline.pipeline.build_registry",
        lambda selected: [
            Packaging() if phase_id == "99" else Producer(phase_id) for phase_id in selected
        ],
    )
    result = run_pipeline(config, register, only=ids, dry_run=False)
    assert result.phases[-1].status == "ok", result.phases[-1].error
    metadata = next(
        (config.runs_root / result.run_id / "phases/99").glob("*Final_Metadata_Register.xlsx")
    )
    sheets = pd.read_excel(metadata, sheet_name=None)
    rows = sheets["metadata_register"].query("processing_phase < 99")
    assert rows.source_run_id.eq(result.run_id).all()
    assert rows.source_manifest_state.eq("in_progress_snapshot").all()
    assert rows.source_manifest_sha256.isna().all()
    assert rows.source_manifest_snapshot_sha256.str.fullmatch("[0-9a-f]{64}").all()
    assert rows.source_phase_record_sha256.str.fullmatch("[0-9a-f]{64}").all()
    final_hash = sha256_file(config.runs_root / result.run_id / "run_manifest.json")
    assert not rows.source_manifest_snapshot_sha256.eq(final_hash).any()
