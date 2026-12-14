"""Operation parameters merge with configuration and unknown native keys are rejected."""

from __future__ import annotations

import json

import pytest

from mining_pipeline.engine.phase_registry import operation_spec
from mining_pipeline.engine.run_context import RunContext
from mining_pipeline.engine.workflows.operations import resolve_operation


def _operation(work, identifier, document, cfg, register):
    path = work / f"{identifier}.json"
    path.write_text(json.dumps(document), encoding="utf8")
    operation = resolve_operation(identifier, path)
    operation.bind_context(cfg, register)
    return operation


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

    assert operation_spec("terrain.process").native_keys == set(TerrainProcessing.model_fields)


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


def _declared_ip_settings(cfg, settings, volume=None):
    from mining_pipeline.config import IpSurveyConfig

    survey = IpSurveyConfig(inversion_settings=settings, volume_settings=volume or {})
    return cfg.model_copy(update={"ip_survey": survey})


def test_declared_ip_settings_reach_sections_and_volume(project, monkeypatch):
    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    cfg = _declared_ip_settings(cfg, {"max_iterations": 7, "dc_relative_error": 0.04})
    seen = {}

    class Captured(Exception):
        pass

    def process(roots, output, *, cfg, register, section_settings, volume_settings, deliveries=()):
        seen.update(section=section_settings, volume=volume_settings)
        raise Captured

    monkeypatch.setattr(campaign, "process", process)
    operation = _operation(
        work,
        "ip.process",
        {
            "inputs": {"source_roots": []},
            "parameters": {
                "volume_settings": {"cell_fraction": 0.4, "max_iterations": 9},
                "standard_exceptions": {
                    "ip_survey.inversion_settings.max_iterations": "a slow volume"
                },
            },
        },
        cfg,
        register,
    )
    with pytest.raises(Captured):
        operation.run(RunContext(cfg, register, "ip"))
    assert seen["section"].max_iterations == 7 and seen["section"].dc_relative_error == 0.04
    assert seen["volume"].max_iterations == 9 and seen["volume"].dc_relative_error == 0.04
    assert seen["volume"].cell_fraction == 0.4


def test_a_licences_3d_standard_lies_between_its_controls_and_the_runs_own(project, monkeypatch):
    """The licence declares its 3-D standard once; a model's invocation names only its lines and
    exceptions, and still overrides the standard where it must."""

    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    cfg = _declared_ip_settings(
        cfg, {"max_iterations": 7}, {"core_cell_m": 25.0, "padding_m": 900.0, "max_iterations": 8}
    )
    seen = {}

    class Captured(Exception):
        pass

    def process(roots, output, *, cfg, register, section_settings, volume_settings, deliveries=()):
        seen.update(section=section_settings, volume=volume_settings)
        raise Captured

    monkeypatch.setattr(campaign, "process", process)
    operation = _operation(
        work,
        "ip.process",
        {
            "inputs": {"source_roots": []},
            "parameters": {
                "volume_settings": {"padding_m": 800.0},
                "standard_exceptions": {"ip_survey.volume_settings.padding_m": "a narrow grid"},
            },
        },
        cfg,
        register,
    )
    with pytest.raises(Captured):
        operation.run(RunContext(cfg, register, "ip"))
    volume = seen["volume"]
    assert (volume.core_cell_m, volume.max_iterations, volume.padding_m) == (25.0, 8, 800.0)
    # The 3-D standard is the volume's alone.
    assert seen["section"].max_iterations == 7


@pytest.mark.parametrize("key", ["settings", "section_settings"])
def test_an_ip_run_refines_the_declared_section_settings(project, monkeypatch, key):
    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    cfg = _declared_ip_settings(cfg, {"max_iterations": 7, "dc_relative_error": 0.04})
    seen = {}

    class Captured(Exception):
        pass

    def process(roots, output, *, cfg, register, section_settings, volume_settings, deliveries=()):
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
        operation.run(RunContext(cfg, register, "ip"))
    assert seen["section"].data_loss == "huber"
    assert seen["section"].max_iterations == 7 and seen["section"].dc_relative_error == 0.04


