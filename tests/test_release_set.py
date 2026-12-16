"""A current set of deliverables holds one run of each design step (REL-07, REL-01, REL-02).

Each run is a real run of the literal operation (``tests/helpers/runs``) reading the runs its
invocation names, so every binding the check follows is the one a run's manifest recorded. The
literal operation stands for the design operations: the check is told to hold it as one.

The runs mirror Buduunkhad's BT-1 round of 14 December 2026: two designs (``a`` on the earlier
deposit hypotheses, ``b`` on the later), each with its calculation, value, package and view.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from mining_pipeline.engine.chain import release_set
from mining_pipeline.engine.chain.release_set import (
    Product,
    ReleaseError,
    check_release,
    mixtures,
    registered_products,
)
from mining_pipeline.engine.storage.run_inventory import RunFolder
from tests.helpers.runs import (
    LITERAL_WORKFLOW,
    literal_operation,
    run_under,
    write_literal_output_with_bindings,
)

#: The literal operation's inputs that name runs, in the order a step reads them.
READS = ("terrain_run", "satellite_run", "geology_run")


class Design:
    """Literal runs as a licence's design steps make them: one series per step, named by its
    invocation file, every run of the study in one runs root."""

    def __init__(self, project, monkeypatch) -> None:
        _config, _register, work = project
        self.work, self.monkeypatch = work, monkeypatch
        self.config = work / "config" / "areas" / "buduunkhad.json"
        literal_operation(monkeypatch, work, write_literal_output_with_bindings)
        monkeypatch.setattr(release_set, "RELEASE_OPERATIONS", frozenset({LITERAL_WORKFLOW}))

    def run(self, step: str, run_id: str, *reads: RunFolder, root: str = "design") -> RunFolder:
        spec = self.work / "specs" / root / run_id / f"{step}.json"
        spec.parent.mkdir(parents=True)
        inputs = {
            key: (run.path / "phases" / "02").as_posix()
            for key, run in zip(READS, reads, strict=False)
        }
        spec.write_text(json.dumps({"inputs": inputs}), encoding="utf-8")
        _manifest, runs_root = run_under(
            self.monkeypatch, self.config, self.work / "roots" / root, spec, run_id
        )
        return RunFolder(runs_root, run_id)


@pytest.fixture
def bt1(project, monkeypatch):
    design = Design(project, monkeypatch)
    runs = {}
    for name in ("a", "b"):
        hypotheses = design.run("hypotheses", f"hyp-{name}-r1")
        drill = design.run("drill", f"drill-{name}-r1", hypotheses)
        value = design.run("value", f"value-{name}-r1", drill, hypotheses)
        package = design.run("package", f"package-{name}-r1", drill, value)
        scene = design.run("scene", f"scene-{name}-r1", drill, value, hypotheses)
        runs[name] = {
            "hypotheses": hypotheses,
            "drill": drill,
            "value": value,
            "package": package,
            "scene": scene,
        }
    return design, runs


def _products(*runs: RunFolder) -> list[Product]:
    return [Product(run, "test.json") for run in runs]


def _runs(mixture) -> set[str]:
    return set(mixture.runs)


def test_a_current_set_on_one_run_of_each_design_step_passes(bt1):
    _design, runs = bt1
    later = runs["b"]

    assert mixtures(_products(*later.values())) == []
    check_release(_products(*later.values()), refusal="so nothing is recorded")


def test_packages_of_an_earlier_design_beside_a_later_calculation_are_refused(bt1):
    """REL-07: the calculation and value of the later design, the packages and the view of the
    earlier one, as Buduunkhad's register held them on 14 December 2026."""

    _design, runs = bt1
    current = _products(
        runs["b"]["hypotheses"],
        runs["b"]["drill"],
        runs["b"]["value"],
        runs["a"]["package"],
        runs["a"]["scene"],
    )

    found = {mixture.producer.spec: mixture for mixture in mixtures(current)}

    assert _runs(found["drill.json"]) == {"drill-a-r1", "drill-b-r1"}
    assert found["drill.json"].runs["drill-a-r1"] == ("package-a-r1", "scene-a-r1")
    assert found["drill.json"].runs["drill-b-r1"] == ("drill-b-r1", "value-b-r1")
    assert _runs(found["value.json"]) == {"value-a-r1", "value-b-r1"}
    assert _runs(found["hypotheses.json"]) == {"hyp-a-r1", "hyp-b-r1"}
    with pytest.raises(ReleaseError) as refused:
        check_release(current, refusal="so nothing is recorded")
    message = str(refused.value)
    assert "so nothing is recorded" in message
    assert "drill-a-r1 (bound by package-a-r1, scene-a-r1)" in message
    assert "drill-b-r1 (bound by drill-b-r1, value-b-r1)" in message


def test_one_product_binding_two_runs_of_one_step_is_refused_alone(bt1):
    """REL-01: a view showing the later deposit hypotheses' bodies beside the earlier design,
    whose calculation read the earlier hypotheses."""

    design, runs = bt1
    mixed = design.run(
        "scene", "scene-mixed-r1", runs["a"]["drill"], runs["a"]["value"], runs["b"]["hypotheses"]
    )

    found = {item.producer.spec: item for item in mixtures(_products(mixed))}["hypotheses.json"]

    assert found.runs == {"hyp-a-r1": ("scene-mixed-r1",), "hyp-b-r1": ("scene-mixed-r1",)}
    assert found.routes["hyp-a-r1"] == ("scene-mixed-r1 > drill-a-r1 > hyp-a-r1",)
    with pytest.raises(ReleaseError, match="scene-mixed-r1 > drill-a-r1 > hyp-a-r1"):
        check_release(_products(mixed), refusal="so it is not published")


