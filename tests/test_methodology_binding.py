"""Every methodology file an operation reads is bound to its run, so a change to it changes the
run's identity."""

from __future__ import annotations

import json
import shutil

import pytest

from mining_pipeline.core import methodology
from mining_pipeline.core.methodology import (
    CONTRACT_FILES,
    MethodologyReads,
    UnboundMethodologyError,
    methodology_resource_bytes,
    methodology_resource_path,
)
from mining_pipeline.engine.phase_registry import scientific_operations
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, register_literal_operation

CATALOGUE = "deposit_models.json"


def _reads_the_catalogue(operation, ctx, output):
    output.mkdir(parents=True, exist_ok=True)
    (output / "catalogue.json").write_bytes(methodology_resource_bytes(CATALOGUE))


def _run(project, monkeypatch, **declarations):
    config, register, work = project
    register_literal_operation(monkeypatch, run=_reads_the_catalogue, **declarations)
    spec = work / "reads-methodology.json"
    spec.write_text(json.dumps({"inputs": {}}), encoding="utf-8")
    return run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)


def test_an_operation_reading_a_methodology_file_its_run_does_not_bind_is_refused(
    project, monkeypatch
):
    refused = _run(project, monkeypatch)

    assert f"test.literal reads the methodology file(s) {CATALOGUE}, which its run" in " ".join(
        refused.error.split()
    )
    assert not refused.phases or refused.phases[0].status != "ok"


def test_a_declared_methodology_file_is_bound_and_its_change_changes_the_run_identity(
    project, monkeypatch, tmp_path
):
    copy = tmp_path / "methodology"
    copy.mkdir()
    shutil.copy(methodology_resource_path(CATALOGUE), copy / CATALOGUE)
    resolve = methodology._resource_path
    monkeypatch.setattr(
        methodology,
        "_resource_path",
        lambda name: copy / name if name == CATALOGUE else resolve(name),
    )

    first = _run(project, monkeypatch, methodology=(CATALOGUE,))
    (copy / CATALOGUE).write_bytes((copy / CATALOGUE).read_bytes() + b"\n")
    second = _run(project, monkeypatch, methodology=(CATALOGUE,))

    assert not first.error and not second.error
    config = project[0]
    sealed = config.runs_root / second.run_id / "phases" / "02" / "scientific" / "catalogue.json"
    assert sealed.read_bytes() == (copy / CATALOGUE).read_bytes()
    bound = [
        entry for entry in first.input_snapshots[0].entries if entry.source_keys == ("methodology",)
    ]
    assert [entry.configured_path for entry in bound] == [str(copy / CATALOGUE)]
    identities = [run.execution_identity for run in (first, second)]
    assert identities[0]["phase_inputs_sha256"] != identities[1]["phase_inputs_sha256"]
    assert (
        identities[0]["methodology_contract_sha256"] == identities[1]["methodology_contract_sha256"]
    )


def test_reads_are_checked_once_the_run_knows_what_it_binds():
    reads = MethodologyReads("an operation")
    reads.note("terrain_profiles.json")
    with pytest.raises(UnboundMethodologyError, match="terrain_profiles.json"):
        reads.bind({CATALOGUE})

    reads = MethodologyReads("an operation")
    reads.bind({CATALOGUE})
    for name in (CATALOGUE, *CONTRACT_FILES):
        reads.note(name)
    with pytest.raises(UnboundMethodologyError, match="element_scales.json"):
        reads.note("element_scales.json")


def test_reads_outside_an_operation_are_not_checked():
    assert methodology_resource_bytes(CATALOGUE)


def test_declared_methodology_files_exist_and_a_catalogue_comes_with_its_library():
    # The deposit catalogue names the mineral-systems library it is read with, and reads it by
    # path, not through methodology_resource_bytes, so no read check would see a missing one.
    library = json.loads(methodology_resource_bytes(CATALOGUE))["mineral_systems"]
    for operation in scientific_operations():
        for name in operation.methodology:
            assert methodology_resource_path(name).is_file(), (operation.id, name)
        assert not CONTRACT_FILES & set(operation.methodology), operation.id
        if CATALOGUE in operation.methodology:
            assert library in operation.methodology, operation.id
