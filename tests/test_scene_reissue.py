"""A sealed 3-D view drawn again by today's viewer (``interpretation.scene-reissue``): the page
holds the sealed view's scene value for value and today's scripts, look and words, as a page
written now from that scene would."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.datasets.scene_transport import read_scene_payload
from mining_pipeline.engine.workflows import operations, scene_reissue
from mining_pipeline.engine.workflows.operations import OperationPhase
from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_assets import write_scene_document
from tests.helpers.runs import (
    LITERAL_OPERATION,
    LITERAL_WORKFLOW,
    literal_operation,
    passing_report,
)
from tests.helpers.scenes import _scene

REISSUE = "interpretation.scene-reissue"
SCENE = "interpretation.scene"
#: The slate gradient the view was drawn on before 17 December 2026, standing for an older
#: viewer's look in a sealed page.
OLD_STYLE = {"backdrop_top": [0.290196, 0.345098, 0.407843], "backdrop_bottom": [0.105882] * 3}


def _parts(page: Path) -> dict[str, str]:
    """Each of the page's data elements, its parts joined, by name."""

    found: dict[str, str] = {}
    for name, body in re.findall(
        r'<script (?:id|data-continues)="([a-z-]+)" type="application/json">(.*?)</script>',
        page.read_text(encoding="utf-8"),
        re.S,
    ):
        found[name] = found.get(name, "") + body
    return found


def _sealed_page(folder: Path, scene: dict | None = None) -> Path:
    """A view's page as an older viewer wrote it: today's page with the old backdrop's style."""

    page = write_scene_document(
        folder / "Area_3D_View.html", scene or _scene(), asset_threshold_bytes=0
    )
    text = page.read_text(encoding="utf-8")
    style = _parts(page)["scene-style"]
    page.write_text(text.replace(style, json.dumps(OLD_STYLE)), encoding="utf-8")
    return page


def test_a_view_drawn_again_holds_its_scene_and_todays_viewer(tmp_path):
    """The page drawn again holds the sealed page's scene and drill logs as they were and the
    scene style of today's code; it is the page a view written now from that scene would be, byte
    for byte; its facts name the page it was drawn from."""

    source = _sealed_page(tmp_path / "sealed")
    facts = scene_reissue.execute(source.parent, tmp_path / "reissue")

    drawn = tmp_path / "reissue" / source.name
    assert sha256_value(read_scene_payload(drawn)) == sha256_value(read_scene_payload(source))
    before, after = _parts(source), _parts(drawn)
    assert after["drill-log-data"] == before["drill-log-data"]
    assert json.loads(before["scene-style"]) == OLD_STYLE
    assert json.loads(after["scene-style"]) == color_ramps.scene_style()
    fresh = write_scene_document(
        tmp_path / "fresh" / source.name, read_scene_payload(source), asset_threshold_bytes=0
    )
    assert drawn.read_bytes() == fresh.read_bytes()
    assert facts["source_page"] == source.name
    assert facts["scene_sha256"] == sha256_value(read_scene_payload(source))
    assert json.loads((drawn.parent / scene_reissue.FACTS).read_text(encoding="utf-8")) == facts


def test_a_view_is_drawn_again_from_exactly_one_page(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="holds 0 3-D view pages"):
        scene_reissue.execute(empty, tmp_path / "out")
    two = tmp_path / "two"
    _sealed_page(two)
    write_scene_document(two / "Other_3D_View.html", _scene(), asset_threshold_bytes=0)
    with pytest.raises(ValueError, match="holds 2 3-D view pages"):
        scene_reissue.execute(two, tmp_path / "out")


def test_a_view_whose_scene_would_change_is_not_drawn_again(tmp_path):
    """A page written before a key was renamed holds its scene under the old name; drawn again it
    would hold another scene, so it is refused and left to interpretation.scene."""

    scene = _scene()
    scene["bodies"][0]["bayes_factor"] = 3.0
    source = _sealed_page(tmp_path / "sealed", scene)
    with pytest.raises(ValueError, match="holds a scene other than"):
        scene_reissue.execute(source.parent, tmp_path / "reissue")


def _invocation(work: Path, scene_run: str) -> Path:
    path = work / "reissue.json"
    path.write_text(json.dumps({"inputs": {"scene_run": scene_run}}), encoding="utf-8")
    return path


def test_a_view_is_drawn_again_only_from_a_sealed_view(project, monkeypatch):
    """A folder no run sealed and a sealed run of another operation are refused before anything
    is read."""

    from mining_pipeline.engine.workflows.operations import resolve_operation
    from mining_pipeline.pipeline import run_pipeline

    config, register, work = project

    def bound(scene_run: str):
        operation = resolve_operation(REISSUE, _invocation(work, scene_run))
        operation.bind_context(config, register)
        return operation

    loose = work / "loose"
    _sealed_page(loose)
    with pytest.raises(ValueError, match="which is no sealed run"):
        bound(str(loose))
    with monkeypatch.context() as patch:
        other = literal_operation(patch, work)
        manifest = run_pipeline(
            config, register, workflow=LITERAL_WORKFLOW, spec=other, run_id="other-r1"
        )
        assert not manifest.error, manifest.error
    with pytest.raises(ValueError, match=f"a {LITERAL_WORKFLOW} run"):
        bound("other-r1")


def test_a_sealed_view_drawn_again_is_sealed_as_its_own_run(project, monkeypatch):
    """A sealed view run, drawn again by the operation, gives a sealed run of its own whose page
    holds the view's scene and whose record names the view's run."""

    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.pipeline import run_pipeline

    config, register, work = project
    with monkeypatch.context() as patch:
        # A view run stands in for interpretation.scene: the operation's record and seal, with a
        # page written as a view's.
        view = replace(LITERAL_OPERATION, id=SCENE, phase_id="11")
        registered = operations.operation_spec
        patch.setattr(operations, "operation_spec", lambda w: view if w == SCENE else registered(w))

        def run(operation, ctx):
            from mining_pipeline.engine.run_context import PhaseResult

            page = _sealed_page(ctx.phase_dir(operation.id) / "scientific")
            outputs = sorted(path for path in page.parent.rglob("*") if path.is_file())
            return PhaseResult(operation.id, outputs=outputs)

        patch.setattr(OperationPhase, "run", run)
        patch.setattr(OperationPhase, "qaqc", lambda self, _ctx: passing_report(self))
        spec = work / "view.json"
        spec.write_text(json.dumps({"inputs": {}}), encoding="utf-8")
        manifest = run_pipeline(config, register, workflow=SCENE, spec=spec, run_id="view-r1")
        assert not manifest.error, manifest.error
    sealed = RunLayout(config.runs_root, "view-r1").sealed_phase("11") / "scientific"
    source = scene_reissue.source_page(sealed)

    manifest = run_pipeline(
        config, register, workflow=REISSUE, spec=_invocation(work, "view-r1"), run_id="again-r1"
    )
    assert not manifest.error, manifest.error
    drawn = RunLayout(config.runs_root, "again-r1").sealed_phase("11") / "scientific"
    page = scene_reissue.source_page(drawn)
    assert page.name == source.name
    assert sha256_value(read_scene_payload(page)) == sha256_value(read_scene_payload(source))
    facts = json.loads((drawn / "Operation_Facts.json").read_text(encoding="utf-8"))
    assert "view-r1" in json.dumps(facts)
