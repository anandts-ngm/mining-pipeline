"""CLI coverage for lazy phase metadata and fail-closed storage maintenance."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from mining_pipeline.cli import app

runner = CliRunner()


def _configured_storage(monkeypatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    runs = tmp_path / "runs"
    current = tmp_path / "current"
    results = tmp_path / "results"
    evidence = tmp_path / "evidence-authority"
    runs.mkdir()
    config = SimpleNamespace(
        runs_root=runs,
        output_root=current,
        results_root=results,
        evidence_root=evidence,
    )
    monkeypatch.setattr("mining_pipeline.cli.load_project", lambda _path: (config, ()))
    return runs, current, results


def _orphan_run(runs: Path, run_id: str = "orphan") -> Path:
    run = runs / run_id
    phase = run / "phases" / "00"
    phase.mkdir(parents=True)
    (run / "staging").mkdir()
    artifact = phase / "inventory.json"
    artifact.write_text('{"status":"complete"}', encoding="utf-8")
    (run / "run_manifest.json").write_text(
        json.dumps(
            {
                "manifest_format_version": "2.1.0",
                "run_layout_version": "run-isolated-v1",
                "run_id": run_id,
                "started_at": "2026-08-21T00:00:00+00:00",
                "finished_at": "2026-08-21T00:00:00+00:00",
                "dry_run": False,
                "error": "",
                "selected_phases": ["00"],
                "source_phases": [],
                "phases": [
                    {
                        "phase_id": "00",
                        "status": "ok",
                        "error": "",
                        "sealed_files": [
                            {
                                "path": "phases/00/inventory.json",
                                "sha256": "a" * 64,
                                "size_bytes": artifact.stat().st_size,
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return run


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
        "registry = build_registry(['06'])\n"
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
        "ids": ["06"],
        "loaded": ["mining_pipeline.phases.phase06_recon_pxrf"],
    }


def test_phase_list_reports_metadata_implementation_status() -> None:
    result = runner.invoke(app, ["list"])

    assert result.exit_code == 0
    assert "00  [BUILD]  [AUTOMATED]" in result.stdout
    assert "09  [BUILD]  [AUTOMATED]" in result.stdout


def test_storage_help_exposes_report_and_cleanup_commands() -> None:
    root_help = runner.invoke(app, ["--help"])
    storage_help = runner.invoke(app, ["storage", "--help"])

    assert root_help.exit_code == storage_help.exit_code == 0
    assert "storage" in root_help.stdout
    for command in ("audit", "gc", "dedupe"):
        assert command in storage_help.stdout


def test_storage_audit_and_dedupe_json_are_read_only(monkeypatch, tmp_path: Path) -> None:
    runs, _current, _results = _configured_storage(monkeypatch, tmp_path)
    orphan = _orphan_run(runs)

    audit_result = runner.invoke(app, ["storage", "audit", "--json"])
    dedupe_result = runner.invoke(app, ["storage", "dedupe", "--json"])

    assert audit_result.exit_code == dedupe_result.exit_code == 0
    audit = json.loads(audit_result.stdout)
    dedupe = json.loads(dedupe_result.stdout)
    assert audit["orphan_run_ids"] == ["orphan"]
    assert dedupe["mode"] == "report-only"
    assert dedupe["mutated"] is False
    assert dedupe["content_verified"] is False
    assert orphan.is_dir()


def test_storage_gc_requires_apply_and_explicit_target(monkeypatch, tmp_path: Path) -> None:
    runs, _current, _results = _configured_storage(monkeypatch, tmp_path)
    orphan = _orphan_run(runs)

    preview = runner.invoke(app, ["storage", "gc", "--json"])
    refused = runner.invoke(app, ["storage", "gc", "--apply"])

    assert preview.exit_code == 0
    plan = json.loads(preview.stdout)
    assert [item["target_id"] for item in plan["plan"]["targets"]] == ["run:orphan"]
    assert plan["mutated"] is False
    assert refused.exit_code == 2
    assert "requires one or more explicit --target IDs" in refused.output
    assert orphan.is_dir()

    applied = runner.invoke(
        app,
        ["storage", "gc", "--apply", "--target", "run:orphan", "--json"],
    )

    assert applied.exit_code == 0, applied.output
    result = json.loads(applied.stdout)
    assert result["mutated"] is True
    assert result["result"]["deleted_target_ids"] == ["run:orphan"]
    assert not orphan.exists()
