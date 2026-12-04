"""The 3-D view drawn by three.js (?engine=three, the first stage of the owner's decision of 4
December 2026): the page's own WebGL stays the default; under three.js the page makes no WebGL
of its own, and three.js reads each layer itself; it draws the deposit bodies with the glow the
page's own WebGL gives them, finds what lies under the pointer, opens its details (a shell's
piece where its record measures its pieces) and outlines it while they are open, and follows the
small-pieces switch."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_deposit_glow import (
    BODIES,
    DEPTH,
    FIRST,
    RADIUS,
    SPACING,
    _scene,
    saturation,
)
from tests.test_scene_opening import _cube, _licence, _sheet
from tests.test_scene_solid_pieces import _pieces_view

#: The outline round the feature whose details are open: Blueprint's blue 4.
OUTLINE_RGB = (0x4C, 0x90, 0xF0)

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 const done=()=>{const out=document.createElement('pre');out.id='three';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=engineName==='three'?canvas.getContext('webgl2'):gl;
 const ready=()=>engineName==='three'?!!three&&three.pending()===0:surfaces[surfaceIndex]?.status==='ready';
 const wait=()=>{try{if(!ready()){draw();setTimeout(wait,20);return;}
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(__DEPTH__-O[2])*vexag],1000);
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const read=()=>{const data=pixels();
   const at=(x,y)=>{const i=4*((canvas.height-1-Math.round(y))*canvas.width+Math.round(x));return [data[i],data[i+1],data[i+2]];};
   const mean=(points)=>[0,1,2].map(c=>points.reduce((s,p)=>s+p[c],0)/points.length);
   const around=(c,r)=>mean([...Array(12).keys()].map(k=>{const a=k*Math.PI/6;return at(c.x+r*Math.cos(a),c.y+r*Math.sin(a));}));
   return S.bodies.map((_,i)=>{const x=__FIRST__+__SPACING__*i,c=project(x,0,__DEPTH__),edge=project(x+__RADIUS__,0,__DEPTH__),r=Math.hypot(edge.x-c.x,edge.y-c.y);
    return {ring:around(c,r+5),centre:mean([at(c.x,c.y),around(c,0.25*r)]),rim:around(c,0.93*r)};});};
  const shown=read();S.bodies.forEach((_,i)=>{visible[i]=false;});const hidden=read();S.bodies.forEach((_,i)=>{visible[i]=true;});
  result.ring=shown.map((s,i)=>s.ring.map((v,c)=>v-hidden[i].ring[c]));result.centre=shown.map(s=>s.centre);result.rim=shown.map(s=>s.rim);
  // How many pixels are drawn in the outline's blue.
  const outlined=()=>{const data=pixels();let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-__R__)<=3&&Math.abs(data[i+1]-__G__)<=3&&Math.abs(data[i+2]-__B__)<=3)n++;return n;};
  const c=project(__FIRST__,0,__DEPTH__),box=canvas.getBoundingClientRect(),x=box.left+c.x,y=box.top+c.y;
  result.before=outlined();
  if(engineName==='three'){
   const hit=three.pick(x,y),body=three.pick(x,y,key=>key.startsWith('body:'));
   result.pick={hit:hit&&hit.key,body:body&&body.key,east:body&&body.point[0]+O[0],north:body&&body.point[1]+O[1],rl:body&&body.point[2]+O[2]};
  }
  const entry=inspector.pick(x,y);result.details=entry&&entry.key;
  inspector.inspect('body:0');result.open=outlined();
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));result.closed=outlined();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""
for name, value in (("DEPTH", DEPTH), ("RADIUS", RADIUS), ("FIRST", FIRST), ("SPACING", SPACING)):
    CHECKS = CHECKS.replace(f"__{name}__", str(value))
for name, value in zip("RGB", OUTLINE_RGB, strict=True):
    CHECKS = CHECKS.replace(f"__{name}__", str(value))


def _drawn(tmp_path, engine: str | None) -> dict:
    browser = require_browser("the 3-D view drawn by three.js")
    page = before_first_draw(render_scene_html(_scene()), CHECKS)
    path = tmp_path / f"{engine or 'default'}.html"
    url = path.as_uri() + (f"?engine={engine}" if engine else "")
    result = browser_result(
        browser, tmp_path, page, "three", window="1400,800", budget_ms=8000, path=path, url=url
    )
    assert "error" not in result, result
    assert result["glError"] == 0, result
    return result


@pytest.fixture(scope="module")
def drawn(tmp_path_factory) -> dict[str, dict]:
    return {
        engine: _drawn(tmp_path_factory.mktemp(engine), None if engine == "webgl" else engine)
        for engine in ("webgl", "three")
    }


def test_the_page_draws_with_its_own_webgl_unless_its_address_asks_for_three(drawn) -> None:
    assert drawn["webgl"]["engine"] == "webgl"
    assert drawn["three"]["engine"] == "three"


def test_three_draws_the_deposit_bodies_and_their_glow_as_the_pages_own_webgl_does(
    drawn,
) -> None:
    for engine, result in drawn.items():
        ring = np.array(result["ring"])
        very_strong, strong, positive, weak, barren_glowing, barren_matte, gold = ring.sum(axis=1)
        assert very_strong > strong > positive > 30, (engine, ring)
        assert abs(weak) <= 6 and abs(barren_matte) <= 6, (engine, ring)
        for halo in ring[[0, 1, 2, 4, 6]]:
            assert halo.min() > 0.8 * halo.max(), (engine, ring)
        assert gold > 0.8 * very_strong, (engine, ring)
        whiter = saturation(np.array(result["centre"])) - saturation(np.array(result["rim"]))
        assert whiter[0] > whiter[1] > whiter[2] > 0.07, (engine, whiter)
    # Seen through the same ground, each body's fill is its colour in both engines, to within
    # the page's own WebGL's ambient occlusion and the two engines' different antialiasing.
    centre = {engine: np.array(result["centre"]) for engine, result in drawn.items()}
    assert np.abs(centre["three"] - centre["webgl"]).max() < 20, centre
    halo = {engine: np.array(result["ring"]).sum(axis=1) for engine, result in drawn.items()}
    assert np.allclose(halo["three"], halo["webgl"], rtol=0.35, atol=12), halo
    assert len(halo["three"]) == len(BODIES)


def test_three_picks_the_feature_under_the_pointer_and_outlines_it_while_its_details_are_open(
    drawn,
) -> None:
    result = drawn["three"]
    # The ground lies over the bodies; the details look through it to the body beneath, as the
    # page's own picking does.
    assert result["pick"]["hit"] == "ground", result["pick"]
    assert result["pick"]["body"] == "body:0", result["pick"]
    assert abs(result["pick"]["east"] - FIRST) < RADIUS + 1, result["pick"]
    assert abs(result["pick"]["north"]) < RADIUS + 1, result["pick"]
    assert DEPTH - RADIUS - 1 < result["pick"]["rl"] < DEPTH + RADIUS + 1, result["pick"]
    assert result["details"] == "body:0"
    # No pixel is drawn in the outline's blue until the body's details open, and none after
    # they close.
    assert result["before"] == 0 and result["closed"] == 0, result
    assert result["open"] > 200, result
    # The page's own WebGL draws no outline.
    assert drawn["webgl"]["details"] == "body:0"
    assert drawn["webgl"]["open"] == 0, drawn["webgl"]


PIECES = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 try{
  showGround=showFloor=false;camera.orient(0,1.2);camera.frame([20-O[0],0-O[1],(-10-O[2])*vexag],200);
  const panel=document.getElementById('feature-inspector'),context=canvas.getContext('webgl2');
  const outlined=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-__R__)<=3&&Math.abs(data[i+1]-__G__)<=3&&Math.abs(data[i+2]-__B__)<=3)n++;return n;};
  const click=(e,n,z)=>{draw();const p=project(e,n,z);canvas.dispatchEvent(new MouseEvent('click',{clientX:Math.round(p.x),clientY:Math.round(p.y),bubbles:true}));
   return {key:panel.hidden?null:panel.dataset.feature,title:panel.querySelector('h2')?.textContent,outline:outlined()};};
  result.big=click(0,-40,-10);result.small=click(75,-20,0);
  inspector.inspect('body:0');result.whole=outlined();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='pieces-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
for name, value in zip("RGB", OUTLINE_RGB, strict=True):
    PIECES = PIECES.replace(f"__{name}__", str(value))


def test_three_opens_and_outlines_the_piece_of_a_shell_under_the_pointer(tmp_path) -> None:
    browser = require_browser("a shell's pieces drawn by three.js")
    page = before_first_draw(render_scene_html(_pieces_view()), PIECES)
    path = tmp_path / "pieces.html"
    result = browser_result(
        browser,
        tmp_path,
        page,
        "pieces-result",
        budget_ms=6000,
        timeout=120,
        path=path,
        url=path.as_uri() + "?engine=three",
    )
    assert "error" not in result, result["error"]
    assert result["engine"] == "three" and result["glError"] == 0, result
    big, small = result["big"], result["small"]
    # The same pieces as the page's own WebGL opens (test_scene_solid_pieces).
    assert big["key"] == "piece:0:0" and small["key"] == "piece:0:1", result
    assert big["title"].endswith("· Piece 1 of 2") and small["title"].endswith("· Piece 2 of 2")
    # Each piece is outlined alone, the smaller block's outline the shorter, and the whole
    # shell's goes round both.
    assert 0 < small["outline"] < big["outline"] < result["whole"], result


#: Recorded from before the page's first script runs: each WebGL context asked for (its kind and
#: its canvas's id) and each WebGL 1 object made (buffers, programs, textures, framebuffers).
WEBGL_RECORDER = r"""<script>
window.__webgl={contexts:[],made:0};
(()=>{const getContext=HTMLCanvasElement.prototype.getContext;
 HTMLCanvasElement.prototype.getContext=function(kind,...rest){if(/webgl/.test(kind))window.__webgl.contexts.push(`${kind}#${this.id||'-'}`);return getContext.call(this,kind,...rest);};
 for(const name of ['createBuffer','createProgram','createTexture','createFramebuffer','createRenderbuffer']){const own=WebGLRenderingContext.prototype[name];
  WebGLRenderingContext.prototype[name]=function(...args){window.__webgl.made++;return own.apply(this,args);};}})();
