"""``runs compare`` judges a rerun against an earlier run of one operation, value by value."""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.value_comparison import Rules
from mining_pipeline.engine.input_snapshot import InputSnapshotEntry, InputStatus
from mining_pipeline.engine.run_context import PhaseResult, RunContext
from mining_pipeline.engine.storage import run_comparison
from mining_pipeline.engine.storage.run_comparison import (
    COLUMNS,
    INPUT_MOVED,
    INPUT_MOVED_CHANGED,
    INPUT_NEW_ONLY,
    INPUT_OLD_ONLY,
    INPUT_SAME,
    folder_groups,
    match_inputs,
)
from mining_pipeline.engine.workflows import operations
from mining_pipeline.engine.workflows.operations import OperationPhase
from tests.helpers.runs import (
    LITERAL_OPERATION,
    LITERAL_WORKFLOW,
    literal_operation,
    passing_report,
    run_under,
)

SURVEY = "line,station,rho\nL1,0,100.0\nL1,25,200.0\nL2,0,300.0\n"
#: The literal run's files, written in its staging folder by ``_writing``.
BASE: dict[str, str | bytes] = {
    "survey.csv": SURVEY,
    "facts.json": json.dumps({"lines": 2, "rms": 1.25}),
    "figure.png": b"\x89PNG picture one",
    "scientific/Operation_Invocation.json": json.dumps({"settings": {"beta": 1.0}}),
}


def _writing(files: dict[str, str | bytes]) -> Callable[[OperationPhase, RunContext], PhaseResult]:
    def run(operation: OperationPhase, ctx: RunContext) -> PhaseResult:
        written = []
        for relative, content in files.items():
            path = ctx.phase_dir(operation.id) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
            written.append(path)
        return PhaseResult(operation.id, outputs=written)

    return run


@dataclass
class Runs:
    work: Path
    config: Path
    monkeypatch: pytest.MonkeyPatch

    def run(self, run_id: str, files: dict[str, str | bytes] | None = None) -> Path:
        spec = literal_operation(
            self.monkeypatch, self.work, _writing(files or BASE), name=f"spec-{run_id}"
        )
        manifest, runs_root = run_under(
            self.monkeypatch, self.config, self.work / "root", spec, run_id
        )
        assert not manifest.error, manifest.error
        return runs_root / run_id

    def compare(self, *arguments: str):
        return CliRunner().invoke(app, ["runs", "compare", *arguments])


@pytest.fixture
def runs(project, monkeypatch) -> Runs:
    _config, _register, work = project
    return Runs(work, work / "config" / "areas" / "buduunkhad.json", monkeypatch)


