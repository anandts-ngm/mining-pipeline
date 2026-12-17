"""A licence's run graph is captured from a chain that ran, and an update reruns what a change
reaches: the affected steps, their binding to sealed runs, the refusals, a raw input's readers,
the rebinding of runs an invocation names, a native specification read as the kept step sharing
it read it, and the deliverables' repointing after the run.

Each run is a real run of the literal operation (``tests/helpers/runs``), run in this process by
the chain runner, so every manifest and input snapshot the update reads is a real one.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.paths import comparison_key
from mining_pipeline.engine import phase_registry
from mining_pipeline.engine.chain import release_set
from mining_pipeline.engine.chain.chain_file import ChainFile, StepRun, load_chain
from mining_pipeline.engine.chain.run_graph import (
    RunGraph,
    SealedRun,
    capture,
    chain_tag,
    load_graph,
    write_graph,
)
from mining_pipeline.engine.chain.runner import materialise, run_chain
from mining_pipeline.engine.chain.update import plan_update, write_update
from mining_pipeline.engine.chain.update_record import record_update, repoint
from mining_pipeline.engine.storage.run_inventory import RunFolder
from mining_pipeline.engine.storage.run_pruning import plan_prune
from tests.helpers.runs import (
    LITERAL_OPERATION,
    LITERAL_WORKFLOW,
    literal_operation,
    run_under,
    write_literal_output_with_bindings,
)
from tests.test_chain import REPO_ROOT, InProcess

TAG = "base-20261119"


class Licence:
    """A licence with one sealed chain: survey reads a raw file, model reads survey, package
    reads model and an external run its invocation names, view reads package; side reads
    nothing."""

    def __init__(self, project, monkeypatch) -> None:
        config, _register, work = project
        self.work, self.monkeypatch = work, monkeypatch
        self.config = work / "config" / "areas" / "buduunkhad.json"
        assert config.base_dir == work
        self.literal = literal_operation(monkeypatch, work, write_literal_output_with_bindings)
        self.raw = work / "inputs" / "drilling" / "holes.csv"
        self.raw.parent.mkdir(parents=True)
        self.raw.write_text("hole,depth\nDH1,40\n", encoding="utf-8")
        _manifest, self.external_root = run_under(
            monkeypatch, self.config, work / "roots" / "external", self.literal, "ext-r1"
        )
        self.external = self.external_root / "ext-r1"
        self.specs = work / "specs"
        self.specs.mkdir()
        self.invocation("package", {"satellite_run": (self.external / "phases/02").as_posix()})
        steps = [
            self.step("survey", inputs={"boundary": str(self.raw)}),
            self.step("model", inputs={"terrain_run": {"step": "survey"}}),
            self.step("package", inputs={"terrain_run": {"step": "model"}}),
            self.step("view", inputs={"geology_run": {"step": "package", "path": "phases/02"}}),
            self.step("side"),
        ]
        self.chain_path = self.specs / "t_base_20261119_chain.json"
        document = {"name": f"t-{TAG}", "code": {"repository": str(REPO_ROOT)}, "steps": steps}
        self.chain_path.write_text(json.dumps(document), encoding="utf-8")
        summary = run_chain(load_chain(self.chain_path), launcher=InProcess(monkeypatch))
        assert summary["succeeded"] == 5, summary

    def invocation(self, name: str, inputs: dict) -> Path:
        path = self.work / "specs" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"inputs": inputs}), encoding="utf-8")
        return path

    def step(self, name: str, **extra) -> dict:
        spec = self.specs / f"{name}.json"
        return {
            "name": name,
            "config": str(self.config),
            "workflow": LITERAL_WORKFLOW,
            "spec": str(spec if spec.is_file() else self.literal),
            "work_root": str(self.work / "roots" / name),
            "run_id_stem": f"t-{name}-{TAG}",
            **extra,
        }

    def graph(self) -> RunGraph:
        return capture([self.chain_path], licence="test_licence")

    def run(self, graph: RunGraph, name: str) -> RunFolder:
        return graph.step(name).run.folder

    def plan(self, changed, **options):
        options.setdefault("tag", "next-20261120")
        options.setdefault("commit", None)
        return plan_update(options.pop("graph", None) or self.graph(), changed, **options)


@pytest.fixture
def licence(project, monkeypatch) -> Licence:
    return Licence(project, monkeypatch)


def _step(name: str, stem: str) -> dict:
    return {
        "name": name,
        "config": "config.json",
        "workflow": LITERAL_WORKFLOW,
        "spec": "spec.json",
        "work_root": "roots",
        "run_id_stem": stem,
    }


def test_capture_names_each_step_once_with_its_sealed_run_and_a_stem_without_the_tag(licence):
    graph = licence.graph()

    assert [step.name for step in graph.steps] == ["survey", "model", "package", "view", "side"]
    assert graph.prefix == "t"
    assert graph.chains[0].tag == TAG
    survey = graph.step("survey")
    assert survey.run_id_stem == "t-survey"
    assert survey.run.run_id == f"t-survey-{TAG}-r1"
    assert graph.step("model").inputs == {"terrain_run": StepRun(step="survey")}
    assert graph.logs == licence.specs / "logs"
    path = licence.work / "graph.json"
    write_graph(path, graph)
    assert load_graph(path) == graph
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["steps"][0]["work_root"] == (licence.work / "roots" / "survey").as_posix()

    without = capture([licence.chain_path], licence="test_licence", leave_out=["si*"])
    assert [step.name for step in without.steps] == ["survey", "model", "package", "view"]
    with pytest.raises(ValueError, match="step model reads step survey, which the graph lacks"):
        capture([licence.chain_path], licence="test_licence", leave_out=["s*"])
    later = licence.specs / "t_later_chain.json"
    other = {**licence.step("side"), "workflow": "remote-sensing.package"}
    later.write_text(json.dumps({"name": "t-later", "steps": [other]}), encoding="utf-8")
    state = json.loads(load_chain(licence.chain_path).state_path.read_text(encoding="utf-8"))
    (licence.specs / "logs" / "t-later.state.json").write_text(
        json.dumps({"steps": {"side": state["steps"]["side"]}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="step side of chain t-later runs another operation"):
        capture([later], licence="test_licence", base=graph)
    merged = capture([licence.chain_path], licence="test_licence", base=graph)
    assert [item.name for item in merged.chains] == [f"t-{TAG}", f"t-{TAG}"]
    assert merged.steps == graph.steps


def test_capture_takes_a_step_a_chain_names_without_running_it_at_its_latest_run(licence):
    later = licence.specs / "t_later_chain.json"
    steps = [
        licence.step("survey", inputs={"boundary": str(licence.raw)}),
        {
            **licence.step("model", inputs={"terrain_run": {"step": "survey"}}),
            "run_id_stem": "t-model-later",
        },
    ]
    document = {"name": "t-later", "code": {"repository": str(REPO_ROOT)}, "steps": steps}
    later.write_text(json.dumps(document), encoding="utf-8")
    summary = run_chain(load_chain(later), only=["model"], launcher=InProcess(licence.monkeypatch))
    assert summary["succeeded"] == 1, summary

    graph = capture([licence.chain_path, later], licence="test_licence")
    assert graph.step("survey").run.run_id == f"t-survey-{TAG}-r1"
    assert graph.step("survey").chain == f"t-{TAG}"
    assert graph.step("model").run.run_id == "t-model-later-r1"
    # No chain given ran survey: it stands for its latest successful run, as the runner read it.
    alone = capture([later], licence="test_licence")
    assert alone.step("survey").run == graph.step("survey").run


def test_the_tag_is_the_ending_most_of_a_chains_name_and_stems_share(tmp_path):
    def tag(name: str, *stems: str) -> str:
        path = tmp_path / f"{name}.json"
        steps = [_step(f"s{index}", stem) for index, stem in enumerate(stems)]
        path.write_text(json.dumps({"name": name, "steps": steps}), encoding="utf-8")
        return chain_tag(load_chain(path))

    assert tag("nkh-ms-fix-20261116", "nkh-mineral-systems-fix-20261116") == "fix-20261116"
    stems = ("nkh-a-colour5-20261119", "nkh-b-c-colour5-20261119", "nkh-d-colour5-20261119")
    assert tag("nkh-colour5b-20261119", *stems) == "colour5-20261119"
    assert tag("x-20261118", "nkh-a-20261118", "nkh-b-20261118", "nkh-c") == "20261118"
    assert tag("x", "nkh-a-20261118", "nkh-b-20261118", "nkh-c") == ""


def test_a_changed_step_reruns_with_every_step_downstream_and_the_rest_bound_sealed(licence):
    graph = licence.graph()

    plan = licence.plan(["model"], graph=graph)

    assert plan.affected == {
        "model": "named as changed",
        "package": "reads step model",
        "view": "reads step package",
    }
    steps = {step.name: step for step in plan.chain.steps}
    assert steps["model"].run_id_stem == "t-model-next-20261120"
    survey = licence.run(graph, "survey").path.as_posix()
    assert steps["model"].inputs == {"terrain_run": survey}
    assert steps["package"].inputs == {"terrain_run": StepRun(step="model")}
    assert steps["view"].inputs == {"geology_run": StepRun(step="package", path="phases/02")}
    assert plan.chain_path == licence.specs / "t_next_20261120_chain.json"
    replaced = {item["by"]["step"]: item["run"] for item in plan.record["replaced"]}
    assert replaced["package"] == licence.run(graph, "package").path.as_posix()

    reused = licence.plan(["model"], reuse=["package"], graph=graph)

    assert reused.affected == {"model": "named as changed"}
    assert reused.reused == {"package": "reads step model"}


def test_a_new_run_of_a_series_rebinds_the_steps_that_read_an_earlier_one(licence):
    run_under(
        licence.monkeypatch,
        licence.config,
        licence.work / "roots" / "external",
        licence.literal,
        "ext-r2",
    )
    newer = licence.external_root / "ext-r2"

    plan = licence.plan([str(newer)])

    assert plan.affected == {
        "package": "read ext-r1, which ext-r2 replaces",
        "view": "reads step package",
    }
    package = next(step for step in plan.chain.steps if step.name == "package")
    assert package.rebind == {licence.external.as_posix(): newer.as_posix()}
    write_update(plan)
    launch = InProcess(licence.monkeypatch)
    summary = run_chain(load_chain(plan.chain_path), launcher=launch)
    assert summary["succeeded"] == 2, summary
    written = json.loads(launch.commands[0].spec.read_text(encoding="utf-8"))
    assert written["inputs"]["satellite_run"] == (newer / "phases" / "02").as_posix()


def test_a_run_from_a_copied_invocation_replaces_the_series_it_is_paired_with(licence):
    copy = licence.work / "elsewhere" / "literal_copy.json"
    copy.parent.mkdir()
    shutil.copyfile(licence.literal, copy)
    run_under(
        licence.monkeypatch, licence.config, licence.work / "roots" / "external", copy, "ext-c1"
    )
    newer = licence.external_root / "ext-c1"
    with pytest.raises(ValueError, match="no step of the pipeline read a run of the series"):
        licence.plan([str(newer)])
    with pytest.raises(ValueError, match="names two run folders"):
        licence.plan([f"{newer}={licence.work}"])

    plan = licence.plan([f"{newer}={licence.external}"])

    assert plan.affected == {
        "package": "read ext-r1, which ext-c1 replaces",
        "view": "reads step package",
    }
    package = next(step for step in plan.chain.steps if step.name == "package")
    assert package.rebind == {licence.external.as_posix(): newer.as_posix()}
    superseded = {item["run"]: item["by"] for item in plan.record["replaced"]}
    assert superseded[licence.external.as_posix()] == {"run": newer.as_posix()}


def _a_reader_of_a_copied_model_run(
    licence: Licence, *, reads_copy: bool = True, through_specification: bool = False
) -> tuple[RunGraph, RunFolder]:
    """The graph with a step ``reader`` that reads, by its folder, a run of model made from a copy
    of model's invocation (as on another machine) that read survey's run, or model's own run where
    ``reads_copy`` is false; and the copied run. With ``through_specification`` the folder is
    named in reader's native specification, ``reader_targeting.json``, and reader's input reads
    model's run, so that a change reaching model reruns reader."""

    graph = licence.graph()
    model = licence.run(graph, "model")
    copy = licence.work / "elsewhere" / "model_copy.json"
    copy.parent.mkdir()
    shutil.copyfile(licence.literal, copy)
    copied = RunFolder(model.runs_root, "t-model-copy-r1")
    read = (copied if reads_copy else model).path.as_posix()
    if through_specification:
        _name_in_targeting(licence, read)
        invocation = {"source_spec": "reader_targeting.json", "inputs": {}}
        (licence.specs / "reader.json").write_text(json.dumps(invocation), encoding="utf-8")
    steps = [
        licence.step("survey", inputs={"boundary": str(licence.raw)}),
        {
            **licence.step("model", inputs={"terrain_run": {"step": "survey"}}),
            "name": "model-copy",
            "spec": str(copy),
            "run_id_stem": "t-model-copy",
        },
        licence.step(
            "reader",
            inputs={"terrain_run": model.path.as_posix() if through_specification else read},
        ),
    ]
    path = licence.specs / "t_copy_chain.json"
    document = {"name": "t-copy", "code": {"repository": str(REPO_ROOT)}, "steps": steps}
    path.write_text(json.dumps(document), encoding="utf-8")
    for name in ("model-copy", "reader"):
        summary = run_chain(load_chain(path), only=[name], launcher=InProcess(licence.monkeypatch))
        assert summary["succeeded"] == 1, summary
    graph = capture([licence.chain_path, path], licence="test_licence", leave_out=["model-copy"])
    return graph, copied


