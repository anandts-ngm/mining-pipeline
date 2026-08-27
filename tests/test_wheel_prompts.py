"""Non-editable wheel smoke test for packaged prompt resources."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


def test_installed_wheel_loads_packaged_prompt_registry(tmp_path: Path) -> None:
    wheel_value = os.environ.get("MINING_PIPELINE_TEST_WHEEL")
    if wheel_value is None:
        pytest.skip("exact wheel smoke test is activated by the post-build CI step")
    wheel = Path(wheel_value).resolve()
    expected_sha256 = os.environ.get("MINING_PIPELINE_TEST_WHEEL_SHA256")
    assert wheel.is_file()
    if expected_sha256 is not None:
        assert hashlib.sha256(wheel.read_bytes()).hexdigest() == expected_sha256
    target = tmp_path / "installed"
    outside = tmp_path / "outside-checkout"
    outside.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INDEX": "1",
        }
    )
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
    expected_resources = {
        "mining_pipeline/core/aster_readiness.py",
        "mining_pipeline/core/boundary_validation.py",
        "mining_pipeline/core/evidence_manifest.py",
        "mining_pipeline/core/georeference.py",
        "mining_pipeline/core/deposit_models.py",
        "mining_pipeline/core/prospect_scoring.py",
        "mining_pipeline/geospatial_ai/phase03_source_workflow.py",
        "mining_pipeline/readiness_cli.py",
        "mining_pipeline/prompt_data/registry.json",
        "mining_pipeline/prompt_data/prompt-lock.json",
        "mining_pipeline/prompt_data/fixtures/document_extraction/1.0.0/system.txt",
        "mining_pipeline/prompt_data/fixtures/document_extraction/1.0.0/user.txt",
        "mining_pipeline/prompt_data/fixtures/feature_critique/1.0.0/system.txt",
        "mining_pipeline/prompt_data/fixtures/feature_critique/1.0.0/user.txt",
        "mining_pipeline/prompt_data/vertical/geological_feature_proposal/1.0.0/system.txt",
        "mining_pipeline/prompt_data/vertical/geological_feature_proposal/1.0.0/user.txt",
        "mining_pipeline/prompt_data/vertical/legend_extraction/1.0.0/system.txt",
        "mining_pipeline/prompt_data/vertical/legend_extraction/1.0.0/user.txt",
        "mining_pipeline/prompt_data/vertical/map_feature_interpretation/1.0.0/system.txt",
        "mining_pipeline/prompt_data/vertical/map_feature_interpretation/1.0.0/user.txt",
        "mining_pipeline/prompt_data/vertical/feature_critique/1.0.0/system.txt",
        "mining_pipeline/prompt_data/vertical/feature_critique/1.0.0/user.txt",
        "mining_pipeline/schema_data/contracts.json",
        "mining_pipeline/methodology_data/authority.json",
        "mining_pipeline/methodology_data/automation_boundaries.json",
        "mining_pipeline/methodology_data/automation_readiness.json",
        "mining_pipeline/methodology_data/execution_policy.json",
        "mining_pipeline/methodology_data/discrepancies.json",
        "mining_pipeline/methodology_data/phase00.json",
        "mining_pipeline/methodology_data/phase01.json",
        "mining_pipeline/methodology_data/phase02.json",
        "mining_pipeline/methodology_data/phase02_processing.json",
        "mining_pipeline/methodology_data/phase03.json",
        "mining_pipeline/methodology_data/phase04.json",
        "mining_pipeline/methodology_data/phase04_migration.json",
        "mining_pipeline/methodology_data/phase05.json",
    }
    assert expected_resources <= names
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-index",
            "--target",
            str(target),
            str(wheel),
        ],
        cwd=outside,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    smoke_env = env | {"PYTHONPATH": str(target)}
    target_repr = repr(str(target))
    script = f"""
from pathlib import Path
import mining_pipeline
from mining_pipeline.ai.prompts import PromptRegistry, default_schema_registry
from mining_pipeline.core.boundary_validation import (
    BOUNDARY_ACCEPTANCE_FORMAT_VERSION,
    BOUNDARY_REVIEW_FORMAT_VERSION,
    BOUNDARY_VALIDATION_FORMAT_VERSION,
)
from mining_pipeline.core.evidence_manifest import (
    EVIDENCE_CATALOG_FORMAT_VERSION,
    EVIDENCE_MANIFEST_FORMAT_VERSION,
)
from mining_pipeline.core.execution_policy import ExecutionMode, load_execution_policy
from mining_pipeline.core.georeference import GEOREFERENCE_ACCEPTANCE_FORMAT_VERSION
from mining_pipeline.core.deposit_models import PHASE03_HANDOFF_FORMAT_VERSION
from mining_pipeline.core.prospect_scoring import PHASE04_RESULT_FORMAT_VERSION
from mining_pipeline.core.publication_manifest import PUBLICATION_MANIFEST_FORMAT_VERSION
from mining_pipeline.core.run_storage import (
    RUN_MANIFEST_FORMAT_VERSION,
    SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS,
    SourcePhaseBinding,
)
from mining_pipeline.geospatial_ai.methodology import (
    load_authority_registry,
    load_automation_readiness,
    load_discrepancy_registry,
    load_phase02_processing_contract,
    load_phase04_migration_contract,
    load_phase_methodology,
    methodology_resource_bytes,
)
from mining_pipeline.pipeline import _methodology_contract_identity