</script>"""

CONTEXTS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 const done=()=>{const out=document.createElement('pre');out.id='contexts';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{try{if(engineName==='three'&&!(three&&three.pending()===0)){draw();setTimeout(wait,20);return;}
  draw();Object.assign(result,window.__webgl,{pageWebGL:gl instanceof WebGLRenderingContext});
  if(engineName==='three')result.drawn=three.stats();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_under_three_the_page_makes_no_webgl_of_its_own(tmp_path, engine) -> None:
    """three.js draws with the one WebGL 2 context it asks for on the page's canvas; the page
    makes no context, program or buffer of its own beside it, so no layer is read for a second,
    hidden engine. The page's own WebGL, the default, works on the same canvas as before."""

    browser = require_browser("the page's WebGL under three.js")
    page = before_first_draw(render_scene_html(_scene()), CONTEXTS)
    assert page.count("<head>") == 1
    page = page.replace("<head>", "<head>" + WEBGL_RECORDER)
    path = tmp_path / f"{engine}.html"
    url = path.as_uri() + ("?engine=three" if engine == "three" else "")
    result = browser_result(
        browser, tmp_path, page, "contexts", window="1400,800", budget_ms=8000, path=path, url=url
    )
    assert "error" not in result, result
    assert result["engine"] == engine
    if engine == "three":
        assert result["contexts"] == ["webgl2#c"], result
        assert result["made"] == 0 and result["pageWebGL"] is False, result
        assert result["drawn"]["geometries"] > 0 and result["drawn"]["triangles"] > 0, result
    else:
        assert result["contexts"] == ["webgl#c"], result
        assert result["made"] > 0 and result["pageWebGL"] is True, result