def _state(folder: Path) -> dict[str, tuple[int, str]]:
    return {
        path.relative_to(folder).as_posix(): (
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _rows(folder: Path) -> list[dict[str, str]]:
    with (folder / "comparison.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_a_rerun_with_the_same_outputs_is_the_same_and_its_runs_are_left_as_they_were(
    runs,
) -> None:
    old = runs.run("survey-r1")
    new = runs.run("survey-r2")
    before = {old: _state(old), new: _state(new)}

    result = runs.compare(str(new), "survey-r1")

    assert result.exit_code == 0, result.output
    facts = json.loads(result.output)
    assert facts["outputs"] == "same within the tolerance"
    assert facts["files"]["in the new run only"] == facts["files"]["in the old run only"] == 0
    report = Path(facts["summary"]).parent
    # The report is filed beside the runs root, in the work root the new run belongs to.
    assert report.parent == new.parent.parent / "comparisons"
    assert report.name.startswith("survey-r2_vs_survey-r1_")
    assert {old: _state(old), new: _state(new)} == before
    summary = (report / "comparison.md").read_text(encoding="utf-8")
    assert "**The outputs are the same within the tolerance.**" in summary
    assert "Exit status 0." in summary
    with (report / "comparison.csv").open(encoding="utf-8", newline="") as handle:
        assert tuple(next(csv.reader(handle))) == COLUMNS
    # A second comparison never writes over a report: the folder named must be new or empty.
    again = runs.compare(str(new), str(old), "--output", str(report))
    assert again.exit_code == 2
    assert "not an empty folder" in again.output


def test_values_changed_beyond_the_tolerance_and_files_in_one_run_make_the_runs_differ(
    runs, tmp_path
) -> None:
    old = runs.run("survey-r1", {**BASE, "retired.csv": "a\n1\n"})
    changed = {
        **BASE,
        "survey.csv": "line,station,rho\nL1,0,100.0\nL1,25,250.0\nL2,0,300.0\n",
        "facts.json": json.dumps({"lines": 2, "rms": 1.5}),
        "figure.png": b"\x89PNG picture two",
        "added.csv": "a\n1\n",
    }
    new = runs.run("survey-r2", changed)
    output = tmp_path / "report"

    result = runs.compare(str(new), str(old), "--output", str(output))

    assert result.exit_code == 1, result.output
    rows = _rows(output)
    by_file = {row["item"]: row["status"] for row in rows if row["section"] == "file"}
    assert by_file["phases/02/survey.csv"] == "changed"
    assert by_file["phases/02/facts.json"] == "changed"
    assert by_file["phases/02/figure.png"] == "bytes differ"
    assert by_file["phases/02/added.csv"] == "in the new run only"
    assert by_file["phases/02/retired.csv"] == "in the old run only"
    rho = next(row for row in rows if row["section"] == "value" and row["quantity"] == "rho")
    assert (rho["changed"], rho["compared"], rho["largest_difference"]) == ("1", "3", "50.0")
    summary = (output / "comparison.md").read_text(encoding="utf-8")
    assert "**The outputs differ.**" in summary
    assert "| survey.csv |  | rho | 3 | 33.3 % |" in summary
    assert "| facts.json | rms | 1.25 | 1.5 | 0.1667 |" in summary
    assert "### Files in the new run only" in summary
    assert "| phases/02 | added.csv |" in summary


def test_working_state_is_listed_but_does_not_make_the_runs_differ(runs, tmp_path) -> None:
    # The IP inversions name each checkpoint folder by a hash of what the fit read, so a rerun's
    # checkpoints never share a path with its original's; only the delivered numbers decide.
    old = runs.run("survey-r1", {**BASE, ".ip_cache/L1/aaaa/model.txt": "1.0\n"})
    new = runs.run("survey-r2", {**BASE, ".ip_cache/L1/bbbb/model.txt": "2.0\n"})
    output = tmp_path / "report"

    result = runs.compare(str(new), str(old), "--output", str(output))

    assert result.exit_code == 0, result.output
    by_file = {row["item"]: row["status"] for row in _rows(output) if row["section"] == "file"}
    working = "working state (checkpoints), not compared"
    assert by_file["phases/02/.ip_cache/L1/aaaa/model.txt"] == working
    assert by_file["phases/02/.ip_cache/L1/bbbb/model.txt"] == working
    summary = (output / "comparison.md").read_text(encoding="utf-8")
    assert "2 of working state (checkpoints) are listed, not compared" in summary
    assert "### Working state (checkpoints), listed and not compared" in summary


def test_the_tolerance_options_decide_whether_a_small_change_counts(runs, tmp_path) -> None:
    old = runs.run("survey-r1")
    nudged = {**BASE, "survey.csv": SURVEY.replace("200.0", "200.0002")}
    new = runs.run("survey-r2", nudged)

    strict = runs.compare(str(new), str(old), "--output", str(tmp_path / "strict"))
    loose = runs.compare(
        str(new), str(old), "--output", str(tmp_path / "loose"), "--relative-tolerance", "1e-5"
    )

    assert strict.exit_code == 1, strict.output
    assert loose.exit_code == 0, loose.output
    assert "1e-05 of the larger" in (tmp_path / "loose" / "comparison.md").read_text("utf-8")


def test_settings_are_compared_field_by_field_and_are_not_outputs(runs, tmp_path) -> None:
    old = runs.run("survey-r1")
    asked = {
        **BASE,
        "scientific/Operation_Invocation.json": json.dumps({"settings": {"beta": 2.0}}),
    }
    new = runs.run("survey-r2", asked)

    result = runs.compare(str(new), str(old), "--output", str(tmp_path / "report"))

    assert result.exit_code == 0, result.output
    setting = next(row for row in _rows(tmp_path / "report") if row["section"] == "setting")
    assert (setting["item"], setting["quantity"]) == ("invocation", "settings.beta")
    assert (setting["old"], setting["new"]) == ("1.0", "2.0")
    summary = (tmp_path / "report" / "comparison.md").read_text(encoding="utf-8")
    assert "| invocation | settings.beta | 1.0 | 2.0 |" in summary
    assert "methodology contract differs" not in summary

    # A literal operation reads no processing standard, so a methodology contract that changed
    # between the runs cannot be traced to this operation's settings, and the report says so.
    earlier, later = (run_comparison.read_sealed_run(path) for path in (old, new))
    identity = {**earlier.manifest.execution_identity, "methodology_contract_sha256": "0" * 64}
    earlier = replace(earlier, manifest=replace(earlier.manifest, execution_identity=identity))
    _settings, notes = run_comparison.compare_settings(earlier, later, Rules())
    assert any(note.startswith("the methodology contract differs") for note in notes)


def test_no_comparison_is_made_of_what_cannot_be_compared(runs, tmp_path) -> None:
    old = runs.run("survey-r1")
    new = runs.run("survey-r2")
    not_a_run = tmp_path / "plain"
    not_a_run.mkdir()

    for arguments, reason in (
        ((str(new), str(new)), "compared with itself"),
        ((str(new), str(not_a_run)), "is not a run folder"),
        ((str(new), str(old), "--output", str(new / "report")), "a run is never written to"),
        ((str(new), "survey-r9"), "is not a run folder"),
    ):
        result = runs.compare(*arguments)
        assert result.exit_code == 2, (arguments, result.output)
        assert reason in result.output
    assert not (new / "report").exists()


def test_a_run_that_did_not_finish_is_not_compared(runs) -> None:
    old = runs.run("survey-r1")
    spec = literal_operation(
        runs.monkeypatch,
        runs.work,
        _writing(BASE),
        qaqc=lambda operation, _ctx: _failing_report(operation),
        name="spec-failed",
    )
    manifest, runs_root = run_under(runs.monkeypatch, runs.config, runs.work / "root", spec, "f-r1")
    assert manifest.error

    result = runs.compare(str(runs_root / "f-r1"), str(old))

    assert result.exit_code == 2
    assert "did not finish with every phase sealed" in result.output


def _failing_report(operation):
    from mining_pipeline.core.qaqc import Decision

    report = passing_report(operation)
    report.add("Known failure", "A blocking item.", decision=Decision.FAIL)
    return report


def test_runs_of_different_operations_are_compared_only_when_asked(runs, tmp_path) -> None:
    old = runs.run("survey-r1")
    other = replace(LITERAL_OPERATION, id="test.other")
    registered = operations.operation_spec
    runs.monkeypatch.setattr(
        operations,
        "operation_spec",
        lambda workflow: other if workflow == "test.other" else registered(workflow),
    )
    spec = runs.work / "spec-other.json"
    spec.write_text(json.dumps({"inputs": {}}), encoding="utf-8")
    from mining_pipeline.pipeline import load_project, run_pipeline

    with runs.monkeypatch.context() as patch:
        patch.setenv("MINING_PIPELINE_WORK_ROOT", str(runs.work / "root"))
        config, register = load_project(runs.config)
        manifest = run_pipeline(
            config, register, workflow="test.other", spec=spec, run_id="other-r1"
        )
        new = config.runs_root / "other-r1"
    assert not manifest.error, manifest.error

    refused = runs.compare(str(new), str(old))
    asked = runs.compare(str(new), str(old), "--output", str(tmp_path / "r"), "--other-workflow")

    assert refused.exit_code == 2
    assert "--other-workflow" in refused.output
    assert asked.exit_code == 0, asked.output
    summary = (tmp_path / "r" / "comparison.md").read_text(encoding="utf-8")
    assert f"different operations: {LITERAL_WORKFLOW} (old) and test.other (new)" in summary


def _entry(path: str, sha: str) -> InputSnapshotEntry:
    return InputSnapshotEntry(
        source_keys=("key",),
        configured_path=path,
        resolved_path=path,
        status=InputStatus.CONSUMED,
        sha256=sha * 64,
        size_bytes=1,
    )


def test_inputs_are_matched_by_path_then_by_bytes_then_by_file_name() -> None:
    old = [
        _entry("C:/data/a.csv", "a"),
        _entry("C:/data/b.csv", "b"),
        _entry("C:/data/c.json", "c"),
        _entry("C:/data/gone.csv", "d"),
        _entry("C:/data/same.csv", "e"),
    ]
    new = [
        _entry("C:/data/a.csv", "f"),
        _entry("D:/moved/b.csv", "b"),
        _entry("D:/moved/c.json", "1"),
        _entry("D:/moved/new.csv", "2"),
        _entry("c:\\data\\same.csv", "e"),
    ]

    matches = {match.path: match.how for match in match_inputs(old, new)}

    assert matches == {
        "C:/data/a.csv": "changed",
        "D:/moved/b.csv": INPUT_MOVED,
        "D:/moved/c.json": INPUT_MOVED_CHANGED,
        "C:/data/gone.csv": INPUT_OLD_ONLY,
        "D:/moved/new.csv": INPUT_NEW_ONLY,
        "c:\\data\\same.csv": INPUT_SAME,
    }


def test_files_in_many_hashed_folders_are_grouped_under_their_parents() -> None:
    paths = [
        f"phases/11/.cache/L{line}/{index:02x}/model.npz" for line in (1, 2) for index in range(9)
    ]
    paths.append("phases/11/summary.csv")

    groups = folder_groups(paths, limit=4)

    assert {folder: len(members) for folder, members in groups.items()} == {
        "phases/11/.cache/L1": 9,
        "phases/11/.cache/L2": 9,
        "phases/11": 1,
    }


def test_a_bare_run_id_names_a_run_beside_the_new_run(tmp_path) -> None:
    new = tmp_path / "runs" / "survey-r2"
    assert run_comparison.run_path("survey-r1", new) == tmp_path / "runs" / "survey-r1"
    assert run_comparison.run_path(str(tmp_path / "x" / "r1"), new) == tmp_path / "x" / "r1"
