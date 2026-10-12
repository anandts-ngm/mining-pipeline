"""Resume never rewrites a run that other records depend on, and repeats nothing it verified."""

from __future__ import annotations

import geopandas as gpd
import pytest
from shapely.geometry import box

from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceOrigin,
    EvidenceRole,
    PhaseEvidenceProduct,
)
from mining_pipeline.core.qaqc import Decision, new_report
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceAuthorityResolver,
    register_pipeline_evidence,
)
from mining_pipeline.phases.base import Phase, PhaseResult
from mining_pipeline.pipeline import ResumeError, run_pipeline


def _use_literal_phases(monkeypatch, *phases: Phase) -> None:
    import mining_pipeline.pipeline as pipeline_module

    original = pipeline_module.build_registry
    replacements = {phase.id: phase for phase in phases}
    monkeypatch.setattr(
        pipeline_module,
        "build_registry",
        lambda ids: [replacements.get(phase.id, phase) for phase in original(ids)],
    )


def _passing_report(phase: Phase):
    report = new_report(phase.id, phase.name)
    report.add("Literal fixture", "Independent known output.", decision=Decision.PASS)
    return report


class LiteralSupportLayer(Phase):
    """Writes one known polygon and declares it as Phase 03 support evidence."""

    id = "02"
    name = "Literal support-layer fixture"
    mode = "build"
    consumes_raw_archive = False

    def run(self, ctx):
        output = ctx.phase_dir(self.id) / "support.gpkg"
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"value": [1]}, geometry=[box(0, 0, 10, 10)], crs=f"EPSG:{ctx.config.target_epsg}"
        ).to_file(output, layer="support_polygon", driver="GPKG")
        result = PhaseResult(self.id, outputs=[output])
        result.evidence_products.append(
            PhaseEvidenceProduct(
                relative_path="support.gpkg",
                layer_name="support_polygon",
                evidence_role=EvidenceRole.ALTERATION_SUPPORT,
                eligible_phases=("03",),
                eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
                limitations=("Synthetic polygon with no field confirmation.",),
            )
        )
        return result

    def qaqc(self, ctx):
        return _passing_report(self)


class InterruptedPhase(Phase):
    """Fails on the first attempt only, as an interrupted execution would."""

    id = "03"
    name = "Literal interrupted fixture"
    mode = "build"
    consumes_raw_archive = False
    attempts = 0

    def run(self, ctx):
        type(self).attempts += 1
        if type(self).attempts == 1:
            raise RuntimeError("synthetic interruption")
        output = ctx.phase_dir(self.id) / "completed.csv"
        output.write_text(f"evidence_records\n{len(ctx.resolved_evidence)}\n", encoding="utf-8")
        return PhaseResult(self.id, outputs=[output])

    def qaqc(self, ctx):
        return _passing_report(self)


def _resolver(config) -> EvidenceAuthorityResolver:
    return EvidenceAuthorityResolver(
        runs_root=config.runs_root,
        evidence_root=config.evidence_root,
        target_epsg=config.target_epsg,
    )


def _register_boundary(config, manifest, phase_index: int = 1):
    artifact = next(
        item.path
        for item in manifest.phases[phase_index].output_artifacts
        if "LicenseBoundary" in item.path and item.path.endswith(".gpkg")
    )
    return register_pipeline_evidence(
        runs_root=config.runs_root,
        evidence_root=config.evidence_root,
        target_epsg=config.target_epsg,
        source_run_id=manifest.run_id,
        artifact_path=artifact,
        layer_name="license_boundary",
        evidence_role=EvidenceRole.ALTERATION_SUPPORT,
        origin=EvidenceOrigin.DETERMINISTIC_PIPELINE,
        eligible_phases=("03",),
        eligible_modes=(EvidenceExecutionMode.SUPPORT_EVIDENCE,),
        registered_by="lifecycle-test",
        registration_reason="Synthetic support layer for resume tests.",
    )


def test_resume_is_refused_for_a_run_bound_by_another_run(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00"])
    run_pipeline(config, register, only=["01"], input_phase_runs={"00": source.run_id})
    manifest_path = config.runs_root / source.run_id / "run_manifest.json"
    recorded = manifest_path.read_bytes()

    with pytest.raises(ResumeError, match="start a new run"):
        run_pipeline(config, register, only=["00"], run_id=source.run_id, resume=True)

    assert manifest_path.read_bytes() == recorded


def test_resume_is_refused_for_a_run_bound_by_the_evidence_catalogue(raw_archive):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    evidence = _register_boundary(config, source)
    manifest_path = config.runs_root / source.run_id / "run_manifest.json"
    recorded = manifest_path.read_bytes()

    with pytest.raises(ResumeError, match=evidence.manifest_id):
        run_pipeline(config, register, only=["00", "01"], run_id=source.run_id, resume=True)

    assert manifest_path.read_bytes() == recorded
    assert _resolver(config).discover_eligible(["03"]) == (evidence.manifest_id,)


def test_resume_reuses_the_recorded_evidence_selection(raw_archive, monkeypatch):
    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    selected = _register_boundary(config, source)
    InterruptedPhase.attempts = 0
    _use_literal_phases(monkeypatch, InterruptedPhase())
    inputs = {"00": source.run_id, "01": source.run_id}
    interrupted = run_pipeline(config, register, only=["03"], input_phase_runs=inputs)
    assert interrupted.phases[0].status == "error"
    assert [item.manifest_id for item in interrupted.evidence_manifests] == [selected.manifest_id]
    later = run_pipeline(config, register, only=["01"], input_phase_runs={"00": source.run_id})
    _register_boundary(config, later, phase_index=0)

    resumed = run_pipeline(
        config,
        register,
        only=["03"],
        input_phase_runs=inputs,
        run_id=interrupted.run_id,
        resume=True,
    )

    assert not resumed.error, resumed.error
    assert resumed.phases[0].status == "ok"
    assert resumed.evidence_manifests == interrupted.evidence_manifests


def test_resume_registers_evidence_declared_by_an_earlier_attempt(raw_archive, monkeypatch):
    import mining_pipeline.pipeline as pipeline_module

    config, register, _raw = raw_archive
    source = run_pipeline(config, register, only=["00", "01"])
    InterruptedPhase.attempts = 0
    _use_literal_phases(monkeypatch, LiteralSupportLayer(), InterruptedPhase())
    register_evidence = pipeline_module._register_phase_evidence
    # The first attempt stops before its catalogue registration, as a killed process would.
    monkeypatch.setattr(pipeline_module, "_register_phase_evidence", lambda **_kwargs: None)
    inputs = {"00": source.run_id, "01": source.run_id}
    interrupted = run_pipeline(config, register, only=["02", "03"], input_phase_runs=inputs)
    assert [phase.status for phase in interrupted.phases] == ["ok", "error"]
    assert _resolver(config).discover_eligible(["03"]) == ()
    monkeypatch.setattr(pipeline_module, "_register_phase_evidence", register_evidence)

    resumed = run_pipeline(
        config,
        register,
        only=["02", "03"],
        input_phase_runs=inputs,
        run_id=interrupted.run_id,
        resume=True,
    )

    assert not resumed.error, resumed.error
    resolver = _resolver(config)
    discovered = resolver.resolve_selected(resolver.discover_eligible(["03"]))
    assert [(item.record.source_run_id, item.record.artifact_path) for item in discovered] == [
        (interrupted.run_id, "phases/02/support.gpkg")
    ]
