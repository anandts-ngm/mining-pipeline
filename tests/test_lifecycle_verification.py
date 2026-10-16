"""Seal verification stays proportional to what a run or export actually binds."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.runs import use_literal_phases


class LiteralDeliverable(Phase):
    """Reads only the bound Phase 01 directory and writes one known table."""

    id = "99"
    name = "Literal downstream fixture"
    mode = "build"
    consumes_raw_archive = False

    def run(self, ctx):
        names = sorted(path.name for path in ctx.phase_dir("01").rglob("*.gpkg"))
        output = ctx.phase_dir(self.id) / "bound_inputs.csv"
        output.write_text("file\n" + "\n".join(names) + "\n", encoding="utf-8")
        return PhaseResult(self.id, outputs=[output])

    def qaqc(self, ctx):
        report = new_report(self.id, self.name)
        report.add("Literal fixture", "Independent known output.", decision=Decision.PASS)
        return report


def _count_seal_verifications(monkeypatch) -> Counter[tuple[str, str]]:
    """Count every request to verify a sealed phase, keyed by (run, phase)."""

    import mining_pipeline.engine.storage.run_storage as storage_module

    counts: Counter[tuple[str, str]] = Counter()
    original = storage_module.verify_sealed_artifacts

    def counting(layout, artifacts, *args, **kwargs):
        artifacts = tuple(artifacts)
        for phase_id in {Path(item.path).parts[1] for item in artifacts}:
            counts[(layout.run_id, phase_id)] += 1
        return original(layout, artifacts, *args, **kwargs)

    for name, module in tuple(sys.modules.items()):
        if (
            name.startswith("mining_pipeline")
            and getattr(module, "verify_sealed_artifacts", None) is original
        ):
            monkeypatch.setattr(module, "verify_sealed_artifacts", counting)
    return counts


def test_bound_predecessor_verification_is_bounded_through_run_and_export(raw_archive, monkeypatch):
    from mining_pipeline.engine.publication.deliverables import export_run

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    assert not source.error
    use_literal_phases(monkeypatch, LiteralDeliverable())
    counts = _count_seal_verifications(monkeypatch)

    dependent = run_pipeline(config, register, only=["99"], input_phase_runs={"01": source.run_id})

    assert not dependent.error, dependent.error
    # The unbound sibling is never hashed. The bound phase is checked when it is bound and
    # again before and after the dependent phase executes, which is what detects drift.
    assert counts[(source.run_id, "00")] == 0
    assert counts[(source.run_id, "01")] <= 3

    counts.clear()
    export_run(config, dependent.run_id, config.base_dir / "delivery")

    assert counts[(source.run_id, "00")] <= 3
    assert counts[(source.run_id, "01")] <= 3
    assert counts[(dependent.run_id, "99")] <= 3


def test_policy_contract_errors_surface_as_storage_errors(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"])
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_policy"]["policy_sha256"] = "f" * 64
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RunStorageError, match="execution-policy binding"):
        load_run_manifest(RunLayout(config.runs_root, source.run_id))
