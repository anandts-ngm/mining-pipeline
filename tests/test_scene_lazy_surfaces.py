"""A body's cells are read only once it is shown, and only once; after the graphics context is
lost the page opens again as the reader left it, or as it opens where the browser keeps no
session."""

import pytest

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene
from tests.test_scene_deposit_glow import ball_cells


def _two_bodies() -> dict:
    """The base scene with two shells of cells, the second hidden as the view opens."""

    scene = _scene()
    first = scene["bodies"][0]
    for key in ("vertices", "faces"):
        first.pop(key)
    first["cell_mask"] = ball_cells((-50.0, 0.0, -50.0), 40.0)
    scene["bodies"].append(
        {**first, "name": "Second IP body", "level": 30.0, "visible_default": False,
         "cell_mask": ball_cells((50.0, 0.0, -50.0), 40.0)}
    )  # fmt: skip
    return scene


#: Ahead of the first draw: counts each body's reads of its cells.
COUNT_READS = r"""
const reads=[0,0],ownRead=SceneCellBodies.read;
SceneCellBodies.read=mask=>{reads[S.bodies.findIndex(body=>body.cell_mask===mask)]++;return ownRead(mask);};
const settled=()=>new Promise(next=>{const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();});
"""

LAZY = (
    COUNT_READS
    + r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  await settled();result.opening=[[...reads],three.state('body:0'),three.state('body:1')];
  const tick=document.querySelector('#hud input[data-i="1"]');
  tick.click();await settled();result.shown=[[...reads],three.state('body:1')];
  tick.click();await settled();tick.click();await settled();result.again=[[...reads],three.state('body:1')];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='lazy-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
)


def test_a_body_is_read_once_it_is_shown_and_kept(tmp_path):
    browser = require_browser("bodies read when shown")
    page = before_first_draw(render_scene_html(_two_bodies()), LAZY)
    result = browser_result(browser, tmp_path, page, "lazy-result", budget_ms=6000)
    assert "error" not in result, result["error"]
    # The hidden body's cells are not read as the view opens; shown, they are read; hidden and
    # shown again, they are drawn from what was read.
    assert result["opening"] == [[1, 0], "ready", "idle"]
    assert result["shown"] == [[1, 1], "ready"]
    assert result["again"] == [[1, 1], "ready"]


@pytest.mark.parametrize("storage_unavailable", [False, True])
def test_after_a_lost_context_the_page_opens_as_the_reader_left_it(tmp_path, storage_unavailable):
    """The page keeps the reader's switches, heights, opacity, camera and panel across a lost
    graphics context (scene_page's webglcontextrestored), and reads the bodies shown again; where
    the browser refuses its session storage, it opens as it opens first, without error."""

    browser = require_browser("a lost graphics context")
    blocked = (
        "<script>Object.defineProperty(window,'sessionStorage',{get(){throw new "
        "DOMException('Storage unavailable','SecurityError');}});</script>"
    )
    page = render_scene_html(_two_bodies())
    if storage_unavailable:
        page = page.replace('<script id="scene"', blocked + '<script id="scene"')
    checks = (
        COUNT_READS
        + r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={},context=canvas.getContext('webgl2');
 const done=()=>{const out=document.createElement('pre');out.id='lost-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  const phase=window.name?JSON.parse(window.name):null;
  if(phase){
   window.name='';await settled();
   Object.assign(result,{visible:[visible[0],visible[1]],vexag,bodyAlpha,camera:JSON.stringify(camera.view())===phase.camera,
    panel:[panels.open,document.getElementById('dock').hidden],reads:[...reads],states:[three.state('body:0'),three.state('body:1')],glError:context.getError()});
   inspector.inspect('hole:0');result.inspected=document.getElementById('feature-inspector').dataset.feature;
   done();return;
  }
  await settled();
  document.querySelector('#hud input[data-i="0"]').click();document.querySelector('#hud input[data-i="1"]').click();
  document.getElementById('vex').value='1.7';document.getElementById('vex').dispatchEvent(new Event('input'));
  document.getElementById('body-alpha').value='.65';document.getElementById('body-alpha').dispatchEvent(new Event('input'));
  camera.rotate(7,-3);camera.pan(4,-6,canvas.clientHeight);camera.zoom(123);
  document.getElementById('dock-close').click();await settled();
  const extension=context.getExtension('WEBGL_lose_context');
  window.name=JSON.stringify({camera:JSON.stringify(camera.view())});
  canvas.addEventListener('webglcontextlost',()=>setTimeout(()=>extension.restoreContext(),60),{once:true});
  extension.loseContext();return;
 }catch(e){result.error=String(e&&e.stack||e);}
 done();
},100));
"""
    )
    path = tmp_path / "lost.html"
    path.write_text(page.replace(FIRST_DRAW, checks + FIRST_DRAW), encoding="utf-8")
    result = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf-8"),
        "lost-result",
        path=path,
        window="900,700",
        budget_ms=10000,
        timeout=60,
    )
    assert "error" not in result, result["error"]
    assert result["glError"] == 0 and result["inspected"] == "hole:0", result
    if storage_unavailable:
        # Nothing kept: the view as it opens, its first body read and drawn, the second hidden.
        assert result["visible"] == [True, False], result
        assert result["vexag"] == 1 and result["bodyAlpha"] == 1, result
        assert result["reads"] == [1, 0] and result["states"] == ["ready", "idle"], result
    else:
        # The first body hidden and the second shown, as the reader left them, and only the
        # shown one read again.
        assert result["visible"] == [False, True], result
        assert result["vexag"] == pytest.approx(1.7) and result["bodyAlpha"] == 0.65, result
        assert result["camera"] is True and result["panel"] == [None, True], result
        assert result["reads"] == [0, 1] and result["states"] == ["idle", "ready"], result
