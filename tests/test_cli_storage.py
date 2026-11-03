"""Public metadata remains lazy; retired administrative commands are absent."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app

runner = CliRunner()


def test_help_and_list_do_not_import_phase_implementations() -> None:
    probe = (
        "import json, sys\n"
        "from typer.testing import CliRunner\n"
        "from mining_pipeline.cli import app\n"
        "runner = CliRunner()\n"
        "help_result = runner.invoke(app, ['--help'])\n"
        "list_result = runner.invoke(app, ['list'])\n"
        "loaded = sorted(name for name in sys.modules "
        "if name.startswith('mining_pipeline.phases.phase'))\n"
        "print(json.dumps({'help': help_result.exit_code, "
        "'list': list_result.exit_code, 'loaded': loaded}))\n"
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
    assert result == {"help": 0, "list": 0, "loaded": []}


def test_scoped_registry_imports_only_selected_phase_implementation() -> None:
    probe = (
        "import json, sys\n"
        "from mining_pipeline.engine.phase_registry import build_registry\n"
        "registry = build_registry(['05'])\n"
        "loaded = sorted(name for name in sys.modules "
        "if name.startswith('mining_pipeline.phases.phase'))\n"
        "print(json.dumps({'ids': [phase.id for phase in registry], 'loaded': loaded}))\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and inline probe
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip())
    assert result == {
        "ids": ["05"],
        "loaded": ["mining_pipeline.phases.phase05_drone_lidar"],
    }


@pytest.mark.parametrize(
    "retired",
    ["storage", "publish", "results", "backup-raw", "config", "readiness", "export", "normalize"],
)
def test_retired_administrative_commands_are_absent(retired):
    result = runner.invoke(app, [retired, "--help"])
    assert result.exit_code == 2
    assert "No such command" in result.output
