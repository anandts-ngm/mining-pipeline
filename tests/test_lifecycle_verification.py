"""A run's execution-policy binding is verified against the repository's contract."""

from __future__ import annotations

import json

import pytest

from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation


def test_policy_contract_errors_surface_as_storage_errors(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work)
    source = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    path = config.runs_root / source.run_id / "run_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_policy"]["policy_sha256"] = "f" * 64
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(RunStorageError, match="execution-policy binding"):
        load_run_manifest(RunLayout(config.runs_root, source.run_id))
