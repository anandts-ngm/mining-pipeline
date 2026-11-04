from __future__ import annotations

import pytest

from mining_pipeline.core.datasets import environment_identity
from mining_pipeline.pipeline import ResumeError, run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation


@pytest.mark.parametrize("package", ["scipy", "pandas", "simpeg", "harmonica", "gempy"])
def test_numerical_dependency_change_changes_execution_identity(monkeypatch, package):
    original = environment_identity.version
    before = environment_identity.execution_environment()
    monkeypatch.setattr(
        environment_identity,
        "version",
        lambda name: "changed-version" if name == package else original(name),
    )
    after = environment_identity.execution_environment()
    assert after != before
    assert after[f"package:{package}"] == "changed-version"


def test_resume_rejects_numerical_library_version_drift(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work)
    run = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec, dry_run=True)
    original = environment_identity.version
    monkeypatch.setattr(
        environment_identity,
        "version",
        lambda name: "changed-scipy" if name == "scipy" else original(name),
    )
    with pytest.raises(ResumeError, match="resume identity differs"):
        run_pipeline(
            config,
            register,
            workflow=LITERAL_WORKFLOW,
            spec=spec,
            dry_run=True,
            run_id=run.run_id,
            resume=True,
        )
