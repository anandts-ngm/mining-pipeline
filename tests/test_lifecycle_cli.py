"""The public CLI reports raw coverage truthfully and runs one registered operation."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation

runner = CliRunner()


def _config_path(config):
    return str(config.base_dir / "config" / "areas" / "buduunkhad.json")


def _validate(config):
    result = runner.invoke(app, ["validate", "--config", _config_path(config)])
    return result, json.loads(result.stdout)


def test_validate_accepts_manifest_acknowledged_gaps(raw_archive):
    config, register, raw_root = raw_archive
    eula = next(item for item in register if item.filename == "KOMPSATEULAForm_3.1.pdf")
    (raw_root / eula.evidence_group / eula.filename).unlink()

    result, report = _validate(config)

    assert result.exit_code == 0, result.output
    assert report["acknowledged_absent_inputs"] == [eula.filename]
    assert report["missing_registered_inputs"] == []


def test_validate_fails_on_unexpected_missing_inputs(raw_archive):
    config, register, raw_root = raw_archive
    boundary = next(item for item in register if item.no == config.boundary.input_no)
    (raw_root / boundary.evidence_group / boundary.filename).unlink()

    result, report = _validate(config)

    assert result.exit_code == 1
    assert report["missing_registered_inputs"] == [boundary.filename]


def test_validate_reports_manifest_size_mismatches(raw_archive):
    config, _register, _raw = raw_archive

    _result, report = _validate(config)

    coverage = report["manifest_coverage"]
    assert coverage["entries"] > 0
    assert coverage["present"] > 0
    mismatch = coverage["size_mismatch"]
    assert mismatch, "synthetic placeholders differ in size from the recorded archive"
    first = mismatch[0]
    assert set(first) == {"filename", "manifest_size_bytes", "local_size_bytes"}
    assert first["manifest_size_bytes"] != first["local_size_bytes"]


def test_run_executes_one_registered_operation(project, monkeypatch):
    config, _register, work = project
    spec = literal_operation(monkeypatch, work)

    result = runner.invoke(
        app,
        [
            "run",
            "--config",
            _config_path(config),
            "--workflow",
            LITERAL_WORKFLOW,
            "--spec",
            str(spec),
        ],
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["selected_phases"] == ["02"]
    assert report["workflow"]["id"] == LITERAL_WORKFLOW
    assert [phase["execution"] for phase in report["phases"]] == ["complete"]


@pytest.mark.parametrize("command", ["run", "inspect"])
def test_a_command_given_no_configuration_assumes_no_licence(project, monkeypatch, command):
    """Without --config or MINING_PIPELINE_CONFIG a command refuses; it never falls back to a
    licence of its own choosing."""

    config, _register, work = project
    spec = literal_operation(monkeypatch, work)
    arguments = (
        ["run", "--workflow", LITERAL_WORKFLOW, "--spec", str(spec)]
        if command == "run"
        else ["inspect", "no-such-run"]
    )

    refused = runner.invoke(app, arguments)

    assert refused.exit_code == 2, refused.output
    assert "Invalid value for '--config'" in refused.output
    assert "MINING_PIPELINE_CONFIG" in refused.output
    monkeypatch.setenv("MINING_PIPELINE_CONFIG", _config_path(config))
    named = runner.invoke(app, arguments)
    assert "MINING_PIPELINE_CONFIG" not in named.output
    if command == "run":
        assert named.exit_code == 0, named.output
        assert json.loads(named.stdout)["manifest"].startswith(str(config.runs_root))


def test_run_requires_an_operation_and_its_invocation(project):
    config, _register, _work = project

    result = runner.invoke(app, ["run", "--config", _config_path(config)])

    assert result.exit_code == 2
    assert "Missing option" in result.output
