"""Operation parameters merge with configuration and unknown native keys are rejected."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mining_pipeline.config import TargetReportsConfig
from mining_pipeline.engine.workflows import operations
from mining_pipeline.engine.workflows.operations import resolve_operation
from mining_pipeline.phases.base import RunContext

REPO = Path(__file__).resolve().parents[1]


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
        ("ip.plan", {"epsg": 32649, "settngs": {}}),
        ("interpretation.geological-mapping", {"epsg": 32649, "scenes": [], "render": True}),
        ("drilling.calculate", {"epsg": 32649, "combined_scene": "scene.html"}),
    ],
)
def test_native_specifications_reject_keys_no_consumer_reads(project, identifier, native):
    _cfg, _register, work = project
    (work / "native.json").write_text(json.dumps(native))
    path = work / "operation.json"
    path.write_text(json.dumps({"source_spec": "native.json"}))
    with pytest.raises(ValueError, match="silently ignored"):
        resolve_operation(identifier, path)


def test_repository_ip_plan_specification_uses_only_read_keys(project):
    _cfg, _register, work = project
    path = work / "operation.json"
    path.write_text(
        json.dumps({"source_spec": str(REPO / "config" / "plans" / "khetsuu_khutul_ip.json")})
    )
    resolve_operation("ip.plan", path)


def test_declared_native_keys_are_read_by_the_engine():
    source = "\n".join(
        path.read_text(encoding="utf8")
        for path in (REPO / "src" / "mining_pipeline").rglob("*.py")
        if path.name != "operations.py"
    )
    for identifier, keys in operations._NATIVE_SPEC_KEYS.items():
        unread = sorted(key for key in keys if f'"{key}"' not in source)
        assert not unread, (identifier, unread)


def test_ip_shared_settings_reach_sections_and_volume(project, monkeypatch):
    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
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
            "parameters": {
                "settings": {"max_iterations": 7, "dc_relative_error": 0.04},
                "volume_settings": {"cell_fraction": 0.4, "max_iterations": 9},
            },
        },
        cfg,
        register,
    )
    with pytest.raises(Captured):
        operation.run(RunContext(cfg, register, "ip", run_isolated=True, active_phase_id="11"))
    assert seen["section"].max_iterations == 7 and seen["section"].dc_relative_error == 0.04
    assert seen["volume"].max_iterations == 9 and seen["volume"].dc_relative_error == 0.04
    assert seen["volume"].cell_fraction == 0.4

    volume_only = _operation(
        work,
        "ip.process",
        {"inputs": {"source_roots": []}, "parameters": {"settings": {"sensitivity_mode": "dense"}}},
        cfg,
        register,
    )
    with pytest.raises(ValueError, match="volume_settings"):
        volume_only.run(RunContext(cfg, register, "ip2", run_isolated=True, active_phase_id="11"))
