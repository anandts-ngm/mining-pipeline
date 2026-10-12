"""Run records stay readable, gates are honoured, and operation runs keep their own identity."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.gates import GateDecision, GateStatus
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout, resolve_source_phase
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import run_pipeline


def _use_literal_phases(monkeypatch, *phases: Phase) -> None:
    import mining_pipeline.pipeline as pipeline_module

    original = pipeline_module.build_registry
    replacements = {phase.id: phase for phase in phases}
    monkeypatch.setattr(
        pipeline_module,
        "build_registry",
        lambda ids: [replacements.get(phase.id, phase) for phase in original(ids)],
    )


class _UnreadableProducts(list):
    def __iter__(self):
        raise TypeError("synthetic failure while reading declared evidence products")


class LiteralMeasurement(Phase):
    """Records one measurement that was attempted but has no value."""

    id = "99"
    name = "Literal measurement fixture"
    mode = "build"
    consumes_raw_archive = False
    fail_after_seal = False

    def run(self, ctx):
        output = ctx.phase_dir(self.id) / "measurement.csv"
        output.write_text("quantity,unit\n,m\n", encoding="utf-8")
        result = PhaseResult(
            self.id,
            outputs=[output],
            facts={"depth_m": float("nan"), "spread_m": [1.5, float("inf")], "count": 1},
        )
        if self.fail_after_seal:
            result.evidence_products = _UnreadableProducts()
        return result

    def qaqc(self, ctx):
        report = new_report(self.id, self.name)
        report.add("Literal fixture", "Independent known output.", decision=Decision.PASS)
        return report


def _airborne_survey(root):
    root.mkdir(parents=True)
    pd.DataFrame(
        {
            "Counter": np.arange(4),
            "Date": "2026/09/27",
            "Time": ["08:00:00.0", "08:00:00.1", "08:00:00.2", "08:00:00.3"],
            "Latitude": 49.2,
            "Longitude": 113.5,
            "Mag": [58000.1, 58000.2, 58000.3, 58000.4],
            "MagValid": [1, 0, 1, 1],
            "Altitude": 1100.0,
            "LocationSource": "G",
        }
    ).to_csv(root / "survey.csv", index=False)
    return root


def _normalization_spec(config):
    roots = _airborne_survey(config.base_dir / "airborne")
    spec = config.base_dir / "normalization.json"
    spec.write_text(json.dumps({"inputs": {"source_roots": [str(roots)]}}), encoding="utf-8")
    return spec


def test_non_finite_facts_are_recorded_as_null_and_the_run_stays_readable(raw_archive, monkeypatch):
    config, register, _raw = raw_archive
    _use_literal_phases(monkeypatch, LiteralMeasurement())

    manifest = run_pipeline(config, register, only=["99"])

    assert not manifest.error, manifest.error
    reloaded = load_run_manifest(RunLayout(config.runs_root, manifest.run_id))
    facts = reloaded.phases[0].facts
    assert facts["depth_m"] is None
    assert facts["spread_m"] == [1.5, None]
    assert facts["count"] == 1


def test_failure_after_sealing_keeps_the_seal_and_a_readable_record(raw_archive, monkeypatch):
    config, register, _raw = raw_archive
    phase = LiteralMeasurement()
    phase.fail_after_seal = True
    _use_literal_phases(monkeypatch, phase)

    manifest = run_pipeline(config, register, only=["99"])

    reloaded = load_run_manifest(RunLayout(config.runs_root, manifest.run_id))
    assert reloaded.phases[0].status == "ok"
    assert reloaded.phases[0].sealed_files
    assert (config.runs_root / manifest.run_id / "phases" / "99" / "measurement.csv").is_file()
    assert any("post-seal bookkeeping failed" in warning for warning in reloaded.warnings)


def test_a_sealed_phase_whose_gate_forbids_advance_stops_its_dependents(raw_archive, monkeypatch):
    from mining_pipeline.phases.phase00_archive import Phase00Archive

    config, register, _raw = raw_archive
    monkeypatch.setattr(
        Phase00Archive,
        "gate",
        lambda self, report, ctx: GateDecision("00", GateStatus.NO_GO, "Custodian review failed"),
    )

    manifest = run_pipeline(config, register, only=["00", "01"])

    assert [phase.phase_id for phase in manifest.phases] == ["00"]
    assert manifest.phases[0].status == "ok" and not manifest.phases[0].advance_allowed
    assert manifest.stopped_at == "00"
    with pytest.raises(RunStorageError, match="did not permit advancement"):
        run_pipeline(config, register, only=["01"], input_phase_runs={"00": manifest.run_id})


def test_provisional_predecessor_still_feeds_supported_processing(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"])
    assert source.phases[0].gate_provisional and source.phases[0].advance_allowed

    dependent = run_pipeline(config, register, only=["01"], input_phase_runs={"00": source.run_id})

    assert dependent.phases[0].status == "ok"


def test_operation_run_cannot_stand_in_for_a_numbered_phase(project):
    config, register, _work = project
    operation = run_pipeline(
        config, register, workflow="magnetics.normalize", spec=_normalization_spec(config)
    )
    assert not operation.error, operation.error
    assert operation.phases[0].phase_id == "11"

    with pytest.raises(RunStorageError, match="magnetics.normalize"):
        resolve_source_phase(config.runs_root, "11", operation.run_id, require_advance=True)
    with pytest.raises(RunStorageError, match="magnetics.normalize"):
        run_pipeline(config, register, only=["99"], input_phase_runs={"11": operation.run_id})


def test_operation_rejects_undeclared_predecessor_runs(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"])
    before = {path.name for path in config.runs_root.iterdir()}

    with pytest.raises(RunStorageError, match="does not declare"):
        run_pipeline(
            config,
            register,
            workflow="magnetics.normalize",
            spec=_normalization_spec(config),
            input_phase_runs={"00": source.run_id},
        )

    assert {path.name for path in config.runs_root.iterdir()} == before
