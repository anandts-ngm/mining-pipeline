"""Resume never rewrites a run that other records depend on, and repeats nothing it verified."""

from __future__ import annotations

import json
import shutil
from typing import cast

import pytest

from mining_pipeline.config import WORK_ROOT_ENV
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.engine.run_context import PhaseResult
from mining_pipeline.engine.storage.run_manifest import record_consumer, run_consumers
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.pipeline import ResumeError, run_pipeline
from tests.helpers.runs import LITERAL_WORKFLOW, literal_operation, write_literal_output


def _recording_run_folders(operation, ctx):
    """Records the run folders it was given, as every operation's facts do."""

    result = write_literal_output(operation, ctx)
    result.facts["sealed_run_inputs"] = operation.sealed_run_inputs
    return result


def test_resume_is_refused_for_a_run_an_operation_reads(project, monkeypatch):
    config, register, work = project
    spec = literal_operation(monkeypatch, work, _recording_run_folders, name="source")
    source = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    consumer_spec = literal_operation(
        monkeypatch,
        work,
        _recording_run_folders,
        inputs={"terrain_run": source.run_id},
        name="consumer",
    )
    consumer = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=consumer_spec)
    assert not consumer.error, consumer.error
    assert run_consumers(config.runs_root, source.run_id) == (consumer.run_id,)
    manifest_path = config.runs_root / source.run_id / "run_manifest.json"
    recorded = manifest_path.read_bytes()

    with pytest.raises(ResumeError, match="start a new run"):
        run_pipeline(
            config,
            register,
            workflow=LITERAL_WORKFLOW,
            spec=spec,
            run_id=source.run_id,
            resume=True,
        )

    assert manifest_path.read_bytes() == recorded


def test_resume_is_refused_for_a_run_an_operation_of_another_work_root_reads(project, monkeypatch):
    config, register, work = project
    monkeypatch.setenv(WORK_ROOT_ENV, str(work / "first-work-root"))
    spec = literal_operation(monkeypatch, work, _recording_run_folders, name="source")
    source = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    source_runs = config.runs_root
    manifest_path = source_runs / source.run_id / "run_manifest.json"
    recorded = manifest_path.read_bytes()

    monkeypatch.setenv(WORK_ROOT_ENV, str(work / "second-work-root"))
    consumer_spec = literal_operation(
        monkeypatch,
        work,
        _recording_run_folders,
        inputs={"terrain_run": str(source_runs / source.run_id)},
        name="consumer",
    )
    consumer = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=consumer_spec)
    assert not consumer.error, consumer.error
    consumer_dir = config.runs_root / consumer.run_id
    binding = cast(dict[str, dict[str, str]], consumer.phases[0].facts["sealed_run_inputs"])
    assert binding["terrain_run"]["runs_root"] == source_runs.resolve().as_posix()

    monkeypatch.setenv(WORK_ROOT_ENV, str(work / "first-work-root"))
    assert run_consumers(source_runs, source.run_id) == (consumer_dir.resolve().as_posix(),)
    with pytest.raises(ResumeError, match="start a new run"):
        run_pipeline(
            config,
            register,
            workflow=LITERAL_WORKFLOW,
            spec=spec,
            run_id=source.run_id,
            resume=True,
        )
    assert manifest_path.read_bytes() == recorded

    # A consumer that no longer exists binds nothing, so its note no longer protects the run.
    shutil.rmtree(consumer_dir)
    assert run_consumers(source_runs, source.run_id) == ()


def test_a_noted_consumer_counts_until_it_finishes_without_binding_the_run(tmp_path):
    bound = RunLayout(tmp_path / "first" / "runs", "archive-run")
    bound.run_dir.mkdir(parents=True)
    bound.manifest_path.write_text("{}", encoding="utf-8")
    consumer = RunLayout(tmp_path / "second" / "runs", "consumer")
    consumer.run_dir.mkdir(parents=True)
    record = {
        "run_id": bound.run_id,
        "runs_root": bound.runs_root.resolve().as_posix(),
        "manifest_sha256": sha256_file(bound.manifest_path),
    }
    record_consumer(consumer, {"ip_runs": [None, record]})
    named = (consumer.run_dir.resolve().as_posix(),)

    # Before its manifest is written, and while it runs, the consumer may still bind the run.
    assert run_consumers(bound.runs_root, bound.run_id) == named
    consumer.manifest_path.write_text(json.dumps({"phases": []}), encoding="utf-8")
    assert run_consumers(bound.runs_root, bound.run_id) == named
    finished = {"finished_at": "2026-11-04T00:00:00+00:00"}
    binds = {"facts": {"sealed_run_inputs": {"ip_runs": [record]}}}
    consumer.manifest_path.write_text(json.dumps({**finished, "phases": [binds]}), encoding="utf-8")
    assert run_consumers(bound.runs_root, bound.run_id) == named
    consumer.manifest_path.write_text(json.dumps({**finished, "phases": []}), encoding="utf-8")
    assert run_consumers(bound.runs_root, bound.run_id) == ()

    bound.manifest_path.write_text('{"rewritten": true}', encoding="utf-8")
    with pytest.raises(RunStorageError, match="changed after it was bound"):
        record_consumer(consumer, {"terrain_run": record})


def test_a_run_that_recorded_a_predecessor_phase_still_protects_it(tmp_path):
    older = tmp_path / "older-consumer" / "run_manifest.json"
    older.parent.mkdir()
    older.write_text(
        json.dumps({"source_phases": [{"phase_id": "00", "source_run_id": "archive-run"}]}),
        encoding="utf-8",
    )
    other = tmp_path / "foreign-root-consumer" / "run_manifest.json"
    other.parent.mkdir()
    other.write_text(
        json.dumps(
            {
                "phases": [
                    {
                        "facts": {
                            "sealed_run_inputs": {
                                "terrain_run": {
                                    "run_id": "archive-run",
                                    "runs_root": (tmp_path / "elsewhere").as_posix(),
                                }
                            }
                        }
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    assert run_consumers(tmp_path, "archive-run") == ("older-consumer",)


def test_resume_completes_an_interrupted_operation(project, monkeypatch):
    attempts: list[int] = []

    def interrupted_once(operation, ctx):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("synthetic interruption")
        output = ctx.phase_dir(operation.id) / "completed.csv"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(f"attempt\n{len(attempts)}\n", encoding="utf-8")
        return PhaseResult(operation.id, outputs=[output])

    config, register, work = project
    spec = literal_operation(monkeypatch, work, interrupted_once)
    interrupted = run_pipeline(config, register, workflow=LITERAL_WORKFLOW, spec=spec)
    assert interrupted.phases[0].status == "error"

    resumed = run_pipeline(
        config,
        register,
        workflow=LITERAL_WORKFLOW,
        spec=spec,
        run_id=interrupted.run_id,
        resume=True,
    )

    assert not resumed.error, resumed.error
    assert resumed.phases[0].status == "ok"
    assert len(attempts) == 2