def test_a_run_no_step_makes_that_read_a_replaced_run_refuses_the_update(licence):
    graph, copied = _a_reader_of_a_copied_model_run(licence)

    # Rerunning survey would leave reader on a run of model made from survey's earlier run, and
    # no step of the graph makes that run, so nothing would bring it up to date.
    with pytest.raises(ValueError, match="step reader read t-model-copy-r1 .*, which read "
                       "t-survey-base-20261119-r1 that this update replaces, and no step of the "
                       "pipeline makes t-model-copy-r1's series"):  # fmt: skip
        licence.plan(["survey"], graph=graph)
    assert licence.plan(["side"], graph=graph).affected == {"side": "named as changed"}


def _name_in_targeting(licence: Licence, folder: str) -> None:
    targeting = {"sources": {"path": f"{folder}/phases/02"}}
    (licence.specs / "reader_targeting.json").write_text(json.dumps(targeting), encoding="utf-8")


def _with_reader_inputs(graph: RunGraph, inputs: dict) -> RunGraph:
    steps = tuple(
        step.model_copy(update={"inputs": inputs}) if step.name == "reader" else step
        for step in graph.steps
    )
    return graph.model_copy(update={"steps": steps})


def test_a_rerun_given_an_input_that_no_longer_names_a_stale_run_is_not_held_by_it(licence):
    graph, copied = _a_reader_of_a_copied_model_run(licence)
    # reader's run read the copied model run through terrain_run. Its rerun is given terrain_run
    # by name, now model's rerun, so it cannot read the copy (as a view whose graph gives
    # hole_value_runs: [] once the valuations that read the old hypotheses are switched off).
    given = _with_reader_inputs(graph, {"terrain_run": StepRun(step="model")})

    plan = licence.plan(["survey"], graph=given)

    assert "reader" in plan.affected
    assert _chain_step(plan, "reader").inputs == {"terrain_run": StepRun(step="model")}
    # Left out, the input may be found another way; still naming the copy, it would be read.
    for inputs in (
        {"geology_run": StepRun(step="model")},
        {"terrain_run": copied.path.as_posix(), "geology_run": StepRun(step="model")},
    ):
        with pytest.raises(ValueError, match="step reader read t-model-copy-r1 .*, which read"):
            licence.plan(["survey"], graph=_with_reader_inputs(graph, inputs))


