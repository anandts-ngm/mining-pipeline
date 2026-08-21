"""CLI coverage for safe project-config migration."""

from __future__ import annotations

from pathlib import Path

import yaml
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.config import CURRENT_CONFIG_SCHEMA_VERSION

runner = CliRunner()


def _legacy_copy(source: Path, destination: Path) -> None:
    document = yaml.safe_load(source.read_text(encoding="utf-8"))
    document.pop("schema_version")
    destination.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def test_config_migrate_defaults_to_a_new_file_and_refuses_replacement(project) -> None:
    _config, _register, work = project
    source = work / "config" / "areas" / "legacy.yaml"
    _legacy_copy(source.with_name("buduunkhad.yaml"), source)

    migrated = runner.invoke(app, ["config", "migrate", "--config", str(source)])
    destination = source.with_name("legacy.v2.yaml")
    assert migrated.exit_code == 0, migrated.output
    assert destination.is_file()
    assert yaml.safe_load(destination.read_text(encoding="utf-8"))["schema_version"] == (
        CURRENT_CONFIG_SCHEMA_VERSION
    )

    refused = runner.invoke(app, ["config", "migrate", "--config", str(source)])
    assert refused.exit_code == 2
    assert "Refusing to overwrite" in refused.output


def test_config_migrate_in_place_is_an_explicit_atomic_replacement(project) -> None:
    _config, _register, work = project
    source = work / "config" / "areas" / "legacy.yaml"
    _legacy_copy(source.with_name("buduunkhad.yaml"), source)

    result = runner.invoke(
        app,
        ["config", "migrate", "--config", str(source), "--in-place"],
    )

    assert result.exit_code == 0, result.output
    assert "legacy -> 2.0.0" in result.output
    assert yaml.safe_load(source.read_text(encoding="utf-8"))["schema_version"] == (
        CURRENT_CONFIG_SCHEMA_VERSION
    )