SWITCH = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 const done=()=>{const out=document.createElement('pre');out.id='switch';out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  const context=canvas.getContext('webgl2'),tick=document.getElementById('pieces');
  const frame=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const differ=(a,b)=>{let n=0;for(let i=0;i<a.length;i+=4)if(Math.abs(a[i]-b[i])+Math.abs(a[i+1]-b[i+1])+Math.abs(a[i+2]-b[i+2])>6)n++;return n;};
  const picked=()=>{draw();const p=project(300,0,-30);return three.pick(p.x,p.y,key=>key==='body:0')?.key??null;};
  const hidden=frame();result.opened=[hideSmallPieces,picked()];
  tick.click();const shown=frame();result.shown=[hideSmallPieces,picked()];
  tick.click();const again=frame();result.hidden=[hideSmallPieces,picked()];
  result.changed=differ(hidden,shown);result.restored=differ(hidden,again);
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();
},300));
"""


def test_three_follows_the_small_pieces_switch(tmp_path) -> None:
    """The shell of test_scene_opening's switch test, drawn by three.js: it opens without its
    small block, neither drawn nor picked; switched off, the block is drawn and picked; switched
    on again, the view is as it opened."""

    browser = require_browser("the small-pieces switch under three.js")
    scene = _licence()
    pieces = [_cube((-300, 0, -40), 50.0), _cube((300, 0, -30), 10.0)]
    pieces += [_sheet((0, 300, -20), 50.0), _sheet((0, -300, -20), 10.0)]
    points, faces, offset = [], [], 0
    for piece_points, piece_faces in pieces:
        points.append(piece_points)
        faces.append(piece_faces + offset)
        offset += len(piece_points)
    scene["bodies"][0].update(encode_display_surface(np.vstack(points), np.vstack(faces)))
    scene["bodies"][0]["display_cell_m"] = 25.0
    page = before_first_draw(render_scene_html(scene), SWITCH)
    path = tmp_path / "switch.html"
    result = browser_result(
        browser,
        tmp_path,
        page,
        "switch",
        window="1200,800",
        budget_ms=6000,
        path=path,
        url=path.as_uri() + "?engine=three",
    )
    assert "error" not in result, result
    assert result["engine"] == "three" and result["glError"] == 0, result
    assert result["opened"] == [True, None], result
    assert result["shown"] == [False, "body:0"], result
    assert result["hidden"] == [True, None], result
    assert result["changed"] > 20 and result["restored"] == 0, result