def test_a_rerun_whose_specification_no_longer_names_a_stale_run_is_not_held_by_it(licence):
    graph, copied = _a_reader_of_a_copied_model_run(licence, through_specification=True)
    stale = "step reader read t-model-copy-r1 .*, which read"
    # Its rerun is handed the native specification whole: still naming the copy, it reads it.
    with pytest.raises(ValueError, match=stale):
        licence.plan(["survey"], graph=graph)

    # No longer naming it (as a drill calculation's value run once economics is off), it cannot.
    _name_in_targeting(licence, licence.run(graph, "model").path.as_posix())
    assert "reader" in licence.plan(["survey"], graph=graph).affected

    # A run it names that read the copy may lead the operation back to it.
    leading = licence.invocation("leading", {"terrain_run": f"{copied.path.as_posix()}/phases/02"})
    roots = licence.work / "roots" / "leading"
    _manifest, root = run_under(licence.monkeypatch, licence.config, roots, leading, "lead-r1")
    _name_in_targeting(licence, (root / "lead-r1").as_posix())
    with pytest.raises(ValueError, match=stale):
        licence.plan(["survey"], graph=graph)


def test_a_step_whose_run_came_from_a_copied_invocation_owns_that_copys_series(licence):
    graph, copied = _a_reader_of_a_copied_model_run(licence)
    # Recording an update that paired the copied run with model's earlier run makes it model's.
    held = SealedRun(run_id=copied.run_id, runs_root=copied.runs_root)
    graph = graph.model_copy(
        update={
            "steps": tuple(
                step.model_copy(update={"run": held}) if step.name == "model" else step
                for step in graph.steps
            )
        }
    )

    plan = licence.plan(["model"], graph=graph)

    assert plan.affected["reader"] == "reads step model"
    reader = next(step for step in plan.chain.steps if step.name == "reader")
    assert reader.rebind == {copied.path.as_posix(): StepRun(step="model")}
    assert "reader" in licence.plan(["survey"], graph=graph).affected


def test_a_copied_run_paired_with_a_steps_run_is_read_by_the_steps_naming_that_run(licence):
    # A step's run remade on another machine from a copy of its invocation: every step that names
    # the step's run by its folder reads the copy instead, as the steps reading the step do.
    graph, copied = _a_reader_of_a_copied_model_run(licence, reads_copy=False)
    model = licence.run(graph, "model")

    plan = licence.plan([f"{copied.path}={model.path}"], graph=graph)

    assert {"reader", "package", "view"} <= set(plan.affected)
    reader = next(step for step in plan.chain.steps if step.name == "reader")
    assert reader.rebind == {model.path.as_posix(): copied.path.as_posix()}


def _copied_run(licence: Licence, root: str, name: str, run_id: str) -> Path:
    """A run made from a copy of the literal invocation named ``name``, a series of its own."""

    copy = licence.work / "elsewhere" / f"{name}.json"
    copy.parent.mkdir(exist_ok=True)
    shutil.copyfile(licence.literal, copy)
    _manifest, runs_root = run_under(
        licence.monkeypatch, licence.config, licence.work / "roots" / root, copy, run_id
    )
    return runs_root / run_id


