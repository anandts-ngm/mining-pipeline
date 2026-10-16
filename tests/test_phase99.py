"""Phase 99 delegates exact inventories to the single verified delivery assembler."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact, sha256_file
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases import phase99_deliverables as module
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase99_deliverables import Phase99DataError, Phase99Deliverables


def _bound_context(project):
    config, register, work = project
    directory = work / "runs" / "historical-science" / "phases" / "03"
    directory.mkdir(parents=True)
    source = directory / "qualified.csv"
    source.write_text("sample_id,value_ppm\nS1,12\n", encoding="utf-8")
    artifact = RunOutputArtifact(
        path="phases/03/qualified.csv",
        sha256=sha256_file(source),
        size_bytes=source.stat().st_size,
    )
    ctx = RunContext(
        config=config,
        register=register,
        run_id="partial-delivery",
        run_isolated=True,
        active_phase_id="99",
        source_phase_dirs={"03": directory},
        source_phase_run_ids={"03": "historical-science"},
        source_phase_output_artifacts={"03": (artifact,)},
        phase_records={
            "03": {
                "phase_id": "03",
                "facts": {"qualification": "screening evidence", "observation_count": 1},
            }
        },
    )
    return ctx, directory, artifact


def test_phase99_uses_exact_bound_inventory_and_explicit_qualified_facts(project, monkeypatch):
    ctx, directory, artifact = _bound_context(project)
    (directory / "unsealed-copy.csv").write_text("not an observation", encoding="utf-8")
    calls = []

    def assemble(destination, **kwargs):
        calls.append((destination, kwargs))
        manifest, report = destination / "manifest.json", destination / "report.pdf"
        manifest.write_text('{"files": []}', encoding="utf-8")
        report.write_bytes(b"shared report")
        return manifest, report

    monkeypatch.setattr(module, "assemble_delivery", assemble)
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert len(calls) == 1
    destination, options = calls[0]
    assert destination == ctx.phase_dir("99")
    assert options["phase_sources"] == {"03": (directory, (artifact,))}
    assert options["phases"] == tuple(ctx.phase_records.values())
    assert options["run_id"] == ctx.run_id
    assert options["config"] is ctx.config
    assert len(options["gaps"]) == 8
    assert "Phase 05 has no bound sealed products." in options["gaps"]
    assert result.outputs == [destination / "manifest.json", destination / "report.pdf"]
    assert result.facts["source_phases"] == ["03"]
    assert result.facts["missing_phases"] == ["01", "02", "05", "06", "07", "08", "09", "11"]
    assert result.facts["external_delivery_used"] is False
    assert all(item.decision is Decision.PASS for item in phase.qaqc(ctx).items)
    json.dumps(result.facts, allow_nan=False)


def test_phase99_rejects_absent_sealed_inputs_without_claiming_an_empty_delivery(project):
    config, register, _work = project
    ctx = RunContext(
        config=config, register=register, run_id="no-input", run_isolated=True, active_phase_id="99"
    )
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    with pytest.raises(Phase99DataError, match="no sealed predecessor artifacts"):
        phase.run(ctx)
    assert not any(path.is_file() for path in ctx.phase_dir("99").rglob("*"))


def test_phase99_dry_run_creates_no_delivery_or_blank_authoring_products(project):
    config, register, _work = project
    ctx = RunContext(config=config, register=register, run_id="plan", dry_run=True)
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"
    assert result.outputs == []
    assert not any(path.is_file() for path in ctx.phase_dir("99").rglob("*"))
    assert all(item.decision is Decision.NA for item in phase.qaqc(ctx).items)


def test_phase99_seals_runner_qaqc_into_the_same_delivery_manifest(project, monkeypatch):
    ctx, _directory, _artifact = _bound_context(project)
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    root = ctx.phase_dir("99")
    manifest = root / "manifest.json"
    manifest.write_text('{"files": [], "run_id": "partial-delivery"}', encoding="utf-8")
    qaqc = root / "QAQC.xlsx"
    pd.DataFrame({"decision": ["Pass"]}).to_excel(qaqc, index=False)
    verified = []
    monkeypatch.setattr(module, "verify_delivery", lambda path: verified.append(path))
    phase.finalize_after_qaqc(ctx, phase.qaqc(ctx), qaqc)
    document = json.loads(manifest.read_text(encoding="utf-8"))
    assert document["files"] == [
        {
            "path": "QAQC.xlsx",
            "sha256": sha256_file(qaqc),
            "size_bytes": qaqc.stat().st_size,
            "phase_id": "99",
            "role": "delivery_qaqc",
        }
    ]
    assert document["run_id"] == ctx.run_id
    assert verified == [root]
    with pytest.raises(Phase99DataError, match="already inventoried"):
        phase.finalize_after_qaqc(ctx, phase.qaqc(ctx), qaqc)
