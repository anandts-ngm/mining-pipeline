"""Public metadata remains lazy; retired commands and options are absent."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app

runner = CliRunner()


def test_help_imports_no_operation_adapter() -> None:
    """An adapter loads only when its operation is asked for, so a broken one breaks only it."""

    probe = (
        "import json, sys\n"
        "from typer.testing import CliRunner\n"
        "from mining_pipeline.cli import app\n"
        "result = CliRunner().invoke(app, ['--help'])\n"
        "loaded = sorted(name for name in sys.modules if '.workflows.adapters.' in name)\n"
        "print(json.dumps({'help': result.exit_code, 'loaded': loaded}))\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and inline probe
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result == {"help": 0, "loaded": []}


@pytest.mark.parametrize(
    "retired",
    ["storage", "publish", "results", "backup-raw", "config", "readiness", "export", "normalize"],
)
def test_retired_administrative_commands_are_absent(retired):
    result = runner.invoke(app, [retired, "--help"])
    assert result.exit_code == 2
    assert "No such command" in result.output


@pytest.mark.parametrize("retired", ["--only", "--from", "--to", "--input-run", "--authorization"])
def test_run_takes_no_phase_selection_or_predecessor_options(retired):
    result = runner.invoke(app, ["run", retired, "x"])
    assert result.exit_code == 2
    assert "No such option" in result.output
