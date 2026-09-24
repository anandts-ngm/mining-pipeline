"""Coverage and reproducibility tests for the consolidated workflow catalog."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.phase_registry import PHASE_SPECS
from mining_pipeline.engine.workflow_catalog import (
    EXTERNAL_INPUT_SPECS,
    PHASE_PRODUCT_SPECS,
    render_catalog,
    validate_catalog,
)
from mining_pipeline.pipeline import load_project

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPOSITORY_ROOT / "config" / "areas" / "buduunkhad.json"


def _rendered_catalog() -> str:
    config, register = load_project(CONFIG_PATH)
    return render_catalog(
        config,
        register,
        config_reference="config/areas/buduunkhad.json",
    )


def test_catalog_covers_every_source_and_product_contract_once() -> None:
    validate_catalog()
    required = [
        requirement for phase in PHASE_SPECS for requirement in phase.load_class().required_products
    ]

    assert len(EXTERNAL_INPUT_SPECS) == 15
    assert len(PHASE_PRODUCT_SPECS) == 85
    assert len(required) == 89


def test_catalog_is_reproducible_without_a_repository_cwd(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    rendered = _rendered_catalog()
    assert rendered == _rendered_catalog()
    assert "Registered historical source assets: **79**" in rendered
    assert "External acquisition sources configured for this project: **13**" in rendered
    assert rendered.count("| `raw:") == 79
    assert "C:\\MINING_PIPELINE_INPUTS" not in rendered
    assert "C:/MINING_PIPELINE_INPUTS" not in rendered


def test_workflow_catalog_cli_checks_and_detects_stale_generated_catalogs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    destination = tmp_path / "catalog.txt"
    args = ["workflow-catalog", "--config", str(CONFIG_PATH)]
    runner = CliRunner()
    result = runner.invoke(app, [*args, "--output", str(destination)])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, [*args, "--check", str(destination)])
    assert result.exit_code == 0, result.output
    destination.write_text("outdated", encoding="utf8")
    result = runner.invoke(app, [*args, "--check", str(destination)])
    assert result.exit_code == 1 and "OUTDATED" in result.output
