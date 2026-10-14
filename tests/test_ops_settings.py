"""Operation parameters merge with configuration and unknown native keys are rejected."""

from __future__ import annotations

import json

import pytest

from mining_pipeline.config import TargetReportsConfig
from mining_pipeline.engine.workflows import operations
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext


def _operation(work, identifier, document, cfg, register):
    path = work / f"{identifier}.json"
    path.write_text(json.dumps(document), encoding="utf8")
    operation = resolve_operation(identifier, path)
    operation.bind_context(cfg, register)
    return operation


def _target_facts(project, monkeypatch, parameters):
    cfg, register, work = project
    cfg = cfg.model_copy(
        update={
            "target_reports": TargetReportsConfig(
                areas=[("sant", "Sant"), ("zuun", "Zuun")],
                block_area={"B01": "sant"},
                line_area={"ZN-L6": "zuun"},
            )
        }
    )
    campaign, geometry = work / "campaign", work / "geometry.json"
    campaign.mkdir()
    geometry.write_text("{}")
    seen = {}

    def consume(_geometry, _campaign, output, *, facts, **_kwargs):
        seen["facts"] = facts
        output.mkdir(parents=True)
        (output / "Target_Facts.json").write_text("{}")
        return output / "Target_Facts.json"

    monkeypatch.setattr(
        "mining_pipeline.engine.workflows.target_reports.write_target_facts", consume
    )
    operation = _operation(
        work,
        "interpretation.target-facts",
        {
            "inputs": {"campaign": str(campaign), "geometry_document": str(geometry)},
            "parameters": parameters,
        },
        cfg,
        register,
    )
    operation.run(RunContext(cfg, register, "facts", run_isolated=True, active_phase_id="10"))
    return seen["facts"]


def test_target_fact_parameters_refine_configured_area_ownership(project, monkeypatch):
    facts = _target_facts(project, monkeypatch, {"pick_tolerance_m": 150.0})
    assert facts.areas == (("sant", "Sant"), ("zuun", "Zuun"))
    assert facts.block_area == {"B01": "sant"} and facts.line_area == {"ZN-L6": "zuun"}
    assert facts.pick_tolerance_m == 150.0


def test_target_fact_parameters_pass_configuration_validation(project, monkeypatch):
    with pytest.raises(ValueError, match="not in target_reports.areas"):
        _target_facts(project, monkeypatch, {"block_area": {"B02": "nowhere"}})


@pytest.mark.parametrize(
    ("identifier", "native"),
    [
        ("interpretation.geological-mapping", {"epsg": 32649, "scenes": [], "render": True}),
        ("drilling.calculate", {"epsg": 32649, "combined_scene": "scene.html"}),
        ("remote-sensing.process", {"scenes": [], "render": True}),
        ("terrain.process", {"target_crs": "EPSG:32649", "unrecognised_workers": 4}),
    ],
)
def test_native_specifications_reject_keys_no_consumer_reads(project, identifier, native):
    _cfg, _register, work = project
    (work / "native.json").write_text(json.dumps(native))
    path = work / "operation.json"
    path.write_text(json.dumps({"source_spec": "native.json"}))
    with pytest.raises(ValueError, match="silently ignored"):
        resolve_operation(identifier, path)


def test_terrain_native_controls_match_the_executed_domain_contract():
    from mining_pipeline.core.terrain.processing import TerrainProcessing

    assert operations._NATIVE_SPEC_KEYS["terrain.process"] == set(TerrainProcessing.model_fields)


def test_terrain_worker_count_is_validated_before_inputs_are_read(project):
    cfg, register, work = project
    native = work / "terrain.json"
    native.write_text(
        json.dumps(
            {
                "target_crs": "EPSG:32649",
                "sources": [
                    {
                        "id": "glo",
                        "product_id": "COPERNICUS_GLO30",
                        "path": "not-read.tif",
                        "declaration": {},
                    }
                ],
                "workers": 0,
            }
        )
    )
    operation = _operation(work, "terrain.process", {"source_spec": str(native)}, cfg, register)
    with pytest.raises(ValueError, match="workers"):
        operation._native_paths()


def _declared_ip_settings(cfg, settings):
    from mining_pipeline.config import IpSurveyConfig

    return cfg.model_copy(update={"ip_survey": IpSurveyConfig(inversion_settings=settings)})


def test_declared_ip_settings_reach_sections_and_volume(project, monkeypatch):
    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    cfg = _declared_ip_settings(cfg, {"max_iterations": 7, "dc_relative_error": 0.04})
    seen = {}

    class Captured(Exception):
        pass

    def process(roots, output, *, cfg, register, section_settings, volume_settings):
        seen.update(section=section_settings, volume=volume_settings)
        raise Captured

    monkeypatch.setattr(campaign, "process", process)
    operation = _operation(
        work,
        "ip.process",
        {
            "inputs": {"source_roots": []},
            "parameters": {"volume_settings": {"cell_fraction": 0.4, "max_iterations": 9}},
        },
        cfg,
        register,
    )
    with pytest.raises(Captured):
        operation.run(RunContext(cfg, register, "ip", run_isolated=True, active_phase_id="11"))
    assert seen["section"].max_iterations == 7 and seen["section"].dc_relative_error == 0.04
    assert seen["volume"].max_iterations == 9 and seen["volume"].dc_relative_error == 0.04
    assert seen["volume"].cell_fraction == 0.4


@pytest.mark.parametrize("key", ["settings", "section_settings"])
def test_an_ip_run_refines_the_declared_section_settings(project, monkeypatch, key):
    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    cfg = _declared_ip_settings(cfg, {"max_iterations": 7, "dc_relative_error": 0.04})
    seen = {}

    class Captured(Exception):
        pass

    def process(roots, output, *, cfg, register, section_settings, volume_settings):
        seen.update(section=section_settings)
        raise Captured

    monkeypatch.setattr(campaign, "process", process)
    operation = _operation(
        work,
        "ip.process",
        {
            "inputs": {"source_roots": []},
            "parameters": {key: {"data_loss": "huber"}, "volume_settings": None},
        },
        cfg,
        register,
    )
    with pytest.raises(Captured):
        operation.run(RunContext(cfg, register, "ip", run_isolated=True, active_phase_id="11"))
    assert seen["section"].data_loss == "huber"
    assert seen["section"].max_iterations == 7 and seen["section"].dc_relative_error == 0.04


def test_ip_section_settings_given_twice_are_refused(project, monkeypatch):
    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    monkeypatch.setattr(campaign, "process", lambda *a, **k: pytest.fail("must be refused first"))
    operation = _operation(
        work,
        "ip.process",
        {
            "inputs": {"source_roots": []},
            "parameters": {"settings": {"doi": True}, "section_settings": {"doi": False}},
        },
        cfg,
        register,
    )
    with pytest.raises(ValueError, match="once"):
        operation.run(RunContext(cfg, register, "ip", run_isolated=True, active_phase_id="11"))


@pytest.mark.parametrize(
    ("settings", "reason"),
    [({"sensitivity_mode": "dense"}, "volume_settings"), ({"max_iterations": "many"}, "invalid")],
)
def test_declared_ip_settings_are_validated_when_the_configuration_loads(project, settings, reason):
    from pydantic import ValidationError

    cfg, _register, _work = project
    with pytest.raises(ValidationError, match=reason):
        _declared_ip_settings(cfg, settings)