assert str(Path(mining_pipeline.__file__).resolve()).startswith(str(Path({target_repr}).resolve()))
registry = PromptRegistry.load_packaged(schema_registry=default_schema_registry())
prompt = registry.get("fixture.document-extraction", "1.0.0")
critic = registry.get("fixture.feature-critique", "1.0.0")
vertical = registry.get("vertical.geological-feature-proposal", "1.0.0")
authority = load_authority_registry()
phase00 = load_phase_methodology("00")
phase01 = load_phase_methodology("01")
phase02 = load_phase_methodology("02")
phase05 = load_phase_methodology("05")
phase03 = load_phase_methodology("03")
phase04 = load_phase_methodology("04")
discrepancies = load_discrepancy_registry()
phase04_migration = load_phase04_migration_contract()
readiness = load_automation_readiness()
execution_policy = load_execution_policy()
phase02_processing = load_phase02_processing_contract()
assert len(methodology_resource_bytes("authority.json")) > 100
assert len(_methodology_contract_identity(["00"])) == 64
assert prompt.components[0].text
assert critic.components[0].text
assert vertical.components[0].text
assert authority.sources
assert all(
    phase.format_version == "1.1.0" and phase.implementation_coverage
    for phase in (phase00, phase01, phase02)
)
assert phase05.phase_id == "05"
assert mining_pipeline.__version__ == "0.8.1"
assert BOUNDARY_VALIDATION_FORMAT_VERSION == "1.0.0"
assert BOUNDARY_REVIEW_FORMAT_VERSION == "1.0.0"
assert BOUNDARY_ACCEPTANCE_FORMAT_VERSION == "1.0.0"
assert GEOREFERENCE_ACCEPTANCE_FORMAT_VERSION == "1.0.0"
assert PHASE03_HANDOFF_FORMAT_VERSION == "1.0.0"
assert PHASE04_RESULT_FORMAT_VERSION == "1.0.0"
assert EVIDENCE_MANIFEST_FORMAT_VERSION == "1.0.0"
assert EVIDENCE_CATALOG_FORMAT_VERSION == "1.0.0"
assert RUN_MANIFEST_FORMAT_VERSION == "3.0.0"
assert SUPPORTED_RUN_MANIFEST_FORMAT_VERSIONS == {{"2.0.0", "2.1.0", "2.2.0", "2.3.0", "3.0.0"}}
assert PUBLICATION_MANIFEST_FORMAT_VERSION == "1.2.0"
# Phase 04's default is the automated candidate generator; the legacy comparator remains
# available for regression but is no longer what a real run selects. Changed together with the
# 03 -> 04 pending-source gate in "allow provisional phase 04 comparator runs".
assert execution_policy.phase_policies[4].phase_id == "04"
assert execution_policy.phase_policies[4].default_real_mode is ExecutionMode.AUTOMATED
assert len(execution_policy.pending_source_gate_rules) == 0
binding = SourcePhaseBinding(
    phase_id="00",
    source_run_id="source-run",
    source_manifest_sha256="a" * 64,
    source_phase_sha256="b" * 64,
)
assert binding.phase_id == "00"
assert "P03-EVIDENCE-AUTHORITY-001" in {{item.requirement_id for item in phase03.requirements}}
assert "P04-EVIDENCE-AUTHORITY-001" in {{item.requirement_id for item in phase04.requirements}}
assert len(discrepancies.discrepancies) == 78
assert any(
    item.discrepancy_id == "METH-DISC-033"
    for item in discrepancies.discrepancies
)
assert discrepancies.discrepancies[-1].discrepancy_id == "METH-DISC-078"
assert len(discrepancies.unresolved()) == 0
assert len(discrepancies.historical_unresolved()) == 23
assert len(readiness.obligations) == 7
assert phase02_processing.scientific_use == "support-evidence-only"
assert phase04_migration.status == "retained-optional-review-workflow"
print(prompt.identity.sha256)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=outside,
        env=smoke_env,
        check=False,
        capture_output=True,
        text=True,
    )
    # Not check=True. This test only runs in CI, so its failure output is all anyone gets; a bare
    # CalledProcessError reports the whole 90-line script and hides the one assertion that broke.
    assert result.returncode == 0, (
        f"packaged-wheel smoke script failed (rc={result.returncode}):\n{result.stderr.strip()}"
    )
    assert len(result.stdout.strip()) == 64
