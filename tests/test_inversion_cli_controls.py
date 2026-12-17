"""Public inversion controls reach their domain without changing observation errors."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.config import load_config

runner = CliRunner()


@pytest.fixture
def configured_commands(project, monkeypatch):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import processing

    cfg, _register, work = project
    boundary = work / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(314000, 5096000, 314100, 5096100)], crs=cfg.target_epsg
    ).to_file(boundary, layer="licence", driver="GPKG")
    monkeypatch.setattr(processing, "resolve_registered_support_paths", lambda *a: (boundary, None))
    return work / "config/areas/buduunkhad.json", work


def _run(config, work, workflow, parameters, *, run_id="inversion-controls", source_roots=()):
    inputs = {"source_roots": [str(path) for path in source_roots]}
    if workflow == "magnetics.process":
        inputs.update(boundary=str(work / "boundary.gpkg"), dem=None)
    spec = work / "operation.json"
    spec.write_text(json.dumps({"inputs": inputs, "parameters": parameters}), encoding="utf8")
    return runner.invoke(
        app,
        [
            "run",
            "--config",
            str(config),
            "--workflow",
            workflow,
            "--spec",
            str(spec),
            "--run-id",
            run_id,
        ],
    )


def _magnetic_result(kwargs, output):
    kwargs["output_dir"].mkdir(parents=True)
    (kwargs["output_dir"] / "method.json").write_text('{"method":"Magnetic control routing"}')
    return SimpleNamespace(
        output_dir=output,
        status=SimpleNamespace(value="PROVISIONAL_NON_SCORING"),
        stage=SimpleNamespace(value="INVERSION_READY"),
        production_line_count=4,
        observation_count_10hz=100,
        qgis_project=None,
    )


def test_ip_process_and_a_magnetic_campaign_invert_sections_with_one_declaration(
    configured_commands, monkeypatch
):
    from mining_pipeline.core.ip import campaign
    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.engine.workflows import magnetics
    from mining_pipeline.products import ip

    config, output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document.setdefault("ip_survey", {})["inversion_settings"] = {
        "max_iterations": 9,
        "dc_relative_error": 0.04,
        "sparse_ip": True,
        "sparse_norms": [0.0, 2.0, 2.0],
    }
    # Values of the company standard the test changes, each named with its reason.
    document["standard_exceptions"] = {
        "ip_survey.inversion_settings.max_iterations": "a test's own value, to see it routed",
        "ip_survey.inversion_settings.dc_relative_error": "a test's own value, to see it routed",
    }
    config.write_text(json.dumps(document), encoding="utf8")
    received = {}

    def ip_process(*args, **kwargs):
        received["ip.process"] = kwargs["section_settings"]
        args[1].mkdir(parents=True)
        (args[1] / "method.json").write_text('{"method":"IP control routing"}')
        return SimpleNamespace(
            support=None, sections=None, volume=None, dem_path=None, fit_status={}, outputs=()
        )

    def magnetic_process(**kwargs):
        received["magnetics.process"] = kwargs["ip_section_settings"]
        return _magnetic_result(kwargs, output)

    monkeypatch.setattr(campaign, "process", ip_process)
    monkeypatch.setattr(campaign, "write_run_inventory", lambda *a, **kw: None)
    monkeypatch.setattr(ip, "write_delivery", lambda *a, **kw: ())
    monkeypatch.setattr(magnetics, "process_campaign", magnetic_process)
    for workflow, parameters in (
        ("ip.process", {"volume_settings": None}),
        ("magnetics.process", {}),
    ):
        result = _run(config, output, workflow, parameters, run_id=workflow.replace(".", "-"))
        assert result.exit_code == 0, result.output
    assert received["ip.process"] == received["magnetics.process"]
    section = received["ip.process"]
    assert section != InversionSettings()
    assert section.max_iterations == 9 and section.dc_relative_error == 0.04
    assert section.sparse_ip and section.sparse_norms == (0.0, 2.0, 2.0)

    # A campaign's own section value departs from the licence's IP standard only with a reason.
    unreasoned = _run(
        config,
        output,
        "magnetics.process",
        {"ip_section_settings": {"max_iterations": 3}},
        run_id="unreasoned",
    )
    assert unreasoned.exit_code != 0 and "standard_exceptions" in unreasoned.output
    refined = _run(
        config,
        output,
        "magnetics.process",
        {
            "ip_section_settings": {"max_iterations": 3},
            "standard_exceptions": {
                "ip_survey.inversion_settings.max_iterations": "a short check of the routing"
            },
        },
        run_id="refined",
    )
    assert refined.exit_code == 0, refined.output
    section = received["magnetics.process"]
    assert section.max_iterations == 3 and section.dc_relative_error == 0.04


@pytest.mark.parametrize("sensitivity_directory", [".", "relative-scratch"])
def test_ip_bounded_controls_only_apply_to_volume(
    configured_commands, monkeypatch, sensitivity_directory
):
    from mining_pipeline.core.ip import campaign
    from mining_pipeline.products import ip

    config, output = configured_commands
    (output / sensitivity_directory).mkdir(exist_ok=True)
    received = {}

    def process(*args, **kwargs):
        received.update(kwargs)
        args[1].mkdir(parents=True)
        (args[1] / "method.json").write_text('{"method":"IP control routing"}')
        return SimpleNamespace(
            support=None, sections=None, volume=None, dem_path=None, fit_status={}, outputs=()
        )

    monkeypatch.setattr(campaign, "process", process)
    monkeypatch.setattr(campaign, "write_run_inventory", lambda *a, **kw: None)
    monkeypatch.setattr(ip, "write_delivery", lambda *a, **kw: ())
    result = _run(
        config,
        output,
        "ip.process",
        {
            "volume_settings": {
                "sensitivity_mode": "bounded",
                "sensitivity_batch_rows": 17,
                "sensitivity_directory": sensitivity_directory,
            }
        },
    )
    assert result.exit_code == 0, result.output
    volume = received["volume_settings"]
    section = received["section_settings"]
    assert volume.sensitivity_mode == "bounded"
    assert volume.sensitivity_batch_rows == 17
    assert Path(volume.sensitivity_directory) == (output / sensitivity_directory).resolve()
    assert not hasattr(section, "sensitivity_mode")
    assert volume.doi and section.doi
    assert volume.dc_relative_error == section.dc_relative_error == 0.05
    assert volume.ip_relative_error == section.ip_relative_error == 0.03
    assert volume.ip_noise_floor_mv_v == section.ip_noise_floor_mv_v == 0.2
    run_manifest = Path(json.loads(result.output)["manifest"])
    recorded = json.loads(
        (run_manifest.parent / "phases/11/scientific/Operation_Spec.json").read_text()
    )
    assert (
        recorded["parameters"]["volume_settings"]["sensitivity_directory"] == sensitivity_directory
    )


def test_magnetic_controls_preserve_physical_settings(configured_commands, monkeypatch):
    from mining_pipeline.engine.workflows import magnetics

    config, output = configured_commands
    received = {}

    def process(**kwargs):
        received.update(kwargs)
        return _magnetic_result(kwargs, output)

    monkeypatch.setattr(magnetics, "process_campaign", process)
    result = _run(
        config,
        output,
        "magnetics.process",
        {
            "settings": {
                "inversion_mode": "both",
                "inversion_sensitivity_storage": "disk",
                "inversion_sensitivity_directory": ".",
                "inversion_scalar_cg_max_iterations": 24,
                "inversion_vector_cg_max_iterations": 35,
                "inversion_cg_relative_tolerance": 0.0001,
                "inversion_numba_threads": 4,
                "inversion_validate_original_response": True,
                "inversion_validation_batch_size": 128,
            },
            # The CG controls are part of the licence's standard, so a run changing them says why.
            "standard_exceptions": {
                f"magnetic_survey.inversion_settings.{key}": "a solver comparison"
                for key in (
                    "inversion_scalar_cg_max_iterations",
                    "inversion_vector_cg_max_iterations",
                    "inversion_cg_relative_tolerance",
                )
            },
        },
    )
    assert result.exit_code == 0, result.output
    settings = received["settings"]
    assert set(settings.standard_exceptions) == {
        "magnetic_survey.inversion_settings.inversion_scalar_cg_max_iterations",
        "magnetic_survey.inversion_settings.inversion_vector_cg_max_iterations",
        "magnetic_survey.inversion_settings.inversion_cg_relative_tolerance",
    }
    assert settings.inversion_sensitivity_storage == "disk"
    assert Path(settings.inversion_sensitivity_directory) == output
    assert settings.inversion_scalar_cg_max_iterations == 24
    assert settings.inversion_vector_cg_max_iterations == 35
    assert settings.inversion_cg_relative_tolerance == 1e-4
    assert settings.inversion_numba_threads == 4
    assert settings.inversion_validate_original_response
    assert settings.inversion_validation_batch_size == 128
    # The rest start from the company standard, not from bare defaults.
    assert settings.inversion_noise_floor_nt == 2.0
    assert settings.max_inversion_observations == 12_000
    assert settings.target_depth_m == 400.0
    assert settings.inversion_data_loss == "huber"
    assert not settings.vertical_reference_validated
    assert not settings.sensor_qaqc_validated
    # Conversions go to the cache the licence and its areas share, not one per configuration.
    assert received["cache_root"] == load_config(config).cache_root / "magnetics"


@pytest.mark.parametrize(
    "workflow,parameters,reason",
    [
        (
            "ip.process",
            {"volume_settings": {"sensitivity_mode": "approximate"}},
            "sensitivity_mode",
        ),
        (
            "ip.process",
            {"volume_settings": {"sensitivity_batch_rows": 0}},
            "sensitivity_batch_rows",
        ),
        (
            "magnetics.process",
            {"settings": {"inversion_sensitivity_storage": "approximate"}},
            "unsupported sensitivity storage mode",
        ),
        (
            "magnetics.process",
            {"settings": {"inversion_line_search_max_iterations": 0}},
            "inversion_line_search_max_iterations",
        ),
    ],
)
def test_invalid_inversion_controls_do_not_start_processing(
    configured_commands, monkeypatch, workflow, parameters, reason
):
    from mining_pipeline.core.ip import campaign
    from mining_pipeline.engine.workflows import magnetics

    config, output = configured_commands

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid controls must be rejected before processing")

    monkeypatch.setattr(campaign, "process", unexpected)
    monkeypatch.setattr(magnetics, "process_campaign", unexpected)
    result = _run(config, output, workflow, parameters)
    assert result.exit_code == 1, result.output
    assert reason in result.output


ACCEPTANCE = {"accepted_on": "2026-11-05", "basis": "Owner decision: walking surveys only."}
FLOWN_ACCEPTANCE = {
    "accepted_on": "2026-12-11",
    "accepts": [
        "tie_line_network_complete",
        "base_diurnal_coverage_complete",
        "platform_compensation",
    ],
    "flights_from": "2026-12-04",
    "flights_until": "2026-12-10",
    "basis": "Owner decision: a drone survey is accepted without a base station.",
}
NOT_ACQUISITION = [
    {
        "file": "KH-MAG-2025/1. Raw_Data/raw_all.csv",
        "sha256": "f50b689653a49e95bd6dc7ffaf30ecad7e160e7c9b71340cc84fce2a884d4d9e",
        "basis": "the contractor's compilation of the flights the folders hold",
    }
]


def test_the_licence_s_magnetic_survey_declarations_reach_each_area_s_magnetic_campaign(
    configured_commands, monkeypatch
):
    from mining_pipeline.engine.workflows import magnetics

    config, output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {
        "base_record_dates": {"base_0824.txt": "2025-08-24"},
        "base_record_dates_basis": "the walking records of that day name the 24th",
        "delivered_table_columns": {"corrected": ["TMI_diurnal_coreected", "TMI_dc"]},
        "not_acquisition": NOT_ACQUISITION,
        "provisional_decision_use": ACCEPTANCE,
        "flown_decision_use": FLOWN_ACCEPTANCE,
    }
    config.write_text(json.dumps(document), encoding="utf8")
    area = config.with_name("buduunkhad-north.json")
    area.write_text(
        json.dumps(
            {
                "schema_version": "3.0.0",
                "extends": "buduunkhad",
                "survey_area": {"name": "North", "slug": "north"},
            }
        ),
        encoding="utf8",
    )
    received = {}

    def process(**kwargs):
        received.update(kwargs)
        return _magnetic_result(kwargs, output)

    monkeypatch.setattr(magnetics, "process_campaign", process)
    result = _run(area, output, "magnetics.process", {})
    assert result.exit_code == 0, result.output
    settings = received["settings"]
    assert settings.base_record_dates == (("base_0824.txt", "2025-08-24"),)
    assert settings.base_record_dates_basis == "the walking records of that day name the 24th"
    assert settings.delivered_table_columns == (("corrected", ("TMI_diurnal_coreected", "TMI_dc")),)
    assert settings.not_acquisition == tuple(NOT_ACQUISITION)
    assert settings.provisional_decision_use == ACCEPTANCE
    # Held with its checks in production-check order, the network after the levelling it
    # qualifies, as its checker returns them.
    assert settings.flown_decision_use == {
        **FLOWN_ACCEPTANCE,
        "accepts": [
            "platform_compensation",
            "base_diurnal_coverage_complete",
            "tie_line_network_complete",
        ],
    }

    monkeypatch.setattr(magnetics, "process_campaign", lambda **kw: pytest.fail("refuse first"))
    for index, (key, value) in enumerate(
        (
            ("base_record_dates", {"base_0824.txt": "2025-08-23"}),
            ("delivered_table_columns", {"raw": "TMI_raw"}),
            ("not_acquisition", NOT_ACQUISITION),
            ("provisional_decision_use", ACCEPTANCE),
            ("flown_decision_use", FLOWN_ACCEPTANCE),
        )
    ):
        restated = _run(
            area, output, "magnetics.process", {"settings": {key: value}}, run_id=f"restated{index}"
        )
        # Refused while the operation is bound, before a run exists: the CLI's exit code 2.
        assert restated.exit_code == 2, restated.output
        assert "declared in the area config's magnetic_survey" in restated.output
        assert key in restated.output
        assert not [path for path in output.rglob(f"restated{index}") if path.is_dir()]


def test_a_declared_file_is_checked_when_the_operation_binds(configured_commands, monkeypatch):
    """Discovery runs while the operation is bound, with the licence's declaration, so a file
    whose bytes are not the declared ones starts no run."""

    import hashlib

    from mining_pipeline.engine.workflows import magnetics

    config, output = configured_commands
    root = output / "campaign"
    (root / "flights").mkdir(parents=True)
    (root / "flights" / "flight.csv").write_text("Time,Mag\n0,58321\n", encoding="utf8")
    compilation = root / "raw_all.csv"
    compilation.write_text("Time,Mag\n0,58321\n1,58322\n", encoding="utf8")
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {
        "not_acquisition": [
            {
                **NOT_ACQUISITION[0],
                "file": "raw_all.csv",
                "sha256": hashlib.sha256(compilation.read_bytes()).hexdigest(),
            }
        ]
    }
    config.write_text(json.dumps(document), encoding="utf8")
    received = {}

    def process(**kwargs):
        received.update(kwargs)
        return _magnetic_result(kwargs, output)

    monkeypatch.setattr(magnetics, "process_campaign", process)
    result = _run(config, output, "magnetics.process", {}, run_id="declared", source_roots=[root])
    assert result.exit_code == 0, result.output
    assert [entry["file"] for entry in received["settings"].not_acquisition] == ["raw_all.csv"]

    monkeypatch.setattr(magnetics, "process_campaign", lambda **kw: pytest.fail("refuse first"))
    compilation.write_text("Time,Mag\n0,58321\n", encoding="utf8")
    changed = _run(config, output, "magnetics.process", {}, run_id="changed", source_roots=[root])
    assert changed.exit_code == 2, changed.output
    assert "holds bytes with SHA-256" in changed.output
    assert not [path for path in output.rglob("changed") if path.is_dir()]


def test_a_base_record_date_without_its_basis_fails_when_the_configuration_loads(
    configured_commands,
):
    from pydantic import ValidationError

    config, _output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {"base_record_dates": {"base_0824.txt": "2025-08-24"}}
    config.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValidationError, match="needs its base_record_dates_basis"):
        load_config(config)


@pytest.mark.parametrize(
    "acceptance,reason",
    [
        ({"accepted_on": "2026-11-05"}, "needs the basis"),
        ({"basis": "owner decision"}, "needs accepted_on as YYYY-MM-DD, not None"),
        ({"accepted_on": "5 November 2026", "basis": "owner decision"}, "YYYY-MM-DD"),
        ({"accepted_on": "2026-11-05", "basis": "  "}, "needs the basis"),
        (
            {"accepted_on": "2026-11-05", "basis": "owner decision", "scope": "walking"},
            "unknown fields: scope",
        ),
    ],
    ids=["no-basis", "no-day", "day-not-iso", "blank-basis", "unknown-field"],
)
def test_an_acceptance_of_provisional_campaigns_needs_its_day_and_basis(
    configured_commands, acceptance, reason
):
    from pydantic import ValidationError

    config, _output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {"provisional_decision_use": acceptance}
    config.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValidationError, match=reason):
        load_config(config)


@pytest.mark.parametrize(
    "accepts,reason",
    [
        (["tie_line_leveling_passed"], "cannot accept tie_line_leveling_passed"),
        (["geometry_valid"], "short_line_acceptance"),
        (["sensor_qaqc_valid"], "sensor_qaqc_acceptance"),
        (["platform_compensation", "heading"], "unknown check 'heading'"),
        ([], "needs accepts as a list"),
    ],
    ids=["levelling", "geometry", "sensor", "unknown", "empty"],
)
def test_an_acceptance_of_a_flown_survey_names_only_checks_it_may_accept(
    configured_commands, accepts, reason
):
    from pydantic import ValidationError

    config, _output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {"flown_decision_use": {**FLOWN_ACCEPTANCE, "accepts": accepts}}
    config.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValidationError, match=reason):
        load_config(config)


@pytest.mark.parametrize(
    "declared,reason",
    [
        (
            {key: value for key, value in FLOWN_ACCEPTANCE.items() if key != "flights_from"},
            "needs flights_from as YYYY-MM-DD",
        ),
        (
            {key: value for key, value in FLOWN_ACCEPTANCE.items() if key != "flights_until"},
            "needs flights_until as YYYY-MM-DD",
        ),
        (
            {**FLOWN_ACCEPTANCE, "flights_from": "2026-12-10", "flights_until": "2026-12-04"},
            "flights_until 2026-12-04 before flights_from 2026-12-10",
        ),
        ({**FLOWN_ACCEPTANCE, "flights_until": "2026-12-32"}, "flights_until as YYYY-MM-DD"),
        ({**FLOWN_ACCEPTANCE, "blocks": ["MAG-B01"]}, "unknown fields: blocks"),
    ],
    ids=["no-flights-from", "no-flights-until", "misordered", "not-a-day", "unknown-field"],
)
def test_an_acceptance_of_a_flown_survey_names_the_days_of_its_flights(
    configured_commands, declared, reason
):
    from pydantic import ValidationError

    config, _output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {"flown_decision_use": declared}
    config.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValidationError, match=reason):
        load_config(config)


def test_an_acceptance_is_declared_as_its_checker_returns_it(configured_commands):
    """The configuration keeps the values the campaign settings and records apply."""

    config, _output = configured_commands
    document = json.loads(config.read_text(encoding="utf8"))
    document["magnetic_survey"] = {
        "provisional_decision_use": {"accepted_on": "2026-11-05", "basis": "  owner decision \n"}
    }
    config.write_text(json.dumps(document), encoding="utf8")
    acceptance = load_config(config).magnetic_survey.provisional_decision_use
    assert acceptance is not None
    assert acceptance.model_dump() == {"accepted_on": "2026-11-05", "basis": "owner decision"}