def test_one_run_paired_with_two_earlier_runs_takes_the_place_of_both(licence):
    # A fit made with its ensembles replaces both the fit and the ensembles made from it.
    other = _copied_run(licence, "other", "other_copy", "oth-r1")
    inputs = {"terrain_run": other.as_posix(), "satellite_run": licence.external.as_posix()}
    path = licence.specs / "t_both_chain.json"
    document = {
        "name": "t-both",
        "code": {"repository": str(REPO_ROOT)},
        "steps": [licence.step("reader", inputs=inputs)],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    summary = run_chain(load_chain(path), launcher=InProcess(licence.monkeypatch))
    assert summary["succeeded"] == 1, summary
    graph = capture([licence.chain_path, path], licence="test_licence")
    both = _copied_run(licence, "both", "both_copy", "both-r1")

    plan = licence.plan([f"{both}={licence.external}", f"{both}={other}"], graph=graph)

    reader = next(step for step in plan.chain.steps if step.name == "reader")
    assert reader.rebind == {
        licence.external.as_posix(): both.as_posix(),
        other.as_posix(): both.as_posix(),
    }


def test_a_run_read_through_an_input_the_operation_no_longer_takes_holds_no_update(licence):
    # The package's run read ext-r1 through satellite_run, an input its operation has since
    # dropped (as the 3-D view dropped the ground images' runs), so no rerun can read the run that
    # way. An input still declared but left out is refused instead (the refusals' test), since
    # the operation may then find the run another way.
    _manifest, runs_root = run_under(
        licence.monkeypatch,
        licence.config,
        licence.work / "roots" / "external",
        licence.literal,
        "ext-r2",
    )
    licence.invocation("package", {})
    narrower = replace(LITERAL_OPERATION, input_keys=("terrain_run", "geology_run", "boundary"))
    licence.monkeypatch.setattr(phase_registry, "operation_spec", lambda _workflow: narrower)

    plan = licence.plan([str(runs_root / "ext-r2")])

    assert plan.affected["package"] == "read ext-r1, which ext-r2 replaces"
    package = next(step for step in plan.chain.steps if step.name == "package")
    assert package.rebind == {}


def _a_package_sharing_its_drill_calculations_specification(
    licence: Licence,
) -> tuple[RunGraph, RunFolder, RunFolder]:
    """The graph with steps ms, drill and drill-package, as a drill calculation and its package:
    drill and drill-package name one native specification, which names an earlier run of ms,
    and both read it rebound to ms's run; with that earlier run and ms's run."""

    _manifest, root = run_under(
        licence.monkeypatch, licence.config, licence.work / "roots" / "ms", licence.literal, "ms-r1"
    )
    earlier = RunFolder(root, "ms-r1")
    targeting = {"sources": {"path": (earlier.path / "phases" / "02").as_posix()}}
    (licence.specs / "targeting.json").write_text(json.dumps(targeting), encoding="utf-8")
    for name in ("drill", "drill-package"):
        document = {"source_spec": "targeting.json", "inputs": {}}
        (licence.specs / f"{name}.json").write_text(json.dumps(document), encoding="utf-8")
    shared = {earlier.path.as_posix(): {"step": "ms"}}
    steps = [
        licence.step("ms"),
        licence.step("drill", rebind=shared),
        licence.step("drill-package", inputs={"terrain_run": {"step": "drill"}}, rebind=shared),
    ]
    path = licence.specs / "t_drill_chain.json"
    document = {"name": "t-drill", "code": {"repository": str(REPO_ROOT)}, "steps": steps}
    path.write_text(json.dumps(document), encoding="utf-8")
    summary = run_chain(load_chain(path), launcher=InProcess(licence.monkeypatch))
    assert summary["succeeded"] == 3, summary
    graph = capture([licence.chain_path, path], licence="test_licence")
    return graph, earlier, licence.run(graph, "ms")


def _chain_step(plan, name: str):
    return next(step for step in plan.chain.steps if step.name == name)


def test_a_rerun_reads_the_specification_it_shares_with_a_reused_step_as_that_steps_run(licence):
    graph, earlier, read = _a_package_sharing_its_drill_calculations_specification(licence)

    plan = licence.plan(["ms", "drill-package"], reuse=["drill"], graph=graph)

    assert plan.affected == {"ms": "named as changed", "drill-package": "named as changed"}
    package = _chain_step(plan, "drill-package")
    # The drill run was made with the specification naming ms's run, so the package's copy of it
    # must name that run too, not the rerun of ms.
    assert package.rebind == {earlier.path.as_posix(): read.path.as_posix()}
    assert package.inputs == {"terrain_run": licence.run(graph, "drill").path.as_posix()}
    kept = {earlier.path.as_posix(): {"step": "ms", "path": None}}
    assert plan.record["rebind"]["drill-package"] == kept


def test_a_rerun_reads_the_rerun_of_a_series_when_the_step_sharing_its_specification_reruns(
    licence,
):
    graph, earlier, _read = _a_package_sharing_its_drill_calculations_specification(licence)

    plan = licence.plan(["ms", "drill-package"], graph=graph)

    assert list(plan.affected) == ["ms", "drill", "drill-package"]
    for name in ("drill", "drill-package"):
        assert _chain_step(plan, name).rebind == {earlier.path.as_posix(): StepRun(step="ms")}


def test_a_run_the_invocation_names_is_read_in_the_rerun_beside_a_shared_specification(licence):
    graph, earlier, read = _a_package_sharing_its_drill_calculations_specification(licence)
    package_invocation = {
        "source_spec": "targeting.json",
        "inputs": {"geology_run": (read.path / "phases" / "02").as_posix()},
    }
    (licence.specs / "drill-package.json").write_text(
        json.dumps(package_invocation), encoding="utf-8"
    )

    plan = licence.plan(["ms", "drill-package"], reuse=["drill"], graph=graph)

    assert _chain_step(plan, "drill-package").rebind == {
        earlier.path.as_posix(): read.path.as_posix(),
        read.path.as_posix(): StepRun(step="ms"),
    }
    # One rebind serves the invocation and the specification, so a run both name cannot be read
    # in the rerun of ms by the one and in the drill run's run of ms by the other.
    package_invocation["inputs"] = {"geology_run": (earlier.path / "phases" / "02").as_posix()}
    (licence.specs / "drill-package.json").write_text(
        json.dumps(package_invocation), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="step drill-package names ms-r1 in its invocation and "
                       "in the native specification it shares with step drill, whose run read "
                       f"{read.run_id} in its place; one rebind serves both files"):  # fmt: skip
        licence.plan(["ms", "drill-package"], reuse=["drill"], graph=graph)


def test_a_rerun_reads_the_specification_it_shares_with_a_replaced_step_as_the_new_run(licence):
    graph, earlier, _read = _a_package_sharing_its_drill_calculations_specification(licence)
    drill = licence.run(graph, "drill")
    # Made from the specification as it stands, this run of drill read ms's earlier run.
    run_under(
        licence.monkeypatch,
        licence.config,
        licence.work / "roots" / "drill",
        licence.specs / "drill.json",
        "drill-ws-r1",
    )
    newer = RunFolder(drill.runs_root, "drill-ws-r1")

    plan = licence.plan([str(newer.path), "ms"], reuse=["drill"], graph=graph)

    assert plan.affected == {
        "drill-package": f"read {drill.run_id}, which drill-ws-r1 replaces",
        "ms": "named as changed",
    }
    package = _chain_step(plan, "drill-package")
    assert package.inputs == {"terrain_run": newer.path.as_posix()}
    assert package.rebind == {earlier.path.as_posix(): earlier.path.as_posix()}


def test_a_raw_input_reaches_the_steps_whose_runs_read_a_file_under_it(licence):
    plan = licence.plan([str(licence.raw.parent)])

    assert list(plan.affected) == ["survey", "model", "package", "view"]
    assert plan.affected["survey"] == f"read files under {licence.raw.parent}"
    empty = licence.work / "inputs" / "trenches"
    empty.mkdir()
    with pytest.raises(ValueError, match="no step's last run read a file under") as refused:
        licence.plan([str(empty)])
    assert f"steps read files under {licence.work / 'inputs'}" in str(refused.value)


def test_a_changed_json_file_that_is_no_chain_reaches_its_readers_as_an_input(licence):
    """A settings file or catalogue is JSON too: it was read as a chain and refused (REP-12)."""

    # The invocation the side step ran from as it is; the others ran from copies binding their
    # chain inputs.
    invocation = licence.literal

    plan = licence.plan([str(invocation)])

    assert plan.affected["side"] == f"read files under {invocation}"
    meant = licence.work / "broken_chain.json"
    meant.write_text(json.dumps({"steps": "none"}), encoding="utf-8")
    with pytest.raises(ValueError, match="steps"):
        licence.plan([str(meant)])


def test_updates_are_refused_with_their_reasons(licence):
    graph = licence.graph()

    def refused(changed: list[str], message: str, **options) -> None:
        with pytest.raises(ValueError, match=message):
            licence.plan(changed, graph=graph, **options)

    def external(root: str, run_id: str) -> Path:
        _manifest, runs_root = run_under(
            licence.monkeypatch,
            licence.config,
            licence.work / "roots" / root,
            licence.literal,
            run_id,
        )
        return runs_root / run_id

    refused(["nothing-here"], "names no step of the pipeline")
    refused(["model"], "cannot be both changed and reused", reuse=["model"])
    refused(["model"], "--reuse names other", reuse=["other"])
    refused([str(external("unread", "u-r1"))], "no step of the pipeline read a run of the series")
    broken = licence.external_root / "ext-r9"
    shutil.copytree(licence.external, broken)
    (broken / "run_manifest.json").write_text("{}", encoding="utf-8")
    refused([str(broken)], "the changed run ext-r9 .* is not sealed")
    newer = external("external", "ext-r2")
    licence.invocation("package", {})
    refused([str(newer)], "neither its invocation nor its native specification")
    licence.raw.unlink()
    refused(["survey"], "step survey: its input .*holes.csv is missing")
    (licence.run(graph, "side").path / "run_manifest.json").write_text("{}", encoding="utf-8")
    refused(["model"], "step side's last run .* is not sealed")


def test_materialise_rebinds_runs_in_the_invocation_and_its_native_specification(tmp_path):
    old = tmp_path / "runs" / "model-r1"
    new = tmp_path / "runs" / "model-r2"
    native = tmp_path / "config" / "targeting.json"
    native.parent.mkdir()
    native.write_text(
        json.dumps(
            {
                "models": [str(old / "phases" / "11" / "model.vtu")],
                "pattern": (old / "phases/11/inversion/*/*_Model.vtu").as_posix(),
                "kept": str(tmp_path / "runs" / "model-r10" / "phases" / "11"),
                "basis": "read from model-r1",
            }
        )
    )
    spec = tmp_path / "invocation.json"
    spec.write_text(json.dumps({"source_spec": "config/targeting.json", "inputs": {}}))
    folder = str(old).upper() if str(old)[1] == ":" else str(old)

    written = materialise(spec, {"terrain_run": str(old)}, "next-r1", {folder: new})

    invocation = json.loads(written.read_text(encoding="utf-8"))
    assert invocation["inputs"]["terrain_run"] == new.as_posix()
    record = Path(invocation["source_spec"])
    assert record == native.with_name("targeting.next-r1.chain.json")
    rebound = json.loads(record.read_text(encoding="utf-8"))
    assert rebound["models"] == [(new / "phases/11/model.vtu").as_posix()]
    assert rebound["pattern"] == (new / "phases/11/inversion/*/*_Model.vtu").as_posix()
    assert rebound["kept"] == str(tmp_path / "runs" / "model-r10" / "phases" / "11")
    assert rebound["basis"] == "read from model-r1"
    unchanged = materialise(spec, {}, "other-r1", {str(tmp_path / "elsewhere"): new})
    assert json.loads(unchanged.read_text())["source_spec"] == "config/targeting.json"


@pytest.mark.parametrize(
    ("rebind", "message"),
    [
        ({"relative/run-r1": "elsewhere"}, "must be an absolute path"),
        ({"/runs/x-r1": {"step": "first", "path": "phases"}}, "whole run of first"),
    ],
)
def test_chain_rebinds_name_whole_runs_by_absolute_folders(rebind, message):
    folders = {
        str(Path(key).absolute()) if key.startswith("/") else key: value
        for key, value in rebind.items()
    }
    steps = [_step("first", "a"), {**_step("second", "b"), "rebind": folders}]
    with pytest.raises(ValueError, match=message):
        ChainFile.model_validate({"steps": steps})


def _deliverables(licence: Licence, graph: RunGraph, extra: list[dict]) -> Path:
    path = licence.work / "config" / "deliverables" / "test_licence.json"
    path.parent.mkdir(parents=True)
    entries = [
        {"run_id": run.run_id, "what": what, "run": run.path.as_posix(), **flags}
        for run, what, flags in (
            (licence.run(graph, "view"), "The view", {}),
            (licence.run(graph, "side"), "Untouched", {}),
            (RunFolder(licence.external_root, "ext-r1"), "External, read by the package", {}),
        )
    ]
    path.write_text(json.dumps({"licence": "Test", "deliverables": entries + extra}, indent=2))
    return path


def test_recording_repoints_only_the_replaced_deliverables_after_a_backup(licence):
    run_under(
        licence.monkeypatch,
        licence.config,
        licence.work / "roots" / "external",
        licence.literal,
        "ext-r2",
    )
    graph = licence.graph()
    graph_path = licence.work / "config" / "pipelines" / "test_licence.json"
    graph_path.parent.mkdir(parents=True)
    write_graph(graph_path, graph)
    deliverables = _deliverables(licence, graph, [])
    before = deliverables.read_bytes()
    plan = licence.plan([str(licence.external_root / "ext-r2")], graph=graph)
    write_update(plan)
    with pytest.raises(ValueError, match="has not sealed every step"):
        record_update(plan.record_path, graph_path, deliverables)
    assert deliverables.read_bytes() == before
    run_chain(load_chain(plan.chain_path), launcher=InProcess(licence.monkeypatch))

    report = record_update(plan.record_path, graph_path, deliverables)

    entries = json.loads(deliverables.read_text(encoding="utf-8"))["deliverables"]
    assert [entry["run_id"] for entry in entries] == [
        "t-view-next-20261120-r1",
        f"t-side-{TAG}-r1",
        "ext-r2",
    ]
    assert {"from": f"t-view-{TAG}-r1", "to": "t-view-next-20261120-r1"} in report["repointed"]
    backup = licence.specs / "logs" / "t-next-20261120.deliverables.before.json"
    assert backup.read_bytes() == before
    advanced = load_graph(graph_path)
    assert advanced.step("package").run.run_id == "t-package-next-20261120-r1"
    assert advanced.step("package").rebind == {
        licence.external.as_posix(): (licence.external_root / "ext-r2").as_posix()
    }
    assert advanced.step("survey").run == graph.step("survey").run
    assert [item.name for item in advanced.chains] == [f"t-{TAG}", "t-next-20261120"]
    assert report["next"][-2:] == [
        "mining-pipeline site documents test-licence",
        "git publish (the code, when the owner asks)",
    ]


def test_recording_refuses_a_deliverable_whose_folder_is_missing(licence):
    graph = licence.graph()
    graph_path = licence.work / "graph.json"
    write_graph(graph_path, graph)
    gone = {"run_id": "gone-r1", "what": "Pruned", "run": (licence.work / "gone-r1").as_posix()}
    deliverables = _deliverables(licence, graph, [gone])
    before = deliverables.read_bytes()
    plan = licence.plan(["view"], graph=graph)
    write_update(plan)
    run_chain(load_chain(plan.chain_path), launcher=InProcess(licence.monkeypatch))

    with pytest.raises(ValueError, match="would name run folders that do not exist"):
        record_update(plan.record_path, graph_path, deliverables)
    assert deliverables.read_bytes() == before
    assert not (licence.specs / "logs" / "t-next-20261120.deliverables.before.json").exists()


def test_recording_leaves_only_a_failed_step_the_owner_names_and_nothing_it_feeds(licence):
    """A step the owner chose to leave out of a round (a ranking across licences, say) keeps
    its earlier run; the others are recorded. A sealed step, a step the chain lacks, or a failed
    step a recorded one reads is refused."""

    run_under(
        licence.monkeypatch,
        licence.config,
        licence.work / "roots" / "external",
        licence.literal,
        "ext-r2",
    )
    graph = licence.graph()
    graph_path = licence.work / "config" / "pipelines" / "test_licence.json"
    graph_path.parent.mkdir(parents=True)
    write_graph(graph_path, graph)
    deliverables = _deliverables(licence, graph, [])
    plan = licence.plan([str(licence.external_root / "ext-r2")], graph=graph)
    write_update(plan)
    chain = load_chain(plan.chain_path)
    run_chain(chain, launcher=InProcess(licence.monkeypatch))
    sealed = chain.state_path.read_text(encoding="utf-8")

    def state(**states: str) -> None:
        document = json.loads(sealed)
        for name, value in states.items():
            document["steps"][name]["state"] = value
        chain.state_path.write_text(json.dumps(document), encoding="utf-8")

    state(view="failed")
    before = deliverables.read_bytes()
    with pytest.raises(ValueError, match="has not sealed every step"):
        record_update(plan.record_path, graph_path, deliverables)
    with pytest.raises(ValueError, match="no step nowhere to leave"):
        record_update(plan.record_path, graph_path, deliverables, left=["nowhere"])
    with pytest.raises(ValueError, match="package sealed its run"):
        record_update(plan.record_path, graph_path, deliverables, left=["view", "package"])
    state(package="failed")
    with pytest.raises(ValueError, match="view needs package"):
        record_update(plan.record_path, graph_path, deliverables, left=["package"])
    assert deliverables.read_bytes() == before

    state(view="failed")
    report = record_update(plan.record_path, graph_path, deliverables, left=["view"])

    assert report["left"] == ["view"]
    assert "view" not in report["runs"]
    entries = json.loads(deliverables.read_text(encoding="utf-8"))["deliverables"]
    assert entries[0]["run_id"] == f"t-view-{TAG}-r1"
    advanced = load_graph(graph_path)
    assert advanced.step("view").run == graph.step("view").run
    assert advanced.step("package").run.run_id == "t-package-next-20261120-r1"


def test_a_rebind_kept_from_an_earlier_update_supersedes_nothing_this_one_records(licence):
    """A step's rebind onto a step this update does not rerun, kept in the graph by the earlier
    update that made that step's run, was recorded then: this update supersedes only the runs of
    the steps it reruns, so it is recorded with those alone."""

    graph = licence.graph()
    survey = licence.run(graph, "survey").path.as_posix()
    steps = tuple(
        step.model_copy(update={"rebind": {survey: StepRun(step="survey")}})
        if step.name == "view"
        else step
        for step in graph.steps
    )
    graph = graph.model_copy(update={"steps": steps})
    graph_path = licence.work / "graph.json"
    write_graph(graph_path, graph)
    deliverables = _deliverables(licence, graph, [])
    plan = licence.plan(["view"], graph=graph)

    assert plan.record["replaced"] == [
        {"run": licence.run(graph, "view").path.as_posix(), "by": {"step": "view"}}
    ]
    write_update(plan)
    run_chain(load_chain(plan.chain_path), launcher=InProcess(licence.monkeypatch))
    report = record_update(plan.record_path, graph_path, deliverables)
    assert report["repointed"] == [{"from": f"t-view-{TAG}-r1", "to": "t-view-next-20261120-r1"}]
    assert load_graph(graph_path).step("view").rebind == {survey: StepRun(step="survey")}


def _recordable(licence: Licence, tag: str = "next-20261120", graph: RunGraph | None = None):
    """A view update that has run, with the graph and deliverables it is to be recorded in."""

    graph = graph or licence.graph()
    graph_path = licence.work / "config" / "pipelines" / "test_licence.json"
    if not graph_path.exists():
        graph_path.parent.mkdir(parents=True, exist_ok=True)
        write_graph(graph_path, graph)
        _deliverables(licence, graph, [])
    deliverables = licence.work / "config" / "deliverables" / "test_licence.json"
    plan = licence.plan(["view"], graph=graph, tag=tag)
    write_update(plan)
    chain = load_chain(plan.chain_path)
    run_chain(chain, launcher=InProcess(licence.monkeypatch))
    return plan, chain, graph_path, deliverables


def _untouched(*files: Path):
    before = {path: path.read_bytes() for path in files}
    return lambda: all(path.read_bytes() == content for path, content in before.items())


def test_recording_refuses_a_run_whose_sealed_files_changed(licence):
    plan, chain, graph_path, deliverables = _recordable(licence)
    state = json.loads(chain.state_path.read_text(encoding="utf-8"))["steps"]["view"]
    sealed = Path(state["runs_root"]) / state["run_id"] / "phases" / "02" / "literal.csv"
    sealed.write_text(sealed.read_text(encoding="utf-8") + "changed\n", encoding="utf-8")
    untouched = _untouched(graph_path, deliverables)

    with pytest.raises(ValueError, match="does not verify against its seal"):
        record_update(plan.record_path, graph_path, deliverables)

    assert untouched()
    assert not (licence.specs / "logs" / "t-next-20261120.deliverables.before.json").exists()


def test_recording_refuses_a_state_or_run_that_is_not_this_chains(licence):
    plan, chain, graph_path, deliverables = _recordable(licence)
    sealed = chain.state_path.read_text(encoding="utf-8")
    untouched = _untouched(graph_path, deliverables)

    def state(**changes) -> None:
        document = json.loads(sealed)
        steps = changes.pop("steps", {})
        for name, values in steps.items():
            document["steps"][name] |= values
        chain.state_path.write_text(json.dumps(document | changes), encoding="utf-8")

    state(chain_file=str(licence.chain_path))
    with pytest.raises(ValueError, match="was written by the chain"):
        record_update(plan.record_path, graph_path, deliverables)
    # A run of another series and work root named as this step's run.
    external = {"run_id": "ext-r1", "runs_root": str(licence.external_root)}
    state(steps={"view": external})
    with pytest.raises(ValueError, match="outside the work root"):
        record_update(plan.record_path, graph_path, deliverables)
    state()
    chain.path.write_text(chain.path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed after"):
        record_update(plan.record_path, graph_path, deliverables)

    assert untouched()


def test_an_interrupted_recording_is_refused_elsewhere_and_finished_by_recording_again(
    licence, monkeypatch
):
    from mining_pipeline.engine.chain import update_record

    plan, chain, graph_path, deliverables = _recordable(licence)
    graph_before = graph_path.read_bytes()
    written = update_record.atomic_bytes

    def fail_on_the_graph(path: Path, content: bytes) -> None:
        if Path(path) == graph_path:
            raise OSError("the disk filled")
        written(path, content)

    monkeypatch.setattr(update_record, "atomic_bytes", fail_on_the_graph)
    with pytest.raises(OSError, match="the disk filled"):
        record_update(plan.record_path, graph_path, deliverables)
    monkeypatch.setattr(update_record, "atomic_bytes", written)

    assert chain.recording_path.is_file()
    assert graph_path.read_bytes() == graph_before
    entries = json.loads(deliverables.read_text(encoding="utf-8"))["deliverables"]
    assert entries[0]["run_id"] == "t-view-next-20261120-r1"
    pruning = plan_prune([licence.work / "roots"], specifications=[licence.work / "config"])
    assert any("was interrupted" in reason for reason in pruning.blockers)
    monkeypatch.chdir(licence.work)
    planned = CliRunner().invoke(
        app,
        ["update", "test-licence", "--tag", "other-20261121", "--changed", "side", "--unfrozen"],
    )
    assert planned.exit_code == 2 and "was interrupted" in planned.output

    report = record_update(plan.record_path, graph_path, deliverables)

    assert not chain.recording_path.exists()
    assert report["repointed"] == [{"from": f"t-view-{TAG}-r1", "to": "t-view-next-20261120-r1"}]
    advanced = load_graph(graph_path)
    assert advanced.step("view").run.run_id == "t-view-next-20261120-r1"
    assert [item.name for item in advanced.chains] == [f"t-{TAG}", "t-next-20261120"]


def test_a_recording_that_finds_its_files_changed_since_it_began_is_refused(licence, monkeypatch):
    from mining_pipeline.engine.chain import update_record

    plan, chain, graph_path, deliverables = _recordable(licence)
    written = update_record.atomic_bytes

    def fail_on_the_graph(path: Path, content: bytes) -> None:
        if Path(path) == graph_path:
            raise OSError("the disk filled")
        written(path, content)

    monkeypatch.setattr(update_record, "atomic_bytes", fail_on_the_graph)
    with pytest.raises(OSError):
        record_update(plan.record_path, graph_path, deliverables)
    monkeypatch.setattr(update_record, "atomic_bytes", written)
    graph_path.write_text(graph_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    untouched = _untouched(graph_path, deliverables)

    with pytest.raises(ValueError, match="changed after the recording"):
        record_update(plan.record_path, graph_path, deliverables)

    assert untouched() and chain.recording_path.is_file()


def test_recording_twice_changes_nothing_and_an_older_update_cannot_undo_a_newer(licence):
    graph = licence.graph()
    older, *_ = _recordable(licence, "next-20261120", graph)
    newer, _chain, graph_path, deliverables = _recordable(licence, "late-20261121", graph)
    record_update(newer.record_path, graph_path, deliverables)
    recorded = _untouched(graph_path, deliverables)

    again = record_update(newer.record_path, graph_path, deliverables)

    assert again["repointed"] == []
    assert recorded()
    assert [item.name for item in load_graph(graph_path).chains] == [f"t-{TAG}", "t-late-20261121"]
    with pytest.raises(ValueError, match="a later update was recorded"):
        record_update(older.record_path, graph_path, deliverables)
    assert recorded()


def test_recording_refuses_a_current_set_on_two_runs_of_one_design_step(licence):
    """REL-07: a deliverable made from the package step's earlier run, beside the view the
    update remakes from the step's new run, would put two designs in one current set, so nothing
    is recorded; marked historical, it stays on its run and the rest is recorded."""

    licence.monkeypatch.setattr(release_set, "RELEASE_OPERATIONS", frozenset({LITERAL_WORKFLOW}))
    graph = licence.graph()
    graph_path = licence.work / "graph.json"
    write_graph(graph_path, graph)
    earlier = licence.run(graph, "package")
    spec = licence.invocation("compare", {"terrain_run": (earlier.path / "phases/02").as_posix()})
    _manifest, root = run_under(
        licence.monkeypatch, licence.config, licence.work / "roots" / "compare", spec, "cmp-r1"
    )
    compare = {"run_id": "cmp-r1", "what": "Compare", "run": (root / "cmp-r1").as_posix()}
    deliverables = _deliverables(licence, graph, [compare])
    before = deliverables.read_bytes()
    plan = licence.plan(["package"], graph=graph)
    write_update(plan)
    run_chain(load_chain(plan.chain_path), launcher=InProcess(licence.monkeypatch))

    with pytest.raises(ValueError, match="different runs of one design step") as refused:
        record_update(plan.record_path, graph_path, deliverables)

    message = str(refused.value)
    assert f"{earlier.run_id} (bound by cmp-r1)" in message
    assert "t-package-next-20261120-r1 (bound by t-view-next-20261120-r1)" in message
    assert deliverables.read_bytes() == before
    assert not (licence.specs / "logs" / "t-next-20261120.deliverables.before.json").exists()

    document = json.loads(before)
    document["deliverables"][-1]["historical"] = "the earlier package's reading, kept to compare"
    deliverables.write_text(json.dumps(document), encoding="utf-8")
    report = record_update(plan.record_path, graph_path, deliverables)

    entries = json.loads(deliverables.read_text(encoding="utf-8"))["deliverables"]
    assert entries[0]["run_id"] == "t-view-next-20261120-r1"
    assert entries[-1] == {
        **compare,
        "historical": "the earlier package's reading, kept to compare",
    }
    assert {"from": f"t-view-{TAG}-r1", "to": "t-view-next-20261120-r1"} in report["repointed"]


def test_an_entry_marked_historical_stays_on_its_run(tmp_path):
    entry = {
        "run_id": "view-old-r1",
        "what": "The view published on 3 December",
        "run": (tmp_path / "view-old-r1").as_posix(),
        "historical": "the view of that round, kept to compare",
    }
    replacement = {str(comparison_key(str(tmp_path / "view-old-r1"))): RunFolder(tmp_path, "v-r2")}

    result = repoint([entry], replacement)

    assert result == {
        "entries": [entry], "repointed": [], "merged": [], "descriptions_to_review": []
    }  # fmt: skip


def test_a_repointed_description_stays_attached_to_the_run_it_was_written_for(tmp_path):
    """REL-03: repointing moves an entry's run but not its words, which describe the earlier
    run (its catalogue, its body count). The entry records the run its words were written for,
    kept through later repoints, and the moves list it for review."""

    entry = {
        "run_id": "hyp-21-r1",
        "what": "Deposit hypotheses on catalogue 1.4.0: 21 bodies",
        "run": (tmp_path / "hyp-21-r1").as_posix(),
    }
    first = {str(comparison_key(str(tmp_path / "hyp-21-r1"))): RunFolder(tmp_path, "hyp-72-r1")}

    moved = repoint([entry], first)

    (once,) = moved["entries"]
    assert once["run_id"] == "hyp-72-r1" and once["what"] == entry["what"]
    assert once["what_written_for"] == "hyp-21-r1"
    assert moved["repointed"] == [{"from": "hyp-21-r1", "to": "hyp-72-r1"}]
    assert moved["descriptions_to_review"] == [
        {"run_id": "hyp-72-r1", "what_written_for": "hyp-21-r1"}
    ]
    second = {str(comparison_key(str(tmp_path / "hyp-72-r1"))): RunFolder(tmp_path, "hyp-73-r1")}
    (twice,) = repoint([once], second)["entries"]
    assert twice["run_id"] == "hyp-73-r1" and twice["what_written_for"] == "hyp-21-r1"
    # Words rewritten for the run they name drop the mark, and a later move marks them again.
    rewritten = {**twice, "what": "Deposit hypotheses on catalogue 1.6.0: 72 bodies"}
    rewritten.pop("what_written_for")
    third = {str(comparison_key(str(tmp_path / "hyp-73-r1"))): RunFolder(tmp_path, "hyp-74-r1")}
    (again,) = repoint([rewritten], third)["entries"]
    assert again["what_written_for"] == "hyp-73-r1"


def test_two_entries_on_one_new_run_keep_the_one_that_offers_documents(tmp_path):
    new = RunFolder(tmp_path, "hyp-new-r1")
    entries: list[dict[str, object]] = [
        {"run_id": run_id, "what": what, "run": (tmp_path / run_id).as_posix()}
        for run_id, what in (
            ("hyp-old-r1", "Read by drilling"),
            ("keep-r1", "Other"),
            ("hyp-mid-r1", "Package"),
        )
    ]
    entries[0]["documents"] = False
    entries.append({"run_id": "loose-r1", "what": "Relative", "run": "loose-r1"})
    entries.append({"run_id": "loose-r2", "what": "Relative", "run": "loose-r2"})
    replacement = {
        str(comparison_key(str(tmp_path / folder))): new for folder in ("hyp-old-r1", "hyp-mid-r1")
    }

    result = repoint(entries, replacement)

    assert [(entry["run_id"], entry["what"]) for entry in result["entries"]] == [
        ("hyp-new-r1", "Package"),
        ("keep-r1", "Other"),
        ("loose-r1", "Relative"),
        ("loose-r2", "Relative"),
    ]
    assert result["merged"] == [
        {"run_id": "hyp-new-r1", "kept": "Package", "dropped": "Read by drilling"}
    ]


def test_the_commands_capture_update_start_and_record(licence, monkeypatch):
    from mining_pipeline.engine import processes

    monkeypatch.chdir(licence.work)
    monkeypatch.setattr(release_set, "DELIVERABLES", Path("config/deliverables"))
    runner = CliRunner()
    captured = runner.invoke(
        app, ["pipeline", "capture", str(licence.chain_path), "--licence", "test-licence"]
    )
    assert captured.exit_code == 0, captured.output
    graph_path = licence.work / "config" / "pipelines" / "test_licence.json"
    assert json.loads(captured.stdout)["graph"] == str(Path("config/pipelines/test_licence.json"))
    again = runner.invoke(
        app, ["pipeline", "capture", str(licence.chain_path), "--licence", "test-licence"]
    )
    assert again.exit_code == 2 and "add --merge" in again.output
    started: dict = {}
    monkeypatch.setattr(
        processes, "start_detached", lambda argv, **options: started.update(argv=argv) or 4321
    )

    result = runner.invoke(
        app,
        ["update", "test-licence", "--tag", "next-20261120", "--changed", "view", "--unfrozen"]
        + ["--run"],
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["steps"] == {"view": "named as changed"}
    assert [step["run_id"] for step in report["dry_run"]["steps"]] == ["t-view-next-20261120-r1"]
    assert report["started"]["pid"] == 4321
    assert started["argv"][-1] == str(licence.specs / "t_next_20261120_chain.json")
    assert report["next"][1].startswith("mining-pipeline update test-licence --tag")
    chain = load_chain(licence.specs / "t_next_20261120_chain.json")
    run_chain(chain, launcher=InProcess(monkeypatch))
    _deliverables(licence, load_graph(graph_path), [])

    recorded = runner.invoke(
        app, ["update", "test-licence", "--tag", "next-20261120", "--record-deliverables"]
    )

    assert recorded.exit_code == 0, recorded.output
    assert json.loads(recorded.stdout)["repointed"] == [
        {"from": f"t-view-{TAG}-r1", "to": "t-view-next-20261120-r1"}
    ]
