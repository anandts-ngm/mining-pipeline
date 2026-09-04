"""Coverage and reproducibility tests for the consolidated workflow catalog."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.engine.phase_registry import PHASE_SPECS
from mining_pipeline.engine.workflow_catalog import (
    EXTERNAL_INPUT_SPECS,
    PHASE_PRODUCT_SPECS,
    load_legacy_deliverables,
    render_catalog,
    validate_catalog,
)
from mining_pipeline.pipeline import load_project

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPOSITORY_ROOT / "config" / "areas" / "buduunkhad.json"
CATALOG_PATH = REPOSITORY_ROOT / "docs_v2" / "catalog.md"


def _rendered_catalog() -> str:
    config, register = load_project(CONFIG_PATH)
    return render_catalog(
        config,
        register,
        repository_root=REPOSITORY_ROOT,
        config_reference="config/areas/buduunkhad.json",
    )


def test_catalog_covers_every_source_and_product_contract_once() -> None:
    legacy = validate_catalog(REPOSITORY_ROOT)
    required = [
        requirement for phase in PHASE_SPECS for requirement in phase.load_class().required_products
    ]

    assert legacy == load_legacy_deliverables(REPOSITORY_ROOT)
    assert len(legacy) == 287
    assert len(EXTERNAL_INPUT_SPECS) == 15
    assert len(PHASE_PRODUCT_SPECS) == 85
    assert len(required) == 89


def test_checked_in_catalog_is_current_and_does_not_copy_machine_paths() -> None:
    rendered = _rendered_catalog()

    assert CATALOG_PATH.read_text(encoding="utf-8") == rendered
    assert "Registered historical source assets: **79**" in rendered
    assert "External acquisition sources configured for this project: **13**" in rendered
    assert rendered.count("| `raw:") == 79
    assert "C:\\MINING_PIPELINE_INPUTS" not in rendered
    assert "C:/MINING_PIPELINE_INPUTS" not in rendered


def test_workflow_catalog_cli_checks_the_generated_document(
    monkeypatch,
) -> None:
    monkeypatch.chdir(REPOSITORY_ROOT)
    result = CliRunner().invoke(
        app,
        [
            "workflow-catalog",
            "--config",
            "config/areas/buduunkhad.json",
            "--check",
            "docs_v2/catalog.md",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "OK:" in result.output
    assert "catalog.md" in result.output