def _ip_run(project, monkeypatch, parameters, declared=None, volume=None):
    """What ip.process hands its campaign, intercepted before anything is computed."""

    from mining_pipeline.core.ip import campaign

    cfg, register, work = project
    cfg = _declared_ip_settings(
        cfg,
        declared or {"max_iterations": 7, "data_loss": "huber", "doi_threshold": 0.1},
        volume or {"padding_m": 900.0, "core_cell_m": 25.0},
    )
    seen = {}

    class Captured(Exception):
        pass

    def process(roots, output, *, cfg, register, section_settings, volume_settings, deliveries=()):
        seen.update(section=section_settings, volume=volume_settings)
        raise Captured

    monkeypatch.setattr(campaign, "process", process)
    operation = _operation(
        work,
        "ip.process",
        {"inputs": {"source_roots": []}, "parameters": parameters},
        cfg,
        register,
    )
    with pytest.raises(Captured):
        operation.run(RunContext(cfg, register, "ip"))
    return seen


@pytest.mark.parametrize(
    "parameters",
    [
        {"settings": {"data_loss": "l2"}},
        {"section_settings": {"max_iterations": 33}},
        {"volume_settings": {"padding_m": 700.0}},
        {"volume_settings": {"doi_threshold": 0.51}},
        {
            "section_settings": {"max_iterations": 33},
            "standard_exceptions": {"ip_survey.inversion_settings.data_loss": "stale"},
        },
    ],
)
def test_an_ip_run_departs_from_its_licence_standard_only_with_a_reason(
    project, monkeypatch, parameters
):
    """CFG-01: a run's section or volume value that differs from its licence's standard needs a
    reason named under standard_exceptions, as a magnetic run's does; one without is refused
    before anything is computed."""

    with pytest.raises(ValueError, match="standard_exceptions"):
        _ip_run(project, monkeypatch, {"volume_settings": None, **parameters})


def test_a_reasoned_ip_departure_and_an_execution_setting_reach_the_campaign(project, monkeypatch):
    seen = _ip_run(
        project,
        monkeypatch,
        {
            "section_settings": {"max_iterations": 33, "line_workers": 3},
            "volume_settings": {"padding_m": 700.0, "doi_threshold": 0.51},
            "standard_exceptions": {
                "ip_survey.inversion_settings.max_iterations": "a slow line",
                "ip_survey.inversion_settings.doi_threshold": "a deeper cut-off",
                "ip_survey.volume_settings.padding_m": "a narrow grid",
            },
        },
    )
    assert seen["section"].max_iterations == 33 and seen["section"].line_workers == 3
    assert seen["section"].doi_threshold == 0.1
    assert (seen["volume"].padding_m, seen["volume"].doi_threshold) == (700.0, 0.51)
    # A value restated as the standard's needs no reason; an explicit null still disables.
    seen = _ip_run(
        project,
        monkeypatch,
        {"section_settings": None, "volume_settings": {"padding_m": 900.0}},
    )
    assert seen["section"] is None and seen["volume"].padding_m == 900.0


def test_an_exception_outside_the_ip_standard_is_refused(project, monkeypatch):
    with pytest.raises(ValueError, match="standard_exceptions"):
        _ip_run(
            project,
            monkeypatch,
            {
                "volume_settings": None,
                "standard_exceptions": {"magnetic_survey.inversion_settings.x": "not here"},
            },
        )


def test_a_magnetic_runs_ip_sections_depart_from_the_ip_standard_only_with_a_reason():
    from mining_pipeline.config import IpSurveyConfig
    from mining_pipeline.engine.workflows.operation_support import ip_refinements

    survey = IpSurveyConfig(inversion_settings={"max_iterations": 7}, volume_settings={})
    with pytest.raises(ValueError, match="standard_exceptions"):
        ip_refinements(survey, {"max_iterations": 33}, None, {})
    section, volume, used = ip_refinements(
        survey,
        {"max_iterations": 33},
        None,
        {"ip_survey.inversion_settings.max_iterations": "a slow line"},
    )
    assert section is not None and section["max_iterations"] == 33 and volume is None
    assert used == {"ip_survey.inversion_settings.max_iterations": "a slow line"}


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
        operation.run(RunContext(cfg, register, "ip"))


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({"sensitivity_mode": "dense"}, "volume_settings"),
        ({"max_iterations": "many"}, "whole number"),
    ],
)
def test_declared_ip_settings_are_validated_when_the_configuration_loads(project, settings, reason):
    from pydantic import ValidationError

    cfg, _register, _work = project
    with pytest.raises(ValidationError, match=reason):
        _declared_ip_settings(cfg, settings)
