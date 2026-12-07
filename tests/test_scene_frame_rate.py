"""What the 3-D view leaves undone to draw a frame sooner leaves its picture as it was: the trench
cut read at its textures' one level, and shells wholly outside the view not drawn. Each is drawn
both ways from the positions ``view_frames`` draws, and the pictures compared to the byte."""

from __future__ import annotations

from mining_pipeline.engine.publication.view_frames import VIEWS, capture, compare
from tests.helpers.browser import require_browser

#: Run before the page's own scripts: the address asks for the page's own WebGL, whose drawing
#: these tests measure, until it is removed.
OWN_ENGINE = "history.replaceState(null,'',location.pathname+'?engine=webgl');"
#: Run before the page's own scripts: WebGL offers the page no EXT_shader_texture_lod, so the
#: trench cut reads its textures with texture2D, as it did before.
HIDE_TEXTURE_LOD = (
    "(()=>{const name='EXT_shader_texture_lod',proto=WebGLRenderingContext.prototype;"
    "const get=proto.getExtension,list=proto.getSupportedExtensions;"
    "proto.getExtension=function(n){return n===name?null:get.call(this,n);};"
    "proto.getSupportedExtensions=function(){return (list.call(this)||[]).filter(n=>n!==name);};})();"
)
#: Whether the page reads the cut at level 0.
CUT_READ = "window.__viewFrameNotes={cutLod:CUT_LOD};"
#: The draw calls of each frame.
COUNT_DRAWS = (
    "window.__viewFrameNotes={};"
    "{const drawElements=gl.drawElements.bind(gl);let calls=0;"
    "gl.drawElements=(...a)=>{calls++;return drawElements(...a);};"
    "const counted=draw;draw=function(){calls=0;counted();window.__viewFrameNotes.calls=calls;};}"
)
#: Every shell drawn, whether or not it lies in the view.
NO_CULLING = (
    "{const culling=draw;draw=function(){meshes.forEach(m=>{for(const g of [m,m.full,m.solid,m.large])"
    "if(g)g.cullBox=null;});culling();};}"
)


def _identical(first: dict, second: dict) -> None:
    assert first["errors"] == [] and second["errors"] == [], (first["errors"], second["errors"])
    for name in VIEWS:
        found = compare(first["frames"][name], second["frames"][name])
        assert found["identical"], (name, found)


def _proposed_trench_view(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.helpers.proposed import empty_drill_run, with_trenches
    from tests.test_interpretation_scene import EPSG, SOUTH, WEST, _spec

    trenched = with_trenches(
        empty_drill_run(tmp_path / "trenched", epsg=EPSG),
        WEST + 400.0,
        SOUTH + 400.0,
        ("TR-01", "TR-02"),
    )
    facts = execute(_spec(tmp_path), tmp_path / "out", drill_runs=[trenched])
    return tmp_path / "out" / facts["html"]


def test_the_trench_cut_read_at_its_one_level_draws_the_same_picture(tmp_path):
    """A dug trench and two proposed ones, each cut into the ground: read at level 0 where the
    device offers it, and with texture2D where it does not, the cut leaves the same ground at
    every position, the trench itself among them."""

    from tests.test_dug_trenches import _trench_view

    browser = require_browser("the trench cut read at its textures' one level")
    for folder in ("dug", "proposed"):
        (tmp_path / folder).mkdir()
    _, dug = _trench_view(tmp_path / "dug")
    proposed = _proposed_trench_view(tmp_path / "proposed")
    for page in (dug, proposed):
        read_at_level = capture(
            page,
            browser=browser,
            area="Block",
            window=(700, 500),
            splice=CUT_READ,
            early=OWN_ENGINE,
        )
        read_plain = capture(
            page,
            browser=browser,
            area="Block",
            window=(700, 500),
            splice=CUT_READ,
            early=OWN_ENGINE + HIDE_TEXTURE_LOD,
        )
        assert read_at_level["notes"]["trench"] == {"cutLod": True}
        assert read_plain["notes"]["trench"] == {"cutLod": False}
        _identical(read_at_level, read_plain)


def test_a_shell_outside_the_view_is_not_drawn_and_the_picture_is_the_same(tmp_path):
    """Framed on the south area and closed in on its shell, its trench and its holes, the view
    leaves out the shells wholly outside it, and draws the same picture as with every shell
    drawn."""

    from tests.test_interpretation_scene import _area_view

    browser = require_browser("shells outside the view left out")
    facts, out = _area_view(tmp_path, areas=True)
    page = out / facts["html"]
    culled, whole = (
        capture(
            page, browser=browser, area="South", window=(700, 500), splice=splice, early=OWN_ENGINE
        )
        for splice in (COUNT_DRAWS, COUNT_DRAWS + NO_CULLING)
    )
    _identical(culled, whole)
    calls = {
        name: (culled["notes"][name]["calls"], whole["notes"][name]["calls"])
        for name in VIEWS
        if culled["frames"][name] is not None
    }
    assert all(left <= right for left, right in calls.values()), calls
    assert any(left < right for left, right in calls.values()), calls