def test_a_run_reading_an_earlier_run_of_its_own_step_stands_for_it(bt1):
    """A drill calculation reusing an earlier one's geology (its ``previous`` input), or one
    trenching an earlier one again, replaces it; a product of the earlier run does not."""

    design, runs = bt1
    again = design.run("drill", "drill-c-r1", runs["b"]["drill"])
    valued = design.run("value", "value-c-r1", again, runs["b"]["hypotheses"])

    assert mixtures(_products(again, valued, runs["b"]["hypotheses"])) == []
    (found,) = [
        item
        for item in mixtures(_products(again, runs["b"]["value"]))
        if item.producer.spec == "drill.json"
    ]
    assert found.runs == {"drill-b-r1": ("value-b-r1",), "drill-c-r1": ("drill-c-r1",)}


def _register(folder: Path, name: str, entries: list[dict]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps({"licence": name, "deliverables": entries}), encoding="utf-8")
    return path


def _entry(run: RunFolder, **flags) -> dict:
    return {"run_id": run.run_id, "what": run.run_id, "run": run.path.as_posix(), **flags}


def test_entries_marked_historical_leave_the_current_set(bt1):
    design, runs = bt1
    folder = design.work / "deliverables"
    entries = [_entry(run) for run in runs["b"].values()]
    kept = _entry(runs["a"]["scene"], historical="published 3 December 2026, kept to compare")
    path = _register(folder, "bkh.json", [*entries, kept])

    own, others = registered_products(path)

    assert [item.run.run_id for item in own] == [run.run_id for run in runs["b"].values()]
    assert others == []
    check_release(own, others, refusal="so nothing is recorded")
    with pytest.raises(ReleaseError, match="scene-a-r1"):
        check_release([*own, Product(runs["a"]["scene"], "bkh.json")], refusal="x")
    for flag in ("", 1, None):
        _register(folder, "bkh.json", [*entries, _entry(runs["a"]["scene"], historical=flag)])
        with pytest.raises(ReleaseError, match="historical"):
            registered_products(path)


def test_a_ranking_across_licences_must_read_each_licences_current_hypotheses(bt1):
    """REL-02: a ranking in one licence's register that read another licence's earlier deposit
    hypotheses holds that licence back; a mixture only among a third licence's runs does not."""

    design, runs = bt1
    folder = design.work / "deliverables"
    ranking = design.run("ranking", "ranking-r1", runs["a"]["hypotheses"])
    _register(folder, "nkh.json", [_entry(ranking)])
    bkh = _register(folder, "bkh.json", [_entry(run) for run in runs["b"].values()])

    own, others = registered_products(bkh)

    assert [item.run.run_id for item in others] == ["ranking-r1"]
    with pytest.raises(ReleaseError) as refused:
        check_release(own, others, refusal="so nothing is recorded")
    assert "hyp-a-r1 (bound by ranking-r1 in nkh.json)" in str(refused.value)

    _register(folder, "nkh.json", [_entry(ranking, historical="the ranking of 1 December")])
    zuun = [_entry(design.run("zuun_drill", f"zuun-drill-{n}-r1")) for n in (1, 2)]
    _register(folder, "zuun.json", zuun)
    own, others = registered_products(bkh)
    check_release(own, others, refusal="so nothing is recorded")
    assert [item.producer.spec for item in mixtures(others, own)] == ["zuun_drill.json"]


def test_two_drill_runs_of_one_id_in_different_work_roots_are_refused_in_one_set(bt1, monkeypatch):
    """A field identifier is ``<drill run id>/<name>``: unique only while no two drill runs the
    set stands on share an id, which two work roots can (REL-07). Their products are of different
    series, so no mixture is found, but the set is refused."""

    design, runs = bt1
    monkeypatch.setattr(release_set, "FIELD_ID_OPERATIONS", frozenset({LITERAL_WORKFLOW}))
    elsewhere = design.run("drill", "drill-a-r1", root="parallel")
    package = design.run("package", "package-x-r1", elsewhere, root="parallel")
    current = _products(runs["a"]["package"], package)

    assert mixtures(current) == []
    with pytest.raises(ReleaseError) as refused:
        check_release(current, refusal="so nothing is recorded")
    message = str(refused.value)
    assert "drill-a-r1" in message and "so nothing is recorded" in message
    assert str(runs["a"]["drill"].runs_root) in message and str(elsewhere.runs_root) in message
    # Either work root's design alone passes.
    check_release(_products(*runs["a"].values()), refusal="x")
    check_release(_products(package), refusal="x")


def test_a_bound_run_that_is_gone_or_unreadable_cannot_be_traced(bt1):
    design, runs = bt1
    gone = design.run("hypotheses", "hyp-gone-r1")
    reader = design.run("drill", "drill-gone-r1", gone)
    shutil.rmtree(gone.path)

    with pytest.raises(ReleaseError, match="hyp-gone-r1.*no longer exists"):
        check_release(_products(reader), refusal="x")

    manifest = runs["b"]["value"].path / "run_manifest.json"
    manifest.write_text("{", encoding="utf-8")
    with pytest.raises(ReleaseError, match="value-b-r1.*no readable manifest"):
        check_release(_products(runs["b"]["package"]), refusal="x")
    with pytest.raises(ReleaseError, match="no-such-run"):
        check_release(_products(RunFolder(design.work, "no-such-run")), refusal="x")
